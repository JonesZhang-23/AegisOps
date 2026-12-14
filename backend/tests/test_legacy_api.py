from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.sql.schema import MetaData


@pytest.fixture
def legacy_app(monkeypatch):
    for key, value in {
        "MYSQL_HOST": "127.0.0.1",
        "MYSQL_PORT": "3306",
        "MYSQL_USER": "test",
        "MYSQL_PASSWORD": "test",
        "MYSQL_DATABASE": "test",
    }.items():
        monkeypatch.setenv(key, value)

    # The legacy application creates tables on import.
    monkeypatch.setattr(MetaData, "create_all", Mock())
    import main

    return main.app


def test_legacy_openapi_routes(legacy_app):
    assert legacy_app.openapi()["info"]["version"] == "2.1.0"
    kb = "/api/knowledge-bases/{knowledge_base_id}"
    expected = {
        "/": {"get"},
        "/api/auth/register": {"post"},
        "/api/auth/login": {"post"},
        "/api/auth/me": {"get"},
        "/api/auth/admin/test": {"get"},
        "/api/knowledge-bases": {"get", "post"},
        kb: {"get", "patch", "delete"},
        f"{kb}/documents": {"post"},
        f"{kb}/documents/{{document_id}}": {"delete"},
        f"{kb}/documents/{{document_id}}/process": {"post"},
        f"{kb}/search": {"post"},
        f"{kb}/index": {"get"},
        f"{kb}/index/rebuild": {"post"},
        "/api/research/evaluations/retrieval": {"get"},
        f"{kb}/qa": {"post"},
        f"{kb}/chat": {"post"},
        "/api/agent/run": {"post"},
        "/api/agent/chat": {"post"},
        "/api/agent/knowledge-bases/{knowledge_base_id}/run": {"post"},
    }
    paths = legacy_app.openapi()["paths"]
    for path, methods in expected.items():
        assert methods <= paths[path].keys()


def test_qa_checks_owner_before_retrieval(legacy_app, monkeypatch):
    from app.api import qa

    lookup = Mock(return_value=None)
    retrieve = Mock()
    monkeypatch.setattr(qa, "get_knowledge_base", lookup)
    monkeypatch.setattr(qa, "answer_question", retrieve)
    db = Mock()

    with pytest.raises(HTTPException) as error:
        qa.knowledge_base_qa(9, qa.QARequest(question="Redis?"), db, SimpleNamespace(id=42))

    assert error.value.status_code == 404
    lookup.assert_called_once_with(db=db, knowledge_base_id=9, owner_id=42)
    retrieve.assert_not_called()


def test_wiki_research_requires_admin_and_validates_query(legacy_app, monkeypatch):
    from app.api import research
    from app.dependencies import get_current_user

    run = AsyncMock(return_value={"status": "evidence_found"})
    monkeypatch.setattr(research, "run_wiki_research", run)
    endpoint = "/api/research/wiki"
    client = TestClient(legacy_app)
    assert client.post(endpoint, json={"question": "Redis PING"}).status_code == 401

    try:
        legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="user")
        assert client.post(endpoint, json={"question": "Redis PING"}).status_code == 403
        run.assert_not_called()

        legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="admin")
        assert client.post(endpoint, json={"question": "  "}).status_code == 422
        response = client.post(endpoint, json={"question": " Redis PING "})
        assert response.status_code == 200
        assert response.json()["status"] == "evidence_found"
        run.assert_awaited_once_with("Redis PING", [], 2, True, public_query=None)
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)


def test_research_workbench_serves_same_origin_assets(legacy_app):
    client = TestClient(legacy_app)
    page = client.get("/research/")
    assert page.status_code == 200
    assert 'src="./app.js?v=2.1-hybrid"' in page.text
    assert 'href="./styles.css' in page.text
    assert client.get("/research/app.js").status_code == 200
    assert client.get("/research/styles.css").status_code == 200
    assert client.get("/research/platform.js").status_code == 200


def test_evaluation_page_api_requires_admin(legacy_app, monkeypatch):
    from app.api import research
    from app.dependencies import get_current_user

    client = TestClient(legacy_app)
    url = "/api/research/evaluations/latest"
    assert client.get(url).status_code == 401
    legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(role="admin")
    try:
        monkeypatch.setattr(research, "read_evaluation", lambda: None)
        assert client.get(url).status_code == 404
        monkeypatch.setattr(research, "read_evaluation", lambda: {"recall_at_5": 1.0})
        assert client.get(url).json()["recall_at_5"] == 1.0
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)


def test_platform_lists_are_protected_and_owner_scoped(legacy_app, monkeypatch):
    from app.api import agent, document
    from app.dependencies import get_current_user

    client = TestClient(legacy_app)
    docs = "/api/knowledge-bases/42/documents"
    diagnostics = "/api/agent/diagnostics"
    assert client.get(docs).status_code == 401
    assert client.get(diagnostics).status_code == 401
    history = Mock(return_value=[])
    lookup = Mock(return_value=None)
    monkeypatch.setattr(agent, "list_diagnostics", history)
    monkeypatch.setattr(document, "get_knowledge_base", lookup)
    legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, role="user")
    legacy_app.dependency_overrides[document.get_db] = lambda: Mock()
    try:
        assert client.get(docs).status_code == 404
        assert lookup.call_args.kwargs["owner_id"] == 7
        assert client.get(diagnostics).json() == []
        history.assert_called_once_with(7)
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)
        legacy_app.dependency_overrides.pop(document.get_db, None)


def test_fixed_diagnostic_requires_login_and_rejects_unknown_tool(legacy_app, monkeypatch):
    from app.api import agent
    from app.dependencies import get_current_user

    direct = Mock(return_value={
        "question": "check_redis_connection", "answer": "ok", "tool_calls": [],
        "tool_call_count": 1, "metrics": {"model_calls": 0},
    })
    model = Mock()
    monkeypatch.setattr(agent, "run_redis_diagnostic", direct)
    monkeypatch.setattr(agent, "run_agent_langchain", model)
    monkeypatch.setattr(agent, "remember_diagnostic", Mock())
    client = TestClient(legacy_app)
    base = "/api/agent/diagnostics/redis/"
    assert client.post(base + "check_redis_connection").status_code == 401
    legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, role="user")
    try:
        assert client.post(base + "check_redis_connection").json()["metrics"]["model_calls"] == 0
        assert client.post(base + "redis_flush").status_code == 422
        assert client.get("/api/research/evaluations/latest").status_code == 403
        direct.assert_called_once_with("check_redis_connection")
        model.assert_not_called()
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)


def test_platform_chat_namespaces_preserve_legacy_keys():
    from app.services.chat_history_service import _get_history_key

    original = _get_history_key(1, "shared")
    assert original == "aegisops:chat:1:shared"
    assert len({original, _get_history_key(1, "shared", "ops"),
                _get_history_key(1, "shared", "rag:1"), _get_history_key(1, "shared", "rag:2")}) == 4


def test_unified_execution_roles_and_research_resume(legacy_app, monkeypatch):
    from app.api import executions
    from app.dependencies import get_current_user

    task_id = "74b1dbde-07f1-4e58-a594-da9f2303b25d"
    create = Mock(return_value={"id": task_id})
    run = AsyncMock(return_value={
        "id": task_id, "state": "completed", "result": {"trace_id": "abc", "evidence": []},
    })
    fixed = Mock(return_value={"metrics": {"model_calls": 0}})
    monkeypatch.setattr(executions, "create_research_task", create)
    monkeypatch.setattr(executions, "run_research_task", run)
    monkeypatch.setattr(executions, "fixed_redis_diagnostic", fixed)
    client = TestClient(legacy_app)
    url = "/api/executions"
    assert client.get(url).status_code == 401
    user = SimpleNamespace(id=5, role="user")
    legacy_app.dependency_overrides[get_current_user] = lambda: user
    try:
        assert client.get(url).json()["kinds"] == ["ops_chat", "redis_diagnostic"]
        assert client.post(url, json={"kind": "research", "question": "Redis?"}).status_code == 403
        assert client.post(url + "/research/" + task_id + "/resume").status_code == 403
        assert client.post(url, json={"kind": "redis_diagnostic", "tool": "invalid"}).status_code == 422
        assert client.post(url, json={"kind": "ops_chat", "question": "x", "session_id": "s",
                                      "isolated_session": False}).status_code == 422
        create.assert_not_called()

        response = client.post(url, json={"kind": "redis_diagnostic", "tool": "check_redis_connection"})
        assert response.status_code == 200
        assert len(response.json()["trace_id"]) == 32
        assert response.json()["result"]["metrics"]["model_calls"] == 0

        user.role = "admin"
        result = client.post(url, json={"kind": "research", "question": "Redis?"}).json()
        assert result["execution_id"] == task_id and result["trace_id"] == "abc"
        assert client.post(url + "/research/" + task_id + "/resume").json()["state"] == "completed"
        assert create.call_count == 1 and run.await_count == 2
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)


def test_chat_session_endpoints_use_only_scoped_histories(legacy_app, monkeypatch):
    from app.api import agent, qa
    from app.dependencies import get_current_user

    read = Mock(return_value=[])
    clear = Mock()
    for module in (agent, qa):
        monkeypatch.setattr(module, "get_history", read)
        monkeypatch.setattr(module, "clear_history", clear)
    lookup = Mock(return_value=object())
    monkeypatch.setattr(qa, "get_knowledge_base", lookup)
    client = TestClient(legacy_app)
    ops = "/api/agent/chat/sessions/shared"
    rag = "/api/knowledge-bases/42/chat/sessions/shared"
    assert client.get(ops).status_code == 401
    legacy_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7)
    legacy_app.dependency_overrides[qa.get_db] = lambda: Mock()
    try:
        assert client.get(ops).json() == []
        read.assert_called_with(7, "shared", scope="ops")
        assert client.delete(rag).status_code == 204
        clear.assert_called_once_with(7, "shared", scope="rag:42")
        lookup.return_value = None
        assert client.delete(rag).status_code == 404
        assert clear.call_count == 1
        assert client.get("/api/agent/chat/sessions/bad.value").status_code == 422
    finally:
        legacy_app.dependency_overrides.pop(get_current_user, None)
        legacy_app.dependency_overrides.pop(qa.get_db, None)


def test_password_change_and_logout_revoke_sessions(legacy_app, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app import dependencies
    from app.api import auth
    from app.models.user import User
    from app.services import auth_service

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    User.__table__.create(engine)
    values = {}
    fake_redis = SimpleNamespace(
        get=values.get, set=lambda key, value, **_: values.update({key: value}),
        delete=lambda key: values.pop(key, None), scan_iter=lambda **_: iter(list(values)),
    )
    for module in (auth, dependencies, auth_service):
        monkeypatch.setattr(module, "redis_client", fake_redis)

    def test_db():
        with Session(engine) as db:
            yield db

    legacy_app.dependency_overrides[auth.get_db] = test_db
    try:
        client = TestClient(legacy_app)
        prefix = "/api/auth"
        for invalid in ("abc123!xy", "x" * 31 + "1", "onlyletters", "onlyletters  "):
            response = client.post(f"{prefix}/register", json={
                "username": "local-test", "password": invalid,
            })
            assert response.status_code == 422
            assert invalid not in response.text
            assert "input" not in response.json()["detail"][0]
        original = {"username": "local-test", "password": "example-old-password"}
        assert client.post(f"{prefix}/register", json=original).is_success

        def login(data):
            response = client.post(f"{prefix}/login", json=data)
            assert response.status_code == 200
            return {"Authorization": f"Bearer {response.json()['access_token']}"}

        first, second = login(original), login(original)
        assert first != second
        assert client.post(f"{prefix}/logout", headers=first).status_code == 204
        assert client.get(f"{prefix}/me", headers=first).status_code == 401
        assert client.get(f"{prefix}/me", headers=second).status_code == 200

        change = {"current_password": "incorrect", "new_password": "example-new-password"}
        assert client.post(f"{prefix}/change-password", json=change, headers=second).status_code == 400
        change["current_password"] = original["password"]
        invalid_change = {**change, "new_password": "1234567890"}
        response = client.post(f"{prefix}/change-password", json=invalid_change, headers=second)
        assert response.status_code == 422
        assert invalid_change["new_password"] not in response.text
        assert client.post(f"{prefix}/change-password", json=change, headers=second).status_code == 204
        assert client.get(f"{prefix}/me", headers=second).status_code == 401
        assert client.post(f"{prefix}/login", json=original).status_code == 401
        assert login({**original, "password": change["new_password"]})
    finally:
        legacy_app.dependency_overrides.pop(auth.get_db, None)
