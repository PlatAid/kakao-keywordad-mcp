"""Tests for KakaoClient using httpx.MockTransport.

The per-user business token lives on the credentials (built per call from the
tool's business_token argument) — no token provider. Verifies header
construction (Bearer + adAccountId), adAccountId omission for discovery,
401 -> KakaoAuthError, 429 backoff, and missing-token error.
"""

from __future__ import annotations

import httpx
import pytest

from kakao_keywordad_mcp.accounts import KakaoCredentials
from kakao_keywordad_mcp.auth import KakaoAuthError
from kakao_keywordad_mcp.kakao_client import KakaoAPIError, KakaoClient


def _client(business_token="biz-token-1", ad_account_id="98765") -> KakaoClient:
    return KakaoClient(
        KakaoCredentials(business_token=business_token, ad_account_id=ad_account_id)
    )


@pytest.fixture(autouse=True)
def _patch_asyncclient(monkeypatch):
    import kakao_keywordad_mcp.kakao_client as mod

    real = httpx.AsyncClient
    holder: dict = {}

    def factory(*args, **kwargs):
        if "transport" not in kwargs and holder.get("transport") is not None:
            kwargs["transport"] = holder["transport"]
        return real(*args, **kwargs)

    monkeypatch.setattr(mod.httpx, "AsyncClient", factory)
    return holder


async def test_headers_and_json(_patch_asyncclient):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["adacct"] = request.headers.get("adaccountid")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"content": [{"id": 1}]})

    _patch_asyncclient["transport"] = httpx.MockTransport(handler)
    data = await _client().get("/openapi/v1/campaigns", params={"page": 1})

    assert data == {"content": [{"id": 1}]}
    assert seen["auth"] == "Bearer biz-token-1"
    assert seen["adacct"] == "98765"
    assert "page=1" in seen["url"]


async def test_no_adaccount_header_when_id_absent(_patch_asyncclient):
    """Discovery: with no ad_account_id, the adAccountId header is omitted."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["has_adacct"] = "adaccountid" in request.headers
        return httpx.Response(200, json={"content": []})

    _patch_asyncclient["transport"] = httpx.MockTransport(handler)
    await _client(ad_account_id="").get("/openapi/v1/adAccounts/pages")
    assert seen["has_adacct"] is False


async def test_missing_token_raises(_patch_asyncclient):
    _patch_asyncclient["transport"] = httpx.MockTransport(
        lambda r: httpx.Response(200, json={})
    )
    with pytest.raises(KakaoAuthError):
        await _client(business_token="").get("/openapi/v1/campaigns")


async def test_401_raises_auth_error(_patch_asyncclient):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"msg": "invalid token"})

    _patch_asyncclient["transport"] = httpx.MockTransport(handler)
    with pytest.raises(KakaoAuthError) as exc:
        await _client().get("/openapi/v1/campaigns")
    assert "재발급" in str(exc.value)


async def test_429_backoff_then_success(_patch_asyncclient, monkeypatch):
    import kakao_keywordad_mcp.kakao_client as mod

    async def no_sleep(_):
        return None

    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, json={"ok": True})

    _patch_asyncclient["transport"] = httpx.MockTransport(handler)
    data = await _client().get("/openapi/v1/campaigns/report")
    assert data == {"ok": True}
    assert state["n"] == 2


async def test_4xx_raises(_patch_asyncclient):
    _patch_asyncclient["transport"] = httpx.MockTransport(
        lambda r: httpx.Response(400, text="bad request")
    )
    with pytest.raises(KakaoAPIError) as exc:
        await _client().get("/openapi/v1/campaigns")
    assert exc.value.status_code == 400
