"""Exercise the hardened application over HTTP on a disposable Compose project."""

import argparse
import subprocess
from secrets import token_hex
from time import monotonic, sleep

import httpx

from smoke_compose import register_and_login, require_status

JOBS = "/api/executions/jobs"
CONNECTION = {"kind": "redis_diagnostic", "tool": "check_redis_connection"}


def await_job(client, headers, job, timeout=150):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        state = require_status(client.get(f"{JOBS}/{job['id']}", headers=headers), 200).json()
        if state["state"] in {"completed", "failed", "timed_out", "cancelled"}:
            return state
        sleep(0.5)
    raise AssertionError("Job did not reach a terminal state")


def submit(client, auth, payload, key=None):
    headers = {**auth, "Idempotency-Key": key or token_hex(12)}
    return require_status(client.post(JOBS, headers=headers, json=payload), 202).json()


def admin_login(client, backend):
    credentials = {"username": f"hardening_{token_hex(5)}", "password": "A!" + token_hex(13)}
    subprocess.run(
        ["docker", "exec", "-i", backend, "python", "-B", "create_admin.py",
         credentials["username"], "--password-stdin"],
        input=credentials["password"] + "\n", text=True, stdout=subprocess.DEVNULL, check=True,
    )
    session = require_status(client.post("/api/auth/login", json=credentials), 200).json()
    return {"Authorization": "Bearer " + session["access_token"]}


def wait_healthy(containers):
    limit = monotonic() + 90
    while monotonic() < limit:
        probe = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", *containers],
            capture_output=True, text=True, check=True,
        )
        if probe.stdout.splitlines() == ["healthy"] * len(containers):
            return
        sleep(1)
    raise AssertionError("Restarted containers did not become healthy")


def main(base_url, backend, restart, restart_stores):
    with httpx.Client(base_url=base_url, timeout=25, trust_env=False) as client:
        health = require_status(client.get("/healthz"), 200).json()
        assert all(health["checks"][check] for check in ("mysql", "redis", "redis_tools", "wiki_tools"))
        owner, outsider = register_and_login(client), register_and_login(client)
        admin = admin_login(client, backend)
        research = {"kind": "research", "question": "What does Redis return for PING?", "report": True}
        require_status(client.post(JOBS, json=research, headers=owner), 403)
        require_status(client.get("/api/research/evaluations/history", headers=owner), 403)
        require_status(client.get("/api/research/evaluations/history", headers=admin), 200)

        key = token_hex(12)
        job = submit(client, owner, CONNECTION, key)
        assert submit(client, owner, CONNECTION, key)["id"] == job["id"]
        assert submit(client, outsider, CONNECTION, key)["id"] != job["id"]
        require_status(client.post(JOBS, headers={**owner, "Idempotency-Key": key},
                                   json={**CONNECTION, "tool": "get_redis_memory_info"}), 409)
        require_status(client.get(f"{JOBS}/{job['id']}", headers=outsider), 404)
        require_status(client.post(f"{JOBS}/{job['id']}/cancel", headers=outsider), 404)
        connection = await_job(client, owner, job)
        assert connection["state"] == "completed", connection["error"]
        assert connection["result"]["metrics"]["model_calls"] == 0

        for tool, field in (("check_redis_connection", "connected"), ("get_redis_memory_info", "used_memory"),
                            ("get_redis_server_info", "redis_version")):
            result = require_status(client.post(f"/api/agent/diagnostics/redis/{tool}", headers=owner), 200).json()
            assert result["metrics"]["model_calls"] == 0
            assert result["tool_calls"][0]["success"] and field in result["tool_calls"][0]["result"]["data"]
        print("HTTP health, RBAC, idempotency and all three deterministic diagnostics passed", flush=True)

        research_job = submit(client, admin, research)
        selected = await_job(client, admin, research_job)
        assert selected["state"] == "completed", selected["error"]
        report = selected["result"]["report"]
        assert "PONG" in report["answer"] and any("PONG" in citation["quote"] for citation in report["citations"])
        assert len(selected["result"]["trace_id"]) == 32
        require_status(client.put(f"/api/research/saved-evidence/{research_job['id']}", headers=admin), 200)
        print(f"Research with Wiki citations and saved evidence passed, trace {selected['result']['trace_id']}", flush=True)

        session = token_hex(8)
        marker = "OPS-VERIFY-" + token_hex(4).upper()
        ops = {"kind": "ops_chat", "session_id": session}
        cancelled = submit(client, owner, {**ops, "question": "Check live Redis memory usage."})
        stop = require_status(client.post(f"{JOBS}/{cancelled['id']}/cancel", headers=owner), 200).json()
        assert stop["state"] == "cancelled"
        assert require_status(client.get(f"/api/agent/chat/sessions/{session}", headers=owner), 200).json() == []
        one = await_job(client, owner, submit(client, owner, {
            **ops, "question": f"Check whether Redis is reachable right now. Remember the marker {marker}."
        }))
        assert one["state"] == "completed", one["error"]
        assert any(item["tool_name"] == "check_redis_connection" and item["success"]
                   for item in one["result"]["tool_calls"])
        two = await_job(client, owner, submit(client, owner, {
            **ops, "question": "Repeat the exact marker from my previous question."
        }))
        assert two["state"] == "completed" and marker in two["result"]["answer"]
        assert len(two["result"]["trace_id"]) == 32
        print(f"Queued cancellation and two-turn Ops with an actual Redis tool passed, trace {one['result']['trace_id']}",
              flush=True)

        if restart:
            if restart_stores:
                project, delimiter, _ = backend.rpartition("-backend-")
                if not delimiter:
                    raise ValueError("Pass a Compose backend container name to restart its data stores")
                stores = [f"{project}-mysql-1", f"{project}-redis-1"]
                subprocess.run(["docker", "restart", *stores], check=True, stdout=subprocess.DEVNULL)
                wait_healthy(stores)
            subprocess.run(["docker", "restart", backend], check=True, stdout=subprocess.DEVNULL)
            limit = monotonic() + 60
            while monotonic() < limit:
                try:
                    if client.get("/healthz", timeout=2).is_success:
                        break
                except httpx.HTTPError:
                    pass
                sleep(1)
            require_status(client.get("/healthz"), 200)
            saved = require_status(client.get("/api/research/saved-evidence", headers=admin), 200).json()
            assert saved
            assert len(require_status(client.get(f"/api/agent/chat/sessions/{session}", headers=owner), 200).json()) == 4
            assert require_status(client.get(f"{JOBS}/{research_job['id']}", headers=admin), 200).json()["state"] == "completed"
            scope = "MySQL, Redis and backend" if restart_stores else "Backend"
            print(f"{scope} restart preserved login, research, evidence, job state and chat", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8003")
    parser.add_argument("--backend", default="aegisops-hardening-check-backend-1")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--restart-stores", action="store_true", help="Also restart the disposable MySQL and Redis")
    args = parser.parse_args()
    main(args.base_url, args.backend, args.restart or args.restart_stores, args.restart_stores)
