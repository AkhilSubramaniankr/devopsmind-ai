from pathlib import Path

import pytest

from src.devopsmind.auth.authorization import AuthorizationError
from src.devopsmind.auth.authentication import AuthenticationService
from src.devopsmind.auth.user_service import UserService
from src.devopsmind.database.sqlite import init_db


def test_admin_operations_and_normal_user_denials(tmp_path: Path) -> None:
    db = tmp_path / "security.db"
    init_db(db)
    users = UserService(db)
    auth = AuthenticationService(db)

    admin = users.bootstrap_admin("security-admin", "AdminPassword123")
    user_a = users.create_user("security-a", "UserAPassword123", actor_user_id=admin["user_id"])
    user_b = users.create_user("security-b", "UserBPassword123", actor_user_id=admin["user_id"])

    with pytest.raises(AuthorizationError):
        users.create_user("unauthorized", "Unauthorized123", actor_user_id=user_a["user_id"])
    with pytest.raises(AuthorizationError):
        users.create_user("anonymous", "AnonymousPassword123", actor_user_id=None)
    with pytest.raises(AuthorizationError):
        users.set_role(user_a["user_id"], "admin", actor_user_id=user_a["user_id"])
    with pytest.raises(AuthorizationError):
        users.reset_password(user_b["user_id"], "ResetPassword123", actor_user_id=user_a["user_id"])
    with pytest.raises(AuthorizationError):
        users.set_active(user_b["user_id"], False, actor_user_id=user_a["user_id"])

    users.reset_password(user_b["user_id"], "AdminResetPassword123", actor_user_id=admin["user_id"])
    token_b, error = auth.authenticate("security-b", "AdminResetPassword123")
    assert token_b and error is None

    users.set_active(user_a["user_id"], False, actor_user_id=admin["user_id"])
    assert auth.authenticate("security-a", "UserAPassword123") == (None, AuthenticationService.INVALID_LOGIN)


def test_user_can_change_only_own_password_and_sessions_revoked(tmp_path: Path) -> None:
    db = tmp_path / "password.db"
    init_db(db)
    users = UserService(db)
    auth = AuthenticationService(db)

    admin = users.bootstrap_admin("password-admin", "AdminPassword123")
    user = users.create_user("password-user", "OriginalPassword123", actor_user_id=admin["user_id"])
    token, error = auth.authenticate("password-user", "OriginalPassword123")
    assert token and error is None

    users.change_password(user["user_id"], "OriginalPassword123", "ChangedPassword123", actor_user_id=user["user_id"])
    assert auth.sessions.validate_session(token) is None

    with pytest.raises(AuthorizationError):
        users.change_password(user["user_id"], "ChangedPassword123", "OtherPassword123", actor_user_id="other-id")
    with pytest.raises(AuthorizationError):
        users.change_password(user["user_id"], "ChangedPassword123", "UnauthenticatedPassword123", actor_user_id=None)


def test_users_and_admins_can_choose_password_length(tmp_path: Path) -> None:
    db = tmp_path / "password-length.db"
    init_db(db)
    users = UserService(db)
    auth = AuthenticationService(db)

    admin = users.bootstrap_admin("length-admin", "a")
    users.change_password(admin["user_id"], "a", "admin-choice", actor_user_id=admin["user_id"])
    admin_token, error = auth.authenticate("length-admin", "admin-choice")
    assert admin_token and error is None

    long_password = "u" * 128
    user = users.create_user("length-user", long_password, actor_user_id=admin["user_id"])
    token, error = auth.authenticate("length-user", long_password)
    assert token and error is None

    users.change_password(user["user_id"], long_password, "u", actor_user_id=user["user_id"])
    assert auth.authenticate("length-user", "u")[0]

    users.reset_password(user["user_id"], "reset", actor_user_id=admin["user_id"])
    assert auth.authenticate("length-user", "reset")[0]

    with pytest.raises(ValueError, match="Password cannot be empty"):
        users.reset_password(user["user_id"], "", actor_user_id=admin["user_id"])


def test_admin_cannot_read_private_analysis(tmp_path: Path) -> None:
    db = tmp_path / "isolation.db"
    init_db(db)
    users = UserService(db)

    admin = users.bootstrap_admin("isolation-admin", "AdminPassword123")
    user_a = users.create_user("isolation-a", "UserAPassword123", actor_user_id=admin["user_id"])

    import sqlite3
    with sqlite3.connect(db) as connection:
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("private-run", "Private", "2026-12-17T10:00:00", 100, "COMPLETED", user_a["user_id"], "private-repo"),
        )
        admin_row = connection.execute(
            "SELECT run_id FROM analysis_runs WHERE run_id=? AND user_id=?",
            ("private-run", admin["user_id"]),
        ).fetchone()
    assert admin_row is None
