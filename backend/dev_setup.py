"""Build the local Compose stack and synchronize its Wiki demo page."""

import argparse
import os
import subprocess
from pathlib import Path

from dotenv import dotenv_values

BACKEND = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="aegisops-dev")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--wiki-url", default="http://host.docker.internal:3000")
    parser.add_argument("--public-wiki-url", default="http://127.0.0.1:3000")
    parser.add_argument("--title", default="Redis Health Check")
    parser.add_argument("--admin", help="Prompt to initialize an administrator")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    env_path = BACKEND / ".env"
    config = {**dotenv_values(env_path), **os.environ}
    required = ("DOCKER_MYSQL_ROOT_PASSWORD", "DOCKER_MYSQL_PASSWORD", "WIKI_API_TOKEN", "LLM_API_KEY", "LLM_MODEL")
    missing = [name for name in required if not config.get(name)]
    if missing:
        parser.exit(1, "Required local settings are missing: " + ", ".join(missing) + "\n")
    runner_env = {**os.environ, "AEGISOPS_PORT": str(args.port)}
    compose = [
        "docker", "compose", "--env-file", str(env_path), "-p", args.project,
        "-f", str(BACKEND / "compose.yaml"),
    ]
    try:
        subprocess.run([*compose, "config", "--quiet"], env=runner_env, check=True)
        subprocess.run(
            [*compose, "up", "--build", "-d", "--wait", "--wait-timeout", "180"],
            env=runner_env, check=True,
        )
        subprocess.run([
            *compose, "exec", "-T", "backend", "python", "-B", "wiki_sync.py", "sync", args.title,
            "--wiki-url", args.wiki_url, "--public-url", args.public_wiki_url, "--token-stdin",
        ], input=config["WIKI_API_TOKEN"] + "\n", text=True, env=runner_env, check=True)
        subprocess.run([*compose, "exec", "-T", "backend", "python", "-B", "-m", "app.services.reranker"],
                       env=runner_env, check=True)
        if args.admin:
            subprocess.run([
                *compose, "exec", "backend", "python", "-B", "create_admin.py", args.admin,
            ], env=runner_env, check=True)
    except (OSError, subprocess.CalledProcessError):
        parser.exit(1, "Local setup failed. Check the preceding Docker or Wiki status.\n")
    print(f"Research workbench: http://127.0.0.1:{args.port}/research/")


if __name__ == "__main__":
    main()
