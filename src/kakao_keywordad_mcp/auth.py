"""Auth error type for the Kakao business-token model.

Model (confirmed against Kakao docs):
  * The **business token** is issued per *user* (per authorizing Kakao account)
    via the business-auth OAuth flow, has no refresh_token, and is long-lived.
  * It is NOT an app-level constant — every user who logs in gets their own
    token, whose accessible ad accounts come from `tokeninfo.ad_account_ids`.
  * So the token is never stored in .env; it is supplied at call time as a tool
    argument (`business_token`). .env holds only app-level issuance config
    (REST API key, business-auth client secret, redirect URI — see config.py).

There is therefore no runtime token *provider* — the token arrives with each
request. A rejected/absent token surfaces `KakaoAuthError`.
"""

from __future__ import annotations


class KakaoAuthError(RuntimeError):
    """Business token is missing or rejected (401). Not auto-recoverable — the
    user must re-authenticate (business-auth OAuth) to obtain a fresh token."""
