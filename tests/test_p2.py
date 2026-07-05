"""P2 tests: rate-limit throttle, date-range chunking, and report wiring."""

from __future__ import annotations

import pytest

import kakao_keywordad_mcp.server as srv
from kakao_keywordad_mcp.daterange import chunk_date_range
from kakao_keywordad_mcp.throttle import Throttle


# --- Throttle ---------------------------------------------------------------


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


async def test_throttle_spaces_same_key():
    clock = FakeClock()
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        clock.t += s  # simulate time passing during sleep

    tr = Throttle({"k": 5.0}, now=clock, sleep=sleep)
    await tr.acquire("k")  # first call: no wait
    await tr.acquire("k")  # immediate second: must wait ~5s
    assert slept == [5.0]


async def test_throttle_no_wait_after_interval():
    clock = FakeClock()
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        clock.t += s

    tr = Throttle({"k": 5.0}, now=clock, sleep=sleep)
    await tr.acquire("k")
    clock.t += 6.0  # enough time elapses
    await tr.acquire("k")
    assert slept == []  # no throttling needed


async def test_throttle_zero_interval_and_unknown_key():
    tr = Throttle({"k": 0.0})
    await tr.acquire("k")  # interval 0 -> no-op
    await tr.acquire("unknown")  # unknown key -> no-op


async def test_throttle_keys_independent():
    clock = FakeClock()
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        clock.t += s

    tr = Throttle({"a": 5.0, "b": 1.0}, now=clock, sleep=sleep)
    await tr.acquire("a")
    await tr.acquire("b")  # different key, no wait
    assert slept == []


# --- Date chunking ----------------------------------------------------------


def test_chunk_none_returns_single():
    assert chunk_date_range("20260101", "20260601", None) == [("20260101", "20260601")]


def test_chunk_splits_by_max_days():
    out = chunk_date_range("20260101", "20260110", 4)
    assert out == [
        ("20260101", "20260104"),
        ("20260105", "20260108"),
        ("20260109", "20260110"),
    ]


def test_chunk_exact_and_single_day():
    assert chunk_date_range("20260101", "20260101", 7) == [("20260101", "20260101")]
    assert chunk_date_range("20260101", "20260107", 7) == [("20260101", "20260107")]


def test_chunk_rejects_reversed():
    with pytest.raises(ValueError):
        chunk_date_range("20260110", "20260101", 5)


# --- Report wiring (chunking + throttle in _report) -------------------------


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls: list[tuple[str, dict | None]] = []

    async def get(self, uri, *, params=None):
        self.calls.append((uri, params))
        return self.response


async def test_report_chunks_long_range(monkeypatch):
    client = FakeClient({"data": [{"imp": 1}]})
    monkeypatch.setattr(srv, "_client", lambda *a, **k: client)

    async def no_throttle(_key):
        return None

    monkeypatch.setattr(srv._throttle, "acquire", no_throttle)
    monkeypatch.setattr(srv, "_REPORT_MAX_DAYS", 4)

    rows = await srv.get_campaign_performance(
        business_token="t", ad_account_id="A1", start="20260101", end="20260110"
    )
    # 10 days / 4 -> 3 windows -> 3 calls, each returning 1 row
    assert len(client.calls) == 3
    assert all("_chunk" in r for r in rows)
    assert client.calls[0][1]["start"] == "20260101"
    assert client.calls[0][1]["end"] == "20260104"


async def test_report_single_when_no_max(monkeypatch):
    client = FakeClient({"data": [{"imp": 1}]})
    monkeypatch.setattr(srv, "_client", lambda *a, **k: client)
    monkeypatch.setattr(srv, "_REPORT_MAX_DAYS", None)

    rows = await srv.get_campaign_performance(
        business_token="t", ad_account_id="A1", start="20260101", end="20260601"
    )
    assert len(client.calls) == 1
    assert "_chunk" not in rows[0]
