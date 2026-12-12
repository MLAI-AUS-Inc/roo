"""Validated HTTP request bodies."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    replaces: UUID | None = None
    title: str = Field(min_length=1, max_length=180)
    content: str = Field(min_length=1, max_length=24000)


class Publication(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_public: bool


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)
