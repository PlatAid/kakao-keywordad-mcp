"""Kakao business-auth as a FastMCP OAuth provider (login-on-connect).

Same "login base" as the Google Ads / Analytics / Naver Search Ads MCPs — the
MCP server is an OAuth-protected resource whose upstream IdP is Kakao. When a
client connects it is sent through the **Kakao business login**; no manual
`/auth/kakao/login` step, no shared session. The client holds the Kakao business
token (OAuthProxy forwards the upstream token transparently); each request
carries it, this verifier introspects it via `kapi.kakao.com/v1/business/
tokeninfo`, and tools read it with `get_access_token().token`.

Modeled on fastmcp's GoogleProvider (also an OAuthProxy). Kakao business-auth is
a non-standard OAuth variant (dedicated /oauth/business/* endpoints, no
refresh_token, token verified by introspection), so PKCE is not forwarded
upstream and the token lifetime uses a fallback.

Identical to the Kakao Moment MCP's provider — only the scope differs
(keyword_management, passed in by the server).
"""

from __future__ import annotations

import httpx
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.auth.oauth_proxy import OAuthProxy

TOKENINFO_URL = "https://kapi.kakao.com/v1/business/tokeninfo"
AUTHORIZE_URL = "https://kauth.kakao.com/oauth/business/authorize"
TOKEN_URL = "https://kauth.kakao.com/oauth/business/token"
REVOKE_URL = "https://kapi.kakao.com/v1/business/revoke"


class KakaoBusinessTokenVerifier(TokenVerifier):
    """Validate a Kakao business token via the tokeninfo introspection endpoint.

    Returns an AccessToken carrying the token itself (so tools can reuse it as
    the Bearer for the ads API) plus token_user_id / ad_account_ids as claims.
    """

    def __init__(self, *, required_scope: str, timeout_seconds: float = 10.0, **kwargs):
        super().__init__(**kwargs)
        self._required_scope = required_scope
        self._timeout = timeout_seconds

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    TOKENINFO_URL, headers={"Authorization": f"Bearer {token}"}
                )
            if resp.status_code != 200:
                return None
            info = resp.json()
            status = info.get("status")
            if status is not None and status != "ACTIVE":
                return None
            scopes: set[str] = set()
            ad_account_ids: list[str] = []
            for ag in info.get("biz_agreements", []):
                scopes.update(ag.get("scope") or [])
                ad_account_ids += [str(a) for a in (ag.get("ad_account_ids") or [])]
            if self._required_scope and self._required_scope not in scopes:
                return None
            return AccessToken(
                token=token,
                client_id=str(info.get("token_user_id") or "kakao-business"),
                scopes=sorted(scopes),
                expires_at=None,  # business token is long-lived (no refresh)
                claims={
                    "token_user_id": info.get("token_user_id"),
                    "ad_account_ids": ad_account_ids,
                },
            )
        except Exception:  # noqa: BLE001
            return None


class KakaoBusinessProvider(OAuthProxy):
    """OAuthProxy bridging Kakao business-auth to MCP clients."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str | None,
        base_url: str,
        scope: str,
        resource_ids: str | None = None,
        redirect_path: str = "/auth/callback",
        client_storage=None,
        jwt_signing_key: str | None = None,
    ):
        extra: dict[str, str] = {"scope": scope}
        # resource_ids (ScopeGroup:ResourceId, e.g. "keyword:*") grants ALL of the
        # user's ad accounts in that group in one authorization — otherwise the
        # Kakao consent screen only lets the user pick a single ad account.
        if resource_ids:
            extra["resource_ids"] = resource_ids
        super().__init__(
            upstream_authorization_endpoint=AUTHORIZE_URL,
            upstream_token_endpoint=TOKEN_URL,
            # Revoke the upstream Kakao business token when FastMCP tears a token
            # down (logout / cleanup) so stale tokens don't pile up toward Kakao's
            # per-user issuance cap (KOE236). Paired with persistent client_storage
            # (Firestore) so redeploys reuse the token instead of minting a new one.
            upstream_revocation_endpoint=REVOKE_URL,
            upstream_client_id=client_id,
            upstream_client_secret=client_secret,
            token_verifier=KakaoBusinessTokenVerifier(required_scope=scope),
            base_url=base_url,
            redirect_path=redirect_path,
            valid_scopes=[scope],
            extra_authorize_params=extra,
            # Kakao expects client_id/secret in the POST body (form), not Basic auth
            # header — otherwise token exchange fails with "invalid_client / client_id null".
            token_endpoint_auth_method="client_secret_post",
            # Skip FastMCP's own consent screen and go straight to Kakao login —
            # Kakao provides its own consent, so the intermediate page is redundant.
            require_authorization_consent="external",
            forward_pkce=False,  # Kakao business-auth does not accept PKCE upstream
            client_storage=client_storage,
            jwt_signing_key=jwt_signing_key,
        )
