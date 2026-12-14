"""BM25 inverted postings and reciprocal rank fusion shared by KB, Wiki and Eval."""
from collections import Counter, defaultdict
from functools import lru_cache
import logging
from math import log1p
import re
from time import perf_counter
from typing import Literal
from uuid import uuid4

import jieba
from opentelemetry.trace import StatusCode

from app.services import reranker
from app.core.telemetry import research_span, tracer

Mode = Literal["hybrid", "bm25", "vector"]
FORMAT = 1
RRF_K = 3
BASELINE = "adaptive-rrf-2"
POLICY = "cross-encoder-blend-2-" + reranker.REVISION[:8]
# Midpoint between hardest negative and weakest positive on the calibration set.
MIN_SIMILARITY = 0.444
GENERIC = set("查看 检查 使用 进行 情况 查询 问题 服务 数据 怎么办 显示 返回 可以 需要 这个 哪个 用来 如何 解决 原因 操作 系统 应用 发生 出现 获取 发现 处理 我的 what how does when where can with from for this that please".split())
STOP = set("的 了 是 在 有 我 和 与 怎么 如何 为什么 什么 是否 哪些 一个 the a of is to in and for".split())
WORDS = re.compile(r"[a-z0-9_]+(?:[.:/-][a-z0-9_]+)*|[\u3400-\u9fff]+")
jieba.setLogLevel(logging.WARNING)


@lru_cache(maxsize=1)
def tokenizer():
    engine = jieba.Tokenizer()
    for term in ("慢查询", "缓存穿透", "缓存雪崩", "主从复制", "内存碎片", "持久化", "连接池", "限流"):
        engine.add_word(term, freq=100000)
    return engine


def tokenize(text: str) -> list[str]:
    tokens = []
    for word in WORDS.findall(text.casefold()):
        if word.isascii():
            tokens.append(word)
            components = re.split(r"[_:./-]+", word)
            if len(components) > 1:
                tokens.extend(part for part in components if len(part) > 1)
        else:
            tokens.extend(tokenizer().cut_for_search(word, HMM=False))
    return [token for token in tokens if token not in STOP]


def build_index(rows: dict) -> dict:
    index = {"format": FORMAT, "rows": {}, "postings": {}, "lengths": {}, "total": 0}
    update_index(index, rows, ())
    return index


def update_index(index, rows, removed):
    for key in set(removed).union(rows):
        prior = index["rows"].pop(key, None)
        if prior is None:
            continue
        index["total"] -= index["lengths"].pop(key)
        for term in set(tokenize(prior["content"])):
            posting = index["postings"][term]
            posting.pop(key)
            if not posting:
                del index["postings"][term]
    for key, row in rows.items():
        tokens = tokenize(row["content"])
        index["rows"][key] = row
        index["lengths"][key] = len(tokens)
        index["total"] += len(tokens)
        for term, frequency in Counter(tokens).items():
            index["postings"].setdefault(term, {})[key] = frequency
    index["version"] = uuid4().hex


def bm25(index, query, limit):
    count = len(index["rows"])
    if not count or not index["total"]:
        return {}
    average = index["total"] / count
    scores = defaultdict(float)
    for term in dict.fromkeys(tokenize(query)):
        posting = index["postings"].get(term, {})
        idf = log1p((count - len(posting) + 0.5) / (len(posting) + 0.5))
        for key, frequency in posting.items():
            norm = 0.25 + 0.75 * index["lengths"][key] / average
            scores[key] += idf * frequency * 2.2 / (frequency + 1.2 * norm)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    return {key: scores[key] for key in ordered[:limit]}


def vector_scores(keys, vectors, embedding, limit):
    similarities = vectors @ embedding
    return {keys[i]: float(similarities[i]) for i in (-similarities).argsort(kind="stable")[:limit]}


def lexical_signals(index, query):
    terms = {t for t in tokenize(query) if len(t) > 1 and t not in GENERIC}
    coverage = Counter()
    for term in terms:
        coverage.update(index["postings"].get(term, {}).keys())
    return {key: count / len(terms) for key, count in coverage.items()}


def search(index, query, top_k, vector_lookup, mode: Mode = "hybrid", *, rerank=True):
    if mode not in ("hybrid", "vector", "bm25") or not query.strip() or top_k < 1:
        raise ValueError("Invalid retrieval request")
    if not index["rows"]:
        return []
    limit = min(len(index["rows"]), max(40, top_k * 4))
    started = perf_counter()
    scores = {"bm25": {}, "vector": {}}
    coverage = {}
    failed = []
    times = {}
    with research_span(tracer, "Hybrid retrieval", attributes={"retrieval.mode": mode}) as root:
        for channel in scores:
            if mode not in ("hybrid", channel):
                continue
            before = perf_counter()
            try:
                with research_span(tracer, "Retrieve " + channel):
                    values = bm25(index, query, limit) if channel == "bm25" else vector_lookup(limit)
                    if channel == "bm25" and values:
                        coverage = lexical_signals(index, query)
                    scores[channel] = {key: value for key, value in values.items() if key in index["rows"]}
            except Exception:
                if mode != "hybrid" or failed:
                    raise
                failed.append(channel)
                root.set_attribute("retrieval.degraded", channel)
            times[channel] = round((perf_counter() - before) * 1000, 3)

        ranks = {channel: {key: pos for pos, key in enumerate(values, 1)}
                 for channel, values in scores.items()}
        candidates = set(scores["bm25"]) | set(scores["vector"])
        peak = max(scores["vector"].values(), default=-1)
        exact = {key for key in scores["bm25"] if coverage.get(key, 0) >= .6}
        if failed and not candidates:
            root.set_status(StatusCode.ERROR)
            raise RuntimeError("No candidates available from surviving retriever")
        # A vector search always returns neighbors, even for out-of-domain requests.
        # Gate the query before fusion, allowing a strong literal identifier match.
        if mode == "bm25" or "vector" in failed:
            candidates &= coverage.keys()
        elif peak < MIN_SIMILARITY:
            candidates &= exact
        elif mode == "hybrid":
            candidates = {key for key in candidates if key in exact
                          or scores["vector"].get(key, -1) >= MIN_SIMILARITY - .12
                          or coverage.get(key, 0) >= .35}
        root.set_attribute("retrieval.abstained", not candidates)
        root.set_attribute("retrieval.peak", float(peak))
        enabled = mode == "hybrid" and rerank
        policy = POLICY if enabled else BASELINE
        root.set_attribute("retrieval.policy", policy)
        # A weak lexical match must not automatically defeat a strong semantic match.
        weight = min(1., max(coverage.values(), default=0) ** 2 * 2)
        lexical = list(scores["bm25"].values())
        leader = next(iter(scores["bm25"]), None)
        margin = 1 - lexical[1] / lexical[0] if len(lexical) > 1 else 0.

        def lexical_weight(key):
            if not scores["vector"]:
                return 1.
            return max(weight, margin) if key == leader and coverage.get(key) else weight

        with research_span(tracer, "Rank fusion"):
            fused = {key: sum((lexical_weight(key) if channel == "bm25" else 1.)
                              / (RRF_K + rank[key]) for channel, rank in ranks.items() if key in rank)
                     for key in candidates}
            ordered = sorted(candidates, key=lambda key: (-fused[key], ranks["vector"].get(key, limit + 1), key))
        initial = {key: rank for rank, key in enumerate(ordered, 1)}
        logits = {}
        model_ranks = {}
        combined = {}
        stage = "skipped" if enabled else "disabled"
        if enabled and len(ordered) > 1 and not failed:
            head = ordered[:reranker.WINDOW]
            before = perf_counter()
            try:
                with research_span(tracer, "Cross-encoder rerank", attributes={
                    "rerank.model": reranker.MODEL, "rerank.candidates": len(head),
                }):
                    values = reranker.score(query, [index["rows"][key]["content"] for key in head])
                    logits = dict(zip(head, values, strict=True))
                    # Logits and first-stage scores have different scales. Preserve the
                    # original order on ties and give tied logits the same rank.
                    model_ranks = {key: 1 + sum(v > logits[key] for v in values) for key in head}
                    combined = {key: 1 / (RRF_K + initial[key]) +
                                reranker.RANK_WEIGHT / (RRF_K + model_ranks[key]) for key in head}
                    ordered[:len(head)] = sorted(head, key=lambda key: -combined[key])
                    stage = "applied"
            except Exception as error:
                failed.append("rerank")
                logits = {}
                stage = "fallback"
                root.set_attribute("retrieval.degraded", "rerank")
                logging.warning("Rerank unavailable (%s), using RRF", type(error).__name__)
            times["rerank"] = round((perf_counter() - before) * 1000, 3)
        root.set_attribute("rerank.status", stage)
        root.set_attribute("retrieval.candidates", len(candidates))
        elapsed = round((perf_counter() - started) * 1000, 3)
        results = []
        for position, key in enumerate(ordered[:top_k], 1):
            similarity = scores["vector"].get(key)
            detail = {
                "policy": policy, "rerank_status": stage, "rrf_rank": initial[key],
                "model_rank": model_ranks.get(key), "combined_score": combined.get(key),
                "rerank_score": logits.get(key), "rerank_count": len(logits),
                "threshold": MIN_SIMILARITY, "lexical_coverage": coverage.get(key, 0),
                "lexical_weight": lexical_weight(key), "exact_override": bool(scores["vector"]) and peak < MIN_SIMILARITY,
                "mode": mode, "rank": position, "version": index["version"],
                "bm25_rank": ranks["bm25"].get(key), "vector_rank": ranks["vector"].get(key),
                "bm25_score": scores["bm25"].get(key), "similarity": similarity,
                "rrf_score": fused[key] if mode == "hybrid" else None,
                "vector_count": len(scores["vector"]), "bm25_count": len(scores["bm25"]),
                "candidates": len(candidates), "duration_ms": elapsed, "channel_ms": times, "failed": failed,
            }
            results.append({**index["rows"][key], "id": key, "retrieval": detail,
                            "distance": 1 - similarity if similarity is not None else None})
        return results
