from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.devopsmind.agents.code_review_agent import (
    CodeReviewAgent,
    make_unified_patch,
)
from src.devopsmind.agents.code_review_patches import apply_review_patch
from src.devopsmind.analysis_reporting import AnalysisDataError, load_stored_analysis
from src.devopsmind.auth import UserService
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.storage.workspace import UserWorkspace


def _context(
    repository: Path, language: str = "Python"
) -> dict[str, Any]:
    extension = {
        "Python": ".py",
        "Java": ".java",
        "JavaScript": ".js",
        "TypeScript": ".ts",
        "Ruby": ".rb",
    }[language]
    source_files = list(repository.glob(f"*{extension}"))
    return {
        "detected_languages": [
            {"language": language, "file_count": len(source_files), "confidence": 1.0}
        ],
        "tool_availability": (
            {language: {"ruff": True}} if language == "Python" else {language: {}}
        ),
        "file_inventory": [
            {
                "relative_path": path.name,
                "full_path": str(path),
                "extension": path.suffix,
                "size_bytes": path.stat().st_size,
            }
            for path in source_files
        ],
        "language_analysis_results": [
            {
                "language": language,
                "file_path": str(path),
                "metadata": {
                    "parser": "Python AST" if language == "Python" else "regex-fallback",
                    "semantic_analysis": "partial" if language != "Python" else "full",
                },
            }
            for path in source_files
        ],
    }


def _available_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "review-test-model:latest")
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.get",
        lambda *_args, **_kwargs: httpx.Response(
            200,
            json={"models": [{"name": "review-test-model:latest"}]},
            request=httpx.Request("GET", "http://localhost:11434/api/tags"),
        ),
    )


def _chat_response(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={"message": {"content": json.dumps(payload)}},
        request=httpx.Request("POST", "http://localhost:11434/api/chat"),
    )


def test_ruff_findings_are_retained_when_ollama_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sample.py"
    source.write_text("first = 1\nsecond = 2\n", encoding="utf-8")
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter",
        lambda _path: [
            {
                "filename": "sample.py",
                "code": "F841",
                "message": "Local variable is assigned to but never used",
                "location": {"row": 1, "column": 1},
                "end_location": {"row": 1, "column": 10},
            },
            {
                "filename": "sample.py",
                "code": "E501",
                "message": "Line too long",
                "location": {"row": 2, "column": 1},
                "end_location": {"row": 2, "column": 10},
            },
        ],
    )
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "review-test-model:latest")
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.get",
        lambda *_args, **_kwargs: httpx.Response(
            200,
            json={"models": []},
            request=httpx.Request("GET", "http://localhost:11434/api/tags"),
        ),
    )
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post",
        lambda *_args, **_kwargs: pytest.fail("unavailable model must not be invoked"),
    )

    agent = CodeReviewAgent("run-static")
    findings = agent.analyze(str(tmp_path), _context(tmp_path))

    retained = [item for item in findings if item.rule_id in {"F841", "E501"}]
    assert len(retained) == 2
    assert all(item.analysis_source == "static" for item in retained)
    assert retained[0].original_code == "first = 1"
    assert agent.review_metadata["ai_status"] == "MODEL_UNAVAILABLE"
    assert "deterministic findings were retained" in agent.review_metadata["limitations"][0]


def test_ollama_is_invoked_and_static_finding_gets_actionable_recommendation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sample.py"
    source.write_text("value = 1\n", encoding="utf-8")
    _available_model(monkeypatch)
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter",
        lambda _path: [
            {
                "filename": "sample.py",
                "code": "F841",
                "message": "Local variable is assigned to but never used",
                "location": {"row": 1, "column": 1},
                "end_location": {"row": 1, "column": 10},
            }
        ],
    )
    requests: list[dict[str, Any]] = []

    def fake_post(_url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        requests.append(json)
        return _chat_response(
            {
                "static_recommendations": [
                    {
                        "issue_index": 0,
                        "what_is_wrong": "The local value is assigned but never read.",
                        "why_is_wrong": "The assignment has no effect and can hide a missing use.",
                        "recommended_solution": "Remove the assignment if it is unnecessary.",
                        "corrected_code": "# value is not needed",
                        "correction_explanation": "Removing the unused assignment avoids dead state.",
                        "assumptions": [],
                    }
                ],
                "additional_findings": [],
                "limitations": [],
            }
        )

    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post", fake_post
    )

    agent = CodeReviewAgent("run-ai")
    findings = agent.analyze(str(tmp_path), _context(tmp_path))

    assert len(requests) == 1
    assert requests[0]["model"] == settings.OLLAMA_MODEL
    finding = next(item for item in findings if item.rule_id == "F841")
    assert "What is wrong?" in finding.description
    assert "Why is it wrong?" in finding.description
    assert finding.recommended_fix == "Remove the assignment if it is unnecessary."
    assert finding.corrected_code == "# value is not needed"
    assert finding.analysis_source == "static"
    assert agent.review_metadata["ai_status"] == "AVAILABLE"


def test_logic_issue_receives_grounded_code_recommendation_and_valid_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "factorial.py"
    original = "    fact"
    source.write_text(
        "fact = 1\nfor i in range(1, n + 1):\n    fact\nprint(fact)\n",
        encoding="utf-8",
    )
    _available_model(monkeypatch)
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter", lambda _path: []
    )
    response_payload = {
        "static_recommendations": [],
        "additional_findings": [
            {
                "title": "Factorial accumulator is never updated",
                "severity": "MEDIUM",
                "category": "logic",
                "classification": "CONFIRMED",
                "line_start": 3,
                "line_end": 3,
                "original_code": original,
                "what_is_wrong": "The loop only evaluates fact and never changes it.",
                "why_is_wrong": "The accumulator remains 1 for every positive n.",
                "recommended_solution": "Multiply the accumulator by i on each iteration.",
                "corrected_code": "    fact *= i",
                "correction_explanation": "Each iteration multiplies the product by the next factor.",
                "assumptions": ["Assumes n is defined as a nonnegative integer."],
                "evidence": original,
            }
        ],
        "limitations": [],
    }
    calls: list[dict[str, Any]] = []

    def fake_post(_url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        calls.append(json)
        return _chat_response(response_payload)

    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post", fake_post
    )

    findings = CodeReviewAgent("run-logic").analyze(
        str(tmp_path), _context(tmp_path)
    )

    assert len(calls) == 1
    assert "Language: Python" in calls[0]["messages"][0]["content"]
    finding = next(item for item in findings if item.analysis_source == "ai")
    assert finding.classification == "CONFIRMED"
    assert finding.original_code == original
    assert finding.corrected_code == "    fact *= i"
    ast.parse(finding.corrected_code.strip())
    assert finding.assumptions == ["Assumes n is defined as a nonnegative integer."]
    assert finding.safe_to_apply is False


def test_ai_finding_duplicating_ruff_is_not_counted_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "unused.py"
    original = "value = 1"
    source.write_text(original + "\n", encoding="utf-8")
    _available_model(monkeypatch)
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter",
        lambda _path: [
            {
                "filename": "unused.py",
                "code": "F841",
                "message": "Local variable value is assigned to but never used",
                "location": {"row": 1, "column": 1},
                "end_location": {"row": 1, "column": 10},
            }
        ],
    )
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post",
        lambda *_args, **_kwargs: _chat_response(
            {
                "static_recommendations": [],
                "additional_findings": [
                    {
                        "title": "Unused local variable value",
                        "severity": "LOW",
                        "category": "maintainability",
                        "classification": "CONFIRMED",
                        "line_start": 1,
                        "line_end": 1,
                        "original_code": original,
                        "what_is_wrong": "The local variable value is assigned but never used.",
                        "why_is_wrong": "The unused variable adds dead state.",
                        "recommended_solution": "Remove the unused assignment.",
                        "corrected_code": None,
                        "correction_explanation": "No replacement is needed.",
                        "assumptions": [],
                        "evidence": original,
                    }
                ],
                "limitations": [],
            }
        ),
    )

    findings = CodeReviewAgent("run-dedup").analyze(
        str(tmp_path), _context(tmp_path)
    )

    code_findings = [
        item
        for item in findings
        if item.analysis_source in {"static", "ai"}
    ]
    assert len(code_findings) == 1
    assert code_findings[0].rule_id == "F841"


def test_unsupported_language_reports_limited_parser_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    java = tmp_path / "Example.java"
    java.write_text("class Example { void run() { } }\n", encoding="utf-8")
    _available_model(monkeypatch)
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter",
        lambda _path: pytest.fail("Ruff must not run for Java"),
    )
    prompts: list[str] = []

    def fake_post(_url: str, *, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        prompts.append(json["messages"][0]["content"])
        return _chat_response(
            {
                "static_recommendations": [],
                "additional_findings": [],
                "limitations": ["Java parser is structural only."],
            }
        )

    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post", fake_post
    )

    agent = CodeReviewAgent("run-java")
    findings = agent.analyze(str(tmp_path), _context(tmp_path, "Java"))

    assert prompts and "Language: Java" in prompts[0]
    assert "regex-fallback (partial)" in prompts[0]
    assert any("PARTIAL_ANALYSIS" in item.title for item in findings)
    assert agent.review_metadata["limitations"] == ["Java parser is structural only."]


def test_unsupported_language_is_explicitly_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "example.rb"
    source.write_text("def run\n  true\nend\n", encoding="utf-8")
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.run_ruff_linter",
        lambda _path: pytest.fail("Ruff must not run for Ruby"),
    )
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.get",
        lambda *_args, **_kwargs: pytest.fail("unsupported code must not invoke Ollama"),
    )
    monkeypatch.setattr(
        "src.devopsmind.agents.code_review_agent.httpx.post",
        lambda *_args, **_kwargs: pytest.fail("unsupported code must not invoke Ollama"),
    )

    agent = CodeReviewAgent("run-ruby")
    findings = agent.analyze(str(tmp_path), _context(tmp_path, "Ruby"))

    assert agent.review_metadata["ai_status"] == "NOT_APPLICABLE"
    assert any("Ruby" in item for item in agent.review_metadata["limitations"])
    unsupported = next(
        item for item in findings if "UNSUPPORTED_LANGUAGE" in item.title
    )
    assert "no code-level conclusions were made" in unsupported.description


def test_patch_preview_uses_reviewed_line_without_writing_source(
    tmp_path: Path,
) -> None:
    source = tmp_path / "factorial.py"
    source.write_text("first = 1\n    fact\nlast = 3\n", encoding="utf-8")
    original_bytes = source.read_bytes()

    patch = make_unified_patch(
        "factorial.py",
        "    fact",
        "    fact *= i",
        line_number=2,
    )

    assert "@@ -2,1 +2,1 @@" in patch
    assert "-    fact" in patch
    assert "+    fact *= i" in patch
    assert source.read_bytes() == original_bytes


def _registered_repository(
    database: Path,
    user_id: str,
    name: str,
    run_id: str,
) -> tuple[UserWorkspace, Path]:
    workspace = UserWorkspace(database.parent, user_id)
    repository = workspace.create_repository_directory(name)
    (repository / "app.py").write_text("value = 1\n", encoding="utf-8")
    repository_id = f"repo-{name}"
    workspace.register_repository(
        database, repository_id, name, repository, "test"
    )
    with sqlite3.connect(database) as connection:
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id,
                name,
                "2026-12-18T00:00:00",
                None,
                "COMPLETED",
                user_id,
                repository_id,
            ),
        )
    return workspace, repository


def test_proposed_patch_never_writes_without_confirmation(
    tmp_path: Path,
) -> None:
    database = tmp_path / "data" / "devopsmind.db"
    init_db(database)
    users = UserService(database)
    admin = users.bootstrap_admin("patch-admin", "admin-password")
    user = users.create_user(
        "patch-user", "patch-password", actor_user_id=admin["user_id"]
    )
    _workspace, repository = _registered_repository(
        database, user["user_id"], "patch", "patch-run"
    )
    source = repository / "app.py"
    original_bytes = source.read_bytes()

    with pytest.raises(PermissionError, match="confirmation"):
        apply_review_patch(
            database,
            user_id=user["user_id"],
            run_id="patch-run",
            file_path="app.py",
            original_code="value = 1",
            replacement_code="value = 2",
            reviewed_sha256=hashlib.sha256(original_bytes).hexdigest(),
            confirmed=False,
        )

    assert source.read_bytes() == original_bytes

    patched_path, backup_path = apply_review_patch(
        database,
        user_id=user["user_id"],
        run_id="patch-run",
        file_path="app.py",
        original_code="value = 1",
        replacement_code="value = 2",
        reviewed_sha256=hashlib.sha256(original_bytes).hexdigest(),
        confirmed=True,
    )
    assert patched_path.read_text(encoding="utf-8") == "value = 2\n"
    assert backup_path.read_bytes() == original_bytes


def test_user_cannot_load_another_users_code_review_results(
    tmp_path: Path,
) -> None:
    database = tmp_path / "data" / "devopsmind.db"
    init_db(database)
    users = UserService(database)
    admin = users.bootstrap_admin("isolation-admin", "admin-password")
    user_a = users.create_user(
        "review-user-a", "user-a-password", actor_user_id=admin["user_id"]
    )
    user_b = users.create_user(
        "review-user-b", "user-b-password", actor_user_id=admin["user_id"]
    )
    _workspace, _repository = _registered_repository(
        database, user_b["user_id"], "private", "private-review-run"
    )

    with pytest.raises(AnalysisDataError, match="not found"):
        load_stored_analysis(
            database, "private-review-run", user_id=user_a["user_id"]
        )
    with pytest.raises(PermissionError, match="not owned"):
        apply_review_patch(
            database,
            user_id=user_a["user_id"],
            run_id="private-review-run",
            file_path="app.py",
            original_code="value = 1",
            replacement_code="value = 2",
            reviewed_sha256="unused",
            confirmed=True,
        )


def test_analysis_selection_has_separate_authoritative_state_and_widget_key() -> None:
    app_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "devopsmind"
        / "ui"
        / "app.py"
    )
    tree = ast.parse(app_path.read_text(encoding="utf-8"))
    selection_widget = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "selectbox"
        and any(
            keyword.arg == "key"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "dm_run_selector"
            for keyword in node.keywords
        )
    )
    assert any(keyword.arg == "index" for keyword in selection_widget.keywords)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            continue
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
        )
        assert not any(
            isinstance(target, ast.Subscript)
            and isinstance(target.value, ast.Attribute)
            and target.value.attr == "session_state"
            and isinstance(target.slice, ast.Constant)
            and target.slice.value == "dm_run_selector"
            for target in targets
        )
    assert not any(
        keyword.arg == "key"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == "dm_selected_run"
        for keyword in selection_widget.keywords
    )
