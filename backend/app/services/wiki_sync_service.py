from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
import json
import os

import chromadb
from chromadb.api.models.Collection import Collection
from filelock import FileLock

from app.services.hybrid_search import Mode, build_index, search
from app.schemas.wiki import WikiPage
from app.services.embedding_service import encode_query, encode_texts
from app.services.text_splitter import split_text
from app.services.wiki_provider import WikiProvider, WikiProviderError

INDEX_DIR = Path(__file__).resolve().parents[2] / "chroma_db" / "wiki"
SNAPSHOT_PATH = Path(os.getenv("WIKI_SANDBOX_INDEX", str(INDEX_DIR.parent / "wiki_sandbox.json")))


def publish_wiki_snapshot(collection: Collection) -> None:
    records = collection.get(include=["embeddings", "documents", "metadatas"])
    vectors = records["embeddings"] if records["ids"] else []
    if vectors is None or len(vectors) != len(records["ids"]):
        raise ValueError("Wiki embeddings and chunks differ")
    snapshot = {"index": build_index(_rows(records)),
                "vectors": [[float(v) for v in vector] for vector in vectors]}
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > 32 * 1024 * 1024:
        raise ValueError("Wiki snapshot exceeds 32 MiB, previous snapshot retained")
    _atomic_write(SNAPSHOT_PATH, payload)


def _atomic_write(target, payload):
    with NamedTemporaryFile(dir=target.parent, delete=False) as output:
        output.write(payload)
    snapshot_file = Path(output.name)
    snapshot_file.chmod(0o644)
    snapshot_file.replace(target)


@contextmanager
def open_wiki_index() -> Iterator[Collection]:
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    with FileLock(INDEX_DIR / "index.lock", timeout=60):
        client = chromadb.PersistentClient(path=str(INDEX_DIR))
        collection = client.get_or_create_collection(
            "aegisops_wiki", metadata={"hnsw:space": "cosine"},
        )
        _resume_cleanup(collection)
        yield collection


def source_id(base_url, page_id):
    return sha256(f"{base_url.rstrip('/')}/{int(page_id)}".encode()).hexdigest()


def _resume_cleanup(collection):
    journal = SNAPSHOT_PATH.with_suffix(".pending")
    if journal.exists():
        pending = json.loads(journal.read_bytes())
        if pending:
            remove_sources(collection, pending)


def remove_sources(collection, sources):
    # Replay is idempotent. The sandbox checks the journal before and after search.
    keys = sorted(set(sources))
    if not keys:
        return 0
    journal = SNAPSHOT_PATH.with_suffix(".pending")
    _atomic_write(journal, json.dumps(keys).encode())
    for key in keys:
        collection.delete(where={"source_key": key})
    publish_wiki_snapshot(collection)
    _atomic_write(journal, b"[]")
    return len(keys)


def reconcile_wiki(collection, wiki, base_url, *, title=None, apply=False, states=None):
    records = collection.get(include=["metadatas"], **({"where": {"title": title}} if title else {}))
    indexed = {m["page_id"]: m["source_key"] for m in records["metadatas"]
               if (title is None or m["title"] == title)
               and m["source_key"] == source_id(base_url, m["page_id"])}
    if not indexed:
        return []
    if states is None:
        states = wiki.publication_states()
    invalid = [page_id for page_id in sorted(indexed)
               if states.get(page_id) is False
               or (page_id not in states and wiki.missing_by_id(page_id))]
    if apply:
        remove_sources(collection, [indexed[page_id] for page_id in invalid])
    return invalid


def sync_wiki_page(
    collection: Collection, wiki: WikiProvider, wiki_base_url: str, title: str,
) -> tuple[WikiPage, int, bool]:
    hits = [hit for hit in wiki.search(title) if hit.title == title]
    # A deleted page can be recreated under the same title but a different ID.
    states = wiki.publication_states()
    removed = reconcile_wiki(collection, wiki, wiki_base_url, title=title, apply=True, states=states)
    if not hits and removed:
        raise WikiProviderError(f"Removed confirmed invalid page IDs: {removed}")
    if len(hits) != 1:
        raise WikiProviderError(f"Expected one exact title match, found {len(hits)}")
    page_id = int(hits[0].id)
    if states.get(page_id) is not True:
        if page_id in removed:
            raise WikiProviderError("Page missing or unpublished, local index cleared")
        if states.get(page_id) is False or wiki.missing_by_id(page_id):
            remove_sources(collection, [source_id(wiki_base_url, page_id)])
            raise WikiProviderError("Page missing or unpublished, local index cleared")
        raise WikiProviderError("Wiki publication state unavailable")
    page = wiki.read_source(hits[0])
    if page is None:
        raise WikiProviderError("Wiki source was unavailable")

    chunks = split_text(page.content)
    if not chunks:
        remove_sources(collection, [source_id(wiki_base_url, page.id)])
        raise WikiProviderError("Wiki source was empty, local index cleared")

    source_key = source_id(wiki_base_url, page.id)
    content_hash = sha256(page.content.encode()).hexdigest()
    ids = [f"{source_key}:{index}" for index in range(len(chunks))]
    metadata = {
        "source_key": source_key,
        "page_id": page.id,
        "title": page.title,
        "source_url": page.url,
        "locale": page.locale,
        "updated_at": page.updated_at.isoformat(),
        "content_hash": content_hash,
    }
    metadatas = [{**metadata, "chunk_index": index} for index in range(len(chunks))]

    existing = collection.get(where={"source_key": source_key}, include=["metadatas"])
    by_id = dict(zip(existing["ids"], existing["metadatas"]))
    needs_embedding = any(
        by_id.get(chunk_id, {}).get("content_hash") != content_hash for chunk_id in ids
    )
    if needs_embedding:
        collection.upsert(
            ids=ids, documents=chunks, embeddings=encode_texts(chunks), metadatas=metadatas,
        )
    elif any(by_id[chunk_id] != item for chunk_id, item in zip(ids, metadatas)):
        collection.update(ids=ids, metadatas=metadatas)

    stale_ids = sorted(by_id.keys() - set(ids))
    if stale_ids:
        collection.delete(ids=stale_ids)

    return page, len(chunks), needs_embedding


def _rows(records):
    return {key: {"content": doc, "source_url": meta["source_url"], "metadata": dict(meta)}
            for key, doc, meta in zip(records["ids"], records["documents"], records["metadatas"], strict=True)}


def search_wiki_chunks(collection: Collection, query: str, top_k: int = 5, mode: Mode = "hybrid"):
    def vectors(limit):
        result = collection.query(query_embeddings=[encode_query(query)], n_results=limit, include=["distances"])
        return {key: 1 - distance for key, distance in zip(result["ids"][0], result["distances"][0], strict=True)}

    records = collection.get(include=["documents", "metadatas"])
    return search(build_index(_rows(records)), query, top_k, vectors, mode)
