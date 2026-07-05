"""Business-auth identity APIs (host `kapi.kakao.com`).

These are distinct from the ads API host (`api.keywordad.kakao.com`) and from the
token issuance host (`kauth.kakao.com`). They need only the Bearer business
token (no adAccountId), and are the entry point of the per-user flow:

  * tokeninfo — who the token belongs to (`token_user_id`) and which ad accounts
    it can reach (`biz_agreements[].ad_account_ids`, `*` = all the user owns).
  * userinfo  — the user's business-auth member id + email.

The user calls these first (token only), discovers their ad_account_id(s), then
passes a chosen one to the account-scoped tools.
"""

from __future__ import annotations

from typing import Any

import httpx

from .auth import KakaoAuthError

BUSINESS_API_BASE = "https://kapi.kakao.com"
BUSINESS_AUTHORIZE_URL = "https://kauth.kakao.com/oauth/business/authorize"
BUSINESS_TOKEN_URL = "https://kauth.kakao.com/oauth/business/token"


async def exchange_business_token(
    code: str,
    *,
    rest_api_key: str,
    redirect_uri: str,
    client_secret: str | None = None,
) -> dict[str, Any]:
    """Exchange a business authorization `code` for a business token
    (POST /oauth/business/token). Used by the web login callback."""
    data = {
        "grant_type": "authorization_code",
        "client_id": rest_api_key,
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        data["client_secret"] = client_secret
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            BUSINESS_TOKEN_URL,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"},
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"비즈니스 토큰 교환 실패 {resp.status_code}: {resp.text[:300]}"
            )
        return resp.json()


async def _get(path: str, business_token: str) -> Any:
    if not business_token:
        raise KakaoAuthError(
            "비즈니스 토큰이 필요합니다. 사용자 로그인으로 발급한 토큰을 "
            "business_token 인자로 전달하세요."
        )
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{BUSINESS_API_BASE}{path}",
            headers={"Authorization": f"Bearer {business_token}"},
        )
        if resp.status_code == 401:
            raise KakaoAuthError(
                f"401 on {path}: 비즈니스 토큰이 만료/무효입니다. 재로그인·재발급하세요. "
                f"응답: {resp.text[:300]}"
            )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Kakao business-auth API {resp.status_code} on {path}: {resp.text[:300]}"
            )
        return resp.json()


async def fetch_token_info(business_token: str) -> dict[str, Any]:
    """GET /v1/business/tokeninfo — token_user_id, biz_agreements[].ad_account_ids, status."""
    return await _get("/v1/business/tokeninfo", business_token)


async def fetch_user_info(business_token: str) -> dict[str, Any]:
    """GET /v1/business/userinfo — token_user_id, email, email_verified."""
    return await _get("/v1/business/userinfo", business_token)
