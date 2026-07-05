"""Central configuration — a single place for all Kakao credentials.

Design goal (per requirement: "keys may change later"): every Kakao key/secret
is sourced from the environment, optionally seeded from a gitignored `.env`
file. Rotating a key is a one-file edit (`.env`) with no code change, and no
secret is ever hardcoded in source or committed.

Two credential *kinds*, deliberately separated:

  * App / issuance keys  — used ONLY by the one-time business-token issuance
    helper (scripts/get_business_token.py): the REST API key (OAuth client_id),
    the login & business client secrets, and the redirect URI.
  * Runtime credential   — the long-lived **business token** + `ad_account_id`,
    used on every API call. (Kakao Keyword Ads's business token has no refresh_token
    and is meant to be issued once and reused — see auth.py.)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Default .env location: project root (two levels up from this file's package).
_DEFAULT_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


def load_dotenv(path: str | os.PathLike[str] | None = None) -> None:
    """Minimal .env loader (no external dependency).

    Loads KEY=VALUE lines into os.environ WITHOUT overriding variables already
    set in the real environment (so container/Secret-Manager-injected values
    win over a local .env). Lines starting with '#' and blank lines are ignored;
    surrounding quotes on values are stripped. Missing file is a no-op.
    """
    env_path = Path(path) if path is not None else _DEFAULT_ENV_PATH
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class AppConfig:
    """App-level keys used for the one-time business-token issuance flow."""

    rest_api_key: str  # OAuth client_id
    business_client_secret: str | None  # for POST /oauth/business/token
    login_client_secret: str | None  # standard login secret (kept for completeness)
    redirect_uri: str | None  # must be registered in the Kakao app

    def require_for_issuance(self) -> None:
        missing = [
            name
            for name, val in (
                ("KAKAO_REST_API_KEY", self.rest_api_key),
                ("KAKAO_REDIRECT_URI", self.redirect_uri),
            )
            if not val
        ]
        if missing:
            raise ValueError(
                "비즈니스 토큰 발급에 필요한 값이 없습니다: " + ", ".join(missing)
            )


def load_app_config() -> AppConfig:
    """Read issuance keys from env (after load_dotenv)."""
    return AppConfig(
        rest_api_key=os.environ.get("KAKAO_REST_API_KEY", ""),
        business_client_secret=os.environ.get("KAKAO_BUSINESS_CLIENT_SECRET") or None,
        login_client_secret=os.environ.get("KAKAO_LOGIN_CLIENT_SECRET") or None,
        redirect_uri=os.environ.get("KAKAO_REDIRECT_URI") or None,
    )
