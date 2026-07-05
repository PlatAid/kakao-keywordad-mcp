"""Tool-level tests: verify each tool hits the right endpoint with the right
params, in the runtime-token model (business_token + ad_account_id as args).

No network, no real token: we replace server._client with a fake client.
"""

from __future__ import annotations

import pytest

import kakao_keywordad_mcp.server as srv


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls: list[tuple[str, dict | None]] = []

    async def get(self, uri, *, params=None):
        self.calls.append((uri, params))
        return self.response


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    """Neutralize the module-global report throttle so tool tests don't incur
    real inter-call sleeps (the throttle keeps state across tests)."""
    async def noop(_key):
        return None

    monkeypatch.setattr(srv._throttle, "acquire", noop)


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    def install(response):
        client = FakeClient(response)
        holder["client"] = client
        # _client(business_token, ad_account_id="") — accept any args.
        monkeypatch.setattr(srv, "_client", lambda *a, **k: client)
        return client

    holder["install"] = install
    return holder


async def test_list_campaigns_extracts_content(fake):
    client = fake["install"]({"content": [{"id": 1}, {"id": 2}]})
    rows = await srv.list_campaigns(business_token="t", ad_account_id="A1")
    assert rows == [{"id": 1}, {"id": 2}]
    assert client.calls[0][0] == "/openapi/v1/campaigns"


async def test_list_adgroups_filters_by_campaign(fake):
    client = fake["install"]({"content": []})
    await srv.list_adgroups(business_token="t", ad_account_id="A1", campaign_id="C1")
    uri, params = client.calls[0]
    assert uri == "/openapi/v1/adGroups"
    assert params == {"campaignId": "C1"}


async def test_list_creatives_filters_by_biz_channel(fake):
    client = fake["install"]({"content": []})
    await srv.list_creatives(business_token="t", ad_account_id="A1", biz_channel_id="BC1")
    uri, params = client.calls[0]
    assert uri == "/openapi/v1/creatives/basic"
    assert params == {"bizChannelId": "BC1"}


async def test_list_creatives_requires_biz_channel(fake):
    fake["install"]({"content": []})
    with pytest.raises(ValueError):
        await srv.list_creatives(business_token="t", ad_account_id="A1")


async def test_list_ad_accounts_discovery(fake):
    client = fake["install"]({"content": [{"id": "A1"}]})
    rows = await srv.list_ad_accounts(business_token="t")
    assert rows == [{"id": "A1"}]
    assert client.calls[0][0] == "/openapi/v1/adAccounts/pages"


async def test_performance_report_routes_by_level(fake):
    client = fake["install"]({"data": [{"imp": 10, "click": 2}]})
    rows = await srv.get_performance_report(
        business_token="t", ad_account_id="A1", level="ad_group",
        campaign_id="C1", date_preset="YESTERDAY",
    )
    uri, params = client.calls[0]
    assert uri == "/openapi/v1/adGroups/report"
    assert params["datePreset"] == "YESTERDAY"
    assert params["metricsGroups"] == "BASIC"   # 복수형 (라이브 확정)
    assert params["campaignId"] == "C1"          # AD_GROUP 레벨 필수
    assert rows[0]["impressions"] == 10 and rows[0]["clicks"] == 2


async def test_performance_report_requires_campaign_for_adgroup(fake):
    fake["install"]({})
    with pytest.raises(ValueError):
        await srv.get_performance_report(
            business_token="t", ad_account_id="A1", level="AD_GROUP", date_preset="TODAY"
        )


async def test_performance_report_rejects_bad_level(fake):
    fake["install"]({})
    with pytest.raises(ValueError):
        await srv.get_performance_report(
            business_token="t", ad_account_id="A1", level="BOGUS"
        )


async def test_report_requires_date(fake):
    fake["install"]({})
    with pytest.raises(ValueError):
        await srv.get_campaign_performance(business_token="t", ad_account_id="A1")


async def test_adgroup_performance_adds_campaign_filter(fake):
    client = fake["install"]({"data": []})
    await srv.get_adgroup_performance(
        business_token="t", ad_account_id="A1", date_preset="TODAY", campaign_id="C9"
    )
    _, params = client.calls[0]
    assert params["campaignId"] == "C9"
    assert params["datePreset"] == "TODAY"
