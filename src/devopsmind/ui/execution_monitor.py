from __future__ import annotations

from time import monotonic
from collections.abc import Iterable
from typing import Any

import networkx as nx

STAGE_SPECS = {
    "preprocessing": (
        "repository_preprocessing",
        "Repository Discovery",
        "Inventorying repository files and extracting Python AST metadata.",
    ),
    "code_review": (
        "code_review",
        "Code Review Agent",
        "Scanning source files and evaluating Ruff findings.",
    ),
    "security": (
        "security",
        "Security Agent",
        "Checking source code and secrets for security issues.",
    ),
    "architecture": (
        "architecture",
        "Architecture Agent",
        "Analyzing Python dependencies and circular relationships.",
    ),
    "test_gen": (
        "test_generation",
        "Test Generation Agent",
        "Generating and optionally executing isolated PyTest cases.",
    ),
    "cicd": (
        "cicd",
        "CI/CD Monitoring Agent",
        "Retrieving GitHub Actions runs, jobs, and failed logs.",
    ),
    "log_analysis": (
        "log_analysis",
        "Log Analysis Agent",
        "Parsing build logs and extracting meaningful failures.",
    ),
    "documentation": (
        "documentation_rag",
        "Documentation RAG Agent",
        "Indexing and retrieving relevant project documentation.",
    ),
    "diagnosis": (
        "issue_diagnosis",
        "Issue Diagnosis Agent",
        "Correlating findings and operational evidence.",
    ),
    "report": (
        "report_generation",
        "Report Generation Agent",
        "Generating the consolidated Markdown and JSON report.",
    ),
    "persist": (
        "sqlite_persistence",
        "SQLite Persistence",
        "Persisting runs, findings, architecture, and artifacts.",
    ),
}

TERMINAL_STATUSES = {"COMPLETED", "FAILED", "SKIPPED"}
INTEGRATION_OUTCOMES = {"NO DATA", "NOT CONFIGURED"}


def compiled_workflow_nodes(compiled_graph: Any) -> list[str]:
    graph_view = compiled_graph.get_graph()
    workflow_graph = nx.DiGraph()
    workflow_graph.add_nodes_from(str(node) for node in graph_view.nodes)
    workflow_graph.add_edges_from(
        (str(edge.source), str(edge.target)) for edge in graph_view.edges
    )
    return [
        node
        for node in nx.topological_sort(workflow_graph)
        if node not in {"__start__", "__end__", "START", "END"}
    ]


def normalize_status(value: Any) -> str:
    normalized = str(value or "PENDING").strip().upper().replace("_", " ")
    return {
        "SUCCESS": "COMPLETED",
        "ERROR": "FAILED",
        "PARTIAL": "FAILED",
        "NO RUNS": "NO DATA",
        "NO DOCUMENTS": "NO DATA",
    }.get(normalized, normalized)


def build_execution_stages(workflow_nodes: Iterable[str]) -> dict[str, dict[str, Any]]:
    stages: dict[str, dict[str, Any]] = {}
    for node in workflow_nodes:
        if node in {"__start__", "__end__", "START", "END"}:
            continue
        status_key, name, activity = STAGE_SPECS.get(
            node,
            (node, node.replace("_", " ").title(), f"Executing configured workflow stage: {node}."),
        )
        stages[node] = {
            "id": node,
            "node": node,
            "kind": "infrastructure" if node in {"preprocessing", "persist"} else "agent",
            "status_key": status_key,
            "name": name,
            "activity": activity,
            "status": "PENDING",
            "detail_status": None,
            "duration_ms": None,
            "findings": 0,
            "error": None,
            "started_at": None,
        }
    return stages


def mark_stage_started(stages: dict[str, dict[str, Any]], node: str) -> None:
    stage = stages.get(node)
    if not stage:
        return
    if stage["status"] != "PENDING":
        return
    stage["status"] = "RUNNING"
    stage["started_at"] = monotonic()


def mark_stage_completed(
    stages: dict[str, dict[str, Any]],
    node: str,
    agent_statuses: dict[str, dict[str, Any]],
    findings: Any = (),
) -> None:
    stage = stages.get(node)
    if not stage or stage["status"] in TERMINAL_STATUSES:
        return

    status_detail = agent_statuses.get(stage["status_key"], {})
    detail_status = normalize_status(status_detail.get("status", "COMPLETED"))
    stage["detail_status"] = (
        detail_status if detail_status in INTEGRATION_OUTCOMES else None
    )
    stage["status"] = (
        detail_status
        if detail_status in {"FAILED", "SKIPPED"}
        else "COMPLETED"
    )
    stage["error"] = status_detail.get("error")

    duration_ms = status_detail.get("duration_ms")
    if duration_ms is None and stage.get("started_at") is not None:
        duration_ms = max(0, int((monotonic() - stage["started_at"]) * 1000))
    stage["duration_ms"] = duration_ms

    agent_name = {
        "preprocessing": "RepositoryPreprocessing",
        "code_review": "CodeReviewAgent",
        "security": "SecurityAgent",
        "architecture": "ArchitectureAgent",
        "test_gen": "TestGenerationAgent",
        "cicd": "CICDMonitoringAgent",
        "log_analysis": "LogAnalysisAgent",
        "documentation": "DocumentationRAGAgent",
        "diagnosis": "IssueDiagnosisAgent",
        "report": "ReportGenerationAgent",
        "persist": "SQLitePersistence",
    }.get(node)
    if findings:
        stage["findings"] = sum(
            1
            for finding in findings
            if getattr(finding, "agent_name", None) == agent_name
            or (isinstance(finding, dict) and finding.get("agent_name") == agent_name)
        )


def mark_stage_failed(stages: dict[str, dict[str, Any]], node: str, error: str) -> None:
    stage = stages.get(node)
    if not stage or stage["status"] in TERMINAL_STATUSES:
        return
    stage["status"] = "FAILED"
    stage["error"] = error
    if stage.get("started_at") is not None:
        stage["duration_ms"] = max(0, int((monotonic() - stage["started_at"]) * 1000))


def progress_metrics(stages: dict[str, dict[str, Any]]) -> dict[str, int]:
    stages_list = list(stages.values())
    completed = sum(stage["status"] == "COMPLETED" for stage in stages_list)
    failed = sum(stage["status"] == "FAILED" for stage in stages_list)
    skipped = sum(stage["status"] == "SKIPPED" for stage in stages_list)
    running = sum(stage["status"] == "RUNNING" for stage in stages_list)
    pending = sum(stage["status"] == "PENDING" for stage in stages_list)
    total = len(stages_list)
    terminal = completed + failed + skipped
    percent = min(100, int((terminal * 100) / total)) if total else 0
    return {
        "total": total,
        "terminal": terminal,
        "completed": completed,
        "running": running,
        "pending": pending,
        "failed": failed,
        "skipped": skipped,
        "percent": percent,
    }


def current_running_stage(stages: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    return next((stage for stage in stages.values() if stage["status"] == "RUNNING"), None)
