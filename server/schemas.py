"""요청/응답 Pydantic 스키마."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

Direction = Literal["followers", "following", "both"]


class CrawlRequest(BaseModel):
    seeds: list[str] = Field(..., description="시드 사용자 핸들 목록 (@ 유무 무관)")
    depth: int = Field(1, ge=0)
    direction: Direction = "both"
    per_node_limit: int = Field(50, ge=1)
    max_nodes: int = Field(600, ge=1)


class ExpandRequest(BaseModel):
    job_id: str
    user_id: str
    direction: Direction = "both"
    per_node_limit: int = Field(50, ge=1)


class JobStatus(BaseModel):
    id: str
    status: str
    direction: str
    depth: int
    seeds: list[str]
    node_count: int
    edge_count: int
    processed: int
    queued: int
    version: int
    error: Optional[str] = None
    log: list[str] = []
