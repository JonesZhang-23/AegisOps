import json
from copy import deepcopy
from hashlib import sha256
from tempfile import NamedTemporaryFile
from filelock import FileLock

from app.services.hybrid_search import FORMAT, Mode, build_index, search, update_index
from functools import lru_cache
from pathlib import Path

import chromadb

from app.services.embedding_service import encode_texts, encode_query


# 当前文件位于 backend/app/services/ 下
# parents[2] 对应 backend 目录
BACKEND_DIR = Path(__file__).resolve().parents[2]
CHROMA_DIR = BACKEND_DIR / "chroma_db"

COLLECTION_NAME = "aegisops_knowledge"


@lru_cache(maxsize=1)
def get_chroma_collection():
    """
    获取持久化的 Chroma collection。
    首次调用时创建，后续调用复用。
    """
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))

    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )

    return collection


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False) as out:
        json.dump(value, out, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    Path(out.name).replace(path)


def _lock(kb):
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return FileLock(CHROMA_DIR / f"kb-{kb}.lock", timeout=90)


def _path(kb):
    return CHROMA_DIR / f"kb-{kb}.json"


def _state(kb):
    return CHROMA_DIR / f"kb-{kb}.state"


def revision(kb):
    try:
        return json.loads(_state(kb).read_text(encoding="utf8"))["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _rows(kb):
    data = get_chroma_collection().get(where={"knowledge_base_id": kb}, include=["documents", "metadatas"])
    return {key: {"content": doc, "metadata": meta}
            for key, doc, meta in zip(data["ids"], data["documents"], data["metadatas"], strict=True)}


def _publish(kb, index):
    path = _path(kb)
    atomic_json(path, index)
    atomic_json(_state(kb), {"version": index["version"], "sha256": sha256(path.read_bytes()).hexdigest()})
    return index


@lru_cache(maxsize=8)
def _load(path, revision_id, stamp, size):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != json.loads(path.with_suffix(".state").read_bytes())["sha256"]:
        raise ValueError("Index checksum mismatch")
    result = json.loads(raw)
    if result["format"] != FORMAT or result["version"] != revision_id:
        raise ValueError("Stale index")
    return result


def _needs_sql(kb):
    try:
        state = json.loads(_state(kb).read_bytes())
        return state.get("repair_sql") is True
    except FileNotFoundError:
        return False
    except (ValueError, AttributeError):
        # An unreadable state cannot safely rule out a pending SQL commit.
        return True


def _sql_rows(kb):
    from app.database import SessionLocal
    from app.models.document import Document
    from app.models.document_chunk import DocumentChunk

    # Use a new transaction, not the caller's possibly rolled-back or stale snapshot.
    with SessionLocal() as db:
        chunks = db.query(DocumentChunk).join(Document, DocumentChunk.document_id == Document.id).filter(
            Document.knowledge_base_id == kb
        ).all()
        rows = {f"doc_{item.document_id}_chunk_{item.chunk_index}": {
            "content": item.content, "metadata": {"document_id": item.document_id,
            "knowledge_base_id": kb, "chunk_index": item.chunk_index}} for item in chunks}
        if len(rows) != len(chunks):
            raise IndexConflict("数据库片段编号重复，无法安全修复")
        return rows


def _repair_sql(kb, rows):
    # Under the KB writer lock. Keep the marker until both derived indexes are ready.
    collection = get_chroma_collection()
    snapshot = build_index(rows)
    stale = set(_rows(kb)) - rows.keys()
    keys = list(rows)
    atomic_json(_state(kb), {"version": None, "repair_sql": True})
    for start in range(0, len(keys), 64):
        batch = keys[start:start + 64]
        contents = [rows[key]["content"] for key in batch]
        collection.upsert(ids=batch, documents=contents, embeddings=encode_texts(contents),
                          metadatas=[rows[key]["metadata"] for key in batch])
    if stale:
        collection.delete(ids=sorted(stale))
    if _rows(kb) != rows:
        raise IndexConflict("向量库与数据库仍有差异，请重试")
    return _publish(kb, snapshot)


def _current(kb):
    if _needs_sql(kb):
        return _repair_sql(kb, _sql_rows(kb))
    version = revision(kb)
    if version:
        try:
            path = _path(kb)
            stat = path.stat()
            return _load(path, version, stat.st_mtime_ns, stat.st_size)
        except (OSError, KeyError, ValueError, TypeError):
            pass
    return _publish(kb, build_index(_rows(kb)))


def index_status(kb, rebuild=False, *, check_sql=False, repair_sql=False):
    with _lock(kb):
        if repair_sql or _needs_sql(kb):
            _repair_sql(kb, _sql_rows(kb))
            rebuild = False
        rows = _rows(kb)
        sql_rows = _sql_rows(kb) if check_sql or repair_sql else None
        if rebuild and sql_rows is not None and rows != sql_rows:
            raise IndexConflict("MySQL 与 Chroma 不一致，请使用 /index/repair 从已提交片段修复")
        previous = revision(kb)
    # Expensive tokenization runs outside the writer lock. Reject a concurrent change.
    replacement = build_index(rows) if rebuild else None
    with _lock(kb):
        if _needs_sql(kb) or previous != revision(kb):
            raise IndexConflict("知识库已更新，请重试")
        index = _publish(kb, replacement) if rebuild else _current(kb)
        return {"version": index["version"], "format": index["format"],
                "documents": len({row["metadata"]["document_id"] for row in rows.values()}),
                "chunks": len(index["rows"]), "vectors": len(rows), "terms": len(index["postings"]),
                "sql_consistent": None if sql_rows is None else sql_rows == rows,
                "consistent": index["rows"] == rows and (sql_rows is None or sql_rows == rows)}


class IndexConflict(RuntimeError):
    pass


def upsert_document_chunks(document_id: int, knowledge_base_id: int, chunks: list[dict], *, db=None) -> None:
    kb = knowledge_base_id
    rows = {f"doc_{document_id}_chunk_{item['chunk_index']}": {
        "content": item["content"], "metadata": {"document_id": document_id,
        "knowledge_base_id": kb, "chunk_index": item["chunk_index"]}} for item in chunks}
    embeddings = encode_texts([r["content"] for r in rows.values()]) if rows else []
    with _lock(kb):
        collection = get_chroma_collection()
        index = deepcopy(_current(kb))
        old = {key for key, row in index["rows"].items() if row["metadata"]["document_id"] == document_id}
        update_index(index, rows, old)
        # SQL-backed callers commit inside the lock, before exposing a new revision.
        atomic_json(_state(kb), {"version": None, "repair_sql": db is not None})
        if rows:
            collection.upsert(ids=list(rows), documents=[r["content"] for r in rows.values()],
                              embeddings=embeddings, metadatas=[r["metadata"] for r in rows.values()])
        if stale := old - rows.keys():
            collection.delete(ids=sorted(stale))
        if db is not None:
            db.commit()
        _publish(kb, index)


def delete_document_chunks(document_id: int, knowledge_base_id: int, *, db=None) -> None:
    upsert_document_chunks(document_id, knowledge_base_id, [], db=db)


def clear_index(kb, *, db=None):
    with _lock(kb):
        atomic_json(_state(kb), {"version": None, "repair_sql": db is not None})
        get_chroma_collection().delete(where={"knowledge_base_id": kb})
        if db is not None:
            db.commit()
        _publish(kb, build_index({}))


def search_similar_chunks(query: str, knowledge_base_id: int, top_k: int = 5, mode: Mode = "hybrid"):
    kb = knowledge_base_id

    def vectors(limit):
        result = get_chroma_collection().query(query_embeddings=[encode_query(query)], n_results=limit,
                                               where={"knowledge_base_id": kb}, include=["distances"])
        return {key: 1 - distance for key, distance in zip(result["ids"][0], result["distances"][0], strict=True)}

    with _lock(kb):
        index = _current(kb)
    # Concurrent readers share immutable snapshots. Never mix two published revisions.
    hits = search(index, query, top_k, vectors, mode)
    if revision(kb) == index["version"]:
        return hits
    with _lock(kb):
        return search(_current(kb), query, top_k, vectors, mode)
