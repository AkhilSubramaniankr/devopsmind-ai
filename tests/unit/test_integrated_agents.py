import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest

from src.devopsmind.agents.cicd_agent import CICDMonitoringAgent
from src.devopsmind.agents.diagnosis_agent import IssueDiagnosisAgent
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.agents.test_gen_agent import TestGenerationAgent as GenerationAgent
from src.devopsmind.analysis_reporting import load_stored_analysis
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.orchestration import graph as graph_module
from src.devopsmind.preprocessing.ast_parser import preprocess_repository
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text


def test_cicd_agent_uses_gh_metadata_and_reports_actual_failed_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = json.dumps(
        [
            {
                "databaseId": 15,
                "workflowName": "CI",
                "displayTitle": "unit tests",
                "status": "completed",
                "conclusion": "failure",
                "event": "push",
                "createdAt": "2026-01-01",
                "updatedAt": "2026-01-02",
                "url": "https://github.com/owner/project/actions/runs/15",
            }
        ]
    )

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["check"] is False
        if command[2] == "list":
            assert command[:4] == ["gh", "run", "list", "--repo"]
            return subprocess.CompletedProcess(command, 0, output, "")
        assert command[2:4] == ["view", "15"]
        if command[-1] == "--log-failed":
            kwargs["stdout"].write(b"pytest failed\n")
            return subprocess.CompletedProcess(command, 0, None, b"")
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "jobs": [
                        {
                            "name": "pytest",
                            "status": "completed",
                            "conclusion": "failure",
                            "url": "https://github.com/owner/project/actions/runs/15/job/1",
                            "steps": [
                                {
                                    "name": "Run tests",
                                    "status": "completed",
                                    "conclusion": "failure",
                                }
                            ],
                        }
                    ]
                }
            ),
            "",
        )

    monkeypatch.setattr("src.devopsmind.agents.cicd_agent.subprocess.run", fake_run)
    result = CICDMonitoringAgent("analysis-1").analyze("owner/project")

    assert result["status"] == "COMPLETED"
    assert result["runs"][0]["databaseId"] == 15
    assert result["runs"][0]["jobs"][0]["name"] == "pytest"
    assert result["failed_logs"][0]["content"] == "pytest failed\n"
    assert result["failed_logs"][0]["truncated"] is False
    assert result["findings"][0].severity == "HIGH"
    assert "Failed job(s): pytest" in result["findings"][0].description
    assert "failure" in result["findings"][0].description


def test_cicd_agent_marks_no_runs_and_rejects_command_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.devopsmind.agents.cicd_agent.subprocess.run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "[]", ""),
    )
    assert CICDMonitoringAgent("run").analyze("owner/project")["status"] == "NO DATA"
    with pytest.raises(ValueError, match="owner/repository"):
        CICDMonitoringAgent("run").analyze("owner/project && whoami")


def _write_workflow(repository: Path) -> Path:
    workflow_dir = repository / ".github" / "workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "ci.yml").write_text(
        "name: CI\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
        encoding="utf-8",
    )
    return workflow_dir


def test_cicd_discovers_workflows_and_filters_runs_by_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_workflow(tmp_path)
    output = json.dumps(
        [
            {
                "databaseId": 15,
                "workflowName": "CI",
                "displayTitle": "unit tests",
                "status": "completed",
                "conclusion": "success",
                "event": "push",
                "createdAt": "2026-01-01",
                "updatedAt": "2026-01-02",
                "url": "https://github.com/owner/project/actions/runs/15",
            }
        ]
    )
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr("src.devopsmind.agents.cicd_agent.subprocess.run", fake_run)
    result = CICDMonitoringAgent("run").analyze(
        "owner/project", repository_path=tmp_path, branch="feature/ci"
    )

    assert result["status"] == "COMPLETED"
    assert result["workflow_count"] == 1
    assert result["workflows"][0]["path"] == ".github/workflows/ci.yml"
    assert result["runs"][0]["conclusion"] == "success"
    assert commands[0][-2:] == ["--branch", "feature/ci"]


def test_cicd_distinguishes_no_workflows_and_no_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = CICDMonitoringAgent("run")
    without_workflows = agent.analyze("owner/project", repository_path=tmp_path)
    assert without_workflows["status"] == "NOT CONFIGURED"
    assert without_workflows["reason"] == "NO_WORKFLOWS"

    _write_workflow(tmp_path)
    monkeypatch.setattr(
        "src.devopsmind.agents.cicd_agent.subprocess.run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 0, "[]", ""
        ),
    )
    no_runs = agent.analyze("owner/project", repository_path=tmp_path)
    assert no_runs["status"] == "NO DATA"
    assert no_runs["workflow_count"] == 1


def test_cicd_reports_access_denied_without_exposing_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_workflow(tmp_path)
    def denied(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command, 1, "", "HTTP 403: Resource not accessible by integration"
        )

    monkeypatch.setattr("src.devopsmind.agents.cicd_agent.subprocess.run", denied)
    result = CICDMonitoringAgent("run").analyze(
        "owner/project", repository_path=tmp_path
    )
    assert result["status"] == "FAILED"
    assert result["reason"] == "ACCESS_DENIED"
    assert "403" in result["error"]


def test_diagnosis_links_findings_only_with_shared_file_evidence() -> None:
    findings = [
        {
            "id": "1",
            "severity": "MEDIUM",
            "agent_name": "CodeReviewAgent",
            "file_path": "src/app.py",
            "title": "style",
            "description": "",
        },
        {
            "id": "2",
            "severity": "HIGH",
            "agent_name": "SecurityAgent",
            "file_path": "src/app.py",
            "title": "unsafe input",
            "description": "",
        },
        {
            "id": "3",
            "severity": "LOW",
            "agent_name": "LogAnalysisAgent",
            "file_path": "logs/app.log",
            "title": "timeout",
            "description": "",
        },
    ]

    result = IssueDiagnosisAgent().analyze(findings)

    assert len(result["correlations"]) == 1
    assert result["correlations"][0]["relation"] == "same_file"
    assert result["root_cause_candidates"][0]["candidate_finding_id"] == "2"
    assert (
        "not proof of causation" in result["root_cause_candidates"][0]["interpretation"]
    )


def test_documentation_rag_indexes_local_docs_and_masks_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[float(len(text)), 1.0] for text in texts]

        def embed_query(self, text: str) -> list[float]:
            return [float(len(text)), 1.0]

    database = tmp_path / "state.db"
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", database)
    init_db()

    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text(
        "Setup and test instructions. api_key = 'local-secret-value'\n",
        encoding="utf-8",
    )
    result = DocumentationRAGAgent(database, FakeEmbedder()).index_and_retrieve(
        project, "test instructions"
    )

    assert result["status"] == "COMPLETED"
    assert result["chunks_indexed"] == 1
    assert "[REDACTED]" in result["matches"][0]["content"]
    with sqlite3.connect(database) as connection:
        content = connection.execute("SELECT content FROM knowledge_chunks").fetchone()[
            0
        ]
    assert "local-secret-value" not in content


def test_documentation_rag_returns_no_data_and_deactivates_stale_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, float(len(text))] for text in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, float(len(text))]

    database = tmp_path / "state.db"
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", database)
    init_db()
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("Project usage documentation", encoding="utf-8")
    agent = DocumentationRAGAgent(database, FakeEmbedder())
    assert agent.index_and_retrieve(project, "usage")["status"] == "COMPLETED"

    (project / "README.md").unlink()
    result = agent.index_and_retrieve(project, "usage")
    assert result["status"] == "NO DATA"
    with sqlite3.connect(database) as connection:
        active = connection.execute(
            "SELECT count(*) FROM knowledge_chunks WHERE is_active = 1"
        ).fetchone()[0]
    assert active == 0


def test_documentation_rag_embedding_failure_is_actionable_and_keeps_old_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class WorkingEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 1.0] for _ in texts]

        def embed_query(self, _text: str) -> list[float]:
            return [1.0, 1.0]

    class FailingEmbedder:
        def embed_documents(self, _texts: list[str]) -> list[list[float]]:
            raise RuntimeError("local model unavailable")

        def embed_query(self, _text: str) -> list[float]:
            raise AssertionError("query embedding should not be attempted")

    database = tmp_path / "state.db"
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", database)
    init_db()
    project = tmp_path / "project"
    project.mkdir()
    document = project / "README.md"
    document.write_text("Old indexed setup instructions", encoding="utf-8")
    assert DocumentationRAGAgent(database, WorkingEmbedder()).index_and_retrieve(
        project, "setup"
    )["status"] == "COMPLETED"
    document.write_text("New setup instructions", encoding="utf-8")

    with pytest.raises(RuntimeError, match="ollama pull"):
        DocumentationRAGAgent(database, FailingEmbedder()).index_and_retrieve(
            project, "setup"
        )
    with sqlite3.connect(database) as connection:
        active_content = connection.execute(
            "SELECT content FROM knowledge_chunks WHERE is_active = 1"
        ).fetchone()[0]
    assert active_content == "Old indexed setup instructions"


def test_documentation_rag_extracts_pdf_text_and_retrieves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            assert "PDF deployment documentation" in texts[0]
            return [[1.0, 2.0] for _ in texts]

        def embed_query(self, _text: str) -> list[float]:
            return [1.0, 2.0]

    database = tmp_path / "state.db"
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(settings, "DB_PATH", database)
    init_db()
    project = tmp_path / "project"
    project.mkdir()
    pdf_content = b"BT /F1 18 Tf 72 720 Td (PDF deployment documentation) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(pdf_content)).encode()
        + b" >>\nstream\n"
        + pdf_content
        + b"\nendstream",
    ]
    pdf_bytes = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf_bytes))
        pdf_bytes.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref_offset = len(pdf_bytes)
    pdf_bytes.extend(f"xref\n0 {len(offsets)}\n".encode())
    pdf_bytes.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf_bytes.extend(f"{offset:010d} 00000 n \n".encode())
    pdf_bytes.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    (project / "operations.pdf").write_bytes(pdf_bytes)

    result = DocumentationRAGAgent(database, FakeEmbedder()).index_and_retrieve(
        project, "deployment"
    )
    assert result["status"] == "COMPLETED"
    assert result["matches"][0]["source_path"] == "operations.pdf"
    assert "PDF deployment documentation" in result["matches"][0]["content"]


def test_documentation_failure_is_reported_and_persisted_by_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingDocumentation:
        def index_and_retrieve(self, _path: str, _query: str, **_kwargs: Any) -> dict[str, Any]:
            raise RuntimeError(
                "Could not create document embeddings with local Ollama model "
                "'nomic-embed-text'. Confirm Ollama is running."
            )

    database = tmp_path / "state.db"
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(settings, "DB_PATH", database)
    init_db(database)
    monkeypatch.setattr(
        graph_module, "DocumentationRAGAgent", FailingDocumentation
    )
    repository = tmp_path / "repository"
    repository.mkdir()
    state: graph_module.DevOpsState = {
        "run_id": "rag-failure-run",
        "target_path": str(repository),
        "log_path": "",
        "findings": [],
        "graph_metadata": {},
        "status": "RUNNING",
    }

    graph_module.run_documentation_node(state)
    graph_module.run_report_node(state)
    graph_module.persist_results_node(state)

    assert state["status"] == "FAILED"
    assert state["agent_status"]["documentation_rag"]["status"] == "FAILED"
    assert "Confirm Ollama is running" in state["documentation"]["error"]
    stored = load_stored_analysis(database, "rag-failure-run")
    integrations = stored["artifacts"]["integrations"]["content"]
    assert integrations["documentation"]["status"] == "FAILED"
    assert integrations["agent_status"]["documentation_rag"]["status"] == "FAILED"
    assert integrations["agent_status"]["sqlite_persistence"]["status"] == "COMPLETED"
    assert stored["artifacts"]["report"]["content"]["analysis_status"] == "FAILED"
    assert "Documentation retrieval" in stored["artifacts"]["report"]["text"]
    assert "Confirm Ollama is running" in stored["artifacts"]["report"]["text"]


def test_reports_mask_common_secret_formats() -> None:
    assert (
        redact_sensitive_text("token=gho_example1234567890 Bearer abcdef123")
        == "token=[REDACTED] Bearer [REDACTED]"
    )


def test_settings_reject_remote_ollama_endpoint() -> None:
    from src.devopsmind.config import Settings

    with pytest.raises(ValueError, match="local Ollama"):
        Settings(OLLAMA_BASE_URL="https://example.invalid")


def test_preprocessor_inventories_supported_files_and_extracts_ast(
    tmp_path: Path,
) -> None:
    (tmp_path / "README.md").write_text("# Docs\n", encoding="utf-8")
    (tmp_path / "module.py").write_text(
        "import os\n\ndef run(value):\n    return value\n", encoding="utf-8"
    )
    (tmp_path / "unsupported.bin").write_bytes(b"\x00")

    result = preprocess_repository(str(tmp_path))

    assert result["file_count"] == 3
    assert result["supported_file_count"] == 2
    assert result["python_file_count"] == 1
    assert result["python_ast"][0]["functions"][0]["name"] == "run"


def test_generated_tests_are_not_run_on_the_host_without_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.devopsmind.agents.test_gen_agent as module

    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    monkeypatch.setattr(settings, "TEST_SANDBOX_IMAGE", "")
    agent = GenerationAgent("run")
    agent.llm = type(
        "FakeLLM",
        (),
        {"invoke": lambda _self, _prompt: "def test_value(): assert True"},
    )()
    monkeypatch.setattr(
        agent,
        "extract_target_functions",
        lambda _path: [
            {
                "name": "value",
                "file_path": "module.py",
                "code_snippet": "def value(): return True",
            }
        ],
    )
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail(
            "generated Python must not run on the host"
        ),
    )

    findings = agent.generate_and_execute_tests(str(tmp_path))

    assert findings == []
    assert agent.execution_results[0]["status"] == "not_configured"
    assert list(agent.sandbox_dir.glob("test_value_*.py"))


def test_generated_tests_use_restricted_docker_runner_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.devopsmind.agents.test_gen_agent as module

    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    monkeypatch.setattr(settings, "TEST_SANDBOX_IMAGE", "devopsmind-test:local")
    agent = GenerationAgent("run")
    agent.llm = type(
        "FakeLLM",
        (),
        {"invoke": lambda _self, _prompt: "def test_value(): assert True"},
    )()
    monkeypatch.setattr(
        agent,
        "extract_target_functions",
        lambda _path: [
            {
                "name": "value",
                "file_path": "module.py",
                "code_snippet": "def value(): return True",
            }
        ],
    )
    commands: list[list[str]] = []

    def fake_run(
        command: list[str], **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "passed", "")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    findings = agent.generate_and_execute_tests(str(tmp_path))

    assert findings == []
    assert agent.execution_results[0]["status"] == "passed"
    assert commands[0][0:2] == ["docker", "run"]
    assert "--network=none" in commands[0]
    assert "--read-only" in commands[0]
    assert "--cap-drop=ALL" in commands[0]
    assert "pytest" in commands[0]


def test_graph_integrates_agents_reports_and_persists_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "state.db"
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "DB_PATH", database)
    target = tmp_path / "project"
    target.mkdir()
    log = tmp_path / "build.log"
    log.write_text("All jobs passed\n", encoding="utf-8")

    class FakeCodeReview:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id
            self.review_metadata = {
                "analysis_source": "static",
                "ai_status": "NOT_APPLICABLE",
                "model": "test-model",
                "files_reviewed": 0,
                "invocations": 0,
                "limitations": [],
            }

        def analyze(
            self, _path: str, _language_context: Any = None
        ) -> list[Finding]:
            return [
                Finding(
                    id="code-1",
                    run_id=self.run_id,
                    agent_name="CodeReviewAgent",
                    severity="MEDIUM",
                    file_path="src/main.py",
                    title="Style issue",
                    description="Detected by Ruff",
                )
            ]

    class FakeSecurity:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        def analyze(
            self, _path: str, _language_context: Any = None
        ) -> list[Finding]:
            return [
                Finding(
                    id="security-1",
                    run_id=self.run_id,
                    agent_name="SecurityAgent",
                    severity="HIGH",
                    file_path="src/main.py",
                    title="Unsafe input",
                    description="Detected by Bandit",
                )
            ]

    class FakeArchitecture:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        def analyze(
            self,
            _path: str,
            _language_analysis: Any = None,
            _language_context: Any = None,
        ) -> tuple[list[Finding], dict[str, Any]]:
            return [], {
                "node_count": 1,
                "edge_count": 0,
                "cycles_count": 0,
                "parse_error_count": 0,
                "modules": [],
                "edges": [],
                "cycles": [],
                "parse_errors": [],
            }

    class FakeCICD:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        def analyze(
            self,
            _repository: str | None,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            return {
                "status": "NOT CONFIGURED",
                "repository": None,
                "runs": [],
                "error": None,
            }

    class FakeLog:
        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        def analyze(self, _path: str, **_kwargs: Any) -> list[Finding]:
            return []

    class FakeDocumentation:
        def __init__(self) -> None:
            pass

        def index_and_retrieve(self, _path: str, _query: str, **_kwargs: Any) -> dict[str, Any]:
            return {"status": "NO DATA", "chunks_indexed": 0, "matches": []}

    monkeypatch.setattr(graph_module, "CodeReviewAgent", FakeCodeReview)
    monkeypatch.setattr(graph_module, "SecurityAgent", FakeSecurity)
    monkeypatch.setattr(graph_module, "ArchitectureAgent", FakeArchitecture)
    monkeypatch.setattr(graph_module, "CICDMonitoringAgent", FakeCICD)
    monkeypatch.setattr(graph_module, "LogAnalysisAgent", FakeLog)
    monkeypatch.setattr(graph_module, "DocumentationRAGAgent", FakeDocumentation)

    initial_state = {
            "run_id": "integration-test",
            "target_path": str(target),
            "log_path": str(log),
            "findings": [],
            "graph_metadata": {},
            "status": "RUNNING",
            "repository_url": "https://github.com/acme/project",
            "repository_branch": "feature/ui-refresh",
        }
    result: dict[str, Any] = {}
    progress: list[str] = []
    for update in graph_module.build_devops_graph().stream(
        initial_state, stream_mode="updates"
    ):
        for node_name, node_state in update.items():
            progress.append(node_name)
            result.update(node_state)

    assert result["status"] == "COMPLETED"
    assert result["agent_status"]["documentation_rag"]["status"] == "NO DATA"
    assert result["agent_status"]["cicd"]["status"] == "NOT CONFIGURED"
    assert result["agent_status"]["sqlite_persistence"]["status"] == "COMPLETED"
    assert "duration_ms" in result["agent_status"]["code_review"]
    assert progress == [
        "preprocessing",
        "language_planning",
        "code_review",
        "security",
        "architecture",
        "cicd",
        "log_analysis",
        "documentation",
        "diagnosis",
        "report",
        "persist",
    ]
    assert (
        result["diagnosis"]["root_cause_candidates"][0]["candidate_finding_id"]
        == "security-1"
    )
    assert result["report"]["total_findings"] == 2
    with sqlite3.connect(database) as connection:
        artifacts = {
            row[0]: json.loads(row[1])
            for row in connection.execute(
                "SELECT artifact_type, content_json FROM analysis_artifacts"
            )
        }
    assert {"integrations", "report"} == set(artifacts)
    assert artifacts["report"]["analysis_status"] == "COMPLETED"
    stored = load_stored_analysis(database, "integration-test")
    assert stored["artifacts"]["integrations"]["content"]["repository"] == {
        "url": "https://github.com/acme/project",
        "branch": "feature/ui-refresh",
    }
    assert stored["artifacts"]["integrations"]["content"]["diagnosis"][
        "root_cause_candidates"
    ][0]["candidate_finding_id"] == "security-1"
    stored_status = stored["artifacts"]["integrations"]["content"]["agent_status"]
    stored_integrations = stored["artifacts"]["integrations"]["content"]
    assert stored_integrations["analysis_target"] == {
        "path": str(target.resolve()),
        "display_name": "project",
        "scope": "selected_repository",
    }
    assert stored_integrations["analysis_timestamp"]
    assert stored_status["documentation_rag"]["status"] == "NO DATA"
    assert stored_status["cicd"]["status"] == "NOT CONFIGURED"
    assert stored_status["sqlite_persistence"]["status"] == "COMPLETED"
    assert {
        item["file_path"] for item in stored["findings"]
    } == {"src/main.py"}
