from typing import Literal

from app.schemas.agent import AgentChatRequest
from app.schemas.research import ResearchTaskRequest
from app.services.ops_diagnostic_service import RedisDiagnostic
from pydantic import BaseModel


class ResearchExecution(ResearchTaskRequest):
    kind: Literal["research"]


class OpsExecution(AgentChatRequest):
    kind: Literal["ops_chat"]
    isolated_session: Literal[True] = True


class RedisExecution(BaseModel):
    kind: Literal["redis_diagnostic"]
    tool: RedisDiagnostic
