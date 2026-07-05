"""Server-side session store for per-user business tokens.

Model (P4): a user **logs in once** — the server obtains their business token
(via the business-auth OAuth flow, or a token passed to the `login` tool) and
**stores it server-side, keyed by session** — then reuses it for that user's
subsequent tool calls. The token is therefore neither in .env nor re-passed on
every call; it lives in this store for the session's lifetime.

Backends:
  * `InMemorySessionStore` — process-local (stdio / single instance). Default.
  * `FileSessionStore`     — JSON file (local persistence across restarts).
  * (GCP Secret Manager / Firestore backend lands with the Cloud Run deploy.)

A "session key" identifies the user: for local stdio there is one default
session; for the hosted HTTP server it will be the authenticated user (e.g.
Google Workspace email). The store never logs token values.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import RLock


@dataclass
class Session:
    """One user's active credentials, established at login."""

    business_token: str | None = None
    ad_account_id: str | None = None
    token_user_id: str | None = None  # from tokeninfo, for display/keying

    def masked(self) -> dict:
        """Display form — never exposes the token value."""
        tok = self.business_token
        return {
            "logged_in": bool(tok),
            "token_tail": f"…{tok[-4:]}" if tok and len(tok) >= 4 else None,
            "token_user_id": self.token_user_id,
            "ad_account_id": self.ad_account_id,
        }


class SessionStore:
    def get(self, key: str) -> Session:
        raise NotImplementedError

    def put(self, key: str, session: Session) -> None:
        raise NotImplementedError

    def clear(self, key: str) -> None:
        raise NotImplementedError


class InMemorySessionStore(SessionStore):
    def __init__(self) -> None:
        self._s: dict[str, Session] = {}
        self._lock = RLock()

    def get(self, key: str) -> Session:
        with self._lock:
            return self._s.setdefault(key, Session())

    def put(self, key: str, session: Session) -> None:
        with self._lock:
            self._s[key] = session

    def clear(self, key: str) -> None:
        with self._lock:
            self._s.pop(key, None)


class FileSessionStore(SessionStore):
    """JSON-file backed session store (local persistence). Thread-safe."""

    def __init__(self, path: str) -> None:
        self._path = Path(path)
        self._lock = RLock()
        if not self._path.exists():
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._write({})

    def _read(self) -> dict[str, dict]:
        with self._path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def _write(self, data: dict[str, dict]) -> None:
        tmp = self._path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(self._path)

    def get(self, key: str) -> Session:
        with self._lock:
            rec = self._read().get(key)
            return Session(**rec) if rec else Session()

    def put(self, key: str, session: Session) -> None:
        with self._lock:
            data = self._read()
            data[key] = asdict(session)
            self._write(data)

    def clear(self, key: str) -> None:
        with self._lock:
            data = self._read()
            data.pop(key, None)
            self._write(data)


def build_session_store_from_env() -> SessionStore:
    """Select backend from env. Default: in-memory."""
    import os

    kind = os.environ.get("KAKAO_SESSION_STORE", "memory").lower()
    if kind == "file":
        path = os.environ.get("KAKAO_SESSION_STORE_PATH", "./sessions.json")
        return FileSessionStore(path)
    return InMemorySessionStore()
