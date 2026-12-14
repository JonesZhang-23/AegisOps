"""Run against a disposable AegisOps development stack over HTTP."""

from argparse import ArgumentParser
from secrets import token_hex

import httpx


def require_status(response: httpx.Response, expected: int) -> httpx.Response:
    if response.status_code != expected:
        request = response.request
        raise AssertionError(
            f"{request.method} {request.url.path}: "
            f"expected {expected}, got {response.status_code}"
        )
    return response


def register_and_login(client: httpx.Client) -> dict[str, str]:
    credentials = {
        "username": f"smoke_{token_hex(6)}",
        "password": f"a!{token_hex(13)}",
    }
    require_status(client.post("/api/auth/register", json=credentials), 200)
    login = require_status(client.post("/api/auth/login", json=credentials), 200)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    profile = require_status(client.get("/api/auth/me", headers=headers), 200)
    assert profile.json()["username"] == credentials["username"]
    return headers


def main(index_document: bool, base_url: str = "http://127.0.0.1:8000") -> None:
    with httpx.Client(base_url=base_url, timeout=20, trust_env=False) as client:
        require_status(client.get("/"), 200)
        require_status(client.get("/openapi.json"), 200)
        require_status(client.get("/api/auth/me"), 401)

        owner = register_and_login(client)
        outsider = register_and_login(client)
        require_status(client.get("/api/auth/admin/test", headers=owner), 403)

        created = require_status(
            client.post("/api/knowledge-bases", headers=owner, json={"name": "Compose smoke"}),
            201,
        ).json()
        kb_path = f"/api/knowledge-bases/{created['id']}"
        require_status(client.get(kb_path, headers=owner), 200)
        require_status(client.get(kb_path, headers=outsider), 404)

        invalid_file = {"file": ("sample.pdf", b"Invalid document type")}
        require_status(client.post(f"{kb_path}/documents", headers=owner, files=invalid_file), 400)
        document = {"file": ("smoke.txt", b"Redis responds to PING with PONG.")}
        uploaded = require_status(
            client.post(f"{kb_path}/documents", headers=owner, files=document), 201
        ).json()
        assert uploaded["status"] == "pending"

        answer = require_status(
            client.post(f"{kb_path}/qa", headers=owner, json={"question": "How is Redis checked?"}),
            200,
        ).json()
        assert answer["retrieved_count"] == 0
        assert answer["sources"] == []

        if index_document:
            response = client.post(
                f"{kb_path}/documents/{uploaded['id']}/process",
                headers=owner,
                timeout=300,
            )
            processed = require_status(response, 200).json()
            assert processed["status"] == "completed"
            print(f"Document indexed: knowledge_base_id={created['id']}, document_id={uploaded['id']}")

            state = require_status(client.get(kb_path + "/index", headers=owner), 200).json()
            assert state["sql_consistent"] is True
            require_status(client.post(kb_path + "/index/repair", headers=outsider), 404)
            repaired = require_status(client.post(kb_path + "/index/repair", headers=owner), 200).json()
            assert repaired["consistent"] and repaired["sql_consistent"] and repaired["version"] != state["version"]
            assert state["consistent"] and state["vectors"] == state["chunks"] == 1
            require_status(client.get(kb_path + "/index", headers=outsider), 404)
            require_status(client.post(kb_path + "/index/rebuild", headers=outsider), 404)
            require_status(client.post(kb_path + "/search", headers=outsider, json={"question": "PING"}), 404)
            require_status(client.get("/api/research/evaluations/retrieval", headers=owner), 403)
            rebuilt = require_status(client.post(kb_path + "/index/rebuild", headers=owner), 200).json()
            assert rebuilt["version"] != state["version"] and rebuilt["consistent"]
            for mode in ("bm25", "vector", "hybrid"):
                hits = require_status(client.post(kb_path + "/search", headers=owner,
                                      json={"question": "PING", "mode": mode}), 200).json()
                assert len(hits) == 1 and "PONG" in hits[0]["content"]
                receipt = hits[0]["retrieval"]
                assert receipt["mode"] == mode and receipt["version"] == rebuilt["version"]
                assert not receipt["failed"]
                assert (receipt["bm25_rank"] == 1) == (mode != "vector")
                assert (receipt["vector_rank"] == 1) == (mode != "bm25")
            print("Three search modes, index rebuild and access isolation passed")
            question = "According to the file, what does Redis return when it receives PING?"
            answer = require_status(
                client.post(f"{kb_path}/qa", headers=owner, json={"question": question}, timeout=60), 200
            ).json()
            assert answer["sources"][0]["retrieval"]["mode"] == "hybrid"
            assert "PONG" in answer["answer"].upper()
            assert answer["sources"][0]["supporting_quote"] in answer["sources"][0]["content"]
            for unsupported in ("Redis 作者是哪年出生的？", "Redis PING 指令由哪位工程师设计？", "Redis 的最新版本是多少？"):
                blocked = require_status(client.post(kb_path + "/qa", headers=owner,
                                         json={"question": unsupported}, timeout=60), 200).json()
                assert blocked["abstained"] and not blocked["sources"]
            print("Unsupported same-topic QA refused 3/3")
            assert answer["sources"][0]["original_filename"] == "smoke.txt"
            for endpoint in ("qa", "chat"):
                unrelated = {"question": "如何制作草莓奶油蛋糕？"}
                if endpoint == "chat":
                    unrelated.update(session_id=token_hex(10), isolated_session=True)
                blocked = require_status(client.post(f"{kb_path}/{endpoint}", headers=owner, json=unrelated), 200).json()
                assert blocked["abstained"] and blocked["sources"] == [] and "证据不足" in blocked["answer"]
            print("Live QA and chat abstention passed")
            session = token_hex(10)
            for turn in (question, "Repeat the Redis response from my previous question about PING."):
                reply = require_status(client.post(
                    f"{kb_path}/chat", headers=owner, timeout=60,
                    json={"question": turn, "session_id": session, "isolated_session": True},
                ), 200).json()
                assert reply["sources"][0]["retrieval"]["mode"] == "hybrid"
                assert "PONG" in reply["answer"].upper()
            require_status(client.get(f"{kb_path}/chat/sessions/{session}", headers=outsider), 404)
            joint = require_status(client.post(
                f"/api/agent/knowledge-bases/{created['id']}/run", headers=owner, timeout=90,
                json={"question": "Check whether Redis is reachable right now with the live connection tool."},
            ), 200).json()
            assert joint["sources"][0]["retrieval"]["mode"] == "hybrid"
            assert joint["sources"] and any(
                call["tool_name"] == "check_redis_connection" and call["success"] for call in joint["tool_calls"]
            )
            print("Live RAG, isolated multi-turn RAG and joint Redis diagnosis passed")
            second = require_status(client.post(kb_path + "/documents", headers=owner,
                                    files={"file": ("memory.txt", b"Redis INFO memory shows used_memory_human.")}), 201).json()
            require_status(client.post(f"{kb_path}/documents/{second['id']}/process", headers=owner, timeout=120), 200)
            ranked = require_status(client.post(kb_path + "/search", headers=owner,
                                    json={"question": "Redis INFO memory", "top_k": 1}, timeout=60), 200).json()
            assert len(ranked) == 1 and "used_memory_human" in ranked[0]["content"]
            receipt = ranked[0]["retrieval"]
            assert receipt["rerank_status"] == "applied" and receipt["rerank_count"] == 2
            print("Live cross-encoder reranked two documents before top-1 truncation")

    print("Compose HTTP smoke passed: auth, roles, ownership, TXT upload and empty RAG.")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--index", action="store_true", help="Also process TXT and build its index")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    main(args.index, args.base_url)
