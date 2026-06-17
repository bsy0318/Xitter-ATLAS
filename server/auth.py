"""계정 풀 구성 헬퍼 — setup_account.py 와 앱 시작 시 공용으로 사용."""
from __future__ import annotations

import config
from twscrape import API


async def ensure_account_added(api: API) -> str:
    """.env 설정에 따라 계정을 풀에 추가(또는 갱신). 추가 방식 문자열 반환."""
    if config.X_COOKIES:
        label = config.X_USERNAME or "cookie_account"
        await api.pool.add_account_cookies(label, config.X_COOKIES)
        return "cookies"

    if not (config.X_USERNAME and config.X_PASSWORD):
        raise RuntimeError(
            ".env 에 X_COOKIES 또는 X_USERNAME/X_PASSWORD 를 설정해야 합니다."
        )

    await api.pool.add_account(
        config.X_USERNAME,
        config.X_PASSWORD,
        config.X_EMAIL or config.X_USERNAME,
        config.X_EMAIL_PASSWORD or "",
        proxy=config.X_PROXY,
    )
    return "password"


async def has_active_account(api: API) -> bool:
    try:
        accounts = await api.pool.accounts_info()
    except Exception:  # noqa: BLE001
        return False
    return any(a.get("active") for a in accounts)


async def login_all(api: API) -> None:
    """비활성 계정 로그인 시도."""
    await api.pool.login_all()
