from pathlib import Path
import sqlite3

from src.devopsmind.auth import AuthenticationService, UserService
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.storage.workspace import UserWorkspace


def test_two_users_are_isolated_by_internal_id(tmp_path: Path) -> None:
    db = tmp_path / "devopsmind.db"
    init_db(db)
    users = UserService(db)
    auth = AuthenticationService(db)

    admin = users.bootstrap_admin("admin-a", "AdminPassword123")
    user_a = users.create_user("user-a", "UserAPassword123", role="user", actor_user_id=admin["user_id"])
    user_b = users.create_user("user-b", "UserBPassword123", role="user", actor_user_id=admin["user_id"])

    token_a, error_a = auth.authenticate("user-a", "UserAPassword123")
    token_b, error_b = auth.authenticate("user-b", "UserBPassword123")
    assert error_a is None and error_b is None
    assert token_a and token_b
    assert auth.sessions.validate_session(token_a) == user_a["user_id"]
    assert auth.sessions.validate_session(token_b) == user_b["user_id"]

    workspace_a = UserWorkspace(tmp_path, user_a["user_id"])
    workspace_b = UserWorkspace(tmp_path, user_b["user_id"])
    repo_a = workspace_a.create_repository_directory("repo-a")
    repo_b = workspace_b.create_repository_directory("repo-b")
    (repo_a / "private-a.txt").write_text("A secret", encoding="utf-8")
    (repo_b / "private-b.txt").write_text("B secret", encoding="utf-8")

    workspace_a.register_repository(db, "repo-a-id", "Repo A", repo_a, "local")
    workspace_b.register_repository(db, "repo-b-id", "Repo B", repo_b, "github")
    assert workspace_a.verify_repository(db, "repo-a-id") is not None
    assert workspace_a.verify_repository(db, "repo-b-id") is None

    with sqlite3.connect(db) as connection:
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("run-a", "A", "2026-12-17", 100, "COMPLETED", user_a["user_id"], "repo-a-id"),
        )
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            ("run-b", "B", "2026-12-17", 100, "COMPLETED", user_b["user_id"], "repo-b-id"),
        )

    with sqlite3.connect(db) as connection:
        own = connection.execute("SELECT run_id FROM analysis_runs WHERE run_id=? AND user_id=?", ("run-b", user_b["user_id"])).fetchall()
        cross = connection.execute("SELECT run_id FROM analysis_runs WHERE run_id=? AND user_id=?", ("run-b", user_a["user_id"])).fetchall()
    assert own == [("run-b",)]
    assert cross == []

    auth.logout(token_a)
    assert auth.sessions.validate_session(token_a) is None


def test_deactivated_user_cannot_login(tmp_path: Path) -> None:
    db = tmp_path / "devopsmind.db"
    init_db(db)
    users = UserService(db)
    auth = AuthenticationService(db)
    admin = users.bootstrap_admin("admin-inactive", "AdminPassword123")
    user = users.create_user("inactive-user", "InactivePassword123", actor_user_id=admin["user_id"])
    users.set_active(user["user_id"], False, actor_user_id=admin["user_id"])
    token, error = auth.authenticate("inactive-user", "InactivePassword123")
    assert token is None
    assert error == AuthenticationService.INVALID_LOGIN
