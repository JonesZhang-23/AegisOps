"""Failure injection with an isolated SQL transaction and real ephemeral Chroma."""
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

import chromadb
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.services import vector_store_service as store


@pytest.fixture
def storage(tmp_path, monkeypatch):
    for name, value in {"MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": "3306", "MYSQL_USER": "test",
                        "MYSQL_DATABASE": "test", "MYSQL_PASSWORD": "test"}.items():
        monkeypatch.setenv(name, value)
    from app import database
    from app.models import knowledge_base, user
    from app.models.document import Document
    from app.models.document_chunk import DocumentChunk

    engine = create_engine("sqlite:///" + (tmp_path / "fixture.db").as_posix())
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    collection = chromadb.EphemeralClient().create_collection("kb-" + uuid4().hex)
    monkeypatch.setattr(store, "CHROMA_DIR", tmp_path)
    monkeypatch.setattr(store, "get_chroma_collection", lambda: collection)
    monkeypatch.setattr(store, "encode_texts", lambda texts: [[1., 0.] for _ in texts])
    monkeypatch.setattr(store, "encode_query", lambda q: [1., 0.])
    with factory() as db:
        created = datetime.now(timezone.utc)
        db.add(Document(created_at=created, id=1, knowledge_base_id=7, original_filename="test.txt", file_type="txt",
                        file_path=str(tmp_path / "test.txt"), status="completed"))
        db.add(DocumentChunk(created_at=created, document_id=1, chunk_index=0, content="OLD"))
        db.commit()
        store.index_status(7, repair_sql=True)
        yield db, collection, DocumentChunk
    engine.dispose()


@pytest.mark.parametrize("delete", [True, False])
def test_rollback_after_vector_write_restores_committed_sql(storage, monkeypatch, delete):
    db, collection, chunk = storage
    old_revision = store.revision(7)
    if delete:
        db.query(chunk).delete()
    else:
        db.query(chunk).one().content = "NEW"
    db.flush()
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", Mock(side_effect=RuntimeError("commit failed")))
        with pytest.raises(RuntimeError, match="commit failed"):
            if delete:
                store.delete_document_chunks(1, 7, db=db)
            else:
                store.upsert_document_chunks(1, 7, [{"content": "NEW", "chunk_index": 0}], db=db)
    db.rollback()
    assert store.revision(7) is None
    assert collection.get()["documents"] == ([] if delete else ["NEW"])
    assert store.search_similar_chunks("OLD", 7, mode="bm25")[0]["content"] == "OLD"
    assert not store.search_similar_chunks("NEW", 7, mode="bm25")
    assert store.search_similar_chunks("OLD", 7, mode="vector")[0]["content"] == "OLD"
    assert store.revision(7) != old_revision and store.index_status(7, check_sql=True)["consistent"]


def test_committed_sql_and_failed_publish_repair_on_retry(storage, monkeypatch):
    db, collection, chunk = storage
    db.query(chunk).one().content = "NEW"
    db.flush()
    with monkeypatch.context() as patch:
        patch.setattr(store, "_publish", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError):
            store.upsert_document_chunks(1, 7, [{"content": "NEW", "chunk_index": 0}], db=db)
    assert db.query(chunk).one().content == "NEW"
    assert store._needs_sql(7)
    with monkeypatch.context() as patch:
        patch.setattr(store, "encode_texts", Mock(side_effect=RuntimeError("offline")))
        with pytest.raises(RuntimeError):
            store.search_similar_chunks("OLD", 7)
    assert store._needs_sql(7)
    assert store.index_status(7, check_sql=True)["consistent"]
    assert not store.search_similar_chunks("OLD", 7, mode="bm25")
    assert not store._needs_sql(7)


def test_detect_drift_reject_unsafe_rebuild_and_repair_only_one_kb(storage):
    _, collection, _ = storage
    store.upsert_document_chunks(2, 8, [{"content": "OTHER", "chunk_index": 0}])
    collection.delete(where={"knowledge_base_id": 7})
    store.upsert_document_chunks(3, 7, [{"content": "ORPHAN", "chunk_index": 0}])
    assert not store.index_status(7, check_sql=True)["sql_consistent"]
    with pytest.raises(store.IndexConflict):
        store.index_status(7, rebuild=True, check_sql=True)
    assert store.index_status(7, repair_sql=True)["consistent"]
    assert collection.get(where={"knowledge_base_id": 7})["documents"] == ["OLD"]
    assert store.search_similar_chunks("OTHER", 8, mode="bm25")[0]["content"] == "OTHER"
