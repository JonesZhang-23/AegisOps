from datetime import datetime

from pydantic import BaseModel, Field


class WikiSearchHit(BaseModel):
    id: str
    title: str
    description: str
    path: str
    locale: str
    url: str


class WikiPage(BaseModel):
    id: int
    title: str
    description: str
    path: str
    locale: str
    content: str
    content_type: str = Field(validation_alias="contentType")
    updated_at: datetime = Field(validation_alias="updatedAt")
    url: str
