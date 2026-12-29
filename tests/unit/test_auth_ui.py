from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from src.devopsmind.auth import AuthenticationService, UserService
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.ui import login_health

REPO_ROOT = Path(__file__).resolve().parents[2]
HEALTH_KEYS = (
    "ollama",
    "chat_model",
    "embedding_model",
    "sqlite",
    "language_intelligence",
    "agents",
)


def _prepare_auth_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[AppTest, UserService, AuthenticationService]:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    monkeypatch.setattr(
        login_health,
        "_run_health_checks",
        lambda *_args: login_health.LoginHealthSnapshot(
            checks={
                key: login_health.HealthCheck("Available", "Test readiness.")
                for key in HEALTH_KEYS
            },
            checked_at=time.time(),
        ),
    )
    init_db()
    users = UserService(settings.DB_PATH)
    auth = AuthenticationService(settings.DB_PATH)
    app = AppTest.from_file(
        REPO_ROOT / "src" / "devopsmind" / "ui" / "app.py",
        default_timeout=60,
    )
    return app, users, auth


def _sign_in(app: AppTest, login_id: str, password: str) -> None:
    app.get_by_key("dm_login_user_id").set_value(login_id)
    app.get_by_key("dm_login_password").set_value(password)
    app.get_by_key("dm_login_submit").click().run()


def _sign_out(app: AppTest, auth: AuthenticationService) -> str:
    token = app.session_state["dm_auth_token"]
    app.get_by_key("dm_logout").click().run()
    assert not app.exception
    assert app.session_state["dm_auth_token"] is None
    assert auth.sessions.validate_session(token) is None
    assert "Sign In to Command Center" in "\n".join(
        str(item.value) for item in app.markdown
    )
    return token


def test_login_page_has_responsive_branding_and_password_visibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, _ = _prepare_auth_app(tmp_path, monkeypatch)
    users.bootstrap_admin("login-admin", "admin-password")

    app.run()

    assert not app.exception
    rendered = "\n".join(str(item.value) for item in app.markdown)
    assert "Sign In to Command Center" in rendered
    assert "Enter your credentials to access your engineering intelligence workspace." in rendered
    assert app.get_by_key("dm_login_submit").label == "Launch Command Center →"
    assert "Build with clarity." in rendered
    assert "Ship with confidence." in rendered
    assert "ENGINEERING INTELLIGENCE PLATFORM" in rendered
    assert "Engineering Intelligence" in rendered
    assert "AI-powered engineering intelligence for code quality" in rendered
    for feature in (
        "Intelligent Code Analysis",
        "Security Insights",
        "Architecture Intelligence",
        "AI-Powered Engineering Agents",
    ):
        assert feature not in rendered
    assert rendered.count("devopsmind@local:~$") == 1
    assert "system health --check" in rendered
    assert "LOCAL-FIRST" in rendered
    assert rendered.index(
        "AI-powered engineering intelligence for code quality"
    ) < rendered.index("devopsmind@local:~$") < rendered.index("LOCAL-FIRST")
    assert any(item.label == "System Diagnostics" for item in app.expander)
    assert app.get_by_key("dm_login_health_refresh").label == "Refresh checks"
    assert "Ollama connectivity" in rendered
    assert "Engineering agent execution readiness" in rendered
    assert "dm-login-health-desktop" not in rendered
    assert "dm-login-health-mobile" not in rendered
    assert "@media (max-width: 640px)" in rendered
    assert "prefers-reduced-motion" in rendered
    assert app.get_by_key("dm_login_password") is not None


def test_first_admin_can_be_created_from_the_login_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, _ = _prepare_auth_app(tmp_path, monkeypatch)

    app.run()
    assert not app.exception
    assert any("Create your administrator" in item.value for item in app.markdown)

    app.get_by_key("dm_first_admin_submit").click().run()
    assert any("Enter an Admin User ID and password" in item.value for item in app.error)

    app.get_by_key("dm_first_admin_user_id").set_value("first-admin")
    app.get_by_key("dm_first_admin_password").set_value("chosen-password")
    app.get_by_key("dm_first_admin_confirm").set_value("chosen-password")
    app.get_by_key("dm_first_admin_submit").click().run()

    assert not app.exception
    assert users.get_by_login_id("first-admin")["role"] == "admin"


def test_invalid_and_deactivated_login_show_safe_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, _ = _prepare_auth_app(tmp_path, monkeypatch)
    admin = users.bootstrap_admin("auth-admin", "admin-password")
    inactive = users.create_user(
        "inactive-user",
        "inactive-password",
        active=False,
        actor_user_id=admin["user_id"],
    )

    app.run()
    app.get_by_key("dm_login_submit").click().run()
    assert not app.exception
    assert app.error
    assert "Enter your User ID and password" in app.error[0].value

    _sign_in(app, "unknown-user", "wrong-password")
    assert not app.exception
    assert any("Sign-in failed" in item.value for item in app.error)

    _sign_in(app, inactive["login_id"], "inactive-password")
    assert not app.exception
    assert any("contact an administrator" in item.value for item in app.error)
    assert app.session_state["dm_auth_token"] is None


def test_login_remains_usable_while_health_checks_are_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, _ = _prepare_auth_app(tmp_path, monkeypatch)
    users.bootstrap_admin("pending-health-admin", "admin-password")
    started = threading.Event()
    release = threading.Event()

    def pending_health(*_args: object) -> login_health.LoginHealthSnapshot:
        started.set()
        assert release.wait(10)
        return login_health.LoginHealthSnapshot(
            checks={
                key: login_health.HealthCheck("Available", "Test readiness.")
                for key in HEALTH_KEYS
            },
            checked_at=time.time(),
        )

    monkeypatch.setattr(login_health, "_run_health_checks", pending_health)
    try:
        app.run()
        assert started.wait(1)
        assert any(
            "Checks are running in the background" in str(item.value)
            for item in app.markdown
        )

        _sign_in(app, "pending-health-admin", "admin-password")
        assert not app.exception
        assert app.session_state["dm_auth_token"]
    finally:
        release.set()


def test_repeated_logout_and_relogin_reset_selection_between_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, auth = _prepare_auth_app(tmp_path, monkeypatch)
    admin = users.bootstrap_admin("isolation-admin", "admin-password")
    user_a = users.create_user(
        "user-a", "user-a-password", actor_user_id=admin["user_id"]
    )
    user_b = users.create_user(
        "user-b", "user-b-password", actor_user_id=admin["user_id"]
    )
    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.executemany(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                ("private-run-a", "Private A", "2026-12-17T10:00:00", 90, "COMPLETED", user_a["user_id"]),
                ("private-run-b", "Private B", "2026-12-17T11:00:00", 95, "COMPLETED", user_b["user_id"]),
            ],
        )

    app.run()
    spinner_messages: list[str] = []
    original_spinner = st.spinner

    @contextmanager
    def observe_spinner(text: str, *args: object, **kwargs: object):
        spinner_messages.append(text)
        with original_spinner(text, *args, **kwargs):
            yield

    monkeypatch.setattr(st, "spinner", observe_spinner)
    _sign_in(app, "user-a", "user-a-password")
    assert not app.exception
    assert "Verifying your credentials..." in spinner_messages
    assert app.session_state["dm_active_user_id"] == user_a["user_id"]
    assert "dm_login_password" not in app.session_state
    assert app.session_state["dm_selected_run"] == "private-run-a"
    assert "private-run-b" not in app.get_by_key("dm_run_selector").options
    nav_labels = {button.label for button in app.button}
    assert "Account Administration" not in nav_labels

    first_token = _sign_out(app, auth)
    assert first_token
    assert "dm_selected_run" not in app.session_state
    assert app.session_state["dm_login_password"] == ""

    _sign_in(app, "user-b", "user-b-password")
    assert not app.exception
    assert app.session_state["dm_active_user_id"] == user_b["user_id"]
    assert app.session_state["dm_selected_run"] == "private-run-b"
    assert "private-run-a" not in app.get_by_key("dm_run_selector").options

    _sign_out(app, auth)
    _sign_in(app, "user-a", "user-a-password")
    assert not app.exception
    assert app.session_state["dm_active_user_id"] == user_a["user_id"]
    assert app.session_state["dm_selected_run"] == "private-run-a"

    _sign_out(app, auth)
    _sign_in(app, "user-a", "user-a-password")
    assert not app.exception
    assert app.session_state["dm_selected_run"] == "private-run-a"


def test_admin_navigation_remains_admin_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, users, _ = _prepare_auth_app(tmp_path, monkeypatch)
    users.bootstrap_admin("only-admin", "admin-password")

    app.run()
    _sign_in(app, "only-admin", "admin-password")

    assert not app.exception
    assert "Account Administration" in {button.label for button in app.button}
