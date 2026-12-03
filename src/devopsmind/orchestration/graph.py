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
from src.devopsmind.preprocessing.ast_parser import preprocess_repository
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text


# Define Shared State across Graph Nodes
class DevOpsState(TypedDict):
    run_id: str
    target_path: str
    log_path: str
    findings: list[Finding]
    graph_metadata: dict[str, Any]
    status: str
    github_repository: NotRequired[str | None]
    project_name: NotRequired[str]
    preprocessing: NotRequired[dict[str, Any]]
    cicd: NotRequired[dict[str, Any]]
    pipeline_logs: NotRequired[list[dict[str, Any]]]
    documentation: NotRequired[dict[str, Any]]
    diagnosis: NotRequired[dict[str, Any]]
    test_execution: NotRequired[list[dict[str, Any]]]
    agent_status: NotRequired[dict[str, dict[str, str]]]
    report: NotRequired[dict[str, Any]]
    report_markdown: NotRequired[str]
    report_json: NotRequired[str]


def _record_agent_status(
    state: DevOpsState, agent: str, status: str, error: str | None = None
) -> None:
    statuses = state.setdefault("agent_status", {})
    statuses[agent] = {
        "status": status,
        **({"error": redact_sensitive_text(error)} if error else {}),
    }


def run_preprocessing_node(state: DevOpsState) -> DevOpsState:
    print(
        "\n[LangGraph] Inventorying repository files and extracting Python AST metadata..."
    )
    try:
        state["preprocessing"] = preprocess_repository(state["target_path"])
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


def run_code_review_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing CodeReviewAgent node...")
    try:
        agent = CodeReviewAgent(run_id=state["run_id"])
        findings = agent.analyze(state["target_path"])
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
    try:
        agent = SecurityAgent(run_id=state["run_id"])
        findings = agent.analyze(state["target_path"])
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
    try:
        agent = ArchitectureAgent(run_id=state["run_id"])
        findings, meta = agent.analyze(state["target_path"])
        state["findings"].extend(findings)
        state["graph_metadata"] = meta
        _record_agent_status(state, "architecture", "completed")
    except (OSError, ValueError, RuntimeError) as exc:
        _record_agent_status(state, "architecture", "error", str(exc))
    return state


def run_test_gen_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing TestGenerationAgent node...")
    agent = TestGenerationAgent(run_id=state["run_id"])
    findings = agent.generate_and_execute_tests(state["target_path"])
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
    try:
        result = CICDMonitoringAgent(state["run_id"]).analyze(
            state.get("github_repository")
        )
        state["findings"].extend(result.pop("findings", []))
        state["pipeline_logs"] = result.pop("failed_logs", [])
        state["cicd"] = result
        _record_agent_status(
            state,
            "cicd",
            "error" if result["status"] == "partial" else result["status"],
            result.get("error"),
        )
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        state["cicd"] = {
            "status": "error",
            "repository": state.get("github_repository"),
            "runs": [],
            "error": redact_sensitive_text(str(exc)),
        }
        _record_agent_status(state, "cicd", "error", str(exc))
    return state


def run_log_analysis_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Executing LogAnalysisAgent node...")
    pipeline_logs = state.get("pipeline_logs", [])
    if not state["log_path"] and not pipeline_logs:
        _record_agent_status(state, "log_analysis", "skipped")
        return state
    agent = LogAnalysisAgent(run_id=state["run_id"])
    findings: list[Finding] = []
    errors: list[str] = []
    if state["log_path"]:
        try:
            findings.extend(agent.analyze(state["log_path"]))
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(str(exc))
    for pipeline_log in pipeline_logs:
        try:
            findings.extend(
                agent.analyze_content(
                    pipeline_log["content"],
                    pipeline_log["source"],
                    pipeline_log.get("line_offset", 0),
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
    query = " ".join(
        str(finding.title) + " " + str(finding.description)
        for finding in state["findings"]
    )[:4000]
    if not query.strip():
        query = "project setup, architecture, testing, and operational documentation"
    try:
        state["documentation"] = DocumentationRAGAgent().index_and_retrieve(
            state["target_path"], query
        )
        _record_agent_status(
            state, "documentation_rag", state["documentation"]["status"]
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
            "status": "error",
            "chunks_indexed": 0,
            "matches": [],
            "error": redact_sensitive_text(str(exc)),
        }
        _record_agent_status(state, "documentation_rag", "error", str(exc))
    return state


def run_diagnosis_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Correlating findings and operational evidence...")
    state["diagnosis"] = IssueDiagnosisAgent().analyze(
        [finding.model_dump() for finding in state["findings"]],
        state.get("cicd", {}).get("runs", []),
        state.get("documentation", {}).get("matches", []),
    )
    _record_agent_status(state, "issue_diagnosis", "completed")
    return state


def run_report_node(state: DevOpsState) -> DevOpsState:
    print("\n[LangGraph] Generating consolidated report from collected results...")
    if "test_generation" not in state.get("agent_status", {}):
        _record_agent_status(state, "test_generation", "skipped")
    state["status"] = (
        "PARTIAL"
        if any(
            status.get("status") == "error"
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
    integrations = {
        "cicd": state.get("cicd", {}),
        "pipeline_log_sources": [
            {
                "run_id": log.get("run_id"),
                "source": log.get("source"),
                "truncated": log.get("truncated", False),
                "line_offset": log.get("line_offset", 0),
            }
            for log in state.get("pipeline_logs", [])
        ],
        "documentation": state.get("documentation", {}),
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
    init_db()
    conn = sqlite3.connect(settings.DB_PATH)
    cursor = conn.cursor()

    timestamp = datetime.now().isoformat()
    errors = [
        status.get("error")
        for status in state.get("agent_status", {}).values()
        if status.get("status") == "error"
    ]
    state["status"] = "PARTIAL" if errors else "COMPLETED"
    if state.get("report"):
        state["report"]["analysis_status"] = state["status"]
        state["report_markdown"], state["report_json"] = ReportGenerationAgent().render(
            state["report"]
        )
    cursor.execute(
        "INSERT OR REPLACE INTO analysis_runs VALUES (?, ?, ?, ?, ?)",
        (
            state["run_id"],
            state.get("project_name")
            or Path(state["target_path"]).name
            or settings.PROJECT_NAME,
            timestamp,
            None,
            state["status"],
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
        for key in ("modules", "edges", "cycles", "parse_errors")
    }
    cursor.execute(
        """INSERT OR REPLACE INTO architecture_snapshots
           (run_id, graph_json, metrics_json, timestamp)
           VALUES (?, ?, ?, ?)""",
        (
            state["run_id"],
            json.dumps(graph_data, ensure_ascii=False),
            json.dumps(metrics, ensure_ascii=False),
            timestamp,
        ),
    )

    for f in state["findings"]:
        cursor.execute(
            """INSERT OR REPLACE INTO agent_findings 
               (finding_id, run_id, agent_name, severity, file_path, line_number, title, description, recommended_fix, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                f.timestamp,
            ),
        )

    artifact_values = {
        "integrations": {
            "cicd": state.get("cicd", {}),
            "pipeline_log_sources": [
                {
                    "run_id": log.get("run_id"),
                    "source": log.get("source"),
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
    for artifact_type, content in artifact_values.items():
        cursor.execute(
            """INSERT OR REPLACE INTO analysis_artifacts
               (run_id, artifact_type, content_json, content_text, timestamp)
               VALUES (?, ?, ?, ?, ?)""",
            (
                state["run_id"],
                artifact_type,
                json.dumps(content, ensure_ascii=False, allow_nan=False),
                state.get("report_markdown") if artifact_type == "report" else None,
                timestamp,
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
    workflow.add_edge("preprocessing", "code_review")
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
