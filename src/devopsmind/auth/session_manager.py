from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


class SessionManager:
    def __init__(self, db_path: str | Path, session_ttl_minutes: int = 480) -> None:
        self.db_path = Path(db_path)
        self.session_ttl_minutes = session_ttl_minutes

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=self.session_ttl_minutes)
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "INSERT INTO sessions (session_id, user_id, created_at, expires_at, revoked) VALUES (?, ?, ?, ?, 0)",
                (token, user_id, now.isoformat(), expires.isoformat()),
            )
        return token

    def validate_session(self, token: str | None) -> str | None:
        if not token:
            return None
        now = datetime.now(timezone.utc)
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            row = connection.execute(
                """SELECT s.user_id, s.expires_at, u.is_active
                   FROM sessions s JOIN users u ON u.user_id = s.user_id
                   WHERE s.session_id = ? AND s.revoked = 0""",
                (token,),
            ).fetchone()
        if row is None:
            return None
        user_id, expires_at, is_active = row
        try:
            expires = datetime.fromisoformat(expires_at)
        except (TypeError, ValueError):
            return None
        if not is_active or expires <= now:
            self.revoke_session(token)
            return None
        return user_id

    def revoke_session(self, token: str) -> None:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute("UPDATE sessions SET revoked = 1 WHERE session_id = ?", (token,))

    def revoke_user_sessions(self, user_id: str) -> None:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute("UPDATE sessions SET revoked = 1 WHERE user_id = ?", (user_id,))

    def purge_expired_sessions(self) -> None:
        cutoff = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (cutoff,))
