"""FastAPI 진입점 — REST API + 정적 프론트엔드 서빙.

실행:  python app.py   (또는)  uvicorn app:app --reload
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from twscrape import API

import config
from server.auth import ensure_account_added, has_active_account
from server.crawler import Crawler, JobManager
from server.db import GraphStore
from server.schemas import CrawlRequest, ExpandRequest

WEB_DIR = Path(__file__).resolve().parent / "web"

state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    api = API(str(config.ACCOUNTS_DB))
    # 쿠키 방식이면 즉시 활성화 가능하므로 시작 시 추가 시도
    if config.X_COOKIES:
        try:
            await ensure_account_added(api)
        except Exception as e:  # noqa: BLE001
            print(f"[startup] 쿠키 계정 추가 실패: {e}")
    store = GraphStore(config.CACHE_DB)
    crawler = Crawler(api, store)
    state["api"] = api
    state["store"] = store
    state["manager"] = JobManager(crawler)
    active = await has_active_account(api)
    print(f"[startup] 로그인 계정: {config.login_account_label()} / 활성: {active}")
    if not active:
        print("[startup] ⚠️  활성 계정 없음 — 'python setup_account.py' 를 먼저 실행하세요.")
    yield
    store.close()


app = FastAPI(title="Xitter ATLAS", lifespan=lifespan)


@app.middleware("http")
async def no_cache(request, call_next):
    """프론트 자산은 항상 최신을 받도록 캐시를 비활성화 (개발 중 자산 불일치 방지)."""
    resp = await call_next(request)
    if not request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


def manager() -> JobManager:
    return state["manager"]


@app.get("/api/auth/status")
async def auth_status():
    active = await has_active_account(state["api"])
    return {"active": active, "account": config.login_account_label()}


@app.post("/api/crawl")
async def start_crawl(req: CrawlRequest):
    seeds = [s for s in (x.strip() for x in req.seeds) if s]
    if not seeds:
        raise HTTPException(400, "시드 사용자를 한 명 이상 입력하세요.")
    req.seeds = seeds
    job = manager().create(req)
    return {"job_id": job.id}


@app.get("/api/crawl/{job_id}")
async def crawl_status(job_id: str):
    job = manager().get(job_id)
    if not job:
        raise HTTPException(404, "작업을 찾을 수 없습니다.")
    return job.status_dict()


@app.get("/api/graph/{job_id}")
async def graph(job_id: str):
    job = manager().get(job_id)
    if not job:
        raise HTTPException(404, "작업을 찾을 수 없습니다.")
    return job.graph_dict()


@app.post("/api/crawl/{job_id}/stop")
async def stop_crawl(job_id: str):
    ok = manager().stop(job_id)
    return {"stopped": ok}


@app.post("/api/expand")
async def expand(req: ExpandRequest):
    job = await manager().expand(req)
    if not job:
        raise HTTPException(404, "작업을 찾을 수 없습니다.")
    return job.graph_dict()


# 정적 프론트엔드 (API 라우트 이후에 마운트해야 우선순위가 보장됨)
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="static")


if __name__ == "__main__":
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
