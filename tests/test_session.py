"""Tests for the login-once session model (P4-1): token store + login/use_account
+ session-based credential resolution (_tok / _acct)."""

from __future__ import annotations

import pytest

import kakao_keywordad_mcp.server as srv
from kakao_keywordad_mcp.auth import KakaoAuthError
from kakao_keywordad_mcp.token_store import InMemorySessionStore, Session


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch):
    """Isolate each test with a fresh in-memory session store."""
    monkeypatch.setattr(srv, "_store", InMemorySessionStore())


# --- token_store ------------------------------------------------------------


def test_store_put_get_clear():
    store = InMemorySessionStore()
    assert store.get("k").business_token is None  # default empty session
    store.put("k", Session(business_token="t", ad_account_id="A1"))
    assert store.get("k").business_token == "t"
    store.clear("k")
    assert store.get("k").business_token is None


def test_session_masked_hides_token():
    m = Session(business_token="secret-abcd", token_user_id="u1", ad_account_id="A1").masked()
    assert m["logged_in"] is True
    assert m["token_tail"] == "…abcd"
    assert "secret" not in str(m)


# --- login / resolution -----------------------------------------------------


async def test_login_stores_and_resolves(monkeypatch):
    async def fake_ti(tok):
        assert tok == "tok-1"
        return {
            "token_user_id": "u1",
            "biz_agreements": [{"group": "keyword", "ad_account_ids": ["A1", "A2"]}],
        }

    monkeypatch.setattr(srv, "fetch_token_info", fake_ti)

    r = await srv.login(business_token="tok-1")
    assert r["logged_in"] is True and r["token_user_id"] == "u1"
    # token now resolves from session without passing it
    assert srv._tok(None) == "tok-1"
    status = await srv.session_status()
    assert status["logged_in"] is True and status["token_user_id"] == "u1"


async def test_use_account_sets_active():
    await srv.use_account(ad_account_id="A9")
    assert srv._acct(None) == "A9"


async def test_explicit_arg_overrides_session(monkeypatch):
    async def fake_ti(tok):
        return {"token_user_id": "u1"}

    monkeypatch.setattr(srv, "fetch_token_info", fake_ti)
    await srv.login(business_token="session-tok")
    await srv.use_account(ad_account_id="A1")
    # explicit values win over session
    assert srv._tok("override-tok") == "override-tok"
    assert srv._acct("A2") == "A2"


async def test_tok_requires_login():
    with pytest.raises(KakaoAuthError):
        srv._tok(None)


async def test_acct_requires_selection():
    with pytest.raises(ValueError):
        srv._acct(None)


async def test_logout_clears(monkeypatch):
    async def fake_ti(tok):
        return {"token_user_id": "u1"}

    monkeypatch.setattr(srv, "fetch_token_info", fake_ti)
    await srv.login(business_token="t")
    await srv.use_account(ad_account_id="A1")
    await srv.logout()
    assert srv._sess().business_token is None
    assert srv._sess().ad_account_id is None
