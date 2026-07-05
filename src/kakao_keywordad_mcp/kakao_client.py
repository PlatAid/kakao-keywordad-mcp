"""Async HTTP client for the Kakao Keyword Ads API.

Handles: Bearer auth from per-call credentials, the required `adAccountId`
header, 429 backoff, JSON decoding, and a clear auth error on 401. One client
instance is bound to one call's credentials.

Base host: https://api.keywordad.kakao.com, endpoint prefix /openapi/v1.

Note on 401: the Kakao business token has no refresh mechanism (see
auth.py), so a 401 is not auto-recoverable — we surface `KakaoAuthError` telling
the operator to re-issue the token, rather than silently retrying.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlencode

import httpx

from .accounts import KakaoCredentials
from .auth import KakaoAuthError

BASE_URL = "https://api.keywordad.kakao.com"

_MAX_RETRIES = 3
_BACKOFF_BASE_SECONDS = 1.0


class KakaoAPIError(RuntimeError):
    """Raised when the Kakao Keyword Ads API returns a non-2xx response."""

    def __init__(self, status_code: int, path: str, body: str) -> None:
        self.status_code = status_code
        self.path = path
        self.body = body
        super().__init__(f"Kakao Keyword Ads API {status_code} on {path}: {body[:500]}")


class KakaoClient:
    def __init__(
        self,
        creds: KakaoCredentials,
        *,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
    ) -> None:
        self._creds = creds
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        # The per-user business token is supplied on the credentials (built from
        # the tool's business_token argument), so no token provider/refresh.
        if not self._creds.business_token:
            raise KakaoAuthError(
                "비즈니스 토큰이 필요합니다. 사용자 로그인으로 발급한 토큰을 "
                "business_token 인자로 전달하세요."
            )
        headers = {
            "Authorization": f"Bearer {self._creds.business_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        # adAccountId is optional: account-discovery endpoints (/adAccounts/pages)
        # need only the token. Include the header only when we have an account id.
        if self._creds.ad_account_id:
            headers["adAccountId"] = str(self._creds.ad_account_id)
        return headers

    async def request(
        self,
        method: str,
        uri: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """Authenticated request. `uri` is the path (e.g. '/openapi/v1/campaigns');
        `params` become the query string."""
        clean_params = (
            {k: v for k, v in params.items() if v is not None} if params else None
        )
        query = f"?{urlencode(clean_params, doseq=True)}" if clean_params else ""
        url = f"{self._base_url}{uri}{query}"

        last_exc: Exception | None = None
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for attempt in range(_MAX_RETRIES):
                headers = self._headers()
                resp = await client.request(
                    method.upper(), url, headers=headers, json=json
                )
                if resp.status_code == 401:
                    # Business token rejected — not auto-recoverable (no refresh).
                    raise KakaoAuthError(
                        f"401 on {uri}: 비즈니스 토큰이 만료/무효입니다. "
                        "scripts/get_business_token.py로 재발급하세요. "
                        f"응답: {resp.text[:300]}"
                    )
                if resp.status_code == 429:
                    wait = _BACKOFF_BASE_SECONDS * (2**attempt)
                    last_exc = KakaoAPIError(429, uri, resp.text)
                    await asyncio.sleep(wait)
                    continue
                if resp.status_code >= 400:
                    raise KakaoAPIError(resp.status_code, uri, resp.text)
                if not resp.content:
                    return None
                return resp.json()
        assert last_exc is not None
        raise last_exc

    async def get(self, uri: str, *, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", uri, params=params)

    async def post(
        self, uri: str, *, params: dict[str, Any] | None = None, json: Any = None
    ) -> Any:
        return await self.request("POST", uri, params=params, json=json)
