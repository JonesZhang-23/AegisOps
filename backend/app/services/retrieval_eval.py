"""Offline, labeled retrieval evaluation. No completion model or production documents."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import log2
from pathlib import Path
from statistics import mean
from time import perf_counter

from filelock import FileLock
import numpy as np

from app.services import reranker
from app.services.embedding_service import MODEL_NAME, encode_query, encode_texts
from app.services.hybrid_search import FORMAT, RRF_K, POLICY, MIN_SIMILARITY, build_index, search, vector_scores
from app.services.vector_store_service import atomic_json

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "tests" / "retrieval_cases.json"
HISTORY = ROOT / "chroma_db" / "retrieval_evals.json"
BUSINESS = CASES.with_name("retrieval_ops.json")
MODES = ("vector", "bm25", "rrf", "hybrid")


def metrics(relevant, ranking):
    gold = set(relevant)
    if not gold:
        return {}
    ranked = list(dict.fromkeys(ranking))[:10]
    positions = [i for i, key in enumerate(ranked, 1) if key in gold]
    dcg = sum(1 / log2(i + 1) for i in positions)
    ideal = sum(1 / log2(i + 1) for i in range(1, min(len(gold), 10) + 1))
    return {
        **{f"recall_{k}": len(gold.intersection(ranked[:k])) / len(gold) for k in (1, 5, 10)},
        "precision_5": len(gold.intersection(ranked[:5])) / 5,
        "mrr_10": 1 / positions[0] if positions else 0,
        "ndcg_10": dcg / ideal,
    }


def read_runs():
    try:
        runs = json.loads(HISTORY.read_bytes())
        for run in runs:
            for mode, rows in run.get("details", {}).items():
                run["summary"][mode].setdefault("false_rejections", sum(
                    bool(row["relevant"]) and not row["ranking"] for row in rows))
        return runs
    except FileNotFoundError:
        return []


def save_run(run):
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(HISTORY.with_suffix(".lock"), timeout=10):
        atomic_json(HISTORY, [run, *read_runs()[:19]])


def evaluate(path=CASES):
    dataset = json.loads(path.read_bytes())
    docs = dataset["documents"]
    queries = dataset["queries"]
    index = build_index({key: {"content": doc} for key, doc in docs.items()})
    keys = list(docs)
    vectors = np.asarray(encode_texts(list(docs.values())), dtype=np.float32)
    encode_query("预热")
    reranker.score("预热", list(docs.values())[:2])
    details = {mode: [] for mode in MODES}
    for i, (category, query, relevant) in enumerate(queries):
        if not set(relevant) <= docs.keys() or (category == "negative") != (not relevant):
            raise ValueError(f"Invalid labels on query {i}")
        offset = i % len(MODES)
        for mode in MODES[offset:] + MODES[:offset]:
            start = perf_counter()
            hits = search(index, query, 10, lambda limit: vector_scores(keys, vectors, encode_query(query), limit),
                          "hybrid" if mode == "rrf" else mode, rerank=mode == "hybrid")
            duration = (perf_counter() - start) * 1000
            if any(hit["retrieval"]["failed"] for hit in hits):
                raise RuntimeError("Cannot benchmark degraded retrieval")
            ranking = [hit["id"] for hit in hits]
            receipt = hits[0]["retrieval"] if hits else {}
            if mode == "hybrid" and len(hits) > 1 and receipt["rerank_status"] != "applied":
                raise RuntimeError("Expected cross-encoder scores")
            details[mode].append({"query": query, "group": category, "relevant": relevant, "ranking": ranking,
                                  "reranked": receipt.get("rerank_count", 0),
                                  "rerank_ms": receipt.get("channel_ms", {}).get("rerank", 0),
                                  "ms": round(duration, 3), **metrics(relevant, ranking)})
    summary = {}
    for mode, items in details.items():
        positives = [item for item in items if item["relevant"]]
        negatives = [item for item in items if not item["relevant"]]
        scores = {key: round(mean(item[key] for item in positives), 6) for key in metrics(["x"], [])}
        latency = [item["ms"] for item in items]
        summary[mode] = {
            **scores, "p50_ms": round(float(np.percentile(latency, 50)), 3),
            "p95_ms": round(float(np.percentile(latency, 95)), 3),
            "reranked_queries": sum(bool(item["reranked"]) for item in items),
            "false_rejections": sum(not item["ranking"] for item in positives),
            "negative_hits": sum(bool(item["ranking"]) for item in negatives),
            "groups": {group: round(mean(item["recall_5"] for item in positives if item["group"] == group), 6)
                       for group in sorted({item["group"] for item in positives})},
            "misses": [item for item in positives if item["recall_5"] < 1],
        }
    return {"created": datetime.now(timezone.utc).isoformat(), "dataset": dataset["version"],
            "provenance": dataset.get("provenance", "通用运维标注集"),
            "rank_weight": reranker.RANK_WEIGHT, "reranker": reranker.MODEL, "revision": reranker.REVISION, "window": reranker.WINDOW,
            "digest": sha256(json.dumps(dataset, sort_keys=True).encode()).hexdigest(),
            "policy": POLICY, "threshold": MIN_SIMILARITY, "model": MODEL_NAME, "format": FORMAT, "rrf_k": RRF_K, "documents": len(keys),
            "queries": len(queries), "negatives": len(negatives), "summary": summary, "details": details}
