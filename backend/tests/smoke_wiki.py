"""Verify search and source reads against the local Wiki.js instance."""

import argparse
import os
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

from app.services.wiki_provider import WikiProvider, WikiProviderError


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("title", help="Exact title of an indexed sample page")
    parser.add_argument("--contains", required=True, help="Expected text in the page source")
    args = parser.parse_args()
    config = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    token = os.getenv("WIKI_API_TOKEN") or config.get("WIKI_API_TOKEN")
    if not token:
        sys.exit("WIKI_API_TOKEN is missing. Configure it locally before running this check.")

    with httpx.Client(trust_env=False) as client:
        wiki = WikiProvider(client, "http://127.0.0.1:3000", token)
        try:
            matches = [hit for hit in wiki.search(args.title) if hit.title == args.title]
            if len(matches) != 1:
                sys.exit(f"Expected one exact title match, found {len(matches)}.")
            page = wiki.read_source(matches[0])
        except (WikiProviderError, ValueError) as error:
            sys.exit(f"Wiki read failed: {error}")

    if page is None or args.contains not in page.content:
        sys.exit("Wiki page is missing or its source does not contain the expected text.")
    print(f"Wiki search and source read passed: page={page.id}, updated={page.updated_at.isoformat()}")


if __name__ == "__main__":
    main()
