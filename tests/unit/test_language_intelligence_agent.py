import json
import sqlite3
from pathlib import Path

import pytest

from src.devopsmind.agents.language_intelligence_agent import LanguageIntelligenceAgent
from src.devopsmind.agents.code_review_agent import CodeReviewAgent
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.agents.security_agent import SecurityAgent
from src.devopsmind.languages.intelligence import LanguageIntelligencePlanner
from src.devopsmind.analysis_reporting import load_stored_analysis
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.orchestration import graph as graph_module
from src.devopsmind.preprocessing.ast_parser import preprocess_repository

FIXTURES = Path(__file__).parents[1] / "fixtures" / "multilang"
FIXTURE_LANGUAGES = {
    "python": "Python",
    "java": "Java",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "csharp": "C#",
    "go": "Go",
    "c": "C",
    "cpp": "C++",
    "php": "PHP",
    "mixed": None,
}


def test_agent_module_is_only_a_compatibility_alias() -> None:
    assert LanguageIntelligenceAgent is LanguageIntelligencePlanner


@pytest.mark.parametrize(("fixture", "expected_language"), FIXTURE_LANGUAGES.items())
def test_lia_classifies_language_fixtures(fixture: str, expected_language: str | None) -> None:
    repository = FIXTURES / fixture
    preprocessing = preprocess_repository(str(repository))
    result = LanguageIntelligencePlanner().analyze(
        str(repository.resolve()),
        f"run-{fixture}",
        repository,
        file_inventory=preprocessing["inventory"],
        detected_language_candidates=preprocessing["language_profile"]["languages"],
        parsed_results=preprocessing["language_analysis"],
    )

    languages = {item["language"] for item in result["detected_languages"]}
    if expected_language:
        assert expected_language in languages
    else:
        assert {"JavaScript", "TypeScript", "Java"} <= languages
    assert result["parser_selection"]
    assert result["execution_plan"]
    assert result["repository_id"] == str(repository.resolve())
    assert all("file_path" in item for entries in result["parser_selection"].values() for item in entries)


def test_lia_detects_confirmed_framework_build_and_test_evidence(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        json.dumps(
            {
                "packageManager": "pnpm@9.0.0",
                "dependencies": {"react": "^18.0.0", "express": "^4.0.0"},
                "devDependencies": {"vitest": "^1.0.0"},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.ts").write_text("export function app() { return true; }\n", encoding="utf-8")
    preprocessing = preprocess_repository(str(tmp_path))

    result = LanguageIntelligencePlanner().analyze(
        "repo-1",
        "run-1",
        tmp_path,
        file_inventory=preprocessing["inventory"],
        parsed_results=preprocessing["language_analysis"],
    )

    assert result["framework_details"]["React"]["classification"] == "CONFIRMED"
    assert result["framework_details"]["Express"]["classification"] == "CONFIRMED"
    assert result["detected_build_systems"]["Node.js"]["classification"] == "PROBABLE"
    assert result["package_managers"]["pnpm"]["classification"] == "CONFIRMED"
    assert result["test_frameworks"]["Vitest"]["classification"] == "CONFIRMED"


def test_lia_classifies_javascript_and_typescript_together(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"name":"web-app"}', encoding="utf-8")
    (tmp_path / "client.js").write_text("export function start() {}\n", encoding="utf-8")
    (tmp_path / "client.ts").write_text("export function typedStart(): void {}\n", encoding="utf-8")

    result = LanguageIntelligencePlanner().analyze("repo", "mixed-js-ts", tmp_path)
    languages = {item["language"] for item in result["detected_languages"]}
    assert {"JavaScript", "TypeScript"} <= languages
    assert result["project_types"][0]["type"] == "mixed_language_repository"


def test_lia_classifies_java_backend_with_react_frontend(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"react":"^18.0.0"}}', encoding="utf-8"
    )
    (tmp_path / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion></project>",
        encoding="utf-8",
    )
    (tmp_path / "Server.java").write_text(
        "class Server { void start() {} }\n", encoding="utf-8"
    )
    (tmp_path / "App.tsx").write_text(
        "export function App() { return null; }\n", encoding="utf-8"
    )

    result = LanguageIntelligencePlanner().analyze("repo", "java-react", tmp_path)
    languages = {item["language"] for item in result["detected_languages"]}
    assert {"Java", "TypeScript"} <= languages
    assert result["framework_details"]["React"]["classification"] == "CONFIRMED"
    assert {item["type"] for item in result["project_types"]} >= {
        "web_frontend",
        "mixed_language_repository",
    }


def test_lia_classifies_python_backend_with_typescript_frontend(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "backend"\ndependencies = ["fastapi"]\n',
        encoding="utf-8",
    )
    (tmp_path / "main.py").write_text("def run():\n    return True\n", encoding="utf-8")
    (tmp_path / "frontend.ts").write_text(
        "export function render(): void {}\n", encoding="utf-8"
    )

    result = LanguageIntelligencePlanner().analyze("repo", "python-ts", tmp_path)
    languages = {item["language"] for item in result["detected_languages"]}
    assert {"Python", "TypeScript"} <= languages
    assert result["framework_details"]["FastAPI"]["classification"] == "CONFIRMED"
    assert "Python" in result["tool_availability"]


def test_lia_reports_missing_parser_and_tools(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    preprocessing = preprocess_repository(str(tmp_path))
    result = LanguageIntelligencePlanner().analyze(
        "repo-1",
        "run-1",
        tmp_path,
        file_inventory=preprocessing["inventory"],
        parser_registry={},
        tool_availability_registry={"Python": {"ruff": False, "bandit": False}},
    )

    parser = result["parser_selection"]["Python"][0]
    assert parser["parser_available"] is False
    assert result["capability_matrix"]["Python"]["parsing"]["status"] == "FAIL"
    assert result["missing_tools"]["Python"] == ["bandit", "ruff"]


def test_lia_reports_missing_tools_without_claiming_analysis(tmp_path: Path) -> None:
    (tmp_path / "service.go").write_text("package service\n", encoding="utf-8")
    result = LanguageIntelligencePlanner().analyze(
        "repo",
        "missing-tools",
        tmp_path,
        tool_availability_registry={"Go": {"go": False, "golangci-lint": False}},
    )
    assert result["missing_tools"]["Go"] == ["go", "golangci-lint"]
    assert result["capability_matrix"]["Go"]["code_review"]["status"] == "PARTIAL"
    assert result["capability_matrix"]["Go"]["parsing"]["status"] == "PARTIAL"


def test_agents_report_missing_python_tools_without_running_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "module.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    context = {
        "detected_languages": [
            {"language": "Python", "file_count": 1, "confidence": 1.0}
        ],
        "tool_availability": {
            "Python": {"ruff": False, "bandit": False, "pytest": False}
        },
    }

    def unexpected_execution(*args, **kwargs):
        raise AssertionError("Unavailable tool was executed")

    monkeypatch.setattr("src.devopsmind.agents.code_review_agent.run_ruff_linter", unexpected_execution)
    monkeypatch.setattr("src.devopsmind.agents.security_agent.run_bandit_scanner", unexpected_execution)
    review_findings = CodeReviewAgent("run").analyze(str(tmp_path), context)
    security_findings = SecurityAgent("run").analyze(str(tmp_path), context)
    assert any("Missing Python analysis tools" in finding.title for finding in review_findings)
    assert any("Missing Python security tools" in finding.title for finding in security_findings)


def test_lia_handles_malformed_and_empty_repositories(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{ malformed", encoding="utf-8")
    (tmp_path / "app.js").write_text("function start() {}\n", encoding="utf-8")
    result = LanguageIntelligencePlanner().analyze("repo", "malformed", tmp_path)
    assert result["status"] == "PARTIAL"
    assert result["manifest_diagnostics"][0]["path"] == "package.json"

    empty = tmp_path / "empty"
    empty.mkdir()
    empty_result = LanguageIntelligencePlanner().analyze("repo", "empty", empty)
    assert empty_result["detected_languages"] == []
    assert empty_result["project_types"][0]["type"] == "unknown_or_empty"
    assert empty_result["execution_plan"] == [
        {
            "target": "repository",
            "actions": [
                {
                    "agent": "cicd",
                    "action": "use_detected_build_systems_as_workflow_context",
                    "build_systems": [],
                }
            ],
        }
    ]

    unknown = tmp_path / "unknown"
    unknown.mkdir()
    (unknown / "module.rs").write_text("fn main() {}\n", encoding="utf-8")
    unknown_result = LanguageIntelligencePlanner().analyze("repo", "unknown", unknown)
    assert unknown_result["detected_languages"] == []
    assert unknown_result["capability_matrix"] == {}

    manifest_only = tmp_path / "manifest-only"
    manifest_only.mkdir()
    (manifest_only / "package.json").write_text('{"name":"empty-package"}', encoding="utf-8")
    probable = LanguageIntelligencePlanner().analyze(
        "repo", "manifest-only", manifest_only
    )
    assert {
        item["classification"] for item in probable["detected_languages"]
    } == {"PROBABLE"}
    assert all(item["file_count"] == 0 for item in probable["detected_languages"])


def test_lia_marks_parser_failures_partial(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    preprocessing = preprocess_repository(str(tmp_path))
    result = LanguageIntelligencePlanner().analyze(
        "repo",
        "parse-error",
        tmp_path,
        file_inventory=preprocessing["inventory"],
        parsed_results=preprocessing["language_analysis"],
    )
    assert result["capability_matrix"]["Python"]["parsing"]["status"] == "PARTIAL"


def test_lia_failure_keeps_graph_state_and_records_diagnostic(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args, **kwargs):
        raise RuntimeError("planning failed")

    monkeypatch.setattr(
        graph_module.LanguageIntelligencePlanner, "analyze", fail
    )
    state = {
        "run_id": "run-1",
        "repository_id": "repo-1",
        "analysis_run_id": "run-1",
        "target_path": str(FIXTURES / "python"),
        "findings": [],
        "graph_metadata": {"kept": True},
        "status": "RUNNING",
        "preprocessing": {"inventory": [], "language_profile": {}},
    }

    result = graph_module.run_language_intelligence_planning_node(state)
    assert result["graph_metadata"] == {"kept": True}
    assert result["language_intelligence"]["status"] == "FAILED"
    assert result["language_diagnostics"][0]["message"] == "planning failed"
    assert "language_intelligence" not in result.get("agent_status", {})


def test_planning_preserves_existing_language_state_values() -> None:
    repository = FIXTURES / "python"
    preprocessing = preprocess_repository(str(repository))
    state = {
        "run_id": "state-preservation",
        "repository_id": "existing-repository-id",
        "analysis_run_id": "existing-analysis-id",
        "target_path": str(repository),
        "findings": [],
        "graph_metadata": {},
        "status": "RUNNING",
        "detected_languages": ["preexisting"],
        "capability_matrix": {"preexisting": {"rag": {"status": "PASS"}}},
        "language_diagnostics": [{"message": "preexisting diagnostic"}],
        "preprocessing": {
            "inventory": preprocessing["inventory"],
            "language_profile": preprocessing["language_profile"],
            "available_tools": preprocessing["available_tools"],
        },
        "language_analysis_results": preprocessing["language_analysis"],
    }

    result = graph_module.run_language_intelligence_planning_node(state)

    assert result["repository_id"] == "existing-repository-id"
    assert result["analysis_run_id"] == "existing-analysis-id"
    assert result["detected_languages"] == ["preexisting"]
    assert result["capability_matrix"] == {
        "preexisting": {"rag": {"status": "PASS"}}
    }
    assert result["language_diagnostics"] == [
        {"message": "preexisting diagnostic"}
    ]


def test_lia_results_persist_with_repository_and_run_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "analysis.sqlite"
    monkeypatch.setattr(graph_module.settings, "DB_PATH", database)
    state = {
        "run_id": "run-1",
        "repository_id": "repo-1",
        "analysis_run_id": "run-1",
        "target_path": str(FIXTURES / "python"),
        "findings": [],
        "graph_metadata": {},
        "status": "RUNNING",
        "language_intelligence": {
            "repository_id": "repo-1",
            "analysis_run_id": "run-1",
            "detected_languages": [{"language": "Python"}],
            "detected_frameworks": [],
            "detected_build_systems": {},
            "parser_selection": {},
            "tool_availability": {},
            "capability_matrix": {},
            "execution_plan": [],
            "diagnostics": [],
        },
    }

    graph_module.persist_results_node(state)

    with sqlite3.connect(database) as connection:
        row = connection.execute(
            """SELECT repository_id, detected_languages_json, project_types_json
               FROM language_intelligence_results WHERE analysis_run_id = ?""",
            ("run-1",),
        ).fetchone()
    assert row is not None
    assert row[0] == "repo-1"
    assert json.loads(row[1]) == [{"language": "Python"}]
    assert json.loads(row[2]) == []
    loaded = load_stored_analysis(database, "run-1")
    integrations = loaded["artifacts"]["integrations"]["content"]
    assert integrations["language_intelligence"]["detected_languages"] == [
        {"language": "Python"}
    ]
    with sqlite3.connect(database) as connection:
        integration_json = connection.execute(
            "SELECT content_json FROM analysis_artifacts WHERE run_id = ? AND artifact_type = 'integrations'",
            ("run-1",),
        ).fetchone()[0]
    assert "language_intelligence" not in json.loads(integration_json)


def test_language_intelligence_schema_migration_preserves_existing_rows(
    tmp_path: Path,
) -> None:
    database = tmp_path / "legacy.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE language_intelligence_results (
                analysis_run_id TEXT PRIMARY KEY,
                repository_id TEXT NOT NULL,
                detected_languages_json TEXT NOT NULL,
                frameworks_json TEXT NOT NULL,
                build_systems_json TEXT NOT NULL,
                parser_selection_json TEXT NOT NULL,
                tool_availability_json TEXT NOT NULL,
                capability_matrix_json TEXT NOT NULL,
                execution_plan_json TEXT NOT NULL,
                diagnostics_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            """INSERT INTO language_intelligence_results VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "existing-run",
                "existing-repo",
                '[{"language":"Java"}]',
                "[]",
                "{}",
                "{}",
                "{}",
                "{}",
                "[]",
                "[]",
                "2026-12-16T00:00:00",
            ),
        )

    init_db(database)

    with sqlite3.connect(database) as connection:
        row = connection.execute(
            """SELECT repository_id, detected_languages_json,
                      project_types_json, framework_details_json
               FROM language_intelligence_results WHERE analysis_run_id = ?""",
            ("existing-run",),
        ).fetchone()
    assert row == ("existing-repo", '[{"language":"Java"}]', "[]", "{}")


def test_langgraph_runs_language_planning_before_engineering_agents() -> None:
    compiled = graph_module.build_devops_graph()
    edges = {
        (edge.source, edge.target) for edge in compiled.get_graph().edges
    }
    assert ("preprocessing", "language_planning") in edges
    assert ("language_planning", "code_review") in edges
    assert "language_intelligence" not in {
        node.name for node in compiled.get_graph().nodes.values()
    }
    all_agents_graph = graph_module.build_devops_graph(skip_test_execution=False)
    graph_node_names = {
        node.name for node in all_agents_graph.get_graph().nodes.values()
    }
    assert {
        "code_review",
        "security",
        "architecture",
        "test_gen",
        "cicd",
        "log_analysis",
        "documentation",
        "diagnosis",
        "report",
        "language_planning",
    } <= graph_node_names


def test_test_generation_selects_supported_python_framework(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    selected_frameworks: list[str] = []

    class FakeTestGeneration:
        def __init__(self, run_id: str) -> None:
            assert run_id == "test-run"
            self.execution_results = [{"status": "passed"}]

        def generate_and_execute_tests(
            self, target_path: str, *, test_framework: str
        ) -> list[object]:
            assert target_path == "repo"
            selected_frameworks.append(test_framework)
            return []

    monkeypatch.setattr(
        graph_module, "TestGenerationAgent", FakeTestGeneration
    )
    state = {
        "run_id": "test-run",
        "target_path": "repo",
        "findings": [],
        "language_intelligence": {
            "detected_languages": [
                {"language": "Python", "file_count": 1}
            ],
            "test_frameworks": {
                "JUnit": {"languages": ["Java"]},
                "pytest": {"languages": ["Python"]},
            },
        },
    }

    graph_module.run_test_gen_node(state)

    assert selected_frameworks == ["pytest"]
    assert state["agent_status"]["test_generation"]["status"] == "COMPLETED"


def test_test_generation_skips_unsupported_python_framework(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UnexpectedTestGeneration:
        def __init__(self, run_id: str) -> None:
            raise AssertionError("Unsupported framework should not run generation")

    monkeypatch.setattr(
        graph_module, "TestGenerationAgent", UnexpectedTestGeneration
    )
    state = {
        "run_id": "test-run",
        "target_path": "repo",
        "findings": [],
        "language_intelligence": {
            "detected_languages": [
                {"language": "Python", "file_count": 1}
            ],
            "test_frameworks": {
                "unittest": {"languages": ["Python"]}
            },
        },
    }

    graph_module.run_test_gen_node(state)

    assert state["test_execution"][0]["status"] == "unsupported_framework"
    assert state["agent_status"]["test_generation"]["status"] == "SKIPPED"


def test_log_analysis_uses_language_context() -> None:
    from src.devopsmind.agents.log_agent import LogAnalysisAgent

    agent = LogAnalysisAgent("log-run")
    prompts: list[str] = []

    class FakeLLM:
        def invoke(self, prompt: str) -> str:
            prompts.append(prompt)
            return "The build failed in the Java service."

    agent.llm = FakeLLM()
    findings = agent.analyze_content(
        "ERROR: build failed",
        "build.log",
        language_context={
            "detected_languages": [{"language": "Java"}],
            "detected_frameworks": [{"name": "Spring Boot"}],
            "detected_build_systems": {"Maven": {}},
        },
    )

    assert "Java" in prompts[0]
    assert "Spring Boot" in prompts[0]
    assert findings[0].evidence["repository_technology_context"] == {
        "languages": ["Java"],
        "frameworks": ["Spring Boot"],
        "build_systems": ["Maven"],
    }


def test_architecture_consumes_normalized_parser_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.devopsmind.agents import architecture_agent

    repository = FIXTURES / "java"
    preprocessing = preprocess_repository(str(repository))

    def parser_must_not_run(*args, **kwargs):
        raise AssertionError("Architecture reran the language parser")

    monkeypatch.setattr(architecture_agent, "ANALYZERS", {"Java": parser_must_not_run})
    graph, _, errors = architecture_agent.build_architecture_graph(
        repository, preprocessing["language_analysis"]
    )
    assert any(node.get("name") == "HealthService" for _, node in graph.nodes(data=True))
    assert errors == []


def test_rag_consumes_lia_language_and_framework_metadata(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"react":"^18.0.0"}}', encoding="utf-8"
    )
    (tmp_path / "App.tsx").write_text(
        "export function App() { return 'React component'; }\n",
        encoding="utf-8",
    )
    preprocessing = preprocess_repository(str(tmp_path))
    language_context = LanguageIntelligencePlanner().analyze(
        "repo",
        "rag-run",
        tmp_path,
        file_inventory=preprocessing["inventory"],
        parsed_results=preprocessing["language_analysis"],
    )

    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, 0.0]

    database = tmp_path / "rag.sqlite"
    rag = DocumentationRAGAgent(database, FakeEmbedder())
    result = rag.index_and_retrieve(
        tmp_path,
        "React component",
        analysis_run_id="rag-run",
        language_context=language_context,
    )

    assert result["chunks_indexed"] > 0
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            """SELECT language, framework FROM knowledge_chunks
               WHERE source_path = 'App.tsx' AND is_active = 1"""
        ).fetchone()
    assert row == ("TypeScript", "React")
