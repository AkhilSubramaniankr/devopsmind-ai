from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .password_manager import PasswordManager
from .session_manager import SessionManager
from .user_service import UserService


class AuthenticationService:
    INVALID_LOGIN = "Invalid User ID or password"

    def __init__(self, db_path: str | Path, max_attempts: int = 5, lock_minutes: int = 15) -> None:
        self.db_path = Path(db_path)
        self.passwords = PasswordManager()
        self.users = UserService(db_path)
        self.sessions = SessionManager(db_path)
        self.max_attempts = max_attempts
        self.lock_minutes = lock_minutes

    def authenticate(self, login_id: str, password: str) -> tuple[str | None, str | None]:
        login_id = login_id.strip()
        now = datetime.now(timezone.utc)
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            recent = connection.execute(
                """SELECT COUNT(*) FROM login_attempts
                   WHERE login_id=? AND succeeded=0 AND attempted_at >= ?""",
                (login_id, (now - timedelta(minutes=self.lock_minutes)).isoformat()),
            ).fetchone()[0]
        if recent >= self.max_attempts:
            return None, self.INVALID_LOGIN

        user = self.users.get_by_login_id(login_id)
        valid = bool(user and user.get("is_active") and self.passwords.verify_password(password, user["password_hash"]))
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "INSERT INTO login_attempts (login_id, attempted_at, succeeded) VALUES (?, ?, ?)",
                (login_id, now.isoformat(), int(valid)),
            )
        if not valid:
            return None, self.INVALID_LOGIN

        if self.passwords.needs_rehash(user["password_hash"]):
            self.users._set_password_hash(user["user_id"], password)
        token = self.sessions.create_session(user["user_id"])
        return token, None

    def logout(self, token: str | None) -> None:
        if token:
            self.sessions.revoke_session(token)
