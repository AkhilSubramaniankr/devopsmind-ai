import json
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, NotRequired, TypedDict

import httpx
from langgraph.graph import END, StateGraph
from ollama import ResponseError

from src.devopsmind.agents.architecture_agent import ArchitectureAgent
from src.devopsmind.agents.cicd_agent import CICDMonitoringAgent
from src.devopsmind.agents.code_review_agent import CodeReviewAgent
from src.devopsmind.agents.diagnosis_agent import IssueDiagnosisAgent
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.agents.log_agent import LogAnalysisAgent
from src.devopsmind.agents.report_agent import ReportGenerationAgent
from src.devopsmind.agents.security_agent import SecurityAgent
from src.devopsmind.agents.test_gen_agent import TestGenerationAgent
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.languages.intelligence import LanguageIntelligencePlanner
from src.devopsmind.preprocessing.ast_parser import preprocess_repository
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text
from src.devopsmind.utils.finding_provenance import normalize_finding_provenance


# Define Shared State across Graph Nodes
class DevOpsState(TypedDict):
    run_id: str
    user_id: NotRequired[str]
    repository_id: NotRequired[str]
    analysis_run_id: NotRequired[str]
    detected_languages: NotRequired[list[str]]
    detected_frameworks: NotRequired[list[dict[str, Any]]]
    detected_build_systems: NotRequired[dict[str, Any]]
    project_types: NotRequired[list[dict[str, Any]]]
    language_analysis_plan: NotRequired[list[dict[str, Any]]]
    parser_selection: NotRequired[dict[str, Any]]
    tool_availability: NotRequired[dict[str, Any]]
    capability_matrix: NotRequired[dict[str, Any]]
    language_diagnostics: NotRequired[list[dict[str, Any]]]
    language_intelligence: NotRequired[dict[str, Any]]
    language_analysis_results: NotRequired[list[dict[str, Any]]]
    parsed_source_metadata: NotRequired[dict[str, Any]]
    code_review_metadata: NotRequired[dict[str, Any]]
    architecture_results: NotRequired[dict[str, Any]]
    rag_status: NotRequired[str]
    rag_indexing_results: NotRequired[dict[str, Any]]
    rag_retrieval_results: NotRequired[dict[str, Any]]
    target_path: str
    log_path: str
    findings: list[Finding]
    graph_metadata: dict[str, Any]
    status: str
    github_repository: NotRequired[str | None]
    project_name: NotRequired[str]
    repository_url: NotRequired[str | None]
    repository_branch: NotRequired[str | None]
    preprocessing: NotRequired[dict[str, Any]]
    cicd: NotRequired[dict[str, Any]]
    pipeline_logs: NotRequired[list[dict[str, Any]]]
    documentation: NotRequired[dict[str, Any]]
    diagnosis: NotRequired[dict[str, Any]]
    test_execution: NotRequired[list[dict[str, Any]]]
    agent_status: NotRequired[dict[str, dict[str, Any]]]
    report: NotRequired[dict[str, Any]]
    report_markdown: NotRequired[str]
    report_json: NotRequired[str]


def _record_agent_status(
    state: DevOpsState, agent: str, status: str, error: str | None = None
) -> None:
    statuses = state.setdefault("agent_status", {})
    previous = statuses.get(agent, {})
    now = datetime.now().astimezone()
    canonical_status = {
        "COMPLETED": "COMPLETED",
        "SUCCESS": "COMPLETED",
        "RUNNING": "RUNNING",
        "ERROR": "FAILED",
        "FAILED": "FAILED",
        "PARTIAL": "FAILED",
        "NO_RUNS": "NO DATA",
        "NO_DATA": "NO DATA",
        "NO_DOCUMENTS": "NO DATA",
        "NOT_CONFIGURED": "NOT CONFIGURED",
        "NO_QUERY": "SKIPPED",
        "SKIPPED": "SKIPPED",
    }.get(status.strip().replace(" ", "_").upper(), "FAILED")
    started_at = previous.get("started_at") or now.isoformat()
    details: dict[str, Any] = {
        "status": canonical_status,
        "started_at": started_at,
    }
    if canonical_status != "RUNNING":
        details["completed_at"] = now.isoformat()
        try:
            started = datetime.fromisoformat(started_at)
            details["duration_ms"] = max(
                0, int((now - started).total_seconds() * 1000)
            )
        except ValueError:
            details["duration_ms"] = None
    if error:
        details["error"] = redact_sensitive_text(error)
    statuses[agent] = details


def run_preprocessing_node(state: DevOpsState) -> DevOpsState:
    print(
        "\n[LangGraph] Inventorying repository files and running registered parsers..."
    )
    _record_agent_status(state, "repository_preprocessing", "RUNNING")
    try:
        state.setdefault("repository_id", str(Path(state["target_path"]).resolve()))
        state.setdefault("analysis_run_id", state["run_id"])
        state["preprocessing"] = preprocess_repository(state["target_path"])
        profile = state["preprocessing"].get("language_profile", {})
        state.setdefault(
            "detected_languages",
            [item["language"] for item in profile.get("languages", [])],
        )
        state.setdefault(
            "language_analysis_results",
            state["preprocessing"].get("language_analysis", []),
        )
        state.setdefault("parsed_source_metadata", profile)
        _record_agent_status(state, "repository_preprocessing", "completed")
    except (OSError, ValueError, RuntimeError) as exc:
        state["preprocessing"] = {
            "status": "error",
            "file_count": 0,
            "supported_file_count": 0,
            "python_file_count": 0,
            "python_ast_error_count": 0,
            "inventory": [],
            "python_ast": [],
            "error": redact_sensitive_text(str(exc)),
        }
        _record_agent_status(state, "repository_preprocessing", "error", str(exc))
    return state


def run_language_intelligence_planning_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Planning repository analysis by language and capability...")
    try:
        result = LanguageIntelligencePlanner().analyze(
            repository_id=state.get("repository_id", state["target_path"]),
            analysis_run_id=state.get("analysis_run_id", state["run_id"]),
            repository_path=state["target_path"],
            file_inventory=state.get("preprocessing", {}).get("inventory", []),
            detected_language_candidates=state.get("preprocessing", {})
            .get("language_profile", {})
            .get("languages", []),
            parser_registry=None,
            tool_availability_registry=state.get("preprocessing", {}).get(
                "available_tools"
            ),
            parsed_results=state.get("language_analysis_results", []),
        )
        state.setdefault("language_intelligence", result)
        state.setdefault(
            "detected_languages",
            [item["language"] for item in result["detected_languages"]],
        )
        state.setdefault("detected_frameworks", result["detected_frameworks"])
        state.setdefault("detected_build_systems", result["detected_build_systems"])
        state.setdefault("project_types", result["project_types"])
        state.setdefault("language_analysis_plan", result["execution_plan"])
        state.setdefault("parser_selection", result["parser_selection"])
        state.setdefault("tool_availability", result["tool_availability"])
        state.setdefault("capability_matrix", result["capability_matrix"])
        state.setdefault("language_diagnostics", result["diagnostics"])
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        diagnostic = {
            "severity": "ERROR",
            "stage": "language_planning",
            "message": redact_sensitive_text(str(exc)),
        }
        state.setdefault("language_intelligence", {
            "status": "FAILED",
            "repository_id": state.get("repository_id", state["target_path"]),
            "analysis_run_id": state.get("analysis_run_id", state["run_id"]),
            "detected_languages": [],
            "detected_frameworks": [],
            "detected_build_systems": {},
            "project_types": [],
            "parser_selection": {},
            "tool_availability": {},
            "capability_matrix": {},
            "execution_plan": [],
            "diagnostics": [diagnostic],
        })
        state.setdefault("language_diagnostics", []).append(diagnostic)
        print(f"[LangGraph] Language planning failed: {diagnostic['message']}")
    return state


def run_code_review_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing CodeReviewAgent node...")
    _record_agent_status(state, "code_review", "RUNNING")
    try:
        agent = CodeReviewAgent(run_id=state["run_id"])
        language_context = state.get("language_intelligence")
        if language_context and language_context.get("status") == "FAILED":
            language_context = None
        review_context = dict(language_context or {})
        review_context["file_inventory"] = state.get("preprocessing", {}).get(
            "inventory", []
        )
        review_context["language_analysis_results"] = state.get(
            "language_analysis_results", []
        )
        findings = agent.analyze(
            state["target_path"], review_context
        )
        state["code_review_metadata"] = agent.review_metadata
        state["findings"].extend(findings)
        _record_agent_status(state, "code_review", "completed")
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        RuntimeError,
        httpx.HTTPError,
        ResponseError,
    ) as exc:
        _record_agent_status(state, "code_review", "error", str(exc))
    return state


def run_security_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing SecurityAgent node...")
    _record_agent_status(state, "security", "RUNNING")
    try:
        agent = SecurityAgent(run_id=state["run_id"])
        language_context = state.get("language_intelligence")
        if language_context and language_context.get("status") == "FAILED":
            language_context = None
        findings = agent.analyze(
            state["target_path"], language_context
        )
        state["findings"].extend(findings)
        _record_agent_status(state, "security", "completed")
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        RuntimeError,
        httpx.HTTPError,
        ResponseError,
    ) as exc:
        _record_agent_status(state, "security", "error", str(exc))
    return state


def run_architecture_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing ArchitectureAgent node...")
    _record_agent_status(state, "architecture", "RUNNING")
    try:
        agent = ArchitectureAgent(run_id=state["run_id"])
        language_context = state.get("language_intelligence")
        if language_context and language_context.get("status") == "FAILED":
            language_context = None
        findings, meta = agent.analyze(
            state["target_path"],
            state.get("language_analysis_results"),
            language_context,
        )
        state["findings"].extend(findings)
        state["graph_metadata"] = meta
        state["architecture_results"] = meta
        _record_agent_status(state, "architecture", "completed")
    except (OSError, ValueError, RuntimeError) as exc:
        _record_agent_status(state, "architecture", "error", str(exc))
    return state


def run_test_gen_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing TestGenerationAgent node...")
    language_context = state.get("language_intelligence", {})
    language_entries = language_context.get(
        "detected_languages", []
    )
    has_python = any(
        item.get("language") == "Python" and item.get("file_count", 0) > 0
        for item in language_entries
    ) if language_entries else "Python" in state.get("detected_languages", [])
    if not has_python:
        state["test_execution"] = []
        _record_agent_status(state, "test_generation", "SKIPPED")
        return state
    python_frameworks = [
        name
        for name, details in language_context.get("test_frameworks", {}).items()
        if "Python" in details.get("languages", [])
    ]
    selected_framework = next(
        (name for name in python_frameworks if name.casefold() == "pytest"),
        None,
    )
    if python_frameworks and selected_framework is None:
        state["test_execution"] = [
            {
                "status": "unsupported_framework",
                "frameworks": python_frameworks,
                "reason": "Test generation currently supports pytest only.",
            }
        ]
        _record_agent_status(state, "test_generation", "SKIPPED")
        return state
    _record_agent_status(state, "test_generation", "RUNNING")
    agent = TestGenerationAgent(run_id=state["run_id"])
    findings = agent.generate_and_execute_tests(
        state["target_path"], test_framework=selected_framework or "pytest"
    )
    state["findings"].extend(findings)
    state["test_execution"] = agent.execution_results
    if any(
        result["status"]
        in {
            "runner_error",
            "execution_error",
            "timed_out",
            "cleanup_error",
            "generation_error",
        }
        for result in agent.execution_results
    ):
        status = "error"
    elif any(
        result["status"] in {"passed", "failed"} for result in agent.execution_results
    ):
        status = "completed"
    else:
        status = "skipped"
    _record_agent_status(state, "test_generation", status)
    return state


def run_cicd_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Collecting GitHub Actions status...")
    _record_agent_status(state, "cicd", "RUNNING")
    try:
        result = CICDMonitoringAgent(state["run_id"]).analyze(
            state.get("github_repository"),
            repository_path=state["target_path"],
            branch=state.get("repository_branch"),
        )
        state["findings"].extend(result.get("findings", []))
        state["pipeline_logs"] = result.get("failed_logs", [])
        state["cicd"] = {
            key: value
            for key, value in result.items()
            if key not in {"findings", "failed_logs"}
        }
        state["cicd"]["detected_build_systems"] = state.get(
            "detected_build_systems", {}
        )
        _record_agent_status(
            state,
            "cicd",
            result["status"],
            result.get("error"),
        )
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        state["cicd"] = {
            "status": "FAILED",
            "reason": "MONITORING_ERROR",
            "repository": state.get("github_repository"),
            "branch": state.get("repository_branch"),
            "workflows": [],
            "workflow_count": 0,
            "runs": [],
            "failed_logs": [],
            "error": redact_sensitive_text(str(exc)),
        }
        _record_agent_status(state, "cicd", "error", str(exc))
    return state


def run_log_analysis_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing LogAnalysisAgent node...")
    _record_agent_status(state, "log_analysis", "RUNNING")
    pipeline_logs = state.get("pipeline_logs", [])
    if not state["log_path"] and not pipeline_logs:
        _record_agent_status(state, "log_analysis", "SKIPPED")
        return state
    agent = LogAnalysisAgent(run_id=state["run_id"])
    findings: list[Finding] = []
    errors: list[str] = []
    if state["log_path"]:
        try:
            findings.extend(
                agent.analyze(
                    state["log_path"],
                    source_scope=state.get("log_source_scope", "repository"),
                    language_context=state.get("language_intelligence"),
                )
            )
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(str(exc))
    for pipeline_log in pipeline_logs:
        try:
            findings.extend(
                agent.analyze_content(
                    pipeline_log["content"],
                    pipeline_log["source"],
                    pipeline_log.get("line_offset", 0),
                    source_scope="external_ci",
                    language_context=state.get("language_intelligence"),
                )
            )
        except (OSError, ValueError, RuntimeError, httpx.HTTPError, ResponseError) as exc:
            errors.append(str(exc))
    state["findings"].extend(findings)
    if errors:
        _record_agent_status(state, "log_analysis", "error", "; ".join(errors))
    else:
        _record_agent_status(state, "log_analysis", "completed")
    return state


def run_documentation_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Indexing and retrieving local project documentation...")
    _record_agent_status(state, "documentation_rag", "RUNNING")
    query = " ".join(
        str(finding.title) + " " + str(finding.description)
        for finding in state["findings"]
    )[:4000]
    if not query.strip():
        query = "project setup, architecture, testing, and operational documentation"
    try:
        language_context = state.get("language_intelligence")
        if language_context and language_context.get("status") == "FAILED":
            language_context = None
        state["documentation"] = DocumentationRAGAgent().index_and_retrieve(
            state["target_path"],
            query,
            analysis_run_id=state["run_id"],
            user_id=state.get("user_id"),
            repository_id=state.get("repository_id"),
            language_context=language_context,
        )
        state["rag_status"] = state["documentation"]["status"]
        state["rag_indexing_results"] = state["documentation"]
        state["rag_retrieval_results"] = {"matches": state["documentation"].get("matches", [])}
        _record_agent_status(
            state,
            "documentation_rag",
            state["documentation"]["status"],
        )
    except (
        httpx.HTTPError,
        ResponseError,
        OSError,
        sqlite3.Error,
        ValueError,
        RuntimeError,
    ) as exc:
        state["documentation"] = {
            "status": "FAILED",
            "chunks_indexed": 0,
            "matches": [],
            "error": redact_sensitive_text(str(exc)),
        }
        _record_agent_status(state, "documentation_rag", "error", str(exc))
    return state


def run_diagnosis_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Correlating findings and operational evidence...")
    _record_agent_status(state, "issue_diagnosis", "RUNNING")
    state["diagnosis"] = IssueDiagnosisAgent().analyze(
        [finding.model_dump() for finding in state["findings"]],
        state.get("cicd", {}).get("runs", []),
        state.get("documentation", {}).get("matches", []),
        state.get("language_intelligence"),
    )
    _record_agent_status(state, "issue_diagnosis", "completed")
    return state


def run_report_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Generating consolidated report from collected results...")
    state["findings"] = normalize_finding_provenance(
        state["findings"], state["target_path"]
    )
    _record_agent_status(state, "report_generation", "RUNNING")
    if "test_generation" not in state.get("agent_status", {}):
        _record_agent_status(state, "test_generation", "SKIPPED")
    state["status"] = (
        "FAILED"
        if any(
            status.get("status") == "FAILED"
            for status in state.get("agent_status", {}).values()
        )
        else "COMPLETED"
    )
    metadata = state.get("graph_metadata", {})
    architecture = {
        "metrics": {
            key: value
            for key, value in metadata.items()
            if key
            in {
                "node_count",
                "edge_count",
                "cycles_count",
                "parse_error_count",
                "isolated_module_count",
                "average_dependency_count",
                "highly_connected_modules",
            }
        }
    }
    language_context = state.get("language_intelligence")
    language_summary = (
        {
            key: language_context[key]
            for key in (
                "status",
                "detected_languages",
                "detected_frameworks",
                "detected_build_systems",
                "project_types",
                "capability_matrix",
                "missing_tools",
                "diagnostics",
            )
            if key in language_context
        }
        if language_context
        else {}
    )
    integrations = {
        "analysis_target": {
            "path": str(Path(state["target_path"]).resolve()),
            "display_name": state.get("project_name")
            or Path(state["target_path"]).name,
            "scope": "selected_repository",
        },
        "analysis_timestamp": state.get("analysis_timestamp"),
        "code_review": state.get("code_review_metadata", {}),
        "repository": {
            "url": state.get("repository_url"),
            "branch": state.get("repository_branch"),
        },
        "cicd": state.get("cicd", {}),
        "pipeline_log_sources": [
            {
                "run_id": log.get("run_id"),
                "source": log.get("source"),
                "source_scope": "external_ci",
                "truncated": log.get("truncated", False),
                "line_offset": log.get("line_offset", 0),
            }
            for log in state.get("pipeline_logs", [])
        ],
        "documentation": state.get("documentation", {}),
        "language_intelligence": language_summary,
        "diagnosis": state.get("diagnosis", {}),
        "preprocessing": {
            key: value
            for key, value in state.get("preprocessing", {}).items()
            if key not in {"inventory", "python_ast"}
        },
        "test_execution": state.get("test_execution", []),
        "agent_status": state.get("agent_status", {}),
    }
    generated = ReportGenerationAgent().generate(
        {
            "run_id": state["run_id"],
            "project_name": state.get("project_name")
            or Path(state["target_path"]).name,
            "timestamp": datetime.now().isoformat(),
            "status": state.get("status", "UNKNOWN"),
        },
        [finding.model_dump() for finding in state["findings"]],
        architecture,
        integrations,
    )
    state["report"] = generated["data"]
    state["report_markdown"] = generated["markdown"]
    state["report_json"] = generated["json"]
    _record_agent_status(state, "report_generation", "completed")
    state["report"]["integrations"]["agent_status"] = state.get("agent_status", {})
    state["report_markdown"], state["report_json"] = ReportGenerationAgent().render(
        state["report"]
    )
    return state


def persist_results_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Persisting consolidated findings to SQLite...")
    state["findings"] = normalize_finding_provenance(
        state["findings"], state["target_path"]
    )
    _record_agent_status(state, "sqlite_persistence", "RUNNING")
    init_db()
    conn = sqlite3.connect(settings.DB_PATH)
    cursor = conn.cursor()

    timestamp = datetime.now().isoformat()
    state["status"] = (
        "FAILED"
        if any(
            status.get("status") == "FAILED"
            for status in state.get("agent_status", {}).values()
        )
        else "COMPLETED"
    )
    if state.get("report"):
        state["report"]["analysis_status"] = state["status"]
        state["report_markdown"], state["report_json"] = ReportGenerationAgent().render(
            state["report"]
        )
    cursor.execute(
        """INSERT OR REPLACE INTO analysis_runs
           (run_id, project_name, timestamp, health_score, status, user_id, repository_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            state["run_id"],
            state.get("project_name")
            or Path(state["target_path"]).name
            or settings.PROJECT_NAME,
            timestamp,
            None,
            state["status"],
            state.get("user_id"),
            state.get("repository_id"),
        ),
    )

    language_result = state.get("language_intelligence")
    if language_result:
        cursor.execute(
            """INSERT OR REPLACE INTO language_intelligence_results
               (analysis_run_id, repository_id, detected_languages_json,
                frameworks_json, framework_details_json, build_systems_json,
                project_types_json, package_managers_json, test_frameworks_json,
                parser_selection_json, tool_availability_json, missing_tools_json,
                capability_matrix_json, execution_plan_json, diagnostics_json,
                status, created_at, user_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                state["run_id"],
                language_result.get("repository_id", state["target_path"]),
                json.dumps(language_result.get("detected_languages", []), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("detected_frameworks", []), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("framework_details", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("detected_build_systems", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("project_types", []), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("package_managers", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("test_frameworks", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("parser_selection", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("tool_availability", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("missing_tools", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("capability_matrix", {}), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("execution_plan", []), ensure_ascii=False, allow_nan=False),
                json.dumps(language_result.get("diagnostics", []), ensure_ascii=False, allow_nan=False),
                language_result.get("status", "COMPLETED"),
                timestamp,
                state.get("user_id"),
            ),
        )

    metadata = state.get("graph_metadata", {})
    metric_names = (
        "node_count",
        "edge_count",
        "cycles_count",
        "parse_error_count",
        "isolated_module_count",
        "average_dependency_count",
        "highly_connected_modules",
    )
    metrics = {name: metadata[name] for name in metric_names if name in metadata}
    graph_data = {
        key: metadata.get(key, [])
        for key in ("modules", "nodes", "edges", "cycles", "parse_errors", "language_profile")
    }
    cursor.execute(
        """INSERT OR REPLACE INTO architecture_snapshots
           (run_id, graph_json, metrics_json, timestamp, user_id, repository_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            state["run_id"],
            json.dumps(graph_data, ensure_ascii=False),
            json.dumps(metrics, ensure_ascii=False),
            timestamp,
            state.get("user_id"),
            state.get("repository_id"),
        ),
    )

    for f in state["findings"]:
        cursor.execute(
            """INSERT OR REPLACE INTO agent_findings
               (finding_id, run_id, agent_name, severity, file_path, line_number,
                title, description, recommended_fix, details_json, timestamp, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                f.id,
                f.run_id,
                f.agent_name,
                f.severity,
                f.file_path,
                f.line_number,
                f.title,
                f.description,
                f.recommended_fix,
                json.dumps(
                    f.model_dump(mode="json"),
                    ensure_ascii=False,
                    allow_nan=False,
                ),
                f.timestamp,
                state.get("user_id"),
                state.get("repository_id"),
            ),
        )

    artifact_values = {
        "integrations": {
            "analysis_target": {
                "path": str(Path(state["target_path"]).resolve()),
                "display_name": state.get("project_name")
                or Path(state["target_path"]).name,
                "scope": "selected_repository",
            },
            "analysis_timestamp": state.get("analysis_timestamp", timestamp),
            "repository": {
                "url": state.get("repository_url"),
                "branch": state.get("repository_branch"),
            },
            "cicd": state.get("cicd", {}),
            "pipeline_log_sources": [
                {
                    "run_id": log.get("run_id"),
                    "source": log.get("source"),
                    "source_scope": "external_ci",
                    "truncated": log.get("truncated", False),
                    "line_offset": log.get("line_offset", 0),
                }
                for log in state.get("pipeline_logs", [])
            ],
            "documentation": state.get("documentation", {}),
            "diagnosis": state.get("diagnosis", {}),
            "preprocessing": state.get("preprocessing", {}),
            "test_execution": state.get("test_execution", []),
            "agent_status": state.get("agent_status", {}),
        },
        "report": state.get("report", {}),
    }
    _record_agent_status(state, "sqlite_persistence", "COMPLETED")
    if state.get("report"):
        state["report"]["integrations"]["agent_status"] = state.get(
            "agent_status", {}
        )
        state["report_markdown"], state["report_json"] = ReportGenerationAgent().render(
            state["report"]
        )
    artifact_values["integrations"]["agent_status"] = state.get("agent_status", {})
    artifact_values["report"] = state.get("report", {})
    for artifact_type, content in artifact_values.items():
        cursor.execute(
            """INSERT OR REPLACE INTO analysis_artifacts
               (run_id, artifact_type, content_json, content_text, timestamp, user_id, repository_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                state["run_id"],
                artifact_type,
                json.dumps(content, ensure_ascii=False, allow_nan=False),
                state.get("report_markdown") if artifact_type == "report" else None,
                timestamp,
                state.get("user_id"),
                state.get("repository_id"),
            ),
        )

    conn.commit()
    conn.close()
    print(
        f"[LangGraph] Successfully persisted {len(state['findings'])} total findings!"
    )
    return state


def build_devops_graph(skip_test_execution: bool = True):
    workflow = StateGraph(DevOpsState)

    # Add Nodes
    workflow.add_node("preprocessing", run_preprocessing_node)
    workflow.add_node("language_planning", run_language_intelligence_planning_node)
    workflow.add_node("code_review", run_code_review_node)
    workflow.add_node("security", run_security_node)
    workflow.add_node("architecture", run_architecture_node)
    workflow.add_node("cicd", run_cicd_node)
    if not skip_test_execution:
        workflow.add_node("test_gen", run_test_gen_node)
    workflow.add_node("log_analysis", run_log_analysis_node)
    workflow.add_node("documentation", run_documentation_node)
    workflow.add_node("diagnosis", run_diagnosis_node)
    workflow.add_node("report", run_report_node)
    workflow.add_node("persist", persist_results_node)

    # Define Workflow Edges (Sequential pipeline or fan-out/fan-in)
    workflow.set_entry_point("preprocessing")
    workflow.add_edge("preprocessing", "language_planning")
    workflow.add_edge("language_planning", "code_review")
    workflow.add_edge("code_review", "security")
    workflow.add_edge("security", "architecture")
    if skip_test_execution:
        workflow.add_edge("architecture", "cicd")
    else:
        workflow.add_edge("architecture", "test_gen")
    if not skip_test_execution:
        workflow.add_edge("test_gen", "cicd")
    workflow.add_edge("cicd", "log_analysis")
    workflow.add_edge("log_analysis", "documentation")
    workflow.add_edge("documentation", "diagnosis")
    workflow.add_edge("diagnosis", "report")
    workflow.add_edge("report", "persist")
    workflow.add_edge("persist", END)

    return workflow.compile()
