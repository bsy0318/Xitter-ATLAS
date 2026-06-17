"""X 계정을 twscrape 풀에 추가하고 로그인합니다.

웹 앱을 띄우기 전에 한 번 실행하세요:

    python setup_account.py

쿠키 방식(.env 의 X_COOKIES)을 쓰면 즉시 활성화되고,
ID/PW 방식이면 로그인(때때로 이메일 인증)을 시도합니다.
"""
import asyncio

from twscrape import API

import config
from server.auth import ensure_account_added, has_active_account, login_all


async def main() -> None:
    print(f"계정 DB: {config.ACCOUNTS_DB}")
    api = API(str(config.ACCOUNTS_DB))

    print(f"로그인 계정: {config.login_account_label()}")
    method = await ensure_account_added(api)
    print(f"계정 추가 방식: {method}")

    if method == "password":
        print("로그인 시도 중... (이메일 인증이 필요할 수 있습니다)")
        try:
            await login_all(api)
        except Exception as e:  # noqa: BLE001
            print(f"로그인 중 오류: {e}")

    info = await api.pool.accounts_info()
    print("\n=== 계정 풀 상태 ===")
    for a in info:
        flag = "활성" if a.get("active") else "비활성"
        print(f" - {a.get('username')}: {flag}")

    if await has_active_account(api):
        print("\n✅ 준비 완료! 이제 'python app.py' 로 웹 앱을 실행하세요.")
    else:
        print(
            "\n⚠️  활성 계정이 없습니다.\n"
            "   ID/PW 로그인이 막혔다면 .env 의 X_COOKIES(auth_token, ct0)를 사용해 보세요.\n"
            "   (브라우저에서 x.com 로그인 후 개발자도구 > Application > Cookies 에서 복사)"
        )


if __name__ == "__main__":
    asyncio.run(main())
