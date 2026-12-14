from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

SearchQuery = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class WikiResearchRequest(BaseModel):
    question: SearchQuery
    follow_up_queries: list[SearchQuery] = Field(default_factory=list, max_length=4)
    max_calls: int = Field(default=2, ge=1, le=5)
    report: bool = True
    public_query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None


class ResearchTaskRequest(WikiResearchRequest):
    saved_evidence_id: UUID | None = None
