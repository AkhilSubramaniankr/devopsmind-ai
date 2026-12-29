from __future__ import annotations

import logging
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_CHECK_LABELS = {
    "ollama": "Ollama connectivity",
    "chat_model": "Configured chat model",
    "embedding_model": "Configured embedding model",
    "sqlite": "SQLite database",
    "language_intelligence": "Language Intelligence Layer",
    "agents": "Engineering agent execution",
}
_AGENT_NODES = {
    "code_review",
    "security",
    "architecture",
    "test_gen",
    "cicd",
    "log_analysis",
    "documentation",
    "diagnosis",
    "report",
}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="login-health")
_lock = threading.Lock()
_futures: dict[tuple[str, ...], Future[LoginHealthSnapshot]] = {}
_cached: dict[tuple[str, ...], tuple[float, LoginHealthSnapshot]] = {}


@dataclass(frozen=True)
class HealthCheck:
    status: str
    detail: str


@dataclass(frozen=True)
class LoginHealthSnapshot:
    checks: dict[str, HealthCheck]
    checked_at: float | None
    checking: bool = False


def _checking_snapshot() -> LoginHealthSnapshot:
    return LoginHealthSnapshot(
        checks={
            key: HealthCheck("Checking", "Health check is in progress.")
            for key in _CHECK_LABELS
        },
        checked_at=None,
        checking=True,
    )


def _failed_snapshot() -> LoginHealthSnapshot:
    return LoginHealthSnapshot(
        checks={
            key: HealthCheck("Check failed", "Refresh to try the check again.")
            for key in _CHECK_LABELS
        },
        checked_at=time.time(),
    )


def _model_name_matches(configured: str, installed: str) -> bool:
    configured_name = configured.strip().casefold()
    installed_name = installed.strip().casefold()
    return installed_name == configured_name or (
        ":" not in configured_name and installed_name == f"{configured_name}:latest"
    )


def _check_ollama(
    endpoint: str, chat_model: str, embedding_model: str, timeout_seconds: float
) -> tuple[HealthCheck, HealthCheck, HealthCheck]:
    if not endpoint.strip():
        not_configured = HealthCheck("Not configured", "No local endpoint is configured.")
        return not_configured, not_configured, not_configured
    try:
        response = httpx.get(
            f"{endpoint.rstrip('/')}/api/tags",
            timeout=timeout_seconds,
            trust_env=False,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        unavailable = HealthCheck("Unavailable", "The local runtime did not respond.")
        return (
            unavailable,
            HealthCheck(
                "Not configured" if not chat_model.strip() else "Unavailable",
                "No model is configured."
                if not chat_model.strip()
                else "Ollama is unavailable.",
            ),
            HealthCheck(
                "Not configured" if not embedding_model.strip() else "Unavailable",
                "No model is configured."
                if not embedding_model.strip()
                else "Ollama is unavailable.",
            ),
        )

    ollama_status = HealthCheck("Available", "Local runtime responded.")
    try:
        payload: Any = response.json()
        models = payload["models"]
        installed_names = [
            str(model.get("name", ""))
            for model in models
            if isinstance(model, dict)
        ]
        if not isinstance(models, list):
            raise TypeError("Invalid model inventory")
    except (ValueError, KeyError, TypeError):
        failed = HealthCheck("Check failed", "Could not read the local model inventory.")
        return ollama_status, failed, failed

    def model_check(configured: str) -> HealthCheck:
        if not configured.strip():
            return HealthCheck("Not configured", "No model is configured.")
        if any(_model_name_matches(configured, name) for name in installed_names):
            return HealthCheck("Available", "Configured model is installed locally.")
        return HealthCheck("Model missing", "Configured model is not installed locally.")

    return ollama_status, model_check(chat_model), model_check(embedding_model)


def _check_sqlite(db_path: str) -> HealthCheck:
    try:
        database_uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        with sqlite3.connect(database_uri, uri=True, timeout=0.5) as connection:
            connection.execute("PRAGMA busy_timeout = 500")
            connection.execute("SELECT 1").fetchone()
    except (OSError, sqlite3.Error, ValueError):
        return HealthCheck("Unavailable", "SQLite could not be read.")
    return HealthCheck("Available", "Read-only database query succeeded.")


def _check_language_intelligence() -> HealthCheck:
    try:
        from src.devopsmind.languages.analyzers import ANALYZERS
        from src.devopsmind.languages.intelligence import LanguageIntelligencePlanner
        from src.devopsmind.languages.registry import LANGUAGE_REGISTRY

        LanguageIntelligencePlanner()
        if not LANGUAGE_REGISTRY or not ANALYZERS:
            return HealthCheck("Degraded", "Parser registry is incomplete.")
    except (ImportError, AttributeError, RuntimeError, TypeError):
        logger.exception("Language Intelligence readiness check failed")
        return HealthCheck("Unavailable", "Language Intelligence could not initialize.")
    return HealthCheck("Available", "Planner and parser registry initialized.")


def _check_agents() -> HealthCheck:
    try:
        from src.devopsmind.orchestration.graph import build_devops_graph

        graph = build_devops_graph(skip_test_execution=False)
        nodes = {
            str(getattr(node, "id", node))
            for node in graph.get_graph().nodes
        }
    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError):
        logger.exception("Engineering agent readiness check failed")
        return HealthCheck("Unavailable", "Engineering workflow could not initialize.")
    if not _AGENT_NODES.issubset(nodes):
        return HealthCheck("Degraded", "One or more engineering agents are unavailable.")
    return HealthCheck("Available", "All nine agent nodes compiled without execution.")


def _run_health_checks(
    db_path: str,
    ollama_endpoint: str,
    chat_model: str,
    embedding_model: str,
    timeout_seconds: float,
) -> LoginHealthSnapshot:
    ollama_status, chat_status, embedding_status = _check_ollama(
        ollama_endpoint, chat_model, embedding_model, timeout_seconds
    )
    checks = {
        "ollama": ollama_status,
        "chat_model": chat_status,
        "embedding_model": embedding_status,
        "sqlite": _check_sqlite(db_path),
        "language_intelligence": _check_language_intelligence(),
        "agents": _check_agents(),
    }
    return LoginHealthSnapshot(checks=checks, checked_at=time.time())


def get_login_health(
    db_path: str | Path,
    ollama_endpoint: str,
    chat_model: str,
    embedding_model: str,
    *,
    cache_ttl_seconds: int,
    timeout_seconds: float,
    refresh: bool = False,
) -> LoginHealthSnapshot:
    key = (
        str(db_path),
        ollama_endpoint,
        chat_model,
        embedding_model,
        str(timeout_seconds),
    )
    with _lock:
        future = _futures.get(key)
        if future is not None and future.done():
            try:
                _cached[key] = (time.monotonic(), future.result())
            except Exception:
                logger.exception("Login health checks failed unexpectedly")
                _cached[key] = (time.monotonic(), _failed_snapshot())
            del _futures[key]
            future = None

        if future is not None:
            return _checking_snapshot()

        cached_result = _cached.get(key)
        if (
            not refresh
            and cached_result is not None
            and time.monotonic() - cached_result[0] < cache_ttl_seconds
        ):
            return cached_result[1]

        _cached.pop(key, None)
        _futures[key] = _executor.submit(
            _run_health_checks,
            str(db_path),
            ollama_endpoint,
            chat_model,
            embedding_model,
            timeout_seconds,
        )
    return _checking_snapshot()
