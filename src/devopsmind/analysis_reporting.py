from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from html import escape
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.devopsmind.utils.redaction import redact_sensitive_text

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
FINDING_COLUMNS = (
    "finding_id",
    "run_id",
    "agent_name",
    "severity",
    "file_path",
    "line_number",
    "title",
    "description",
    "recommended_fix",
    "timestamp",
)
ALLOWED_FINDING_COLUMNS = frozenset(FINDING_COLUMNS)


class AnalysisDataError(ValueError):
    """Raised when a stored analysis run cannot be read reliably."""


def load_stored_analysis(
    db_path: str | Path,
    run_id: str,
    finding_columns: Sequence[str] = FINDING_COLUMNS,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Load one stored run and its actual findings without modifying the database."""
    invalid_columns = [
        column
        for column in finding_columns
        if not isinstance(column, str) or column not in ALLOWED_FINDING_COLUMNS
    ]
    if invalid_columns:
        raise ValueError(
            "Unsupported finding column identifier(s): "
            + ", ".join(repr(column) for column in invalid_columns)
        )
    if not finding_columns:
        raise ValueError("At least one finding column must be requested.")

    database = Path(db_path)
    if not database.is_file():
        raise AnalysisDataError(f"Analysis database does not exist: {database}")

    try:
        uri = f"{database.resolve().as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            missing = {"analysis_runs", "agent_findings"} - tables
            if missing:
                raise AnalysisDataError(
                    "Analysis database is missing required table(s): "
                    + ", ".join(sorted(missing))
                )

            run_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(analysis_runs)")
            }
            if user_id is not None:
                run_owner = (
                    " AND user_id = ?" if "user_id" in run_columns else " AND 1 = 0"
                )
                run_params = (
                    (run_id, user_id) if "user_id" in run_columns else (run_id,)
                )
            else:
                run_owner = ""
                run_params = (run_id,)
            run_row = connection.execute(
                """SELECT run_id, project_name, timestamp, status
                   FROM analysis_runs WHERE run_id = ?""" + run_owner,
                run_params,
            ).fetchone()
            if run_row is None:
                raise AnalysisDataError(f"Analysis run not found: {run_id}")

            finding_columns_available = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(agent_findings)")
            }
            if user_id is not None:
                finding_owner = (
                    " AND user_id = ?"
                    if "user_id" in finding_columns_available
                    else " AND 1 = 0"
                )
                finding_params = (
                    (run_id, user_id)
                    if "user_id" in finding_columns_available
                    else (run_id,)
                )
            else:
                finding_owner = ""
                finding_params = (run_id,)
            finding_rows = connection.execute(
                """SELECT finding_id, run_id, agent_name, severity, file_path,
                          line_number, title, description, recommended_fix, timestamp
                    FROM agent_findings
                    WHERE run_id = ?"""
                + finding_owner
                + " ORDER BY timestamp, finding_id",
                finding_params,
            ).fetchall()
            architecture = None
            if "architecture_snapshots" in tables:
                architecture_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(architecture_snapshots)"
                    )
                }
                if user_id is not None:
                    architecture_owner = (
                        " AND user_id = ?"
                        if "user_id" in architecture_columns
                        else " AND 1 = 0"
                    )
                    architecture_params = (
                        (run_id, user_id)
                        if "user_id" in architecture_columns
                        else (run_id,)
                    )
                else:
                    architecture_owner = ""
                    architecture_params = (run_id,)
                snapshot_row = connection.execute(
                    """SELECT graph_json, metrics_json
                       FROM architecture_snapshots
                       WHERE run_id = ?""" + architecture_owner,
                    architecture_params,
                ).fetchone()
                if snapshot_row is not None:
                    try:
                        architecture = {
                            "graph": json.loads(snapshot_row["graph_json"]),
                            "metrics": json.loads(snapshot_row["metrics_json"]),
                        }
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise AnalysisDataError(
                            f"Architecture snapshot for run {run_id} is malformed: {exc}"
                        ) from exc
            artifacts: dict[str, Any] = {}
            if "analysis_artifacts" in tables:
                artifact_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(analysis_artifacts)"
                    )
                }
                if user_id is not None:
                    artifact_owner = (
                        " AND user_id = ?"
                        if "user_id" in artifact_columns
                        else " AND 1 = 0"
                    )
                    artifact_params = (
                        (run_id, user_id)
                        if "user_id" in artifact_columns
                        else (run_id,)
                    )
                else:
                    artifact_owner = ""
                    artifact_params = (run_id,)
                artifact_rows = connection.execute(
                    """SELECT artifact_type, content_json, content_text
                       FROM analysis_artifacts
                       WHERE run_id = ?""" + artifact_owner,
                    artifact_params,
                ).fetchall()
                for artifact_row in artifact_rows:
                    try:
                        artifacts[artifact_row["artifact_type"]] = {
                            "content": json.loads(artifact_row["content_json"]),
                            "text": artifact_row["content_text"],
                        }
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise AnalysisDataError(
                            f"Stored {artifact_row['artifact_type']} artifact for "
                            f"run {run_id} is malformed: {exc}"
                        ) from exc
            if "language_intelligence_results" in tables:
                available_columns = {
                    row["name"]
                    for row in connection.execute(
                        "PRAGMA table_info(language_intelligence_results)"
                    )
                }
                intelligence_columns = (
                    "analysis_run_id",
                    "repository_id",
                    "detected_languages_json",
                    "frameworks_json",
                    "framework_details_json",
                    "build_systems_json",
                    "project_types_json",
                    "package_managers_json",
                    "test_frameworks_json",
                    "parser_selection_json",
                    "tool_availability_json",
                    "missing_tools_json",
                    "capability_matrix_json",
                    "execution_plan_json",
                    "diagnostics_json",
                    "status",
                )
                selected_columns = [
                    column
                    for column in intelligence_columns
                    if column in available_columns
                ]
                if {"analysis_run_id", "detected_languages_json"} <= set(
                    selected_columns
                ):
                    placeholders = ", ".join(selected_columns)
                    if user_id is not None:
                        intelligence_owner = (
                            " AND user_id = ?"
                            if "user_id" in available_columns
                            else " AND 1 = 0"
                        )
                        intelligence_params = (
                            (run_id, user_id)
                            if "user_id" in available_columns
                            else (run_id,)
                        )
                    else:
                        intelligence_owner = ""
                        intelligence_params = (run_id,)
                    intelligence_row = connection.execute(
                        f"""SELECT {placeholders}
                            FROM language_intelligence_results
                            WHERE analysis_run_id = ?""" + intelligence_owner,
                        intelligence_params,
                    ).fetchone()
                    if intelligence_row is not None:
                        json_fields = {
                            "detected_languages_json": "detected_languages",
                            "frameworks_json": "detected_frameworks",
                            "framework_details_json": "framework_details",
                            "build_systems_json": "detected_build_systems",
                            "project_types_json": "project_types",
                            "package_managers_json": "package_managers",
                            "test_frameworks_json": "test_frameworks",
                            "parser_selection_json": "parser_selection",
                            "tool_availability_json": "tool_availability",
                            "missing_tools_json": "missing_tools",
                            "capability_matrix_json": "capability_matrix",
                            "execution_plan_json": "execution_plan",
                            "diagnostics_json": "diagnostics",
                        }
                        intelligence: dict[str, Any] = {
                            "analysis_run_id": run_id,
                            "status": "COMPLETED",
                        }
                        try:
                            for column in selected_columns:
                                if column.endswith("_json"):
                                    intelligence[json_fields[column]] = json.loads(
                                        intelligence_row[column]
                                    )
                                elif column != "analysis_run_id":
                                    intelligence[column] = intelligence_row[column]
                        except (TypeError, json.JSONDecodeError) as exc:
                            raise AnalysisDataError(
                                f"Language intelligence for run {run_id} is malformed: {exc}"
                            ) from exc
                        integrations_artifact = artifacts.setdefault(
                            "integrations", {"content": {}, "text": None}
                        )
                        integrations = integrations_artifact.get("content")
                        if not isinstance(integrations, dict):
                            raise AnalysisDataError(
                                f"Stored integrations artifact for run {run_id} is malformed."
                            )
                        integrations["language_intelligence"] = intelligence

    except AnalysisDataError:
        raise
    except sqlite3.Error as exc:
        raise AnalysisDataError(f"Could not read analysis database: {exc}") from exc

    return {
        "run": dict(run_row),
        "findings": [
            {column: row[column] for column in finding_columns} for row in finding_rows
        ],
        "architecture": architecture,
        "artifacts": artifacts,
    }


def _finding_payload(finding: Mapping[str, Any]) -> dict[str, Any]:
    payload = {column: finding.get(column) for column in FINDING_COLUMNS}
    for column in ("title", "description", "recommended_fix"):
        if isinstance(payload[column], str):
            payload[column] = redact_sensitive_text(payload[column])
    return payload


def _severity_distribution(findings: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {severity: 0 for severity in SEVERITIES}
    for finding in findings:
        severity = str(finding.get("severity") or "").upper()
        if severity in counts:
            counts[severity] += 1
    return counts


def build_analysis_report(
    run: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
    architecture: Mapping[str, Any] | None = None,
    integrations: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a report using only records supplied from persisted analysis results."""
    normalized_findings = [_finding_payload(finding) for finding in findings]
    categories: dict[str, list[dict[str, Any]]] = {
        "code_review": [],
        "security": [],
        "architecture": [],
        "log_analysis": [],
        "cicd": [],
        "other": [],
    }
    actions: list[dict[str, Any]] = []
    seen_actions: set[tuple[str, str]] = set()

    for finding in normalized_findings:
        agent = str(finding.get("agent_name") or "").casefold()
        if "security" in agent:
            category = "security"
        elif "architecture" in agent:
            category = "architecture"
        elif "log" in agent:
            category = "log_analysis"
        elif "code" in agent and "review" in agent:
            category = "code_review"
        elif "cicd" in agent:
            category = "cicd"
        else:
            category = "other"
        categories[category].append(finding)

        recommendation = str(finding.get("recommended_fix") or "").strip()
        if recommendation:
            action_key = (str(finding.get("severity") or ""), recommendation)
            if action_key not in seen_actions:
                seen_actions.add(action_key)
                actions.append(
                    {
                        "severity": finding.get("severity"),
                        "action": recommendation,
                        "source_finding": finding.get("title"),
                        "agent_name": finding.get("agent_name"),
                        "file_path": finding.get("file_path"),
                    }
                )

    run_details = {
        "project_name": run.get("project_name"),
        "analysis_run_id": run.get("run_id"),
        "analysis_timestamp": run.get("timestamp"),
        "analysis_status": run.get("status"),
    }
    architecture_metrics = None
    if architecture and isinstance(architecture.get("metrics"), Mapping):
        architecture_metrics = dict(architecture["metrics"])

    safe_integrations = _redact_report_value(dict(integrations or {}))
    return {
        **run_details,
        "findings": categories,
        "architecture_metrics": architecture_metrics,
        "architecture_snapshot_available": architecture_metrics is not None,
        "severity_distribution": _severity_distribution(normalized_findings),
        "total_findings": len(normalized_findings),
        "recommended_actions": actions,
        "integrations": safe_integrations,
    }


def _redact_report_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, Mapping):
        return {key: _redact_report_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_report_value(item) for item in value]
    return value


def generate_json_report(report: Mapping[str, Any]) -> str:
    return json.dumps(
        _redact_report_value(report), indent=2, ensure_ascii=False, allow_nan=False
    )


def generate_markdown_report(report: Mapping[str, Any]) -> str:
    lines = [
        f"# Analysis Report: {report.get('project_name') or 'Not recorded'}",
        "",
        f"- **Analysis run ID:** {report.get('analysis_run_id') or 'Not recorded'}",
        f"- **Analysis timestamp:** {report.get('analysis_timestamp') or 'Not recorded'}",
        f"- **Analysis status:** {report.get('analysis_status') or 'Not recorded'}",
        f"- **Total findings:** {report.get('total_findings', 0)}",
        "",
        "## Severity distribution",
    ]
    distribution = report.get("severity_distribution", {})
    for severity in SEVERITIES:
        lines.append(f"- **{severity}:** {distribution.get(severity, 0)}")

    lines.append("")
    lines.append("## Architecture metrics")
    metrics = report.get("architecture_metrics")
    if metrics is None:
        lines.append("Architecture snapshot was not recorded for this analysis run.")
    else:
        lines.extend(
            f"- **{key.replace('_', ' ').title()}:** {value}"
            for key, value in metrics.items()
        )

    category_titles = (
        ("code_review", "Code review findings"),
        ("security", "Security findings"),
        ("architecture", "Architecture findings"),
        ("log_analysis", "Log analysis findings"),
        ("cicd", "CI/CD findings"),
        ("other", "Other findings"),
    )
    for key, title in category_titles:
        lines.extend(["", f"## {title}"])
        items = report.get("findings", {}).get(key, [])
        if not items:
            lines.append("No stored findings in this category.")
            continue
        for finding in items:
            lines.extend(
                [
                    (
                        f"- **[{finding.get('severity') or 'Unspecified'}] "
                        f"{finding.get('title') or 'Untitled finding'}**"
                    ),
                    f"  - Agent: {finding.get('agent_name') or 'Not recorded'}",
                    f"  - File: {finding.get('file_path') or 'Not recorded'}",
                    f"  - Line: {finding.get('line_number') or 'Not recorded'}",
                    f"  - Description: {finding.get('description') or 'Not recorded'}",
                    f"  - Recommended fix: {finding.get('recommended_fix') or 'Not provided'}",
                ]
            )

    lines.extend(["", "## Recommended actions"])
    actions = report.get("recommended_actions", [])
    if actions:
        lines.extend(
            f"- **[{action.get('severity') or 'Unspecified'}]** {action['action']}"
            for action in actions
        )
    else:
        lines.append("No stored recommendations are available.")

    integrations = report.get("integrations", {})
    preprocessing = integrations.get("preprocessing", {})
    lines.extend(["", "## Repository preprocessing"])
    if preprocessing:
        lines.extend(
            [
                f"- **Status:** {preprocessing.get('status', 'not recorded')}",
                f"- **Files inventoried:** {preprocessing.get('file_count', 0)}",
                f"- **Supported files:** {preprocessing.get('supported_file_count', 0)}",
                f"- **Python files:** {preprocessing.get('python_file_count', 0)}",
                (
                    f"- **Python AST errors or skips:** "
                    f"{preprocessing.get('python_ast_error_count', 0)}"
                ),
            ]
        )
    else:
        lines.append("No preprocessing summary was recorded.")

    language_intelligence = integrations.get("language_intelligence", {})
    lines.extend(["", "## Language intelligence"])
    if language_intelligence:
        languages = language_intelligence.get("detected_languages", [])
        if languages:
            lines.append(
                "- **Languages:** "
                + ", ".join(
                    f"{item.get('language')} ({item.get('file_count', 0)} files; "
                    f"{item.get('classification', 'unclassified')})"
                    for item in languages
                )
            )
        frameworks = language_intelligence.get("detected_frameworks", [])
        lines.append(
            "- **Frameworks:** "
            + (
                ", ".join(item.get("name", "Unknown") for item in frameworks)
                or "None detected"
            )
        )
        lines.append(
            "- **Build systems:** "
            + (
                ", ".join(language_intelligence.get("detected_build_systems", {}))
                or "None detected"
            )
        )
        lines.append(
            "- **Project types:** "
            + (
                ", ".join(
                    item.get("type", "Unknown")
                    for item in language_intelligence.get("project_types", [])
                )
                or "Not classified"
            )
        )
        capability_matrix = language_intelligence.get("capability_matrix", {})
        if capability_matrix:
            lines.append("- **Capabilities:**")
            for language, capabilities in sorted(capability_matrix.items()):
                summary = ", ".join(
                    f"{name}: {detail.get('status', 'NOT TESTED')} "
                    f"({detail.get('reason', 'No limitation detail recorded')})"
                    for name, detail in sorted(capabilities.items())
                )
                lines.append(f"  - {language}: {summary}")
        missing_tools = language_intelligence.get("missing_tools", {})
        if missing_tools:
            lines.append(
                "- **Missing tools:** "
                + "; ".join(
                    f"{language}: {', '.join(names)}"
                    for language, names in sorted(missing_tools.items())
                )
            )
        diagnostics = language_intelligence.get("diagnostics", [])
        lines.append(
            f"- **Diagnostics:** {len(diagnostics)} recorded"
            if diagnostics
            else "- **Diagnostics:** None"
        )
    else:
        lines.append("No language-intelligence results were recorded.")

    lines.extend(["", "## GitHub Actions"])
    pipeline = integrations.get("cicd", {})
    lines.append(f"- **Collection status:** {pipeline.get('status', 'Not recorded')}")
    lines.append(f"- **Repository:** {pipeline.get('repository') or 'Not configured'}")
    if pipeline.get("branch"):
        lines.append(f"- **Branch:** {pipeline['branch']}")
    if pipeline.get("workflow_count") is not None:
        lines.append(f"- **Workflow files discovered:** {pipeline['workflow_count']}")
    if pipeline.get("reason"):
        lines.append(f"- **Status reason:** {pipeline['reason']}")
    if pipeline.get("error"):
        lines.append(f"- **Collection error:** {pipeline['error']}")
    workflows = pipeline.get("workflows", [])
    for workflow in workflows:
        lines.append(
            f"- **Workflow:** {workflow.get('name') or 'Not recorded'} "
            f"({workflow.get('path') or 'path not recorded'})"
        )
    pipeline_logs = integrations.get("pipeline_log_sources", [])
    lines.append(f"- **Failed pipeline logs retrieved:** {len(pipeline_logs)}")
    for log_source in pipeline_logs:
        lines.append(
            f"  - Run {log_source.get('run_id')}: "
            f"{log_source.get('source') or 'Unknown source'}; "
            f"truncated: {bool(log_source.get('truncated'))}"
        )
    runs = pipeline.get("runs", [])
    if runs:
        for run in runs:
            lines.append(
                "- **{workflow}** — status: {status}; conclusion: {conclusion}; "
                "updated: {updated}; URL: {url}".format(
                    workflow=run.get("workflowName") or "Workflow",
                    status=run.get("status") or "unknown",
                    conclusion=run.get("conclusion") or "pending",
                    updated=run.get("updatedAt") or "not recorded",
                    url=run.get("url") or "not supplied",
                )
            )
    else:
        lines.append("No workflow runs were returned by GitHub Actions.")

    diagnosis = integrations.get("diagnosis", {})
    candidates = diagnosis.get("root_cause_candidates", [])
    lines.extend(["", "## Evidence-based diagnosis"])
    if candidates:
        for candidate in candidates:
            lines.append(
                f"- **Candidate finding:** {candidate.get('candidate_finding_id') or 'Not recorded'}"
            )
            lines.append(f"  - Interpretation: {candidate.get('interpretation')}")
            lines.append(f"  - Evidence: {candidate.get('evidence')}")
    else:
        lines.append(
            "No cross-agent same-file correlations were found; no root-cause candidate is asserted."
        )

    documentation = integrations.get("documentation", {})
    contexts = documentation.get("matches", [])
    lines.extend(["", "## Documentation retrieval"])
    lines.append(f"- **Status:** {documentation.get('status', 'Not recorded')}")
    lines.append(f"- **Chunks indexed:** {documentation.get('chunks_indexed', 0)}")
    if documentation.get("error"):
        lines.append(f"- **Error:** {documentation['error']}")
    lines.extend(["", "### Retrieved documentation context"])
    if contexts:
        for match in contexts:
            lines.append(
                f"- **{match.get('source_path') or 'Unknown source'}** "
                f"(similarity: {match.get('similarity', 'not recorded')}): "
                f"{match.get('content', '')}"
            )
    else:
        lines.append("No documentation passages were retrieved for this run.")

    test_results = integrations.get("test_execution", [])
    lines.extend(["", "## Generated-test execution"])
    if test_results:
        for result in test_results:
            lines.append(
                f"- **{result.get('test_file')}** — {result.get('status')}; "
                f"return code: {result.get('return_code')}"
            )
    else:
        lines.append("No generated-test execution results were recorded.")

    statuses = integrations.get("agent_status", {})
    lines.extend(["", "## Agent execution status"])
    if statuses:
        for agent, status in statuses.items():
            lines.append(
                f"- **{agent}:** {status.get('status', 'unknown')}"
                + (f" — {status.get('error')}" if status.get("error") else "")
            )
    else:
        lines.append("No agent execution statuses were recorded.")
    return "\n".join(lines) + "\n"


def finding_fingerprint(finding: Mapping[str, Any]) -> str:
    """Fingerprint a finding without using its database-generated ID or description."""
    identity = {
        "agent_name": str(finding.get("agent_name") or "").strip().casefold(),
        "severity": str(finding.get("severity") or "").strip().upper(),
        "file_path": str(finding.get("file_path") or "")
        .replace("\\", "/")
        .strip()
        .casefold(),
        "title": " ".join(str(finding.get("title") or "").casefold().split()),
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def compare_analysis_runs(
    previous_run: Mapping[str, Any],
    current_run: Mapping[str, Any],
    previous_findings: Sequence[Mapping[str, Any]],
    current_findings: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    previous_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    current_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for finding in previous_findings:
        previous_groups[finding_fingerprint(finding)].append(finding)
    for finding in current_findings:
        current_groups[finding_fingerprint(finding)].append(finding)

    newly_detected: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    for fingerprint in sorted(set(previous_groups) | set(current_groups)):
        old_group = previous_groups[fingerprint]
        new_group = current_groups[fingerprint]
        common_count = min(len(old_group), len(new_group))
        unchanged.extend(
            {
                "fingerprint": fingerprint,
                "previous": _finding_payload(old_group[index]),
                "current": _finding_payload(new_group[index]),
            }
            for index in range(common_count)
        )
        resolved.extend(
            {"fingerprint": fingerprint, **_finding_payload(finding)}
            for finding in old_group[common_count:]
        )
        newly_detected.extend(
            {"fingerprint": fingerprint, **_finding_payload(finding)}
            for finding in new_group[common_count:]
        )

    return {
        "previous_run_id": previous_run.get("run_id"),
        "current_run_id": current_run.get("run_id"),
        "previous_total_findings": len(previous_findings),
        "current_total_findings": len(current_findings),
        "previous_severity_distribution": _severity_distribution(previous_findings),
        "current_severity_distribution": _severity_distribution(current_findings),
        "newly_detected": newly_detected,
        "resolved": resolved,
        "unchanged": unchanged,
    }


def generate_findings_csv(report: Mapping[str, Any]) -> str:
    """Generate a run-scoped CSV from report data persisted by the workflow."""
    output = io.StringIO()
    writer = __import__("csv").DictWriter(
        output,
        fieldnames=(
            "finding_id",
            "run_id",
            "agent_name",
            "severity",
            "file_path",
            "line_number",
            "title",
            "description",
            "recommended_fix",
            "timestamp",
        ),
    )
    writer.writeheader()
    for category in (
        "code_review",
        "security",
        "architecture",
        "log_analysis",
        "cicd",
        "other",
    ):
        for finding in report.get("findings", {}).get(category, []):
            writer.writerow({key: finding.get(key, "") for key in writer.fieldnames})
    return output.getvalue()


def generate_findings_json(report: Mapping[str, Any]) -> str:
    """Generate run-scoped findings JSON, separate from the full report JSON."""
    findings = []
    for category in (
        "code_review",
        "security",
        "architecture",
        "log_analysis",
        "cicd",
        "other",
    ):
        findings.extend(report.get("findings", {}).get(category, []))
    return json.dumps(findings, indent=2, ensure_ascii=False, allow_nan=False)


def generate_html_dashboard(report: Mapping[str, Any]) -> str:
    """Generate a standalone HTML dashboard from persisted report values."""
    run_id = report.get("analysis_run_id") or "Not recorded"
    project = report.get("project_name") or "Not recorded"
    timestamp = report.get("analysis_timestamp") or "Not recorded"
    status = report.get("analysis_status") or "Not recorded"
    distribution = report.get("severity_distribution", {})
    severity_rows = "".join(
        f"<tr><td>{severity.title()}</td><td>{int(distribution.get(severity, 0))}</td></tr>"
        for severity in SEVERITIES
    )
    finding_rows = []
    for category in (
        "code_review",
        "security",
        "architecture",
        "log_analysis",
        "cicd",
        "other",
    ):
        for finding in report.get("findings", {}).get(category, []):
            finding_rows.append(
                "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                    escape(str(finding.get("severity") or "")),
                    escape(str(finding.get("agent_name") or "")),
                    escape(str(finding.get("file_path") or "")),
                    escape(str(finding.get("line_number") or "")),
                    escape(str(finding.get("title") or "")),
                )
            )
    findings_table = (
        "".join(finding_rows) or '<tr><td colspan="5">No findings recorded</td></tr>'
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{escape(str(project))} analysis dashboard</title>
<style>body{{font-family:Arial,sans-serif;margin:32px;color:#222}}table{{border-collapse:collapse;width:100%;margin:12px 0}}th,td{{border:1px solid #ccc;padding:8px;text-align:left}}th{{background:#eee}}.grid{{display:grid;grid-template-columns:1fr 1fr;gap:24px}}</style>
</head><body><h1>{escape(str(project))}</h1>
<p><b>Run ID:</b> {escape(str(run_id))}<br><b>Timestamp:</b> {escape(str(timestamp))}<br><b>Status:</b> {escape(str(status))}</p>
<div class="grid"><section><h2>Severity distribution</h2><table><thead><tr><th>Severity</th><th>Count</th></tr></thead><tbody>{severity_rows}</tbody></table></section>
<section><h2>Summary</h2><p>Total findings: {int(report.get('total_findings', 0))}</p></section></div>
<h2>Findings</h2><table><thead><tr><th>Severity</th><th>Agent</th><th>File</th><th>Line</th><th>Title</th></tr></thead><tbody>{findings_table}</tbody></table>
</body></html>"""


def generate_pdf_report(report: Mapping[str, Any]) -> bytes:
    """Generate a compact portable PDF containing persisted report details."""
    lines = [
        f"Analysis Report: {report.get('project_name') or 'Not recorded'}",
        f"Analysis run ID: {report.get('analysis_run_id') or 'Not recorded'}",
        f"Analysis timestamp: {report.get('analysis_timestamp') or 'Not recorded'}",
        f"Overall status: {report.get('analysis_status') or 'Not recorded'}",
        f"Total findings: {report.get('total_findings', 0)}",
        "",
        "Severity distribution:",
    ]
    distribution = report.get("severity_distribution", {})
    for severity in SEVERITIES:
        lines.append(f"- {severity}: {int(distribution.get(severity, 0))}")
    lines.extend(["", "Findings:"])
    for category in (
        "code_review",
        "security",
        "architecture",
        "log_analysis",
        "cicd",
        "other",
    ):
        for finding in report.get("findings", {}).get(category, []):
            lines.extend(
                [
                    f"- [{finding.get('severity') or 'Unspecified'}] {finding.get('title') or 'Untitled'}",
                    f"  Agent: {finding.get('agent_name') or 'Not recorded'}",
                    f"  File: {finding.get('file_path') or 'Not recorded'}",
                    f"  Line: {finding.get('line_number') or 'Not recorded'}",
                    f"  Recommended: {finding.get('recommended_fix') or 'Not provided'}",
                ]
            )
    if report.get("total_findings", 0) == 0:
        lines.append("No findings recorded for this run.")

    content_lines = []
    y = 760
    for line in lines[:75]:
        safe = str(line).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content_lines.append(f"BT /F1 10 Tf 50 {y} Td ({safe[:110]}) Tj ET")
        y -= 14
    stream = "\n".join(content_lines).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(output)
