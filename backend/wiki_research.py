"""Collect cited Wiki evidence through the bounded LangGraph flow."""

import argparse
import asyncio
import json
from app.services.wiki_research_service import run_wiki_research


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--follow-up", action="append", default=[])
    parser.add_argument("--max-calls", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--report", action="store_true", help="Generate a cited report with DeepSeek")
    parser.add_argument("--public-query", help="Optional public keywords to send to Stack Overflow")
    args = parser.parse_args()
    try:
        result = asyncio.run(run_wiki_research(
            args.question, args.follow_up, args.max_calls, args.report, public_query=args.public_query,
        ))
    except (ValueError, RuntimeError, TimeoutError) as error:
        parser.exit(1, f"Wiki research failed: {error}\n")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
