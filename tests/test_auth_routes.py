"""Tests for the web login flow (/auth/kakao/login, /auth/kakao/callback)."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

import kakao_keywordad_mcp.server as srv
from kakao_keywordad_mcp.config import AppConfig
from kakao_keywordad_mcp.token_store import InMemorySessionStore


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(srv, "_store", InMemorySessionStore())
    srv._oauth_states.clear()
    monkeypatch.setattr(
        srv,
        "load_app_config",
        lambda: AppConfig(
            rest_api_key="app-key",
            business_client_secret="biz-secret",
            login_client_secret=None,
            redirect_uri="https://svc.example/auth/kakao/callback",
        ),
    )
    monkeypatch.delenv("KAKAO_MCP_ACCESS_TOKEN", raising=False)
    with TestClient(srv.mcp.http_app()) as c:
        yield c


def test_login_redirects_to_kakao(client):
    r = client.get("/auth/kakao/login", follow_redirects=False)
    assert r.status_code in (302, 307)
    loc = r.headers["location"]
    assert loc.startswith("https://kauth.kakao.com/oauth/business/authorize")
    assert "client_id=app-key" in loc
    assert "scope=keyword_management" in loc
    assert "state=" in loc


def test_login_gated_by_key(client, monkeypatch):
    monkeypatch.setenv("KAKAO_MCP_ACCESS_TOKEN", "gate-secret")
    assert client.get("/auth/kakao/login", follow_redirects=False).status_code == 401
    r = client.get("/auth/kakao/login?key=gate-secret", follow_redirects=False)
    assert r.status_code in (302, 307)


def test_callback_rejects_bad_state(client):
    r = client.get("/auth/kakao/callback?code=abc&state=nope")
    assert r.status_code == 400


def test_callback_happy_path_stores_session(client, monkeypatch):
    async def fake_exchange(code, **kw):
        assert code == "the-code"
        return {"access_token": "biz-tok-xyz"}

    async def fake_tokeninfo(tok):
        assert tok == "biz-tok-xyz"
        return {
            "token_user_id": "u-77",
            "biz_agreements": [{"group": "keyword", "ad_account_ids": ["A1", "A2"]}],
        }

    monkeypatch.setattr(srv, "exchange_business_token", fake_exchange)
    monkeypatch.setattr(srv, "fetch_token_info", fake_tokeninfo)

    # Seed a valid state (as /login would have).
    srv._oauth_states.add("st8")
    r = client.get("/auth/kakao/callback?code=the-code&state=st8")
    assert r.status_code == 200
    assert "로그인 완료" in r.text
    assert "u-77" in r.text and "A1" in r.text
    # session now holds the token
    assert srv._sess().business_token == "biz-tok-xyz"
    assert srv._sess().token_user_id == "u-77"
