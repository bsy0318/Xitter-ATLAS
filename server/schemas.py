"""요청/응답 Pydantic 스키마."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# 수집 소스(관계 유형)
#  followers      : 이 계정을 팔로우하는 사람          (child -> uid, follow)
#  following      : 이 계정이 팔로우하는 사람          (uid -> child, follow)
#  mentions_out   : 이 계정이 글에서 언급한 사람        (uid -> child, mention)
#  mentions_in    : 이 계정을 글에서 언급한 사람        (child -> uid, mention)
Source = Literal["followers", "following", "mentions_out", "mentions_in"]


class CrawlRequest(BaseModel):
    seeds: list[str] = Field(..., description="시드 사용자 핸들 목록 (@ 유무 무관)")
    depth: int = Field(1, ge=0)
    sources: list[Source] = Field(default_factory=lambda: ["followers", "following"])
    per_node_limit: int = Field(50, ge=1)
    tweets_limit: int = Field(20, ge=1)
    max_nodes: int = Field(600, ge=1)


class ExpandRequest(BaseModel):
    job_id: str
    user_id: str
    sources: list[Source] = Field(default_factory=lambda: ["followers", "following"])
    per_node_limit: int = Field(50, ge=1)
    tweets_limit: int = Field(20, ge=1)


class JobStatus(BaseModel):
    id: str
    status: str
    sources: list[str]
    depth: int
    seeds: list[str]
    node_count: int
    edge_count: int
    processed: int
    queued: int
    version: int
    error: Optional[str] = None
    log: list[str] = []
