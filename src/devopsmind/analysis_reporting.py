from __future__ import annotations

import hashlib
import json
import sqlite3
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

            run_row = connection.execute(
                """SELECT run_id, project_name, timestamp, status
                   FROM analysis_runs WHERE run_id = ?""",
                (run_id,),
            ).fetchone()
            if run_row is None:
                raise AnalysisDataError(f"Analysis run not found: {run_id}")

            finding_rows = connection.execute(
                """SELECT finding_id, run_id, agent_name, severity, file_path,
                          line_number, title, description, recommended_fix, timestamp
                    FROM agent_findings
                    WHERE run_id = ? ORDER BY timestamp, finding_id""",
                (run_id,),
            ).fetchall()
            architecture = None
            if "architecture_snapshots" in tables:
                snapshot_row = connection.execute(
                    """SELECT graph_json, metrics_json
                       FROM architecture_snapshots WHERE run_id = ?""",
                    (run_id,),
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
                artifact_rows = connection.execute(
                    """SELECT artifact_type, content_json, content_text
                       FROM analysis_artifacts WHERE run_id = ?""",
                    (run_id,),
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

    lines.extend(["", "## GitHub Actions"])
    pipeline = integrations.get("cicd", {})
    lines.append(f"- **Collection status:** {pipeline.get('status', 'Not recorded')}")
    lines.append(f"- **Repository:** {pipeline.get('repository') or 'Not configured'}")
    if pipeline.get("error"):
        lines.append(f"- **Collection error:** {pipeline['error']}")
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

    contexts = integrations.get("documentation", {}).get("matches", [])
    lines.extend(["", "## Retrieved documentation context"])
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
