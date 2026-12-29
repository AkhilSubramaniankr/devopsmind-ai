from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .password_manager import PasswordManager
from .authorization import AuthorizationError


class UserService:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.passwords = PasswordManager()

    def _require_admin(self, actor_user_id: str | None) -> dict:
        if not actor_user_id:
            raise AuthorizationError("Authentication required")
        actor = self.get_by_internal_id(actor_user_id)
        if not actor or not actor.get("is_active") or actor.get("role") != "admin":
            raise AuthorizationError("Administrator access required")
        return actor

    def _audit(self, actor_user_id: str | None, action: str, target_user_id: str | None, success: bool, details: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                """INSERT INTO security_audit_logs
                   (audit_id, actor_user_id, action, target_user_id, success, details, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (uuid.uuid4().hex, actor_user_id, action, target_user_id, int(success), details[:1000], now),
            )

    def bootstrap_admin(self, login_id: str, password: str) -> dict:
        login_id = login_id.strip()
        if not login_id:
            raise ValueError("User ID is required")
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            if count:
                raise ValueError("An account already exists")
        password_hash = self.passwords.hash_password(password)
        user_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                """INSERT INTO users
                   (user_id, login_id, password_hash, role, is_active, created_at, updated_at)
                   VALUES (?, ?, ?, 'admin', 1, ?, ?)""",
                (user_id, login_id, password_hash, now, now),
            )
        self._audit(user_id, "bootstrap_admin", user_id, True, "First local administrator created")
        return self.get_user(user_id) or {}

    def create_user(self, login_id: str, password: str, role: str = "user", active: bool = True, actor_user_id: str | None = None) -> dict:
        login_id = login_id.strip()
        try:
            self._require_admin(actor_user_id)
        except AuthorizationError:
            self._audit(actor_user_id, "create_user", None, False, f"Denied login_id={login_id}")
            raise
        if not login_id:
            raise ValueError("User ID is required")
        if role not in {"admin", "user"}:
            raise ValueError("Role must be admin or user")
        password_hash = self.passwords.hash_password(password)
        user_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            try:
                connection.execute(
                    """INSERT INTO users
                       (user_id, login_id, password_hash, role, is_active, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, login_id, password_hash, role, int(active), now, now),
                )
            except sqlite3.IntegrityError:
                self._audit(actor_user_id, "create_user", None, False, f"Login ID unavailable: {login_id}")
                raise ValueError("That User ID is already in use") from None
        created = self.get_user(user_id) or {}
        self._audit(actor_user_id, "create_user", user_id, True, f"Created login_id={login_id} role={role}")
        return created

    def get_user(self, user_id: str) -> dict | None:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT user_id, login_id, role, is_active, created_at, updated_at FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_by_login_id(self, login_id: str) -> dict | None:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM users WHERE login_id = ?",
                (login_id.strip(),),
            ).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict]:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT user_id, login_id, role, is_active, created_at, updated_at FROM users ORDER BY login_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_active(self, user_id: str, active: bool, actor_user_id: str | None = None) -> None:
        try:
            self._require_admin(actor_user_id)
        except AuthorizationError:
            self._audit(actor_user_id, "set_active", user_id, False, "Denied")
            raise
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "UPDATE users SET is_active=?, updated_at=? WHERE user_id=?",
                (int(active), now, user_id),
            )
        if not active:
            from .session_manager import SessionManager
            SessionManager(self.db_path).revoke_user_sessions(user_id)
        self._audit(actor_user_id, "set_active", user_id, True, f"is_active={int(active)}")

    def set_role(self, user_id: str, role: str, actor_user_id: str | None = None) -> None:
        try:
            self._require_admin(actor_user_id)
        except AuthorizationError:
            self._audit(actor_user_id, "set_role", user_id, False, "Denied")
            raise
        if role not in {"admin", "user"}:
            raise ValueError("Role must be admin or user")
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "UPDATE users SET role=?, updated_at=? WHERE user_id=?",
                (role, now, user_id),
            )
        self._audit(actor_user_id, "set_role", user_id, True, f"role={role}")

    def change_password(self, user_id: str, current_password: str, new_password: str, actor_user_id: str | None = None) -> None:
        if actor_user_id is None:
            self._audit(None, "change_password", user_id, False, "Unauthenticated")
            raise AuthorizationError("Authentication required")
        if actor_user_id != user_id:
            self._audit(actor_user_id, "change_password", user_id, False, "Denied cross-user password change")
            raise AuthorizationError("Users can change only their own password")
        actor = self.get_by_internal_id(actor_user_id)
        if not actor or not actor.get("is_active"):
            raise AuthorizationError("Authentication required")
        user = self.get_by_internal_id(user_id)
        if not user:
            raise ValueError("Account not found")
        if not self.passwords.verify_password(current_password, user["password_hash"]):
            self._audit(actor_user_id, "change_password", user_id, False, "Incorrect current password")
            raise ValueError("Current password is incorrect")
        self._set_password_hash(user_id, new_password)
        from .session_manager import SessionManager
        SessionManager(self.db_path).revoke_user_sessions(user_id)
        self._audit(actor_user_id, "change_password", user_id, True, "Password changed")

    def reset_password(self, user_id: str, new_password: str, actor_user_id: str | None = None) -> None:
        try:
            self._require_admin(actor_user_id)
        except AuthorizationError:
            self._audit(actor_user_id, "reset_password", user_id, False, "Denied")
            raise
        self._set_password_hash(user_id, new_password)
        from .session_manager import SessionManager
        SessionManager(self.db_path).revoke_user_sessions(user_id)
        self._audit(actor_user_id, "reset_password", user_id, True, "Password reset by administrator")

    def _set_password_hash(self, user_id: str, new_password: str) -> None:
        password_hash = self.passwords.hash_password(new_password)
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "UPDATE users SET password_hash=?, updated_at=? WHERE user_id=?",
                (password_hash, now, user_id),
            )

    def get_by_internal_id(self, user_id: str) -> dict | None:
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return dict(row) if row else None
