"""SQLite 기반 그래프 캐시.

사용자/관계(팔로우·멘션)/조회이력을 저장해 재크롤 시 레이트리밋을 줄입니다.
관계는 rel(follow|mention) 과 weight(언급 횟수 등)를 가집니다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

# 소스 -> (관계종류, 방향)  방향 'in' = neighbor->uid, 'out' = uid->neighbor
SOURCE_SPEC = {
    "followers": ("follow", "in"),
    "following": ("follow", "out"),
    "mentions_out": ("mention", "out"),
    "mentions_in": ("mention", "in"),
}


class GraphStore:
    def __init__(self, db_path: Path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            # 구 스키마(관계 타입 없음) 감지 시 재생성 (캐시는 소모성이므로 안전)
            cols = [r["name"] for r in cur.execute("PRAGMA table_info(edges)").fetchall()]
            if cols and "rel" not in cols:
                cur.executescript("DROP TABLE IF EXISTS edges; DROP TABLE IF EXISTS fetched;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id       TEXT PRIMARY KEY,
                    username TEXT,
                    data     TEXT NOT NULL,
                    updated  REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS edges (
                    source TEXT NOT NULL,
                    target TEXT NOT NULL,
                    rel    TEXT NOT NULL DEFAULT 'follow',
                    weight INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (source, target, rel)
                );
                CREATE TABLE IF NOT EXISTS fetched (
                    user_id     TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    limit_n     INTEGER NOT NULL,
                    ts          REAL NOT NULL,
                    PRIMARY KEY (user_id, source_type)
                );
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source, rel);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target, rel);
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

    def add_rel(self, source: str, target: str, rel: str, weight: int = 1) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO edges(source, target, rel, weight) VALUES(?,?,?,?) "
                "ON CONFLICT(source, target, rel) DO UPDATE SET weight=excluded.weight",
                (source, target, rel, weight),
            )
            self._conn.commit()

    def mark_fetched(self, user_id: str, source_type: str, limit_n: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO fetched(user_id, source_type, limit_n, ts) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id, source_type) DO UPDATE SET limit_n=excluded.limit_n, ts=excluded.ts",
                (user_id, source_type, limit_n, time.time()),
            )
            self._conn.commit()

    # --- 읽기 -----------------------------------------------------------------
    def is_fetched(self, user_id: str, source_type: str, limit_n: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT limit_n FROM fetched WHERE user_id=? AND source_type=?",
                (user_id, source_type),
            ).fetchone()
        return bool(row) and row["limit_n"] >= limit_n

    def get_fetched_limit(self, user_id: str, source_type: str) -> Optional[int]:
        """이전에 이 (user, source) 를 몇 개까지 가져왔는지 (없으면 None)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT limit_n FROM fetched WHERE user_id=? AND source_type=?",
                (user_id, source_type),
            ).fetchone()
        return int(row["limit_n"]) if row else None

    def get_user(self, user_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT data FROM users WHERE id=?", (user_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def get_cached_rel(self, user_id: str, source_type: str) -> list[dict]:
        """캐시된 이웃 목록 반환. 각 항목은 사용자 노드 dict + '_weight'."""
        rel, direction = SOURCE_SPEC[source_type]
        with self._lock:
            if direction == "in":  # neighbor -> uid : edges where target=uid
                rows = self._conn.execute(
                    "SELECT u.data AS data, e.weight AS w FROM edges e JOIN users u ON u.id=e.source "
                    "WHERE e.target=? AND e.rel=?",
                    (user_id, rel),
                ).fetchall()
            else:  # uid -> neighbor : edges where source=uid
                rows = self._conn.execute(
                    "SELECT u.data AS data, e.weight AS w FROM edges e JOIN users u ON u.id=e.target "
                    "WHERE e.source=? AND e.rel=?",
                    (user_id, rel),
                ).fetchall()
        out = []
        for r in rows:
            node = json.loads(r["data"])
            node["_weight"] = r["w"]
            out.append(node)
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()
