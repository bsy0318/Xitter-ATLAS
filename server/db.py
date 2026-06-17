"""SQLite 기반 그래프 캐시.

같은 노드를 반복 크롤하지 않도록 사용자/엣지/조회이력을 저장합니다.
단일 계정 환경에서 레이트리밋 부담을 크게 줄여줍니다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional


class GraphStore:
    def __init__(self, db_path: Path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id        TEXT PRIMARY KEY,
                    username  TEXT,
                    data      TEXT NOT NULL,
                    updated   REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS edges (
                    source TEXT NOT NULL,
                    target TEXT NOT NULL,
                    PRIMARY KEY (source, target)
                );
                CREATE TABLE IF NOT EXISTS fetched (
                    user_id   TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    limit_n   INTEGER NOT NULL,
                    ts        REAL NOT NULL,
                    PRIMARY KEY (user_id, direction)
                );
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target);
                """
            )
            self._conn.commit()

    # --- 쓰기 -----------------------------------------------------------------
    def upsert_user(self, node: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO users(id, username, data, updated) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET username=excluded.username, "
                "data=excluded.data, updated=excluded.updated",
                (node["id"], node.get("username"), json.dumps(node, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def add_edge(self, source: str, target: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO edges(source, target) VALUES(?, ?)", (source, target)
            )
            self._conn.commit()

    def mark_fetched(self, user_id: str, direction: str, limit_n: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO fetched(user_id, direction, limit_n, ts) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id, direction) DO UPDATE SET limit_n=excluded.limit_n, ts=excluded.ts",
                (user_id, direction, limit_n, time.time()),
            )
            self._conn.commit()

    # --- 읽기 -----------------------------------------------------------------
    def is_fetched(self, user_id: str, direction: str, limit_n: int) -> bool:
        """이전에 같은 방향으로 limit_n 이상 가져온 적이 있으면 True."""
        with self._lock:
            row = self._conn.execute(
                "SELECT limit_n FROM fetched WHERE user_id=? AND direction=?",
                (user_id, direction),
            ).fetchone()
        return bool(row) and row["limit_n"] >= limit_n

    def get_user(self, user_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM users WHERE id=?", (user_id,)
            ).fetchone()
        return json.loads(row["data"]) if row else None

    def get_cached_neighbors(self, user_id: str, direction: str) -> list[dict]:
        """캐시된 이웃 사용자 목록 반환.

        followers: target=user_id 인 엣지의 source 들 (= user_id 를 팔로우하는 사람)
        following: source=user_id 인 엣지의 target 들 (= user_id 가 팔로우하는 사람)
        """
        with self._lock:
            if direction == "followers":
                rows = self._conn.execute(
                    "SELECT u.data FROM edges e JOIN users u ON u.id = e.source "
                    "WHERE e.target=?",
                    (user_id,),
                ).fetchall()
            else:  # following
                rows = self._conn.execute(
                    "SELECT u.data FROM edges e JOIN users u ON u.id = e.target "
                    "WHERE e.source=?",
                    (user_id,),
                ).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
