import json
from unittest.mock import Mock

import pytest

from app.services import hybrid_search as hybrid, reranker, retrieval_eval as bench


def example(count=16):
    return hybrid.build_index({str(i): {"content": f"Redis case {i}"} for i in range(count)})


def vectors(limit):
    return {str(i): .95 - .01 * i for i in range(limit)}


def test_rerank_before_top_k_bounded_stable_and_observable(monkeypatch):
    score = Mock(return_value=list(range(12)))
    monkeypatch.setattr(reranker, "score", score)
    hits = hybrid.search(example(), "Redis", 3, vectors)
    assert len(score.call_args.args[1]) == reranker.WINDOW
    assert len(hits) == 3
    info = hits[2]["retrieval"]
    assert hits[2]["content"] == score.call_args.args[1][11]
    assert info["rrf_rank"] == 12 and info["rank"] == 3 and info["model_rank"] == 1
    assert info["rerank_status"] == "applied" and info["rerank_score"] == 11.
    assert info["channel_ms"]["rerank"] >= 0


@pytest.mark.parametrize("error", [TimeoutError, OSError, RuntimeError])
def test_fallback_uses_exact_original_order(monkeypatch, error):
    monkeypatch.setattr(reranker, "score", Mock(side_effect=error))
    idx = example()
    expected = hybrid.search(idx, "Redis", 5, vectors, rerank=False)
    actual = hybrid.search(idx, "Redis", 5, vectors)
    assert [h["id"] for h in actual] == [h["id"] for h in expected]
    assert actual[0]["retrieval"]["failed"] == ["rerank"]
    assert actual[0]["retrieval"]["rerank_status"] == "fallback"


def test_skip_single_channel_single_hit_and_rejection(monkeypatch):
    score = Mock()
    monkeypatch.setattr(reranker, "score", score)
    for mode in ("vector", "bm25"):
        hybrid.search(example(), "Redis", 4, vectors, mode)
    assert not hybrid.search(example(), "天气", 2, lambda n: {"1": .12, "2": .2})
    assert hybrid.search(example(1), "Redis", 1, vectors)[0]["retrieval"]["rerank_status"] == "skipped"
    score.assert_not_called()


def test_business_labels_are_separate_and_grounded():
    dataset = json.loads(bench.BUSINESS.read_bytes())
    assert set(dataset["documents"]) == set(dataset["sources"])
    assert all(set(gold) <= dataset["documents"].keys() and bool(gold) == (group != "negative")
               for group, _, gold in dataset["queries"])
    queries = {q for _, q, _ in dataset["queries"]}
    assert len(queries) == len(dataset["queries"]) >= 70
    assert queries.isdisjoint(q for _, q, _ in json.loads(bench.CASES.read_bytes())["queries"])



def test_tied_logits_keep_rrf_order(monkeypatch):
    idx = example()
    monkeypatch.setattr(reranker, "score", lambda query, docs: [0.] * len(docs))
    before = hybrid.search(idx, "Redis", 10, vectors, rerank=False)
    after = hybrid.search(idx, "Redis", 10, vectors)
    assert [h["id"] for h in before] == [h["id"] for h in after]
    assert all(h["retrieval"]["model_rank"] == 1 for h in after)
