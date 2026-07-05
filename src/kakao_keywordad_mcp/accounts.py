"""Runtime credentials for a single Kakao Keyword Ads API call.

Per the Kakao business-auth model, both values here are **per-user, per-call**
runtime inputs — not configuration:

  * `business_token` — the user's business token (Authorization: Bearer),
    obtained when that user logs in and authorizes. Changes per user/session.
  * `ad_account_id`  — which ad account to target (adAccountId header). Chosen
    from the accounts the token can reach (see get_token_info →
    tokeninfo.ad_account_ids). Empty for account-discovery calls.

Neither is read from the environment; the tool layer builds this object from
arguments passed on each call.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KakaoCredentials:
    """Credentials for one API call (built per-call from tool arguments)."""

    business_token: str  # per-user Bearer token, supplied per call
    ad_account_id: str = ""  # target account; empty for discovery calls
