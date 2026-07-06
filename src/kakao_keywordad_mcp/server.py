"""FastMCP server for Kakao Keyword Ads (search ads) — read-only.

Sibling of the Kakao Moment MCP: identical business-token auth, different
host/hierarchy. Search ads add a **keyword** layer (with a quality index).

Auth model (P4 — "login once, reuse"): the business token is per-user. A user
calls `login(business_token)` once (token obtained via the business-auth OAuth
flow / scripts/get_business_token.py); the server validates it (tokeninfo) and
**stores it in a server-side session**. `use_account(ad_account_id)` picks the
active ad account. Thereafter data tools need no credential arguments — they
resolve the token/account from the session (both remain optional per-call
overrides). Nothing is stored in .env.

Host map: ads API `api.keywordad.kakao.com/openapi/v1`; identity/introspection
`kapi.kakao.com/v1/business/*` (see business_auth_api.py).
"""

from __future__ import annotations

import logging
import os
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .accounts import KakaoCredentials
from .auth import KakaoAuthError
from .business_auth_api import (
    BUSINESS_AUTHORIZE_URL,
    exchange_business_token,
    fetch_token_info,
    fetch_user_info,
)
from .config import load_app_config, load_dotenv
from .daterange import chunk_date_range
from .kakao_client import KakaoClient
from .normalize import METRIC_GLOSSARY, annotate_report_row
from .throttle import Throttle
from .token_store import Session, build_session_store_from_env

load_dotenv()

API_PREFIX = "/openapi/v1"
SCOPE = "keyword_management"  # Kakao business scope for keyword (search) ads


def _build_oauth_storage():
    """Persistent OAuth-state store (client registrations, authorized tokens).

    In-memory/file storage is wiped on every Cloud Run redeploy, which forces a
    re-login and mints a **new** Kakao business token each time — that piles up
    toward Kakao's per-user issuance cap (KOE236). Backing the state with
    Firestore lets redeploys **reuse** the existing token instead of re-minting.

    Enabled when GCP_PROJECT_ID is set; returns None (→ default file storage)
    otherwise, so local runs need no GCP. Same pattern as the Naver / Moment MCPs.
    """
    project = os.environ.get("GCP_PROJECT_ID")
    if not project:
        return None
    try:
        from key_value.aio.stores.firestore import (
            FirestoreStore,
            FirestoreV1CollectionSanitizationStrategy,
            FirestoreV1KeySanitizationStrategy,
        )

        return FirestoreStore(
            project=project,
            database=os.environ.get("KAKAO_OAUTH_FIRESTORE_DATABASE") or None,
            default_collection=os.environ.get(
                "KAKAO_OAUTH_FIRESTORE_COLLECTION", "oauth_state"
            ),
            key_sanitization_strategy=FirestoreV1KeySanitizationStrategy(),
            collection_sanitization_strategy=FirestoreV1CollectionSanitizationStrategy(),
        )
    except Exception as e:  # noqa: BLE001
        logging.warning("Firestore OAuth store unavailable (%s); using file storage", e)
        return None


def _build_auth():
    """Endpoint access gate for the hosted server.

    KAKAO_AUTH_MODE=oauth → **Kakao login-on-connect** (like Google/Naver MCPs):
      the MCP server is an OAuth-protected resource whose IdP is Kakao business-
      auth, so connecting a client triggers the Kakao login and every request
      carries the Kakao business token (see kakao_oauth.py). Needs PUBLIC_BASE_URL
      and the app creds (config.py). This is the recommended hosted mode.

    Otherwise the legacy gates below apply (Google Workspace OAuth / static
    bearer / none), with the /auth/kakao/* session-login routes still available.

    Priority:
      1. Google Workspace OAuth — multi-user, per-user identity (set the
         KAKAO_MCP_OAUTH_* env vars). Preferred when several people use it.
      2. Shared bearer token — a single secret gate (set KAKAO_MCP_ACCESS_TOKEN).
         Google not required; the client must send `Authorization: Bearer <secret>`.
         Good for single-user / small trusted use. This is what protects a public
         Cloud Run URL so a random caller can't reuse a logged-in Kakao session.
      3. None — no gate (local stdio / private endpoints only).

    NB: this gates *who reaches the server* (endpoint access), separate from the
    Kakao *business token* which authorizes *what ad data* (via the login tool).
    """
    if os.environ.get("KAKAO_AUTH_MODE", "").lower() == "oauth":
        base = os.environ.get("PUBLIC_BASE_URL")
        cfg = load_app_config()
        if base and cfg.rest_api_key:
            from .kakao_oauth import KakaoBusinessProvider

            return KakaoBusinessProvider(
                client_id=cfg.rest_api_key,
                client_secret=cfg.business_client_secret,
                base_url=base,
                scope=SCOPE,
                resource_ids=os.environ.get("KAKAO_RESOURCE_IDS"),  # e.g. "keyword:*" = 전체 계정
                jwt_signing_key=os.environ.get("KAKAO_MCP_OAUTH_JWT_KEY"),
                client_storage=_build_oauth_storage(),
            )

    cid = os.environ.get("KAKAO_MCP_OAUTH_CLIENT_ID")
    secret = os.environ.get("KAKAO_MCP_OAUTH_CLIENT_SECRET")
    base_url = os.environ.get("PUBLIC_BASE_URL")
    if cid and secret and base_url:
        from fastmcp.server.auth.providers.google import GoogleProvider

        extra = {}
        domain = os.environ.get("KAKAO_MCP_OAUTH_HD")
        if domain:
            extra["hd"] = domain
        kwargs: dict[str, Any] = dict(
            client_id=cid,
            client_secret=secret,
            base_url=base_url,
            required_scopes=["openid", "email", "profile"],
            extra_authorize_params=extra or None,
        )
        jwt_key = os.environ.get("KAKAO_MCP_OAUTH_JWT_KEY")
        if jwt_key:
            kwargs["jwt_signing_key"] = jwt_key
        return GoogleProvider(**kwargs)

    # Static bearer gate on /mcp — OFF by default. Most remote MCP clients
    # (claude.ai) negotiate auth via OAuth and can't use a manually-set static
    # token, so gating /mcp with a verifier makes them fail to connect. Enable
    # only for header-capable clients (Claude Code/Cursor) via KAKAO_MCP_GATE_MCP=1.
    # NB: KAKAO_MCP_ACCESS_TOKEN is still used to gate the /auth/kakao/* routes
    # (via ?key=), independent of this.
    access = os.environ.get("KAKAO_MCP_ACCESS_TOKEN")
    gate_on = os.environ.get("KAKAO_MCP_GATE_MCP", "").lower() in ("1", "true", "yes")
    if access and gate_on:
        import secrets as _secrets

        from fastmcp.server.auth.providers.debug import DebugTokenVerifier

        return DebugTokenVerifier(
            validate=lambda t: bool(t) and _secrets.compare_digest(t, access),
            client_id="kakao-keywordad-mcp",
        )

    return None


mcp: FastMCP = FastMCP(
    name="kakao-keywordad",
    instructions=(
        "카카오 키워드광고(검색광고) 데이터 조회·분석용 MCP. 사용 순서: (1) login(business_token)으로 "
        "로그인(서버가 토큰 저장) → (2) get_token_info로 접근 가능 광고계정 확인 → (3) "
        "use_account(ad_account_id)로 대상 계정 지정 → (4) 캠페인/키워드/리포트 조회(인자 없이). "
        "business_token·ad_account_id는 세션에 저장되며, 필요하면 각 툴에 직접 넘겨 override 가능. "
        "계층: 광고계정→캠페인→광고그룹→키워드/소재. 키워드 품질지수는 get_keyword_quality. metric-glossary 참고."
    ),
    auth=_build_auth(),
)

logger = logging.getLogger(__name__)

# Session store (login-once token/account). stdio = one default session; the
# hosted HTTP server will key sessions by the authenticated user (P4-2).
_store = build_session_store_from_env()
_SESSION_KEY = "default"


def _sess() -> Session:
    return _store.get(_SESSION_KEY)


def _oauth_ctx():
    """The current request's OAuth AccessToken (KAKAO_AUTH_MODE=oauth), or None."""
    try:
        from fastmcp.server.dependencies import get_access_token

        return get_access_token()
    except Exception:  # noqa: BLE001
        return None


def _tok(business_token: str | None) -> str:
    """Resolve the business token: explicit arg → OAuth request token → login
    session. Supports both the OAuth login-on-connect mode and session mode."""
    if business_token:
        return business_token
    ctx = _oauth_ctx()
    if ctx is not None and getattr(ctx, "token", None):
        return ctx.token
    if _sess().business_token:
        return _sess().business_token
    raise KakaoAuthError(
        "인증되어 있지 않습니다. (OAuth 모드) 클라이언트에서 카카오 로그인하거나, "
        "(세션 모드) login(business_token) 후 사용하세요."
    )


def _acct(ad_account_id: str | None) -> str:
    """Resolve the target ad account: explicit arg → session → (OAuth) the token's
    sole concrete accessible account → error."""
    if ad_account_id:
        return ad_account_id
    if _sess().ad_account_id:
        return _sess().ad_account_id
    ctx = _oauth_ctx()
    if ctx is not None:
        # "*" is a wildcard ("all accounts"), not a concrete selectable account —
        # never auto-send it as adAccountId. Only auto-pick a sole concrete id.
        ids = [
            str(a)
            for a in ((getattr(ctx, "claims", None) or {}).get("ad_account_ids") or [])
            if a != "*"
        ]
        if len(ids) == 1:
            return ids[0]
    raise ValueError(
        "대상 광고계정이 없습니다. use_account(ad_account_id)로 지정하거나 "
        "ad_account_id 인자를 전달하세요. (get_token_info로 접근 가능 계정 확인)"
    )


def _client(business_token: str | None, ad_account_id: str | None = None) -> KakaoClient:
    return KakaoClient(
        KakaoCredentials(
            business_token=_tok(business_token),
            ad_account_id=(ad_account_id or _sess().ad_account_id or ""),
        )
    )


_READ_ONLY = {"readOnlyHint": True}
_DEFAULT_METRICS_GROUP = "BASIC"

_BT = Field(description="비즈니스 토큰 (미지정 시 login 세션 사용). override용")
_ADID = Field(description="대상 광고계정 ID (미지정 시 use_account 세션 사용)")


def _date_params(
    start: str | None, end: str | None, date_preset: str | None
) -> dict[str, Any]:
    if not (start or date_preset):
        raise ValueError(
            "기간(start/end, yyyyMMdd) 또는 date_preset 중 하나는 필요합니다."
        )
    if date_preset:
        return {"datePreset": date_preset}
    params: dict[str, Any] = {"start": start}
    if end:
        params["end"] = end
    return params


def _rows(data: Any) -> list[dict[str, Any]]:
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("content", "data", "reports", "list"):
            val = data.get(key)
            if isinstance(val, list):
                return val
        return [data]
    return []


_REPORT_ENDPOINT = {
    "AD_ACCOUNT": "/adAccounts/report",
    "CAMPAIGN": "/campaigns/report",
    "AD_GROUP": "/adGroups/report",
    "KEYWORD": "/keywords/report",
    "CREATIVE": "/creatives/report",
}

# P2 — rate-limit throttle (keyed by endpoint path).
_throttle = Throttle(
    {
        "/adAccounts/report": 5.0,
        "/campaigns/report": 5.0,
        "/creatives/report": 5.0,
        "/adGroups/report": 1.0,
        "/keywords/report": 1.0,
    }
)

# P2 — optional date chunking; off by default (verify max span live).
_REPORT_MAX_DAYS = int(os.environ.get("KAKAO_REPORT_MAX_DAYS", "0")) or None


async def _report(
    business_token: str | None,
    ad_account_id: str | None,
    endpoint: str,
    *,
    start: str | None,
    end: str | None,
    date_preset: str | None,
    metrics_group: str,
    dimension: str | None = None,
    time_unit: str | None = None,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Shared synchronous report call, rate-limited; long ranges chunked when
    KAKAO_REPORT_MAX_DAYS set (rows tagged with `_chunk`).

    Kakao 키워드광고 report 스펙(라이브 확정): 파라미터명은 `metricsGroups`(복수).
    광고그룹/키워드/소재 리포트는 `campaignId` 필수(호출 툴에서 extra로 전달)."""
    base: dict[str, Any] = {"metricsGroups": metrics_group}
    if dimension:
        base["dimension"] = dimension
    if time_unit:
        base["timeUnit"] = time_unit
    if extra:
        base.update(extra)

    if start and _REPORT_MAX_DAYS:
        windows = chunk_date_range(start, end or start, _REPORT_MAX_DAYS)
    else:
        windows = [None]

    client = _client(business_token, ad_account_id)
    rows: list[dict[str, Any]] = []
    for window in windows:
        await _throttle.acquire(endpoint)
        params = dict(base)
        if window is None:
            params.update(_date_params(start, end, date_preset))
        else:
            params["start"], params["end"] = window
        data = await client.get(f"{API_PREFIX}{endpoint}", params=params)
        chunk_rows = [annotate_report_row(r) for r in _rows(data)]
        if window is not None and len(windows) > 1:
            for r in chunk_rows:
                r.setdefault("_chunk", {"start": window[0], "end": window[1]})
        rows.extend(chunk_rows)
    return rows


# ==========================================================================
# Resources
# ==========================================================================


@mcp.resource("kakao://metric-glossary")
def metric_glossary() -> dict[str, Any]:
    """지표 필드명 → (별칭, 설명) 사전. ⚠️ 필드명은 라이브 응답으로 검증 후 확정 예정."""
    return {
        raw: {"alias": alias, "description": desc}
        for raw, (alias, desc) in METRIC_GLOSSARY.items()
    }


@mcp.resource("kakao://report-dimensions")
def report_dimensions() -> dict[str, Any]:
    """리포트 집계 레벨/지표그룹 참고표."""
    return {
        "levels": list(_REPORT_ENDPOINT),
        "metrics_groups": ["BASIC", "ADDITION", "PIXEL_SDK_CONVERSION"],
        "note": "검색광고 dimension/필드명은 라이브 응답으로 검증 후 확정. metric-glossary 참고.",
    }


# ==========================================================================
# Session: login / account selection
# ==========================================================================


@mcp.tool
async def login(
    business_token: Annotated[str, Field(description="발급받은 비즈니스 토큰")],
) -> dict[str, Any]:
    """비즈니스 토큰으로 로그인한다. 토큰을 tokeninfo로 검증하고 서버 세션에 저장 →
    이후 툴은 토큰 인자 없이 호출 가능. 반환에 token_user_id와 접근 가능 계정(tokeninfo)."""
    info = await fetch_token_info(business_token)
    s = _sess()
    s.business_token = business_token
    s.token_user_id = info.get("token_user_id")
    _store.put(_SESSION_KEY, s)
    return {"logged_in": True, "token_user_id": s.token_user_id, "tokeninfo": info}


@mcp.tool
async def use_account(
    ad_account_id: Annotated[str, Field(description="이후 조회에 사용할 광고계정 ID")],
) -> dict[str, Any]:
    """이후 조회의 기본 대상 광고계정을 세션에 설정한다."""
    s = _sess()
    s.ad_account_id = ad_account_id
    _store.put(_SESSION_KEY, s)
    return s.masked()


@mcp.tool
async def logout() -> dict[str, Any]:
    """세션의 로그인/계정 정보를 지운다."""
    _store.clear(_SESSION_KEY)
    return {"logged_out": True}


@mcp.tool(annotations=_READ_ONLY)
async def session_status() -> dict[str, Any]:
    """현재 인증 상태(로그인 여부·token_user_id·선택된 계정). 토큰 값은 노출하지 않음.

    OAuth 로그인-온-커넥트 모드면 요청의 OAuth 토큰 컨텍스트를 보고(=실제 인증 경로),
    아니면 세션 저장소(login 툴/웹 로그인)를 본다."""
    ctx = _oauth_ctx()
    if ctx is not None and getattr(ctx, "token", None):
        claims = getattr(ctx, "claims", None) or {}
        tok = ctx.token
        ids = [str(a) for a in (claims.get("ad_account_ids") or [])]
        concrete = [i for i in ids if i != "*"]
        sel = _sess().ad_account_id or (concrete[0] if len(concrete) == 1 else None)
        return {
            "logged_in": True,
            "mode": "oauth",
            "token_tail": f"…{tok[-4:]}" if len(tok) >= 4 else None,
            "token_user_id": claims.get("token_user_id"),
            "ad_account_id": sel,
            "accessible_ad_account_ids": ids,
            "all_accounts": "*" in ids,
        }
    return {"mode": "session", **_sess().masked()}


# ==========================================================================
# Web login flow (business-auth OAuth callback) — populates the session so the
# user doesn't paste a token. Browser routes, separate from the /mcp gate:
#   /auth/kakao/login   (protected by ?key=<KAKAO_MCP_ACCESS_TOKEN>) → Kakao authorize
#   /auth/kakao/callback (protected by CSRF state) → exchange code → store in session
# Single-user model: the callback writes the shared "default" session that the
# MCP tools read (safe under the bearer gate + max-instances 1). Multi-user would
# key sessions per authenticated identity.
# ==========================================================================

_oauth_states: set[str] = set()


@mcp.custom_route("/auth/kakao/login", methods=["GET"])
async def kakao_login(request: Request) -> Response:
    import secrets as _secrets

    gate = os.environ.get("KAKAO_MCP_ACCESS_TOKEN")
    if gate and request.query_params.get("key") != gate:
        return HTMLResponse(
            "<h3>접근 거부</h3><p>?key=&lt;access token&gt; 파라미터가 필요합니다.</p>",
            status_code=401,
        )
    cfg = load_app_config()
    if not (cfg.rest_api_key and cfg.redirect_uri):
        return HTMLResponse(
            "<h3>서버 설정 미비</h3><p>KAKAO_REST_API_KEY / KAKAO_REDIRECT_URI 필요.</p>",
            status_code=500,
        )
    state = _secrets.token_urlsafe(16)
    _oauth_states.add(state)
    params = {
        "client_id": cfg.rest_api_key,
        "redirect_uri": cfg.redirect_uri,
        "response_type": "code",
        "scope": request.query_params.get("scope", SCOPE),
        "state": state,
    }
    return RedirectResponse(f"{BUSINESS_AUTHORIZE_URL}?{urlencode(params)}")


@mcp.custom_route("/auth/kakao/callback", methods=["GET"])
async def kakao_callback(request: Request) -> Response:
    qp = request.query_params
    if qp.get("error"):
        return HTMLResponse(
            f"<h3>로그인 실패</h3><pre>{qp.get('error')}: {qp.get('error_description', '')}</pre>",
            status_code=400,
        )
    state = qp.get("state")
    if not state or state not in _oauth_states:
        return HTMLResponse("<h3>state 불일치/만료</h3>", status_code=400)
    _oauth_states.discard(state)
    code = qp.get("code")
    if not code:
        return HTMLResponse("<h3>code 없음</h3>", status_code=400)
    cfg = load_app_config()
    try:
        payload = await exchange_business_token(
            code,
            rest_api_key=cfg.rest_api_key,
            redirect_uri=cfg.redirect_uri,
            client_secret=cfg.business_client_secret,
        )
        token = payload["access_token"]
        info = await fetch_token_info(token)
    except Exception as e:  # noqa: BLE001
        return HTMLResponse(f"<h3>토큰 교환 실패</h3><pre>{e}</pre>", status_code=500)

    s = _sess()
    s.business_token = token
    s.token_user_id = info.get("token_user_id")
    _store.put(_SESSION_KEY, s)

    accounts = [
        a
        for ag in info.get("biz_agreements", [])
        for a in (ag.get("ad_account_ids") or [])
    ]
    key = os.environ.get("KAKAO_MCP_ACCESS_TOKEN", "")
    verify_link = f"/auth/kakao/verify?key={key}" if key else "/auth/kakao/verify"
    return HTMLResponse(
        "<h2>✅ 카카오 비즈니스 로그인 완료</h2>"
        f"<p>token_user_id: <b>{info.get('token_user_id')}</b></p>"
        f"<p>접근 가능 광고계정: <b>{accounts or '(tokeninfo 확인)'}</b></p>"
        "<p>이제 MCP에서 <code>use_account(ad_account_id)</code>로 계정을 선택한 뒤 조회하세요. "
        "이 창은 닫아도 됩니다.</p>"
        f"<p>P1 라이브 검증: <a href=\"{verify_link}\">전체 엔드포인트 응답 구조 확인</a></p>"
    )


@mcp.custom_route("/auth/kakao/verify", methods=["GET"])
async def kakao_verify(request: Request) -> Response:
    """P1 live-probe: run every read endpoint with the session token and return a
    text report of actual response shapes/errors. Gated by ?key=. Read-only."""
    import html as _html

    from .verify import run_probe

    gate = os.environ.get("KAKAO_MCP_ACCESS_TOKEN")
    if gate and request.query_params.get("key") != gate:
        return HTMLResponse("<h3>접근 거부</h3>", status_code=401)
    s = _sess()
    if not s.business_token:
        return HTMLResponse(
            "<h3>로그인 필요</h3><p>먼저 /auth/kakao/login 으로 로그인하세요.</p>",
            status_code=400,
        )
    aid = request.query_params.get("ad_account_id") or s.ad_account_id
    try:
        lines = await run_probe(s.business_token, aid)
    except Exception as e:  # noqa: BLE001
        lines = [f"probe 실패: {type(e).__name__}: {e}"]
    return HTMLResponse(f"<pre>{_html.escape(chr(10).join(lines))}</pre>")


# ==========================================================================
# Discovery (token only)
# ==========================================================================


@mcp.tool(annotations=_READ_ONLY)
async def get_token_info(
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """비즈니스 토큰의 소유자(token_user_id)와 접근 가능 광고계정 조회
    (GET kapi.kakao.com/v1/business/tokeninfo). biz_agreements[].ad_account_ids가
    접근 가능 계정('*'=전체)."""
    return await fetch_token_info(_tok(business_token))


@mcp.tool(annotations=_READ_ONLY)
async def get_user_info(
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """비즈니스 토큰 사용자 정보 (GET /v1/business/userinfo)."""
    return await fetch_user_info(_tok(business_token))


@mcp.tool(annotations=_READ_ONLY)
async def list_ad_accounts(
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """토큰이 접근 가능한 광고계정 목록 (GET /adAccounts/pages). 계정 선택 전에도 호출 가능."""
    return _rows(await _client(business_token).get(f"{API_PREFIX}/adAccounts/pages"))


# ==========================================================================
# Account
# ==========================================================================


@mcp.tool(annotations=_READ_ONLY)
async def get_ad_account(
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """광고계정 상세 (GET /adAccounts/{adAccountId})."""
    aid = _acct(ad_account_id)
    return await _client(business_token, aid).get(f"{API_PREFIX}/adAccounts/{aid}")


@mcp.tool(annotations=_READ_ONLY)
async def get_account_balance(
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """광고계정 실시간 잔액 (GET /adAccounts/balance)."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/adAccounts/balance"
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_biz_right(
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """영업권 조회 (GET /adAccounts/bizRight)."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/adAccounts/bizRight"
    )


# ==========================================================================
# Entities: campaign / adgroup / keyword / creative
# ==========================================================================


@mcp.tool(annotations=_READ_ONLY)
async def list_campaigns(
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """캠페인 목록 (GET /campaigns)."""
    return _rows(
        await _client(business_token, _acct(ad_account_id)).get(f"{API_PREFIX}/campaigns")
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_campaign(
    campaign_id: Annotated[str, Field(description="campaignId")],
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """단일 캠페인 상세 (GET /campaigns/{id})."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/campaigns/{campaign_id}"
    )


@mcp.tool(annotations=_READ_ONLY)
async def list_adgroups(
    ad_account_id: Annotated[str | None, _ADID] = None,
    campaign_id: Annotated[str | None, Field(description="상위 캠페인 필터 (선택)")] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """광고그룹 목록 (GET /adGroups)."""
    params = {"campaignId": campaign_id} if campaign_id else None
    return _rows(
        await _client(business_token, _acct(ad_account_id)).get(
            f"{API_PREFIX}/adGroups", params=params
        )
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_adgroup(
    adgroup_id: Annotated[str, Field(description="adGroupId")],
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """단일 광고그룹 상세 (GET /adGroups/{id})."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/adGroups/{adgroup_id}"
    )


@mcp.tool(annotations=_READ_ONLY)
async def list_keywords(
    ad_account_id: Annotated[str | None, _ADID] = None,
    adgroup_id: Annotated[str | None, Field(description="상위 광고그룹 필터 (선택)")] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """키워드 목록 (GET /keywords)."""
    params = {"adGroupId": adgroup_id} if adgroup_id else None
    return _rows(
        await _client(business_token, _acct(ad_account_id)).get(
            f"{API_PREFIX}/keywords", params=params
        )
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_keyword(
    keyword_id: Annotated[str, Field(description="keywordId")],
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """단일 키워드 상세 (GET /keywords/{id})."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/keywords/{keyword_id}"
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_keyword_quality(
    keyword_id: Annotated[str, Field(description="keywordId")],
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """키워드 품질지수 (GET /keywords/{id}/quality). 검색광고 최적화 분석의 핵심 신호."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/keywords/{keyword_id}/quality"
    )


@mcp.tool(annotations=_READ_ONLY)
async def list_creatives(
    biz_channel_id: Annotated[
        str | None, Field(description="비즈채널 ID (필수). list_campaigns의 bizChannelId 사용")
    ] = None,
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """소재 목록 (GET /creatives/basic?bizChannelId=). bizChannelId 필수 —
    캠페인의 bizChannelId 값을 넘긴다 (소재는 비즈채널 단위)."""
    if not biz_channel_id:
        raise ValueError(
            "bizChannelId가 필요합니다. list_campaigns 결과의 bizChannelId를 전달하세요."
        )
    return _rows(
        await _client(business_token, _acct(ad_account_id)).get(
            f"{API_PREFIX}/creatives/basic", params={"bizChannelId": biz_channel_id}
        )
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_creative(
    creative_id: Annotated[str, Field(description="creativeId")],
    ad_account_id: Annotated[str | None, _ADID] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> dict[str, Any]:
    """단일 소재 상세 (GET /creatives/basic/{id})."""
    return await _client(business_token, _acct(ad_account_id)).get(
        f"{API_PREFIX}/creatives/basic/{creative_id}"
    )


# ==========================================================================
# Performance reports (per level + unified dispatcher)
# ==========================================================================


# 리포트 지표 그룹(복수 가능, 쉼표구분)·기간단위. campaignId 필수 레벨: AD_GROUP/KEYWORD/CREATIVE.
_MG = Field(description="지표 그룹(쉼표구분 복수 가능): BASIC/ADDITION/PIXEL_SDK_CONVERSION")
_TU = Field(description="기간 단위(선택): DAY 등. 미지정 시 기간 합계")
_START = Field(description="시작일 yyyyMMdd")
_END = Field(description="종료일 yyyyMMdd")
_DP = Field(description="TODAY/YESTERDAY/LAST_7DAY 등 (기간과 택일)")
_CID_REQ = Field(description="캠페인 ID (이 리포트는 필수)")


@mcp.tool(annotations=_READ_ONLY)
async def get_account_performance(
    ad_account_id: Annotated[str | None, _ADID] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """광고계정 성과 리포트 (GET /adAccounts/report)."""
    return await _report(
        business_token, _acct(ad_account_id), _REPORT_ENDPOINT["AD_ACCOUNT"],
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit,
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_campaign_performance(
    ad_account_id: Annotated[str | None, _ADID] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """캠페인별 성과 리포트 (GET /campaigns/report)."""
    return await _report(
        business_token, _acct(ad_account_id), _REPORT_ENDPOINT["CAMPAIGN"],
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit,
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_adgroup_performance(
    campaign_id: Annotated[str | None, _CID_REQ] = None,
    ad_account_id: Annotated[str | None, _ADID] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """광고그룹별 성과 리포트 (GET /adGroups/report). campaignId 필수."""
    if not campaign_id:
        raise ValueError("광고그룹 리포트는 campaign_id가 필요합니다.")
    return await _report(
        business_token, _acct(ad_account_id), _REPORT_ENDPOINT["AD_GROUP"],
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit,
        extra={"campaignId": campaign_id},
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_keyword_performance(
    campaign_id: Annotated[str | None, _CID_REQ] = None,
    ad_account_id: Annotated[str | None, _ADID] = None,
    adgroup_id: Annotated[str | None, Field(description="특정 광고그룹 한정 (선택)")] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """키워드별 성과 리포트 (GET /keywords/report). campaignId 필수, adGroupId 선택. 검색광고 분석의 핵심."""
    if not campaign_id:
        raise ValueError("키워드 리포트는 campaign_id가 필요합니다.")
    extra = {"campaignId": campaign_id}
    if adgroup_id:
        extra["adGroupId"] = adgroup_id
    return await _report(
        business_token, _acct(ad_account_id), _REPORT_ENDPOINT["KEYWORD"],
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit, extra=extra,
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_creative_performance(
    campaign_id: Annotated[str | None, _CID_REQ] = None,
    ad_account_id: Annotated[str | None, _ADID] = None,
    adgroup_id: Annotated[str | None, Field(description="특정 광고그룹 한정 (선택)")] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """소재별 성과 리포트 (GET /creatives/report). campaignId 필수, adGroupId 선택."""
    if not campaign_id:
        raise ValueError("소재 리포트는 campaign_id가 필요합니다.")
    extra = {"campaignId": campaign_id}
    if adgroup_id:
        extra["adGroupId"] = adgroup_id
    return await _report(
        business_token, _acct(ad_account_id), _REPORT_ENDPOINT["CREATIVE"],
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit, extra=extra,
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_performance_report(
    level: Annotated[
        str,
        Field(description="집계 레벨: AD_ACCOUNT | CAMPAIGN | AD_GROUP | KEYWORD | CREATIVE"),
    ],
    campaign_id: Annotated[
        str | None, Field(description="캠페인 ID (AD_GROUP/KEYWORD/CREATIVE 레벨 필수)")
    ] = None,
    adgroup_id: Annotated[str | None, Field(description="광고그룹 ID (KEYWORD/CREATIVE 선택)")] = None,
    ad_account_id: Annotated[str | None, _ADID] = None,
    start: Annotated[str | None, _START] = None,
    end: Annotated[str | None, _END] = None,
    date_preset: Annotated[str | None, _DP] = None,
    metrics_group: Annotated[str, _MG] = _DEFAULT_METRICS_GROUP,
    time_unit: Annotated[str | None, _TU] = None,
    business_token: Annotated[str | None, _BT] = None,
) -> list[dict[str, Any]]:
    """레벨 지정 통합 성과 리포트 (KEYWORD 포함). 인사이트 도출용 1급 툴.
    AD_GROUP/KEYWORD/CREATIVE 레벨은 campaign_id 필수."""
    lvl = level.upper()
    endpoint = _REPORT_ENDPOINT.get(lvl)
    if endpoint is None:
        raise ValueError(
            f"level은 {list(_REPORT_ENDPOINT)} 중 하나여야 합니다 (받은 값: {level})."
        )
    extra: dict[str, Any] = {}
    if lvl in ("AD_GROUP", "KEYWORD", "CREATIVE"):
        if not campaign_id:
            raise ValueError(f"{lvl} 리포트는 campaign_id가 필요합니다.")
        extra["campaignId"] = campaign_id
        if adgroup_id and lvl in ("KEYWORD", "CREATIVE"):
            extra["adGroupId"] = adgroup_id
    return await _report(
        business_token, _acct(ad_account_id), endpoint,
        start=start, end=end, date_preset=date_preset,
        metrics_group=metrics_group, time_unit=time_unit,
        extra=extra or None,
    )


def main() -> None:
    """Console entrypoint. Transport via env: KAKAO_MCP_TRANSPORT=stdio|http.

    HTTP mode disables FastMCP 3.4.3+'s Host-header guard (localhost-only by
    default → 421 on the Cloud Run domain). Unnecessary behind Cloud Run TLS.
    Version-tolerant: older FastMCP without the param uses the default app."""
    transport = os.environ.get("KAKAO_MCP_TRANSPORT", "stdio")
    if transport == "http":
        import uvicorn

        host = os.environ.get("HOST", "0.0.0.0")
        port = int(os.environ.get("PORT", "8080"))
        try:
            app = mcp.http_app(host_origin_protection=False)
        except TypeError:
            app = mcp.http_app()
        uvicorn.run(app, host=host, port=port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
