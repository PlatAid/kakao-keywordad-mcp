"""Tests for the business-auth identity API (kapi.kakao.com/v1/business/*)."""

from __future__ import annotations

import httpx
import pytest

from kakao_keywordad_mcp.auth import KakaoAuthError
import kakao_keywordad_mcp.business_auth_api as ba


@pytest.fixture(autouse=True)
def _patch_asyncclient(monkeypatch):
    real = httpx.AsyncClient
    holder: dict = {}

    def factory(*args, **kwargs):
        if "transport" not in kwargs and holder.get("transport") is not None:
            kwargs["transport"] = holder["transport"]
        return real(*args, **kwargs)

    monkeypatch.setattr(ba.httpx, "AsyncClient", factory)
    return holder


async def test_fetch_token_info(_patch_asyncclient):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "token_user_id": "u-123",
                "biz_agreements": [
                    {"group": "moment", "scope": ["moment_management"], "ad_account_ids": ["*"]}
                ],
                "status": "ACTIVE",
            },
        )

    _patch_asyncclient["transport"] = httpx.MockTransport(handler)
    info = await ba.fetch_token_info("biz-tok")

    assert seen["url"] == "https://kapi.kakao.com/v1/business/tokeninfo"
    assert seen["auth"] == "Bearer biz-tok"
    assert info["token_user_id"] == "u-123"
    assert info["biz_agreements"][0]["ad_account_ids"] == ["*"]


async def test_fetch_user_info(_patch_asyncclient):
    _patch_asyncclient["transport"] = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"token_user_id": "u-1", "email": "a@b.com"})
    )
    info = await ba.fetch_user_info("biz-tok")
    assert info["email"] == "a@b.com"


async def test_missing_token_raises():
    with pytest.raises(KakaoAuthError):
        await ba.fetch_token_info("")


async def test_401_raises_auth_error(_patch_asyncclient):
    _patch_asyncclient["transport"] = httpx.MockTransport(
        lambda r: httpx.Response(401, text="expired")
    )
    with pytest.raises(KakaoAuthError):
        await ba.fetch_token_info("biz-tok")
