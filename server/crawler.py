"""BFS 소셜/상호작용 그래프 크롤러 + 작업(Job) 관리.

수집 소스:
  followers / following  : 팔로우 관계 (rel=follow)
  mentions_out           : 이 계정이 트윗/답글에서 언급한 사람 (rel=mention)
  mentions_in            : 이 계정을 언급한 글의 작성자 (검색, rel=mention)
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from typing import Optional

from twscrape import API, gather

import config
from .auth import ensure_account_added, has_active_account
from .db import GraphStore, SOURCE_SPEC
from .schemas import CrawlRequest, ExpandRequest


# --- 정규화 -------------------------------------------------------------------
def _created_iso(v) -> str:
    if not v:
        return ""
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def normalize_user(u) -> dict:
    d = u.dict() if hasattr(u, "dict") else dict(u)
    uid = str(d.get("id"))
    username = d.get("username") or ""
    avatar = (d.get("profileImageUrl") or "").replace("_normal", "_400x400")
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
        "created": _created_iso(d.get("created")),
        "url": f"https://x.com/{username}" if username else "",
        "partial": False,
    }


def normalize_mention_ref(m) -> Optional[dict]:
    """트윗의 mentionedUsers 항목(부분 정보)을 노드로 변환."""
    uid = str(getattr(m, "id", "") or getattr(m, "id_str", "") or "")
    username = getattr(m, "username", "") or ""
    if not uid:
        return None
    name = getattr(m, "displayname", None) or username
    return {
        "id": uid, "username": username, "name": name,
        "followers": 0, "following": 0, "tweets": 0, "avatar": "",
        "verified": False, "description": "", "location": "", "created": "",
        "url": f"https://x.com/{username}" if username else "",
        "partial": True,
    }


class Job:
    """단일 크롤 작업의 상태와 누적 그래프."""

    def __init__(self, request: CrawlRequest):
        self.id = uuid.uuid4().hex[:12]
        self.request = request
        self.status = "pending"
        self.error: Optional[str] = None
        self.nodes: dict[str, dict] = {}
        self.edges: dict[str, dict] = {}  # key: "src->tgt->rel"
        self.processed = 0
        self.queued = 0
        self.log: list[str] = []
        self.version = 0
        self.cancelled = False
        self.created = time.time()
        self._task: Optional[asyncio.Task] = None

    def add_node(self, data: dict, depth: int, seed: bool = False) -> dict:
        nid = data["id"]
        node = self.nodes.get(nid)
        if node is None:
            node = {**data, "depth": depth, "seed": seed, "degree": 0, "expanded": False}
            self.nodes[nid] = node
            self.version += 1
        else:
            # 비어있지 않은 새 값만 갱신 (부분 노드가 enriched 노드를 덮어쓰지 않음)
            for k, v in data.items():
                if k == "partial":
                    continue
                if v not in (None, "", 0, False) or k not in node:
                    node[k] = v
            # 한 번이라도 전체 정보를 받았으면 partial 해제
            node["partial"] = bool(node.get("partial", True)) and bool(data.get("partial", True))
            if depth < node["depth"]:
                node["depth"] = depth
            if seed:
                node["seed"] = True
        return node

    def add_edge(self, source: str, target: str, rel: str = "follow", weight: int = 1) -> bool:
        if source == target:
            return False
        key = f"{source}->{target}->{rel}"
        existing = self.edges.get(key)
        if existing:
            if weight > existing["weight"]:
                existing["weight"] = weight
                self.version += 1
            return False
        self.edges[key] = {"source": source, "target": target, "type": rel, "weight": weight}
        for nid in (source, target):
            if nid in self.nodes:
                self.nodes[nid]["degree"] += 1
        self.version += 1
        return True

    def log_msg(self, msg: str) -> None:
        self.log.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
        self.log = self.log[-200:]

    def status_dict(self) -> dict:
        return {
            "id": self.id, "status": self.status,
            "sources": self.request.sources, "depth": self.request.depth,
            "seeds": self.request.seeds,
            "node_count": len(self.nodes), "edge_count": len(self.edges),
            "processed": self.processed, "queued": self.queued,
            "version": self.version, "error": self.error, "log": self.log[-40:],
        }

    def graph_dict(self) -> dict:
        return {
            "id": self.id, "version": self.version,
            "nodes": list(self.nodes.values()), "edges": list(self.edges.values()),
        }


class Crawler:
    def __init__(self, api: API, store: GraphStore):
        self.api = api
        self.store = store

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

    async def collect_source(self, uid: str, node: dict, source_type: str, req, job: Job,
                             deepen: bool = False) -> list[tuple[dict, int]]:
        """소스별 이웃 목록 [(노드, 가중치)] 반환.

        deepen=True (노드 확장 재호출) 이면 캐시를 건너뛰고 이전 스캔 깊이 + 요청량 만큼
        '더 깊이' 가져옵니다(이어서 더 보기). twscrape 는 커서 저장이 없어 최신부터 다시
        스캔하지만, 그래프는 id 로 중복 제거되고 더 깊은 범위의 신규 항목이 추가됩니다.
        """
        rel, direction = SOURCE_SPEC[source_type]
        is_follow = source_type in ("followers", "following")
        base_limit = req.per_node_limit if is_follow else req.tweets_limit
        limit = base_limit

        DEEPEN_CAP = 2000
        if deepen:
            prior = self.store.get_fetched_limit(uid, source_type) or 0
            if prior >= DEEPEN_CAP:
                cached = self.store.get_cached_rel(uid, source_type)
                job.log_msg(f"최대 스캔 깊이({DEEPEN_CAP}) 도달: {node.get('username') or uid} · {source_type}")
                return [(c, int(c.pop("_weight", 1))) for c in cached]
            limit = min(prior + base_limit, DEEPEN_CAP)  # 이전 깊이 이후로 더 보기
        elif self.store.is_fetched(uid, source_type, limit):
            cached = self.store.get_cached_rel(uid, source_type)
            if cached:
                job.log_msg(f"캐시: {node.get('username') or uid} · {source_type} {len(cached)}건")
                return [(c, int(c.pop("_weight", 1))) for c in cached]

        label = f"{node.get('username') or uid} · {source_type} (≤{limit})"

        async def do_fetch() -> list[tuple[dict, int]]:
            if source_type == "followers":
                users = await gather(self.api.followers(int(uid), limit=limit))
                return [(normalize_user(u), 1) for u in users]
            if source_type == "following":
                users = await gather(self.api.following(int(uid), limit=limit))
                return [(normalize_user(u), 1) for u in users]
            if source_type == "mentions_out":
                tweets = await gather(self.api.user_tweets_and_replies(int(uid), limit=limit))
                counter, refs = {}, {}
                for t in tweets:
                    for m in (getattr(t, "mentionedUsers", None) or []):
                        ref = normalize_mention_ref(m)
                        if not ref or ref["id"] == uid:
                            continue
                        counter[ref["id"]] = counter.get(ref["id"], 0) + 1
                        refs[ref["id"]] = ref
                return [(refs[i], counter[i]) for i in counter]
            if source_type == "mentions_in":
                username = node.get("username")
                if not username:
                    return []
                tweets = await gather(self.api.search(f"@{username}", limit=limit))
                counter, users = {}, {}
                for t in tweets:
                    au = getattr(t, "user", None)
                    if au is None:
                        continue
                    a = normalize_user(au)
                    if a["id"] == uid:
                        continue
                    counter[a["id"]] = counter.get(a["id"], 0) + 1
                    users[a["id"]] = a
                return [(users[i], counter[i]) for i in counter]
            return []

        # 레이트리밋/오류/계정 비활성 시 재시도
        #  ※ twscrape 는 레이트리밋(계정 잠금)은 리셋까지 내부적으로 대기·재시도하므로,
        #     여기서는 예외·계정 비활성(밴/세션만료)·빈 결과(계정 죽음)를 재시도로 보강.
        result = await self._fetch_retry(do_fetch, label, job)
        if job.cancelled or result is None:
            return []

        # 캐시 저장
        for nb, w in result:
            self.store.upsert_user(nb)
            if direction == "in":
                self.store.add_rel(nb["id"], uid, rel, w)
            else:
                self.store.add_rel(uid, nb["id"], rel, w)
        self.store.mark_fetched(uid, source_type, limit)
        job.log_msg(f"수집: {label} {len(result)}건")
        return result

    async def _expand_node(self, uid: str, depth: int, req, job: Job, enqueued, queue,
                           deepen: bool = False) -> None:
        node = job.nodes.get(uid)
        if not node:
            return
        node["expanded"] = True
        for source_type in req.sources:
            if job.cancelled:
                break
            rel, direction = SOURCE_SPEC[source_type]
            neighbors = await self.collect_source(uid, node, source_type, req, job, deepen=deepen)
            for nb, w in neighbors:
                child = job.add_node(nb, depth + 1)
                if direction == "in":
                    job.add_edge(child["id"], uid, rel, w)
                else:
                    job.add_edge(uid, child["id"], rel, w)
                if (
                    queue is not None
                    and child["id"] not in enqueued
                    and depth + 1 < req.depth
                    and len(job.nodes) < req.max_nodes
                ):
                    queue.append((child["id"], depth + 1))
                    enqueued.add(child["id"])
            if config.REQUEST_DELAY > 0:
                await asyncio.sleep(config.REQUEST_DELAY)

    async def run(self, job: Job) -> None:
        req = job.request
        job.status = "running"
        try:
            await self._ensure_account()
            queue: deque[tuple[str, int]] = deque()
            enqueued: set[str] = set()

            for raw in req.seeds:
                if job.cancelled:
                    break
                try:
                    node = await self.resolve_user(raw)
                except RuntimeError as e:
                    job.log_msg(str(e)); continue
                if node is None:
                    job.log_msg(f"'{raw}' 사용자를 찾을 수 없습니다."); continue
                job.add_node(node, 0, seed=True)
                queue.append((node["id"], 0))
                enqueued.add(node["id"])
            job.queued = len(queue)

            while queue and not job.cancelled:
                uid, depth = queue.popleft()
                job.processed += 1
                if depth >= req.depth:
                    n = job.nodes.get(uid)
                    if n:
                        n["expanded"] = True
                    continue
                if len(job.nodes) >= req.max_nodes:
                    job.log_msg(f"노드 상한({req.max_nodes}) 도달 — 확장 중단")
                    break
                await self._expand_node(uid, depth, req, job, enqueued, queue)
                job.queued = len(queue) + job.processed

            job.status = "stopped" if job.cancelled else "done"
            job.log_msg(
                f"완료 — 노드 {len(job.nodes)} · 연결 {len(job.edges)}"
                + (" (사용자 중단)" if job.cancelled else "")
            )
        except Exception as e:  # noqa: BLE001
            job.status = "error"
            job.error = str(e)
            job.log_msg(f"치명적 오류: {e}")

    async def expand(self, job: Job, req: ExpandRequest) -> None:
        try:
            # 이전 중단 흔적 제거 (크롤이 돌고 있지 않을 때만)
            if job.status != "running":
                job.cancelled = False
            await self._ensure_account()
            base = job.nodes.get(req.user_id)
            base_depth = base["depth"] if base else 0
            # 단일 노드 1단계 확장 (큐 없음)
            one = CrawlRequest(
                seeds=[], depth=base_depth + 2, sources=req.sources,
                per_node_limit=req.per_node_limit, tweets_limit=req.tweets_limit,
                max_nodes=10 ** 9,
            )
            # deepen=True: 이미 확장한 노드를 다시 확장하면 이전 깊이 이후로 더 가져옴
            await self._expand_node(req.user_id, base_depth, one, job, set(), None, deepen=True)
            job.log_msg(f"노드 확장 완료: {req.user_id}")
        except Exception as e:  # noqa: BLE001
            job.log_msg(f"확장 오류: {e}")

    async def _ensure_account(self) -> None:
        if not await has_active_account(self.api):
            await self._reactivate(None)
        if not await has_active_account(self.api):
            raise RuntimeError(
                "활성화된 X 계정이 없습니다. 먼저 'python setup_account.py' 를 실행하세요."
            )

    async def _reactivate(self, job: Optional[Job]) -> None:
        """비활성 계정 재활성화 시도 (쿠키 재등록 등)."""
        try:
            await ensure_account_added(self.api)
            if job:
                job.log_msg("계정 재활성화 시도")
        except Exception as e:  # noqa: BLE001
            if job:
                job.log_msg(f"계정 재활성화 실패: {e}")

    async def _sleep_cancellable(self, seconds: float, job: Job) -> None:
        slept = 0.0
        while slept < seconds and not job.cancelled:
            step = min(1.0, seconds - slept)
            await asyncio.sleep(step)
            slept += step

    async def _fetch_retry(self, do_fetch, label: str, job: Job):
        """레이트리밋/오류/계정 비활성 시 재시도. RETRY_MAX=0 이면 무한(중단 시까지)."""
        attempt = 0
        while not job.cancelled:
            # 활성 계정 보장 (없으면 재활성화 시도)
            if not await has_active_account(self.api):
                await self._reactivate(job)
                if not await has_active_account(self.api):
                    attempt += 1
                    if config.RETRY_MAX and attempt >= config.RETRY_MAX:
                        job.log_msg(f"활성 계정 없음(포기): {label}")
                        return None
                    delay = min(config.RETRY_DELAY * (2 ** (attempt - 1)), 60)
                    job.log_msg(f"활성 계정 없음 · {int(delay)}초 후 재시도 {attempt}")
                    await self._sleep_cancellable(delay, job)
                    continue
            try:
                result = await do_fetch()
                # 계정이 도중에 죽어 빈 결과가 난 경우 → 실패로 보고 재시도
                if not result and not await has_active_account(self.api):
                    raise RuntimeError("계정 비활성화로 빈 결과")
                return result
            except Exception as e:  # noqa: BLE001
                attempt += 1
                if config.RETRY_MAX and attempt >= config.RETRY_MAX:
                    job.log_msg(f"재시도 한도 초과(포기): {label} — {e}")
                    return None
                delay = min(config.RETRY_DELAY * (2 ** (attempt - 1)), 60)
                job.log_msg(f"재시도 {attempt} · {int(delay)}초 후: {label} — {e}")
                await self._sleep_cancellable(delay, job)
        return None


class JobManager:
    def __init__(self, crawler: Crawler):
        self.crawler = crawler
        self.jobs: dict[str, Job] = {}

    def create(self, request: CrawlRequest) -> Job:
        request.depth = min(request.depth, config.HARD_MAX_DEPTH)
        request.per_node_limit = min(request.per_node_limit, config.HARD_MAX_PER_NODE)
        request.tweets_limit = min(request.tweets_limit, config.HARD_MAX_TWEETS)
        request.max_nodes = min(request.max_nodes, config.HARD_MAX_NODES)
        if not request.sources:
            request.sources = ["followers", "following"]
        job = Job(request)
        self.jobs[job.id] = job
        job._task = asyncio.create_task(self.crawler.run(job))
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self.jobs.get(job_id)

    def stop(self, job_id: str) -> bool:
        # 크롤뿐 아니라 진행 중인 '노드 확장'도 중단할 수 있도록 상태 무관하게 취소 플래그 설정
        job = self.jobs.get(job_id)
        if job:
            job.cancelled = True
            return True
        return False

    async def expand(self, req: ExpandRequest) -> Optional[Job]:
        job = self.jobs.get(req.job_id)
        if not job:
            return None
        req.per_node_limit = min(req.per_node_limit, config.HARD_MAX_PER_NODE)
        req.tweets_limit = min(req.tweets_limit, config.HARD_MAX_TWEETS)
        await self.crawler.expand(job, req)
        return job
