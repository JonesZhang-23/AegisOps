import json
from math import log2
from unittest.mock import Mock
from uuid import uuid4

import chromadb
import pytest

from app.services.langchain_rag_service import GroundedAnswer
from app.services import hybrid_search as hybrid, vector_store_service as store, retrieval_eval as bench, rag_service


def test_tokens_preserve_identifiers_and_chinese():
    tokens = hybrid.tokenize("GET /api/v1 Redis 连接池 ERR-1040 used_memory_human 缓存穿透")
    assert {"api/v1", "redis", "连接池", "err-1040", "used_memory_human", "缓存穿透"} <= set(tokens)


def test_rrf_deduplicates_and_rejects_unknown_keys():
    index = hybrid.build_index({"a": {"content": "PING"}, "b": {"content": "PONG"}})
    hits = hybrid.search(index, "PING", 5, lambda _: {"outside": 1, "b": .95, "a": .88}, rerank=False)
    assert [hit["id"] for hit in hits] == ["a", "b"]
    assert hits[0]["retrieval"]["rrf_score"] == pytest.approx(1/4 + 1/5)
    assert hits[0]["distance"] == pytest.approx(.12)
    assert hits[1]["retrieval"]["bm25_rank"] is None


def test_modes_and_partial_failure(monkeypatch):
    index = hybrid.build_index({"a": {"content": "PING"}})
    offline = Mock(side_effect=OSError)
    assert hybrid.search(index, "DNS", 2, offline, "bm25") == []
    offline.assert_not_called()
    assert hybrid.search(index, "PING", 2, offline)[0]["retrieval"]["failed"] == ["vector"]
    with pytest.raises(OSError):
        hybrid.search(index, "PING", 2, offline, "vector")
    with pytest.raises(RuntimeError):
        hybrid.search(index, "DNS", 2, offline)
    monkeypatch.setattr(hybrid, "bm25", offline)
    assert hybrid.search(index, "PING", 2, lambda _: {"a": .9})[0]["retrieval"]["failed"] == ["bm25"]
    with pytest.raises(OSError):
        hybrid.search(index, "PING", 2, offline)


@pytest.fixture
def kb(monkeypatch, tmp_path):
    collection = chromadb.EphemeralClient().create_collection("kb-" + uuid4().hex, metadata={"hnsw:space": "cosine"})
    monkeypatch.setattr(store, "CHROMA_DIR", tmp_path)
    monkeypatch.setattr(store, "get_chroma_collection", lambda: collection)
    monkeypatch.setattr(store, "encode_texts", lambda docs: [[1., 0.] for _ in docs])
    monkeypatch.setattr(store, "encode_query", lambda q: [1., 0.])
    return collection


def put(doc, kb_id, *chunks):
    store.upsert_document_chunks(doc, kb_id, [{"content": c, "chunk_index": i} for i, c in enumerate(chunks)])


def test_replace_shorten_delete_and_tenant_isolation(kb):
    put(1, 10, "PING", "OLD")
    put(2, 11, "OTHER")
    version = store.revision(10)
    assert len(store.search_similar_chunks("OTHER", 10, mode="vector")) == 2
    assert not store.search_similar_chunks("OTHER", 10, mode="bm25")
    put(1, 10, "NEW")
    assert store.revision(10) != version
    assert not store.search_similar_chunks("OLD PING", 10, mode="bm25")
    assert store.index_status(10)["vectors"] == 1
    store.delete_document_chunks(1, 10)
    assert store.search_similar_chunks("NEW", 10) == []
    assert store.search_similar_chunks("OTHER", 11)[0]["content"] == "OTHER"
    store.clear_index(11)
    assert kb.count() == 0


def test_backfill_damage_recovery_and_rebuild_conflict(kb, monkeypatch):
    kb.upsert(ids=["original"], documents=["legacy"], embeddings=[[1., 0.]],
              metadatas=[{"knowledge_base_id": 4, "document_id": 3, "chunk_index": 0}])
    assert store.search_similar_chunks("legacy", 4, mode="bm25")[0]["content"] == "legacy"
    old = store.revision(4)
    store._path(4).write_text("broken", encoding="utf8")
    assert store.index_status(4)["consistent"] and old != store.revision(4)
    store.atomic_json(store._state(4), {"version": None})
    assert store.index_status(4)["consistent"]
    def concurrent(rows):
        put(4, 4, "concurrent")
        return hybrid.build_index(rows)
    monkeypatch.setattr(store, "build_index", concurrent)
    with pytest.raises(store.IndexConflict):
        store.index_status(4, rebuild=True)
    assert store.index_status(4)["chunks"] == 2


def test_cache_partition_and_degraded_bypass(monkeypatch, kb):
    put(1, 7, "PING")
    cache = {}
    monkeypatch.setattr(rag_service, "get_json_cache", cache.get)
    monkeypatch.setattr(rag_service, "set_json_cache", lambda key, value, **kw: cache.update({key: value}))
    monkeypatch.setattr(rag_service, "generate_answer_langchain", Mock(return_value=GroundedAnswer(sufficient=True, answer="ok", quote="PING")))
    for mode in ("vector", "bm25", "hybrid"):
        rag_service.answer_question("PING", 7, mode=mode)
    assert len(cache) == 3
    put(1, 7, "PING NEW")
    monkeypatch.setattr(store, "encode_query", Mock(side_effect=OSError))
    assert rag_service.answer_question("PING", 7)["sources"][0]["content"] == "PING NEW"
    assert len(cache) == 3


def test_benchmark_labels_ranking_and_history(tmp_path, monkeypatch):
    data = json.loads(bench.CASES.read_bytes())
    assert len({q for _, q, gold in data["queries"] if gold}) >= 100
    assert all(set(gold) <= data["documents"].keys() for _, _, gold in data["queries"])
    assert bench.metrics([], ["b"]) == {}
    scores = bench.metrics(["a", "b"], ["other", "a", "a"])
    assert scores["recall_1"] == 0 and scores["recall_5"] == .5
    assert scores["precision_5"] == .2 and scores["mrr_10"] == .5
    assert scores["ndcg_10"] == pytest.approx((1/log2(3))/(1+1/log2(3)))
    monkeypatch.setattr(bench, "HISTORY", tmp_path / "runs.json")
    for i in range(21):
        bench.save_run({"n": i})
    assert [r["n"] for r in bench.read_runs()] == list(range(20, 0, -1))



def test_failed_publish_preserves_prior_generation_and_recovers(kb, monkeypatch):
    put(1, 7, "old")
    original = store._path(7).read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(store, "_publish", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            put(1, 7, "new")
    assert store._path(7).read_bytes() == original and store.revision(7) is None
    assert store.search_similar_chunks("new", 7, mode="bm25")[0]["content"] == "new"
    assert not store.search_similar_chunks("old", 7, mode="bm25")


def test_wiki_publishes_aligned_vectors_and_preserves_previous_on_failure(tmp_path, monkeypatch):
    from app.services import wiki_sync_service as wiki
    path = tmp_path / "wiki.json"
    monkeypatch.setattr(wiki, "SNAPSHOT_PATH", path)
    collection = Mock()
    collection.get.return_value = {"ids": ["b", "a"], "documents": ["PONG", "DNS"],
                                   "metadatas": [{"source_url": "b"}, {"source_url": "a"}],
                                   "embeddings": [[1., 0.], [0., 1.]]}
    wiki.publish_wiki_snapshot(collection)
    snapshot = json.loads(path.read_bytes())
    index = snapshot["index"]
    assert list(index["rows"]) == ["b", "a"]
    assert snapshot["vectors"] == [[1., 0.], [0., 1.]]
    assert list(hybrid.bm25(index, "DNS", 1)) == ["a"]
    monkeypatch.setattr(wiki, "build_index", Mock(side_effect=ValueError))
    with pytest.raises(ValueError):
        wiki.publish_wiki_snapshot(collection)
    assert json.loads(path.read_bytes()) == snapshot


def test_gate_threshold_exact_override_and_weak_overlap():
    idx = hybrid.build_index({"a": {"content": "查看 PING 指标"}, "b": {"content": "检查网络延迟"}})
    assert not hybrid.search(idx, "查看天气", 5, lambda _: {"a": .3})
    assert not hybrid.search(idx, "查看天气", 5, lambda _: {}, "bm25")
    assert not hybrid.search(idx, "天气", 5, lambda _: {"a": hybrid.MIN_SIMILARITY - .001})
    assert hybrid.search(idx, "网络", 5, lambda _: {"b": hybrid.MIN_SIMILARITY}, "vector")
    hits = hybrid.search(idx, "PING", 5, lambda _: {"b": .3, "a": .2})
    assert [hit["id"] for hit in hits] == ["a"] and hits[0]["retrieval"]["exact_override"]


def test_weak_literal_cannot_displace_semantic_leader():
    idx = hybrid.build_index({"a": {"content": "Redis 备份"}, "b": {"content": "客户端连接"}})
    hits = hybrid.search(idx, "Redis 调用方等待响应时间太长", 2, lambda _: {"b": .87, "a": .48}, rerank=False)
    assert hits[0]["id"] == "b"
    assert hits[0]["retrieval"]["lexical_weight"] < .5


def test_calibration_disjoint_from_evaluation():
    data = json.loads(bench.CASES.read_bytes())
    cal = json.loads(bench.CASES.with_name("retrieval_calibration.json").read_bytes())
    assert set(cal["positive"]).isdisjoint(cal["negative"])
    assert not set(cal["positive"] + cal["negative"]).intersection(q for _, q, _ in data["queries"])


def test_abstention_skips_llm_and_cache(kb, monkeypatch):
    put(1, 9, "PING PONG")
    monkeypatch.setattr(store, "encode_query", lambda q: [0., 1.])
    monkeypatch.setattr(rag_service, "get_json_cache", lambda key: None)
    generation = Mock()
    cache = Mock()
    monkeypatch.setattr(rag_service, "generate_answer_langchain", generation)
    monkeypatch.setattr(rag_service, "set_json_cache", cache)
    result = rag_service.answer_question("蛋糕配方", 9)
    assert result["abstained"] and result["sources"] == []
    generation.assert_not_called()
    cache.assert_not_called()


@pytest.mark.parametrize("sufficient,quote", [(False, "PING"), (True, ""), (True, "虚构引文"), (True, "文档 ID")])
def test_rejects_unsupported_generation(kb, monkeypatch, sufficient, quote):
    put(1, 7, "PING")
    monkeypatch.setattr(rag_service, "get_json_cache", lambda key: None)
    monkeypatch.setattr(rag_service, "generate_answer_langchain",
                        Mock(return_value=GroundedAnswer(sufficient=sufficient, answer="unsupported", quote=quote)))
    result = rag_service.answer_question("PING", 7)
    assert result["abstained"] and not result["sources"] and "unsupported" not in result["answer"]
