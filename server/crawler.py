"""BFS 소셜 그래프 크롤러 + 작업(Job) 관리.

twscrape 의 단일 API 인스턴스를 공유하며, 작업은 asyncio 태스크로 실행됩니다.
레이트리밋은 twscrape 가 계정/엔드포인트 단위로 자동 처리합니다.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from typing import Optional

from twscrape import API, gather

import config
from .db import GraphStore
from .schemas import CrawlRequest, ExpandRequest


# --- twscrape User -> 노드 dict 정규화 ----------------------------------------
def normalize_user(u) -> dict:
    d = u.dict() if hasattr(u, "dict") else dict(u)
    uid = str(d.get("id"))
    avatar = (d.get("profileImageUrl") or "").replace("_normal", "_400x400")
    username = d.get("username") or ""
    return {
        "id": uid,
        "username": username,
        "name": d.get("displayname") or username,
        "followers": int(d.get("followersCount") or 0),
        "following": int(d.get("friendsCount") or 0),
        "tweets": int(d.get("statusesCount") or 0),
        "avatar": avatar,
        "verified": bool(d.get("verified") or d.get("blue")),
        "description": d.get("rawDescription") or "",
        "location": d.get("location") or "",
        "url": f"https://x.com/{username}" if username else "",
    }


def _directions(direction: str) -> list[str]:
    return ["followers", "following"] if direction == "both" else [direction]


class Job:
    """단일 크롤 작업의 상태와 누적 그래프."""

    def __init__(self, request: CrawlRequest):
        self.id = uuid.uuid4().hex[:12]
        self.request = request
        self.status = "pending"  # pending | running | done | stopped | error
        self.error: Optional[str] = None
        self.nodes: dict[str, dict] = {}
        self.edges: dict[str, dict] = {}  # key: "src->tgt"
        self.processed = 0
        self.queued = 0
        self.log: list[str] = []
        self.version = 0  # 그래프가 바뀔 때마다 증가 (프론트 폴링용)
        self.cancelled = False
        self.created = time.time()
        self._task: Optional[asyncio.Task] = None

    # --- 그래프 변경 ----------------------------------------------------------
    def add_node(self, data: dict, depth: int, seed: bool = False) -> dict:
        nid = data["id"]
        node = self.nodes.get(nid)
        if node is None:
            node = {**data, "depth": depth, "seed": seed, "degree": 0, "expanded": False}
            self.nodes[nid] = node
            self.version += 1
        else:
            node.update({k: v for k, v in data.items() if v not in (None, "", 0) or k not in node})
            if depth < node["depth"]:
                node["depth"] = depth
            if seed:
                node["seed"] = True
        return node

    def add_edge(self, source: str, target: str) -> bool:
        if source == target:
            return False
        key = f"{source}->{target}"
        if key in self.edges:
            return False
        self.edges[key] = {"source": source, "target": target}
        for nid in (source, target):
            if nid in self.nodes:
                self.nodes[nid]["degree"] += 1
        self.version += 1
        return True

    def log_msg(self, msg: str) -> None:
        self.log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
        self.log = self.log[-200:]

    # --- 직렬화 ---------------------------------------------------------------
    def status_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "direction": self.request.direction,
            "depth": self.request.depth,
            "seeds": self.request.seeds,
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "processed": self.processed,
            "queued": self.queued,
            "version": self.version,
            "error": self.error,
            "log": self.log[-40:],
        }

    def graph_dict(self) -> dict:
        return {
            "id": self.id,
            "version": self.version,
            "nodes": list(self.nodes.values()),
            "edges": list(self.edges.values()),
        }


class Crawler:
    def __init__(self, api: API, store: GraphStore):
        self.api = api
        self.store = store

    # --- 네트워크/캐시 조회 ---------------------------------------------------
    async def resolve_user(self, handle: str) -> Optional[dict]:
        handle = handle.lstrip("@").strip()
        if not handle:
            return None
        try:
            u = await self.api.user_by_login(handle)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"'{handle}' 조회 실패: {e}") from e
        if u is None:
            return None
        node = normalize_user(u)
        self.store.upsert_user(node)
        return node

    async def fetch_neighbors(self, user_id: str, direction: str, limit: int, job: Job) -> list[dict]:
        """user_id 의 이웃(팔로워 또는 팔로잉)을 캐시 우선으로 가져옴."""
        if self.store.is_fetched(user_id, direction, limit):
            cached = self.store.get_cached_neighbors(user_id, direction)
            if cached:
                job.log_msg(f"캐시 사용: {user_id} {direction} ({len(cached)}명)")
                return cached[:limit]

        gen = self.api.followers if direction == "followers" else self.api.following
        try:
            users = await gather(gen(int(user_id), limit=limit))
        except Exception as e:  # noqa: BLE001
            job.log_msg(f"오류: {user_id} {direction} — {e}")
            return []

        result = []
        for u in users:
            node = normalize_user(u)
            self.store.upsert_user(node)
            # 캐시에도 관계 저장
            if direction == "followers":
                self.store.add_edge(node["id"], user_id)
            else:
                self.store.add_edge(user_id, node["id"])
            result.append(node)
        self.store.mark_fetched(user_id, direction, limit)
        job.log_msg(f"수집: {user_id} {direction} {len(result)}명")
        return result

    # --- 메인 BFS -------------------------------------------------------------
    async def run(self, job: Job) -> None:
        req = job.request
        job.status = "running"
        try:
            await self._ensure_account(job)
            queue: deque[tuple[str, int]] = deque()
            enqueued: set[str] = set()

            # 시드 해석
            for raw in req.seeds:
                if job.cancelled:
                    break
                try:
                    node = await self.resolve_user(raw)
                except RuntimeError as e:
                    job.log_msg(str(e))
                    continue
                if node is None:
                    job.log_msg(f"'{raw}' 사용자를 찾을 수 없습니다.")
                    continue
                self.add_seed(job, node)
                queue.append((node["id"], 0))
                enqueued.add(node["id"])
            job.queued = len(queue)

            while queue and not job.cancelled:
                uid, depth = queue.popleft()
                job.processed += 1
                node = job.nodes.get(uid)
                if node:
                    node["expanded"] = True
                if depth >= req.depth:
                    continue
                if len(job.nodes) >= req.max_nodes:
                    job.log_msg(f"노드 상한({req.max_nodes}) 도달 — 확장 중단")
                    break

                for direction in _directions(req.direction):
                    if job.cancelled:
                        break
                    neighbors = await self.fetch_neighbors(uid, direction, req.per_node_limit, job)
                    for nb in neighbors:
                        child = job.add_node(nb, depth + 1)
                        if direction == "followers":
                            job.add_edge(child["id"], uid)
                        else:
                            job.add_edge(uid, child["id"])
                        if (
                            child["id"] not in enqueued
                            and depth + 1 < req.depth
                            and len(job.nodes) < req.max_nodes
                        ):
                            queue.append((child["id"], depth + 1))
                            enqueued.add(child["id"])
                    job.queued = len(queue) + job.processed
                    if config.REQUEST_DELAY > 0:
                        await asyncio.sleep(config.REQUEST_DELAY)

            job.status = "stopped" if job.cancelled else "done"
            job.log_msg(
                f"완료 — 노드 {len(job.nodes)}개 · 연결 {len(job.edges)}개"
                + (" (사용자 중단)" if job.cancelled else "")
            )
        except Exception as e:  # noqa: BLE001
            job.status = "error"
            job.error = str(e)
            job.log_msg(f"치명적 오류: {e}")

    async def expand(self, job: Job, req: ExpandRequest) -> None:
        """기존 작업 그래프에서 단일 노드를 추가 확장."""
        try:
            await self._ensure_account(job)
            base = job.nodes.get(req.user_id)
            base_depth = base["depth"] if base else 0
            if base:
                base["expanded"] = True
            for direction in _directions(req.direction):
                neighbors = await self.fetch_neighbors(
                    req.user_id, direction, req.per_node_limit, job
                )
                for nb in neighbors:
                    child = job.add_node(nb, base_depth + 1)
                    if direction == "followers":
                        job.add_edge(child["id"], req.user_id)
                    else:
                        job.add_edge(req.user_id, child["id"])
                if config.REQUEST_DELAY > 0:
                    await asyncio.sleep(config.REQUEST_DELAY)
            job.log_msg(f"노드 확장 완료: {req.user_id}")
        except Exception as e:  # noqa: BLE001
            job.log_msg(f"확장 오류: {e}")

    # --- 보조 ----------------------------------------------------------------
    @staticmethod
    def add_seed(job: Job, node: dict) -> None:
        job.add_node(node, 0, seed=True)

    async def _ensure_account(self, job: Job) -> None:
        """활성 계정이 풀에 있는지 확인."""
        try:
            accounts = await self.api.pool.accounts_info()
        except Exception:  # noqa: BLE001
            accounts = []
        active = [a for a in accounts if a.get("active")]
        if not active:
            raise RuntimeError(
                "활성화된 X 계정이 없습니다. 먼저 'python setup_account.py' 를 실행해 로그인하세요."
            )


class JobManager:
    def __init__(self, crawler: Crawler):
        self.crawler = crawler
        self.jobs: dict[str, Job] = {}

    def create(self, request: CrawlRequest) -> Job:
        # UI 입력값을 하드 상한으로 클램프
        request.depth = min(request.depth, config.HARD_MAX_DEPTH)
        request.per_node_limit = min(request.per_node_limit, config.HARD_MAX_PER_NODE)
        request.max_nodes = min(request.max_nodes, config.HARD_MAX_NODES)
        job = Job(request)
        self.jobs[job.id] = job
        job._task = asyncio.create_task(self.crawler.run(job))
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def stop(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job and job.status == "running":
            job.cancelled = True
            return True
        return False

    async def expand(self, req: ExpandRequest) -> Optional[Job]:
        job = self.jobs.get(req.job_id)
        if not job:
            return None
        await self.crawler.expand(job, req)
        return job
