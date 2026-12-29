from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest

from src.devopsmind.ui import login_health


@pytest.fixture(autouse=True)
def clear_health_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login_health, "_cached", {})
    monkeypatch.setattr(login_health, "_futures", {})


def _response(url: str, payload: object) -> httpx.Response:
    return httpx.Response(
        200,
        json=payload,
        request=httpx.Request("GET", url),
    )


def test_ollama_inventory_checks_configured_models_without_embedding_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        requests.append((url, kwargs))
        return _response(
            url,
            {
                "models": [
                    {"name": "qwen2.5-coder:14b"},
                    {"name": "nomic-embed-text:latest"},
                ]
            },
        )

    monkeypatch.setattr(login_health.httpx, "get", fake_get)

    ollama, chat_model, embedding_model = login_health._check_ollama(
        "http://localhost:11434",
        "qwen2.5-coder:14b",
        "nomic-embed-text",
        0.8,
    )

    assert [item.status for item in (ollama, chat_model, embedding_model)] == [
        "Available",
        "Available",
        "Available",
    ]
    assert len(requests) == 1
    assert requests[0][0] == "http://localhost:11434/api/tags"
    assert requests[0][1]["timeout"] == 0.8
    assert requests[0][1]["trust_env"] is False


def test_ollama_unavailable_and_unconfigured_models_are_distinguished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_get(url: str, **kwargs: object) -> httpx.Response:
        assert kwargs["trust_env"] is False
        raise httpx.ConnectError("private endpoint detail", request=httpx.Request("GET", url))

    monkeypatch.setattr(login_health.httpx, "get", fail_get)
    unavailable = login_health._check_ollama(
        "http://localhost:11434", "chat", "embed", 0.5
    )
    assert [item.status for item in unavailable] == [
        "Unavailable",
        "Unavailable",
        "Unavailable",
    ]
    assert "private endpoint detail" not in " ".join(
        item.detail for item in unavailable
    )

    not_configured = login_health._check_ollama("", "chat", "embed", 0.5)
    assert {item.status for item in not_configured} == {"Not configured"}


def test_model_inventory_reports_missing_and_unconfigured_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def model_inventory(url: str, **kwargs: object) -> httpx.Response:
        assert kwargs["timeout"] == 0.5
        return _response(url, {"models": [{"name": "chat:latest"}]})

    monkeypatch.setattr(login_health.httpx, "get", model_inventory)
    _, chat_model, embedding_model = login_health._check_ollama(
        "http://localhost:11434", "chat", "", 0.5
    )
    assert chat_model.status == "Available"
    assert embedding_model.status == "Not configured"

    _, chat_model, embedding_model = login_health._check_ollama(
        "http://localhost:11434", "missing-chat", "missing-embed", 0.5
    )
    assert chat_model.status == "Model missing"
    assert embedding_model.status == "Model missing"


def test_invalid_ollama_inventory_is_reported_as_check_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def malformed_inventory(url: str, **kwargs: object) -> httpx.Response:
        assert kwargs["trust_env"] is False
        return _response(url, {"items": []})

    monkeypatch.setattr(login_health.httpx, "get", malformed_inventory)
    ollama, chat_model, embedding_model = login_health._check_ollama(
        "http://localhost:11434", "chat", "embed", 0.5
    )
    assert ollama.status == "Available"
    assert chat_model.status == "Check failed"
    assert embedding_model.status == "Check failed"


def test_sqlite_probe_is_read_only_and_reports_unavailable_database(
    tmp_path: Path,
) -> None:
    database = tmp_path / "existing.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE sample (value TEXT)")
        connection.execute("INSERT INTO sample VALUES ('preserve me')")

    assert login_health._check_sqlite(str(database)).status == "Available"
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT value FROM sample").fetchone()[0] == "preserve me"

    assert login_health._check_sqlite(str(tmp_path / "missing.db")).status == "Unavailable"


def test_language_registry_and_all_nine_agent_nodes_initialize() -> None:
    language = login_health._check_language_intelligence()
    agents = login_health._check_agents()

    assert language.status == "Available"
    assert agents.status == "Available"
    assert "nine agent nodes" in agents.detail


def test_health_check_runs_asynchronously_caches_and_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    call_count = 0

    def delayed_check(*args: object) -> login_health.LoginHealthSnapshot:
        nonlocal call_count
        call_count += 1
        assert len(args) == 5
        started.set()
        assert release.wait(3)
        return login_health.LoginHealthSnapshot(
            checks={
                key: login_health.HealthCheck("Available", "Ready.")
                for key in login_health._CHECK_LABELS
            },
            checked_at=time.time(),
        )

    monkeypatch.setattr(login_health, "_run_health_checks", delayed_check)
    check_args = {
        "db_path": tmp_path / "database.db",
        "ollama_endpoint": "http://localhost:11434",
        "chat_model": "chat",
        "embedding_model": "embed",
        "cache_ttl_seconds": 30,
        "timeout_seconds": 0.5,
    }

    first = login_health.get_login_health(**check_args)
    assert first.checking
    assert started.wait(1)

    release.set()
    deadline = time.monotonic() + 2
    completed = login_health.get_login_health(**check_args)
    while completed.checking and time.monotonic() < deadline:
        time.sleep(0.01)
        completed = login_health.get_login_health(**check_args)
    assert not completed.checking
    assert completed.checks["ollama"].status == "Available"
    assert login_health.get_login_health(**check_args) is completed
    assert call_count == 1

    refresh_started = threading.Event()
    refresh_release = threading.Event()

    def delayed_refresh(*args: object) -> login_health.LoginHealthSnapshot:
        assert len(args) == 5
        refresh_started.set()
        assert refresh_release.wait(3)
        return completed

    monkeypatch.setattr(login_health, "_run_health_checks", delayed_refresh)
    refreshed = login_health.get_login_health(**check_args, refresh=True)
    assert refreshed.checking
    assert refresh_started.wait(1)
    refresh_release.set()
    deadline = time.monotonic() + 2
    while refreshed.checking and time.monotonic() < deadline:
        time.sleep(0.01)
        refreshed = login_health.get_login_health(**check_args)
    assert not refreshed.checking
