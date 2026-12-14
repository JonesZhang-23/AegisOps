import asyncio
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.staticfiles import StaticFiles
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database import Base, engine
from app.models import user
from app.models import knowledge_base as knowledge_base_model
from app.models import document_chunk
from app.models import document

from app.api.auth import router as auth_router
from app.api.knowledge_base import router as knowledge_base_router
from app.api.document import router as document_router


from app.api.qa import router as qa_router

from app.api.agent import router as agent_router
from app.api.research import router as research_router
from app.api.executions import router as executions_router
from app.services.execution_worker import worker_loop
from app.core.redis_client import redis_client

# 创建数据库表
Base.metadata.create_all(bind=engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker = asyncio.create_task(worker_loop()) if os.getenv("EXECUTION_WORKER", "1") == "1" else None
    try:
        yield
    finally:
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


app = FastAPI(
    title="AegisOps",
    version="2.1.0",
    lifespan=lifespan,
    swagger_ui_parameters={
        "persistAuthorization": True
    }
)


# 注册认证相关 API
app.include_router(auth_router)
app.include_router(knowledge_base_router)
app.include_router(document_router)
app.include_router(qa_router)
app.include_router(agent_router)
app.include_router(research_router)
app.include_router(executions_router)
app.mount(
    "/research",
    StaticFiles(directory=Path(__file__).resolve().parent / "app" / "static" / "research", html=True),
    name="research-workbench",
)

@app.get("/")
def root():
    return {
        "message": "AegisOps Backend Running"
    }


@app.get("/healthz")
def healthz(response: Response) -> dict:
    checks = {}
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        checks["mysql"] = True
    except SQLAlchemyError:
        checks["mysql"] = False
    try:
        checks["redis"] = redis_client.ping()
    except RedisError:
        checks["redis"] = False
    for tool in ("REDIS", "WIKI"):
        address = os.getenv(f"{tool}_TOOL_SOCKET")
        if address:
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(0.5)
                    client.connect(address)
                checks[f"{tool.lower()}_tools"] = True
            except OSError:
                checks[f"{tool.lower()}_tools"] = False
    healthy = all(checks.values())
    response.status_code = 200 if healthy else 503
    return {"status": "healthy" if healthy else "unavailable", "checks": checks}
