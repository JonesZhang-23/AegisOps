"""Serve only the configured tool family over a local Unix socket."""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from opentelemetry.trace import StatusCode
from pydantic import BaseModel, Field, StringConstraints

from app.core.telemetry import propagator, research_span, tracer

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
kind = os.environ["SANDBOX_KIND"]
index_path = Path("/app/wiki_tool_index/wiki_sandbox.json")
max_snapshot_size = 32 * 1024 * 1024
max_response_size = 64 * 1024


class WikiQuery(BaseModel):
    mode: Literal["hybrid", "bm25", "vector"] = "hybrid"
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    top_k: Annotated[int, Field(ge=1, le=10)] = 5


@app.get("/health")
def health() -> dict:
    return {"kind": kind}


def bounded_response(result: dict | list) -> Response:
    payload = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    if len(payload) > max_response_size:
        raise HTTPException(502, "Tool output exceeded its limit")
    return Response(payload, media_type="application/json")


@lru_cache(maxsize=1)
def load_snapshot(revision: tuple[int, int]):
    import numpy as np

    with index_path.open("rb") as source:
        payload = source.read(max_snapshot_size + 1)
    if len(payload) > max_snapshot_size:
        raise HTTPException(503, "Wiki index snapshot exceeds sandbox capacity")
    from app.services.hybrid_search import FORMAT, build_index
    data = json.loads(payload)
    if isinstance(data, list):
        vectors = [chunk.pop("embedding") for chunk in data]
        index = build_index({str(i): chunk for i, chunk in enumerate(data)})
    else:
        index, vectors = data["index"], data["vectors"]
        if index["format"] != FORMAT:
            index = build_index(index["rows"])
    keys = list(index["rows"])
    if len(keys) != len(vectors):
        raise HTTPException(503, "Inconsistent Wiki snapshot")
    return index, keys, np.asarray(vectors, dtype=np.float32)



if kind == "redis":
    from app.services.redis_diagnostic_service import (
        check_redis_connection,
        get_redis_memory_info,
        get_redis_server_info,
    )

    redis_tools = {
        "check_redis_connection": check_redis_connection,
        "get_redis_memory_info": get_redis_memory_info,
        "get_redis_server_info": get_redis_server_info,
    }

    @app.post("/redis/{tool}")
    def run_redis(tool: str, request: Request) -> Response:
        callback = redis_tools.get(tool)
        if callback is None:
            raise HTTPException(404, "Unknown Redis diagnostic")
        with research_span(tracer, "Sandbox Redis tool", context=propagator.extract(request.headers)) as span:
            span.set_attribute("agent.tool.name", tool)
            result = callback()
            if not result["success"]:
                span.set_status(StatusCode.ERROR)
            return bounded_response(result)

elif kind == "wiki":
    def snapshot_revision():
        journal = index_path.with_suffix(".pending")
        if journal.exists() and journal.read_bytes() != b"[]":
            raise HTTPException(503, "Wiki cleanup pending")
        stat = index_path.stat()
        return stat.st_ino, stat.st_mtime_ns

    @app.post("/wiki/search")
    def search_wiki(params: WikiQuery, request: Request) -> Response:
        from app.services.embedding_service import encode_query

        with research_span(tracer, "Sandbox Wiki search", context=propagator.extract(request.headers)):
            try:
                revision = snapshot_revision()
                index, keys, vectors = load_snapshot(revision)
            except FileNotFoundError:
                return bounded_response([])
            from app.services.hybrid_search import search, vector_scores

            def vectors_for(limit):
                return vector_scores(keys, vectors, encode_query(params.query), limit)

            hits = search(index, params.query, params.top_k, vectors_for, params.mode)
            if snapshot_revision() != revision:
                raise HTTPException(503, "Wiki snapshot changed, retry")
            return bounded_response(hits)

else:
    raise RuntimeError("Unknown sandbox kind")
