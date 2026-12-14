FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --no-deps --index-url https://download.pytorch.org/whl/cpu 'torch==2.14.1+cpu' \
    && python -m pip install -r requirements.txt \
    && python -m pip check

RUN install -d -m 0755 -o 10001 -g 10001 /run/redis-tools /run/wiki-tools

COPY requirements-retrieval.txt .
RUN python -m pip install -r requirements-retrieval.txt

FROM runtime AS sandbox
COPY tool_sandbox_worker.py .
COPY app/core/redis_client.py app/core/telemetry.py app/core/
COPY app/services/redis_diagnostic_service.py app/services/embedding_service.py app/services/
COPY app/services/hybrid_search.py app/services/reranker.py app/services/
USER 10001:10001

FROM runtime AS backend
COPY . .

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
