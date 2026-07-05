"""Live-probe (P1): hit every read endpoint and return a text report of the
ACTUAL response shapes / errors — the raw material for confirming and fixing
endpoint paths, query-param names, response wrapping keys, and report metric
field names.

Shared by scripts/live_verify.py (CLI, token via env) and the gated
`/auth/kakao/verify` route (server-side, uses the login session token so no
token ever leaves the server). Read-only.
"""

from __future__ import annotations

import json
from typing import Any

from .accounts import KakaoCredentials
from .business_auth_api import fetch_token_info, fetch_user_info
from .kakao_client import KakaoClient

API = "/openapi/v1"

_REPORT_LEVELS = [
    ("AD_ACCOUNT", f"{API}/adAccounts/report"),
    ("CAMPAIGN", f"{API}/campaigns/report"),
    ("AD_GROUP", f"{API}/adGroups/report"),
    ("KEYWORD", f"{API}/keywords/report"),
    ("CREATIVE", f"{API}/creatives/report"),
]


def _shape(data: Any) -> str:
    if data is None:
        return "None (empty body)"
    if isinstance(data, list):
        head = data[0] if data else None
        keys = list(head.keys()) if isinstance(head, dict) else type(head).__name__
        return f"list(n={len(data)}) item_keys={keys}"
    if isinstance(data, dict):
        for wk in ("content", "data", "reports", "list"):
            v = data.get(wk)
            if isinstance(v, list):
                head = v[0] if v else None
                keys = (
                    list(head.keys()) if isinstance(head, dict) else type(head).__name__
                )
                return f"dict.{wk}(n={len(v)}) item_keys={keys}"
        return f"dict keys={list(data.keys())}"
    return f"{type(data).__name__}={data!r}"


def _first_id(data: Any) -> str | None:
    if isinstance(data, dict):
        rows = data.get("content") or data.get("data") or []
        if rows and isinstance(rows[0], dict):
            r = rows[0]
            return r.get("id") or r.get("campaignId") or r.get("adGroupId")
    if isinstance(data, list) and data and isinstance(data[0], dict):
        r = data[0]
        return r.get("id") or r.get("campaignId") or r.get("adGroupId")
    return None


async def _probe(out: list[str], client: KakaoClient, label: str, path: str, params=None):
    try:
        data = await client.get(path, params=params)
        out.append(f"[OK ] {label:24} {path}  ->  {_shape(data)}")
        rows = (
            (data.get("content") or data.get("data"))
            if isinstance(data, dict)
            else data
        )
        if isinstance(rows, list) and rows:
            out.append(f"       sample: {json.dumps(rows[0], ensure_ascii=False)[:400]}")
        return data
    except Exception as e:  # noqa: BLE001
        out.append(f"[ERR] {label:24} {path}  ->  {type(e).__name__}: {str(e)[:400]}")
        return None


async def run_probe(business_token: str, ad_account_id: str | None = None) -> list[str]:
    """Probe all read endpoints; return report lines."""
    out: list[str] = ["=== 1) 비즈니스 인증 (kapi.kakao.com) ==="]
    info = await fetch_token_info(business_token)
    out.append(
        f"[OK ] tokeninfo keys={list(info.keys())} "
        f"token_user_id={info.get('token_user_id')} status={info.get('status')}"
    )
    accts: list[str] = []
    for ag in info.get("biz_agreements", []):
        out.append(
            f"       agreement group={ag.get('group')} scope={ag.get('scope')} "
            f"ad_account_ids={ag.get('ad_account_ids')}"
        )
        accts += [a for a in (ag.get("ad_account_ids") or []) if a != "*"]
    try:
        ui = await fetch_user_info(business_token)
        out.append(f"[OK ] userinfo keys={list(ui.keys())}")
    except Exception as e:  # noqa: BLE001
        out.append(f"[ERR] userinfo {type(e).__name__}: {str(e)[:200]}")

    aid = ad_account_id or (accts[0] if accts else None)
    if not aid:
        out.append("⚠ ad_account_id 특정 불가 (tokeninfo에 구체 계정 없음/'*'). ?ad_account_id= 로 지정.")
        return out
    out.append(f"\n대상 ad_account_id = {aid}\n")

    client = KakaoClient(KakaoCredentials(business_token=business_token, ad_account_id=aid))
    disc = KakaoClient(KakaoCredentials(business_token=business_token))

    out.append("=== 2) 광고계정 / 엔티티 (api.keywordad.kakao.com) ===")
    await _probe(out, disc, "list_ad_accounts", f"{API}/adAccounts/pages")
    await _probe(out, client, "get_ad_account", f"{API}/adAccounts/{aid}")
    await _probe(out, client, "get_account_balance", f"{API}/adAccounts/balance")
    campaigns = await _probe(out, client, "list_campaigns", f"{API}/campaigns")
    cid = _first_id(campaigns)
    # bizChannelId (소재 목록에 필요) — 첫 캠페인에서 추출
    bcid = None
    crows = campaigns if isinstance(campaigns, list) else (
        campaigns.get("content") or campaigns.get("data") if isinstance(campaigns, dict) else None
    )
    if crows:
        bcid = crows[0].get("bizChannelId")
    adgroups = await _probe(
        out, client, "list_adgroups", f"{API}/adGroups",
        {"campaignId": cid} if cid else None,
    )
    gid = _first_id(adgroups)
    await _probe(out, client, "list_keywords", f"{API}/keywords",
                 {"adGroupId": gid} if gid else None)
    await _probe(out, client, "list_creatives", f"{API}/creatives/basic",
                 {"bizChannelId": bcid} if bcid else None)

    out.append("=== 3) 리포트 (metricsGroups=BASIC, datePreset=YESTERDAY) ===")
    for lvl, path in _REPORT_LEVELS:
        params = {"metricsGroups": "BASIC", "datePreset": "YESTERDAY"}
        if lvl in ("AD_GROUP", "KEYWORD", "CREATIVE") and cid:
            params["campaignId"] = cid  # 이 레벨들은 campaignId 필수
        await _probe(out, client, f"report:{lvl}", path, params)
    return out
