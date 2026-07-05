#!/usr/bin/env python3
"""One-time Kakao Keyword Ads *business token* issuance helper.

The business token is long-lived and has no refresh (see src/.../auth.py), so
you run this once per Kakao account and paste the result into `.env` as
KAKAO_BUSINESS_TOKEN. Two steps:

  1) `url`      — print the business-auth authorization URL. Open it in a
                  browser, log in with the Kakao account that has access to the
                  ad account, agree to the business consent items, and copy the
                  `code` from the redirected URL.
  2) `exchange` — exchange that code for a business token via
                  POST https://kauth.kakao.com/oauth/business/token.

Keys are read from `.env` / environment via config.py (KAKAO_REST_API_KEY,
KAKAO_BUSINESS_CLIENT_SECRET, KAKAO_REDIRECT_URI). `scope` = your app's approved
business-consent item IDs (comma-separated); find them in the Kakao Developers
console under your app's consent-item / business-permission settings.

Usage:
  python scripts/get_business_token.py url --scope <ID[,ID...]> [--resource-ids <ScopeGroup:ResourceId,...>]
  python scripts/get_business_token.py exchange --code <AUTH_CODE>
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlencode

import httpx

# Allow running as a plain script (no install) by adding src/ to the path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kakao_keywordad_mcp.config import load_app_config, load_dotenv  # noqa: E402

AUTHORIZE_URL = "https://kauth.kakao.com/oauth/business/authorize"
TOKEN_URL = "https://kauth.kakao.com/oauth/business/token"


def cmd_url(args: argparse.Namespace) -> None:
    cfg = load_app_config()
    cfg.require_for_issuance()
    params = {
        "client_id": cfg.rest_api_key,
        "redirect_uri": cfg.redirect_uri,
        "response_type": "code",
        "scope": args.scope,
    }
    if args.resource_ids:
        params["resource_ids"] = args.resource_ids
    if args.state:
        params["state"] = args.state
    print("\n아래 URL을 브라우저에서 열고 로그인·동의 후, 리다이렉트된 주소의 code= 값을 복사하세요:\n")
    print(f"{AUTHORIZE_URL}?{urlencode(params)}\n")


def cmd_exchange(args: argparse.Namespace) -> None:
    cfg = load_app_config()
    cfg.require_for_issuance()
    data = {
        "grant_type": "authorization_code",
        "client_id": cfg.rest_api_key,
        "redirect_uri": cfg.redirect_uri,
        "code": args.code,
    }
    if cfg.business_client_secret:
        data["client_secret"] = cfg.business_client_secret
    resp = httpx.post(
        TOKEN_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"},
        timeout=30.0,
    )
    if resp.status_code >= 400:
        print(f"[에러] {resp.status_code}: {resp.text}", file=sys.stderr)
        sys.exit(1)
    payload = resp.json()
    token = payload.get("access_token")
    print("\n=== 비즈니스 토큰 발급 성공 ===")
    print(f"scope: {payload.get('scope')}")
    print("\n.env에 아래 줄을 추가/교체하세요:\n")
    print(f"KAKAO_BUSINESS_TOKEN={token}\n")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Kakao Keyword Ads 비즈니스 토큰 발급 헬퍼")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_url = sub.add_parser("url", help="인가 URL 생성")
    p_url.add_argument(
        "--scope",
        default="keyword_management",
        help="비즈니스 동의항목 ID (쉼표 구분). 기본값 keyword_management(광고계정 운영, "
        "조회·리포트용). 읽기 전용이면 이것만으로 충분.",
    )
    p_url.add_argument("--resource-ids", help="ScopeGroup:ResourceId,... (선택)")
    p_url.add_argument("--state", help="CSRF 방지용 임의 문자열 (선택)")
    p_url.set_defaults(func=cmd_url)

    p_ex = sub.add_parser("exchange", help="code → 비즈니스 토큰 교환")
    p_ex.add_argument("--code", required=True, help="authorize에서 받은 인가 코드")
    p_ex.set_defaults(func=cmd_exchange)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
