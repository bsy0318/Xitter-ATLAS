"""중앙 설정 로더. .env 파일에서 값을 읽어옵니다."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _path(env_key: str, default: str) -> Path:
    p = Path(os.getenv(env_key, default))
    if not p.is_absolute():
        p = BASE_DIR / p
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# --- 로그인 자격증명 -----------------------------------------------------------
X_COOKIES = os.getenv("X_COOKIES", "").strip()
X_USERNAME = os.getenv("X_USERNAME", "").strip()
X_PASSWORD = os.getenv("X_PASSWORD", "").strip()
X_EMAIL = os.getenv("X_EMAIL", "").strip()
X_EMAIL_PASSWORD = os.getenv("X_EMAIL_PASSWORD", "").strip()
X_PROXY = os.getenv("X_PROXY", "").strip() or None

# --- 데이터 경로 ---------------------------------------------------------------
ACCOUNTS_DB = _path("ACCOUNTS_DB", "data/accounts.db")
CACHE_DB = _path("CACHE_DB", "data/cache.db")

# --- 크롤 기본값 / 안전장치 ----------------------------------------------------
DEFAULT_DEPTH = int(os.getenv("DEFAULT_DEPTH", "1"))
DEFAULT_PER_NODE_LIMIT = int(os.getenv("DEFAULT_PER_NODE_LIMIT", "50"))
DEFAULT_TWEETS_LIMIT = int(os.getenv("DEFAULT_TWEETS_LIMIT", "20"))
MAX_NODES = int(os.getenv("MAX_NODES", "600"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.0"))

# 재시도: 레이트리밋/일시 오류/계정 비활성 시 계속 재시도
#  RETRY_MAX = 0 → 무한 재시도 (중단 버튼으로만 멈춤)
RETRY_MAX = int(os.getenv("RETRY_MAX", "0"))
RETRY_DELAY = float(os.getenv("RETRY_DELAY", "5.0"))  # 기본 대기(초), 지수 증가, 최대 60

# 한 번의 크롤 요청에서 허용하는 절대 상한 (UI 입력값도 이 값으로 클램프됨)
HARD_MAX_DEPTH = 4
HARD_MAX_PER_NODE = 200
HARD_MAX_NODES = 5000
HARD_MAX_TWEETS = 300  # 멘션 추출 시 노드당 스캔할 트윗/검색 결과 상한


def login_account_label() -> str:
    """현재 설정된 로그인 식별자(로그용)."""
    if X_COOKIES:
        return f"{X_USERNAME or 'cookie-account'} (cookies)"
    return X_USERNAME or "(미설정)"
