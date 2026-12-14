"""Sync a single Wiki.js page or query the local Wiki index."""

import argparse
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

from app.services.wiki_provider import WikiProvider, WikiProviderError
from app.services.wiki_sync_service import (
    open_wiki_index, publish_wiki_snapshot, reconcile_wiki, remove_sources,
    search_wiki_chunks, source_id, sync_wiki_page,
)

BACKEND_DIR = Path(__file__).resolve().parent
WIKI_URL = "http://127.0.0.1:3000"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync")
    sync.add_argument("title")
    sync.add_argument("--wiki-url", default=WIKI_URL)
    sync.add_argument("--public-url")
    sync.add_argument("--token-stdin", action="store_true")
    reconcile = commands.add_parser("reconcile", help="Audit indexed page IDs against Wiki publication state")
    reconcile.add_argument("--wiki-url", default=WIKI_URL)
    reconcile.add_argument("--token-stdin", action="store_true")
    reconcile.add_argument("--apply", action="store_true", help="Remove confirmed missing/unpublished pages")
    remove = commands.add_parser("remove", help="Remove one indexed page locally, without editing Wiki.js")
    remove.add_argument("page_id", type=int)
    remove.add_argument("--wiki-url", default=WIKI_URL)
    lookup = commands.add_parser("search")
    lookup.add_argument("query")
    lookup.add_argument("--mode", choices=["bm25", "vector", "hybrid"], default="hybrid")
    commands.add_parser("rebuild")
    args = parser.parse_args()

    if args.command in ("sync", "reconcile"):
        config = dotenv_values(BACKEND_DIR / ".env")
        token = (
            sys.stdin.readline().strip() if args.token_stdin
            else os.getenv("WIKI_API_TOKEN") or config.get("WIKI_API_TOKEN")
        )
        if not token:
            parser.exit(1, "WIKI_API_TOKEN is missing.\n")

    with open_wiki_index() as collection:
        if args.command == "remove":
            if args.page_id <= 0:
                parser.error("Page ID must be positive")
            remove_sources(collection, [source_id(args.wiki_url, args.page_id)])
            print(f"Refreshed snapshot after excluding page {args.page_id}")
            return
        if args.command == "rebuild":
            publish_wiki_snapshot(collection)
            print(f"Published {collection.count()} Wiki chunks")
            return
        if args.command == "search":
            print(json.dumps(search_wiki_chunks(collection, args.query, mode=args.mode), ensure_ascii=True))
            return

        try:
            with httpx.Client(trust_env=False) as http:
                if args.command == "reconcile":
                    ids = reconcile_wiki(collection, WikiProvider(http, args.wiki_url, token),
                                         args.wiki_url, apply=args.apply)
                    print("Removed page IDs:" if args.apply else "Invalid page IDs (dry run):", ids)
                    return
                page, count, indexed = sync_wiki_page(
                    collection,
                    WikiProvider(http, args.wiki_url, token, public_url=args.public_url),
                    args.wiki_url, args.title.strip(),
                )
                publish_wiki_snapshot(collection)
        except (WikiProviderError, ValueError) as error:
            parser.exit(1, f"Wiki sync failed: {error}\n")
        action = "indexed" if indexed else "reused embeddings for"
        print(f"Wiki sync {action} page {page.id}: {count} chunk(s)")


if __name__ == "__main__":
    main()
