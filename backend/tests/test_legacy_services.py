from unittest.mock import Mock
from app.services.langchain_rag_service import GroundedAnswer

from langchain_core.messages import AIMessage, ToolMessage

from app.services import agent_tool_registry, langchain_agent_service, rag_service


def test_rag_falls_back_to_retrieval_when_cache_fails(monkeypatch):
    chunk = {
        "id": "chunk-1",
        "content": "Redis 指标说明",
        "metadata": {"document_id": 3, "chunk_index": 0},
        "distance": 0.1,
    }
    retrieve = Mock(return_value=[chunk])
    generate = Mock(return_value=GroundedAnswer(sufficient=True, answer="根据指标说明得出回答。", quote=chunk["content"]))
    monkeypatch.setattr(rag_service, "revision", lambda kb: "test-version")
    monkeypatch.setattr(rag_service, "get_json_cache", Mock(side_effect=OSError))
    monkeypatch.setattr(rag_service, "set_json_cache", Mock(side_effect=OSError))
    monkeypatch.setattr(rag_service, "search_similar_chunks", retrieve)
    monkeypatch.setattr(rag_service, "generate_answer_langchain", generate)

    result = rag_service.answer_question("Redis 指标是什么？", knowledge_base_id=7)

    rag_service.get_json_cache.assert_called_once()
    rag_service.set_json_cache.assert_called_once()
    retrieve.assert_called_once_with(query="Redis 指标是什么？", knowledge_base_id=7, top_k=5)
    assert chunk["content"] in generate.call_args.kwargs["context"]
    assert result["retrieved_count"] == 1
    assert result["sources"][0]["chunk_id"] == chunk["id"]


def test_rag_skips_generation_when_retrieval_is_empty(monkeypatch):
    generate = Mock()
    monkeypatch.setattr(rag_service, "get_json_cache", Mock(return_value=None))
    monkeypatch.setattr(rag_service, "search_similar_chunks", Mock(return_value=[]))
    monkeypatch.setattr(rag_service, "generate_answer_langchain", generate)

    result = rag_service.answer_question("Redis?", knowledge_base_id=7)

    assert result["retrieved_count"] == 0
    assert result["sources"] == []
    generate.assert_not_called()


def test_langchain_agent_passes_diagnostic_result_back_to_the_model(monkeypatch):
    tool_name = "check_redis_connection"
    diagnostic = Mock(return_value={"success": True, "message": "pong"})
    monkeypatch.setitem(agent_tool_registry.TOOLS[tool_name], "function", diagnostic)
    model = Mock()
    invoke = model.bind_tools.return_value.invoke
    invoke.side_effect = [
        AIMessage(content="", tool_calls=[{"name": tool_name, "args": {}, "id": "call-1"}]),
        AIMessage(content="Redis 可以连接。"),
    ]
    monkeypatch.setattr(langchain_agent_service, "get_langchain_chat_model", lambda: model)

    result = langchain_agent_service.run_agent_langchain("Redis 可以连接吗？")

    diagnostic.assert_called_once_with()
    message = invoke.call_args.args[0][-1]
    assert isinstance(message, ToolMessage)
    assert message.tool_call_id == "call-1"
    assert "pong" in message.content
    assert result["tool_call_count"] == 1
    assert result["metrics"]["model_calls"] == 2
    assert result["metrics"]["duration_ms"] >= 0
    assert result["tool_calls"][0]["duration_ms"] >= 0
    assert result["answer"] == "Redis 可以连接。"


def test_registry_rejects_unregistered_tools_and_extra_arguments():
    assert agent_tool_registry.execute_tool("unknown", "{}")["success"] is False
    assert agent_tool_registry.execute_tool("check_redis_connection", '{"extra": true}')["success"] is False
