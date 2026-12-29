import csv
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any

from src.devopsmind.agents.code_review_agent import make_unified_patch
from src.devopsmind.agents.code_review_patches import apply_review_patch

SEVERITY_ORDER = {
    "CRITICAL": 0,
    "HIGH": 1,
    "MEDIUM": 2,
    "LOW": 3,
    "INFO": 4,
}
SEVERITY_LABELS = {
    "CRITICAL": "Critical",
    "HIGH": "High",
    "MEDIUM": "Medium",
    "LOW": "Low",
    "INFO": "Informational",
}
SEVERITY_MARKDOWN_COLORS = {
    "CRITICAL": "red",
    "HIGH": "orange",
    "MEDIUM": "yellow",
    "LOW": "blue",
    "INFO": "violet",
}
AGENT_LABELS = {
    "codereview": "Code Review Agent",
    "codereviewagent": "Code Review Agent",
    "security": "Security Agent",
    "securityagent": "Security Agent",
    "architecture": "Architecture Agent",
    "architectureagent": "Architecture Agent",
    "loganalysis": "Log Analysis Agent",
    "loganalysisagent": "Log Analysis Agent",
    "issuediagnosis": "Issue Diagnosis Agent",
    "issuediagnosisagent": "Issue Diagnosis Agent",
    "cicd": "CI/CD Monitoring Agent",
    "cicdmonitoringagent": "CI/CD Monitoring Agent",
    "testgeneration": "Test Generation Agent",
    "testgenerationagent": "Test Generation Agent",
    "documentationrag": "Documentation RAG Agent",
    "documentationragagent": "Documentation RAG Agent",
    "reportgeneration": "Report Generation Agent",
    "reportgenerationagent": "Report Generation Agent",
}
CSV_COLUMNS = (
    ("Finding ID", "id"),
    ("Title", "title"),
    ("Severity", "severity"),
    ("Source agent", "agent_name"),
    ("Category", "category"),
    ("File path", "file_path"),
    ("Line number", "line_number"),
    ("Description", "description"),
    ("Evidence", "evidence"),
    ("Suggested remediation", "recommended_fix"),
)
PAGE_SIZE = 10


def _python_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if hasattr(value, "item"):
        return _python_value(value.item())
    if isinstance(value, Mapping):
        return {str(key): _python_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_python_value(item) for item in value]
    return str(value)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    return False


def _records(rows: Any) -> list[dict[str, Any]]:
    if rows is None:
        return []
    if hasattr(rows, "to_dict"):
        return [
            {str(key): _python_value(value) for key, value in row.items()}
            for row in rows.to_dict("records")
        ]
    if isinstance(rows, Mapping):
        return [dict(rows)]
    return [
        {str(key): _python_value(value) for key, value in row.items()}
        for row in rows
        if isinstance(row, Mapping)
    ]


def _normalize_severity(value: Any) -> str:
    severity = str(value or "UNKNOWN").strip().upper().replace(" ", "_")
    if severity in {"INFORMATIONAL", "INFORMATIVE"}:
        return "INFO"
    return severity


def _agent_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def display_agent_name(value: Any) -> str:
    raw = str(value or "").strip()
    return AGENT_LABELS.get(_agent_key(raw), raw or "Unavailable")


def canonical_findings(rows: Any) -> list[dict[str, Any]]:
    """Merge persisted detail JSON with authoritative indexed columns."""
    output: list[dict[str, Any]] = []
    for row in _records(rows):
        details_raw = row.pop("details_json", None)
        details = json.loads(details_raw) if details_raw else {}
        if not isinstance(details, dict):
            raise TypeError("Finding details_json must contain a JSON object")
        finding = dict(details)
        finding.update(
            {key: value for key, value in row.items() if not _is_missing(value)}
        )
        finding["severity"] = _normalize_severity(finding.get("severity"))
        finding["id"] = finding.get("id") or finding.get("finding_id")
        finding["agent_name"] = finding.get("agent_name") or finding.get(
            "source_agent", ""
        )
        finding["category"] = finding.get("category") or finding.get("rule_id")
        line_number = finding.get("line_number")
        if isinstance(line_number, (int, float)) and not isinstance(line_number, bool):
            finding["line_number"] = (
                int(line_number) if float(line_number).is_integer() else line_number
            )
        finding["recommended_fix"] = (
            finding.get("recommended_fix")
            or finding.get("suggested_remediation")
            or finding.get("remediation")
        )
        finding["evidence"] = finding.get("evidence") or finding.get(
            "technical_evidence"
        )
        output.append(_python_value(finding))
    return output


def severity_summary(findings: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    counts = Counter(_normalize_severity(item.get("severity")) for item in findings)
    return {
        "total": sum(counts.values()),
        "critical": counts["CRITICAL"],
        "high": counts["HIGH"],
        "medium": counts["MEDIUM"],
        "low": counts["LOW"],
        "informational": counts["INFO"],
    }


def filter_findings(
    findings: Iterable[Mapping[str, Any]],
    *,
    search: str = "",
    agents: Iterable[str] = (),
    severities: Iterable[str] = (),
    categories: Iterable[str] = (),
    sort_by: str = "severity",
) -> list[dict[str, Any]]:
    search_value = search.casefold().strip()
    agent_filter = set(agents)
    severity_filter = {_normalize_severity(value) for value in severities}
    category_filter = set(categories)
    filtered: list[dict[str, Any]] = []
    for item in findings:
        record = dict(item)
        if agent_filter and str(record.get("agent_name") or "") not in agent_filter:
            continue
        severity = _normalize_severity(record.get("severity"))
        if severity_filter and severity not in severity_filter:
            continue
        category = str(record.get("category") or "")
        if category_filter and category not in category_filter:
            continue
        if search_value and not any(
            search_value in str(record.get(key) or "").casefold()
            for key in ("title", "description", "file_path")
        ):
            continue
        filtered.append(record)

    def line_sort_key(item: Mapping[str, Any]) -> tuple[int, int, str]:
        value = item.get("line_number")
        try:
            return (0, int(value), str(item.get("title") or "").casefold())
        except (TypeError, ValueError):
            return (1, 0, str(item.get("title") or "").casefold())

    sorters = {
        "severity": lambda item: (
            SEVERITY_ORDER.get(_normalize_severity(item.get("severity")), 99),
            str(item.get("title") or "").casefold(),
        ),
        "agent": lambda item: (
            display_agent_name(item.get("agent_name")).casefold(),
            str(item.get("title") or "").casefold(),
        ),
        "file path": lambda item: (
            str(item.get("file_path") or "").casefold(),
            line_sort_key(item),
        ),
        "line number": line_sort_key,
    }
    return sorted(filtered, key=sorters.get(sort_by, sorters["severity"]))


def export_csv(findings: Iterable[Mapping[str, Any]]) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([label for label, _ in CSV_COLUMNS])
    for finding in findings:
        writer.writerow([_csv_value(finding.get(field)) for _, field in CSV_COLUMNS])
    return output.getvalue()


def _csv_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(_python_value(value), ensure_ascii=False)
    return str(value)


def export_json(
    findings: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    project_name: str,
    analysis_target_path: str | None = None,
    analysis_target_display: str | None = None,
    analysis_timestamp: str | None = None,
    agent_execution_statuses: Mapping[str, Any] | None = None,
    exported_at: str | None = None,
) -> str:
    records = [_python_value(dict(item)) for item in findings]
    payload = {
        "run_id": run_id,
        "project_name": project_name,
        "analysis_target_path": analysis_target_path,
        "analysis_target_display": analysis_target_display,
        "analysis_timestamp": analysis_timestamp,
        "agent_execution_statuses": _python_value(agent_execution_statuses or {}),
        "exported_at": exported_at or datetime.now().astimezone().isoformat(),
        "summary": severity_summary(records),
        "findings": records,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)


def export_markdown(
    findings: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    project_name: str,
    exported_at: str | None = None,
) -> str:
    records = [_python_value(dict(item)) for item in findings]
    summary = severity_summary(records)
    lines = [
        f"# Findings report: {project_name}",
        "",
        f"- **Analysis run:** `{run_id}`",
        f"- **Exported:** {exported_at or datetime.now().astimezone().isoformat()}",
        "",
        "## Summary",
        "",
        f"- Total findings: {summary['total']}",
        f"- Critical: {summary['critical']}",
        f"- High: {summary['high']}",
        f"- Medium: {summary['medium']}",
        f"- Low: {summary['low']}",
        f"- Informational: {summary['informational']}",
    ]
    for severity in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"):
        group = [
            item
            for item in records
            if _normalize_severity(item.get("severity")) == severity
        ]
        if not group:
            continue
        lines.extend(
            [
                "",
                f"## {SEVERITY_LABELS.get(severity, severity)} findings",
            ]
        )
        for finding in group:
            lines.extend(_markdown_finding(finding))
    return "\n".join(lines) + "\n"


def _markdown_finding(finding: Mapping[str, Any]) -> list[str]:
    title = str(finding.get("title") or "Untitled finding")
    lines = ["", f"### {title}"]
    fields = (
        ("Finding ID", finding.get("id") or finding.get("finding_id")),
        ("Severity", _normalize_severity(finding.get("severity"))),
        ("Source agent", display_agent_name(finding.get("agent_name"))),
        ("Category / rule", finding.get("category") or finding.get("rule_id")),
        ("File path", finding.get("file_path")),
        ("Line number", finding.get("line_number")),
        ("Description", finding.get("description")),
        (
            "Suggested remediation",
            finding.get("recommended_fix")
            or finding.get("suggested_remediation")
            or finding.get("remediation"),
        ),
    )
    lines.extend(
        f"- **{label}:** {value}"
        for label, value in fields
        if value is not None and value != ""
    )
    for label, value in (
        ("Evidence", finding.get("evidence") or finding.get("technical_evidence")),
        (
            "References",
            finding.get("references")
            or finding.get("related_documentation")
            or finding.get("documentation"),
        ),
    ):
        if value is not None and value != "":
            lines.extend(
                [
                    "",
                    f"**{label}**",
                    "",
                    "```json",
                    json.dumps(_python_value(value), ensure_ascii=False, indent=2),
                    "```",
                ]
            )
    return lines


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._") or "analysis"


def _review_source(finding: Mapping[str, Any]) -> str:
    source = str(finding.get("analysis_source") or "").casefold()
    if source == "ai":
        return "AI analysis"
    if source == "static":
        return "Static analysis"
    if source == "diagnostic":
        return "Other"
    if "codereview" in _agent_key(finding.get("agent_name")):
        return "Static analysis"
    return "Other"


def _review_language(finding: Mapping[str, Any]) -> str:
    language = finding.get("language")
    if language:
        return str(language)
    suffix = Path(str(finding.get("file_path") or "")).suffix.casefold()
    return {
        ".py": "Python",
        ".java": "Java",
        ".js": "JavaScript",
        ".jsx": "JavaScript",
        ".mjs": "JavaScript",
        ".ts": "TypeScript",
        ".tsx": "TypeScript",
        ".cs": "C#",
        ".go": "Go",
        ".c": "C",
        ".h": "C",
        ".cpp": "C++",
        ".cc": "C++",
        ".cxx": "C++",
        ".hpp": "C++",
        ".hh": "C++",
        ".hxx": "C++",
        ".php": "PHP",
    }.get(suffix, "Unknown")


def _code_highlighting_language(language: str) -> str:
    return {
        "C#": "csharp",
        "C++": "cpp",
    }.get(language, language.casefold())


def render_findings_explorer(
    findings: Any,
    runs: Any,
    *,
    db_path: str | Path | None = None,
    selected_run_id: str | None = None,
    user_id: str | None = None,
) -> None:
    import streamlit as st

    all_findings = canonical_findings(findings)
    run_rows = _records(runs)
    run_rows.sort(key=lambda row: str(row.get("timestamp") or ""), reverse=True)
    run_by_id = {
        str(row.get("run_id")): row for row in run_rows if row.get("run_id") is not None
    }
    run_ids = list(run_by_id)
    if run_ids:
        if selected_run_id not in run_by_id:
            st.info("Select an analysis run in the sidebar project context to explore its findings.")
            return
        project_name = str(run_by_id[selected_run_id].get("project_name") or "Project")
        selected_run = run_by_id[selected_run_id]
        run_findings = [
            item for item in all_findings if str(item.get("run_id")) == selected_run_id
        ]
    else:
        selected_run_id = "unavailable"
        project_name = "Project"
        selected_run = {}
        run_findings = all_findings
        st.info("No analysis runs are available. Showing any findings present.")

    run_integrations: Mapping[str, Any] = {}
    if db_path and selected_run_id != "unavailable":
        from src.devopsmind.analysis_reporting import (
            AnalysisDataError,
            load_stored_analysis,
        )

        try:
            stored = load_stored_analysis(
                db_path, selected_run_id, user_id=user_id
            )
        except AnalysisDataError as exc:
            st.warning(f"Run metadata is unavailable for this export: {exc}")
        else:
            run_integrations = (
                stored.get("artifacts", {})
                .get("integrations", {})
                .get("content", {})
            )

    summary = severity_summary(run_findings)
    st.subheader("Findings summary")
    for start in (("total", "critical", "high"), ("medium", "low", "informational")):
        cols = st.columns(3)
        for col, key in zip(cols, start):
            label = "Total findings" if key == "total" else key.title()
            col.metric(label, summary[key], border=True)
    code_review_findings = [
        finding
        for finding in run_findings
        if "codereview" in _agent_key(finding.get("agent_name"))
    ]
    review_metrics = st.columns(4)
    review_metrics[0].metric(
        "Static findings",
        sum(_review_source(item) == "Static analysis" for item in code_review_findings),
        border=True,
    )
    review_metrics[1].metric(
        "AI-detected findings",
        sum(_review_source(item) == "AI analysis" for item in code_review_findings),
        border=True,
    )
    review_metrics[2].metric(
        "Confirmed issues",
        sum(item.get("classification") == "CONFIRMED" for item in code_review_findings),
        border=True,
    )
    review_metrics[3].metric(
        "Potential improvements",
        sum(item.get("classification") == "POTENTIAL" for item in code_review_findings),
        border=True,
    )

    review_status = run_integrations.get("code_review", {})
    if isinstance(review_status, Mapping) and review_status:
        ai_status = str(review_status.get("ai_status") or "NOT RECORDED")
        if ai_status in {"AVAILABLE", "PARTIAL"}:
            st.info(
                f"Local AI review status: {ai_status}. "
                f"Configured model: {review_status.get('model', 'not recorded')}."
            )
        elif ai_status not in {"NOT_APPLICABLE", "NOT_STARTED"}:
            st.warning(
                "AI review was unavailable or incomplete. Displayed deterministic "
                "findings remain available and are not represented as AI-generated."
            )
        limitations = review_status.get("limitations", [])
        if limitations:
            with st.expander("Code review coverage and limitations", expanded=False):
                for limitation in limitations:
                    st.write(f"- {limitation}")

    clear_defaults = {
        "findings_search": "",
        "findings_agents": [],
        "findings_severities": [],
        "findings_categories": [],
        "findings_languages": [],
        "findings_files": [],
        "findings_analysis_sources": [],
        "findings_sort": "Severity (highest first)",
        "findings_group_by": "Severity",
        "findings_page": 1,
    }
    if st.button("Clear all filters", key="findings_clear_filters"):
        for key, value in clear_defaults.items():
            st.session_state[key] = value
        st.rerun()

    source_agents = sorted(
        {str(item.get("agent_name")) for item in run_findings if item.get("agent_name")}
    )
    categories = sorted(
        {str(item.get("category")) for item in run_findings if item.get("category")}
    )
    languages = sorted({_review_language(item) for item in run_findings})
    files = sorted(
        {str(item.get("file_path")) for item in run_findings if item.get("file_path")}
    )
    analysis_sources = sorted({_review_source(item) for item in run_findings})
    filter_columns = st.columns(2)
    search = filter_columns[0].text_input(
        "Search title, description, or file path",
        key="findings_search",
    )
    selected_agents = filter_columns[1].multiselect(
        "Source agent",
        source_agents,
        format_func=display_agent_name,
        key="findings_agents",
    )
    filter_columns = st.columns(2)
    selected_severities = filter_columns[0].multiselect(
        "Severity",
        tuple(SEVERITY_LABELS),
        format_func=lambda value: SEVERITY_LABELS[value],
        key="findings_severities",
    )
    selected_categories = filter_columns[1].multiselect(
        "Finding category",
        categories,
        key="findings_categories",
    )
    filter_columns = st.columns(3)
    selected_languages = filter_columns[0].multiselect(
        "Programming language",
        languages,
        key="findings_languages",
    )
    selected_files = filter_columns[1].multiselect(
        "File",
        files,
        key="findings_files",
    )
    selected_analysis_sources = filter_columns[2].multiselect(
        "Analysis source",
        analysis_sources,
        key="findings_analysis_sources",
    )
    sort_choice = st.selectbox(
        "Sort findings by",
        (
            "Severity (highest first)",
            "Agent",
            "File path",
            "Line number",
        ),
        key="findings_sort",
    )
    filtered = filter_findings(
        run_findings,
        search=search,
        agents=selected_agents,
        severities=selected_severities,
        categories=selected_categories,
        sort_by={
            "Severity (highest first)": "severity",
            "Agent": "agent",
            "File path": "file path",
            "Line number": "line number",
        }[sort_choice],
    )
    filtered = [
        finding
        for finding in filtered
        if (not selected_languages or _review_language(finding) in selected_languages)
        and (not selected_files or str(finding.get("file_path") or "") in selected_files)
        and (
            not selected_analysis_sources
            or _review_source(finding) in selected_analysis_sources
        )
    ]

    st.caption(f"Showing {len(filtered)} of {len(run_findings)} findings for this run.")
    group_by = st.segmented_control(
        "Group findings by",
        ("Severity", "Source agent"),
        default="Severity",
        key="findings_group_by",
    )
    if not filtered:
        st.info("No findings match the selected filters.")
    else:
        page_count = max(1, (len(filtered) + PAGE_SIZE - 1) // PAGE_SIZE)
        if st.session_state.get("findings_page", 1) > page_count:
            st.session_state["findings_page"] = 1
        page = st.selectbox(
            "Page",
            range(1, page_count + 1),
            key="findings_page",
        )
        page_findings = filtered[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for finding in page_findings:
            if group_by == "Source agent":
                group = display_agent_name(finding.get("agent_name"))
            else:
                severity = _normalize_severity(finding.get("severity"))
                group = SEVERITY_LABELS.get(severity, severity.title())
            grouped[group].append(finding)
        preferred = (
            [SEVERITY_LABELS[key] for key in SEVERITY_ORDER]
            if group_by == "Severity"
            else sorted(grouped, key=str.casefold)
        )
        if group_by == "Severity":
            preferred.extend(sorted(set(grouped) - set(preferred), key=str.casefold))
        rendered_index = 0
        for group in preferred:
            if group not in grouped:
                continue
            st.markdown(f"#### {group}")
            for finding in grouped[group]:
                _render_finding(
                    finding,
                    rendered_index,
                    db_path=db_path,
                    user_id=user_id,
                    run_id=selected_run_id,
                )
                rendered_index += 1

    st.subheader("Export findings")
    export_scope = st.segmented_control(
        "Export scope",
        ("All findings", "Filtered findings"),
        default="All findings",
        key="findings_export_scope",
    )
    export_records = run_findings if export_scope == "All findings" else filtered
    st.caption(
        f"{len(export_records)} findings will be included. "
        "All findings exports the complete selected run; filtered findings uses the active filters."
    )
    filename_base = f"{_slug(project_name)}-{_slug(selected_run_id)}"
    json_payload = export_json(
        export_records,
        run_id=selected_run_id,
        project_name=project_name,
        analysis_target_path=(
            run_integrations.get("analysis_target", {}).get("path")
            if isinstance(run_integrations.get("analysis_target"), Mapping)
            else None
        ),
        analysis_target_display=(
            run_integrations.get("analysis_target", {}).get("display_name")
            if isinstance(run_integrations.get("analysis_target"), Mapping)
            else project_name if selected_run else None
        ),
        analysis_timestamp=(
            run_integrations.get("analysis_timestamp")
            or selected_run.get("timestamp")
        ),
        agent_execution_statuses=run_integrations.get("agent_status", {}),
    )
    csv_payload = export_csv(export_records)
    markdown_payload = export_markdown(
        export_records,
        run_id=selected_run_id,
        project_name=project_name,
    )
    with st.container(horizontal=True, vertical_alignment="center"):
        st.download_button(
            "Download CSV",
            data=csv_payload.encode("utf-8"),
            file_name=f"{filename_base}-findings.csv",
            mime="text/csv; charset=utf-8",
        )
        st.download_button(
            "Download JSON",
            data=json_payload.encode("utf-8"),
            file_name=f"{filename_base}-findings.json",
            mime="application/json",
        )
        st.download_button(
            "Download Markdown",
            data=markdown_payload.encode("utf-8"),
            file_name=f"{filename_base}-findings.md",
            mime="text/markdown; charset=utf-8",
        )


def _render_finding(
    finding: Mapping[str, Any],
    index: int,
    *,
    db_path: str | Path | None,
    user_id: str | None,
    run_id: str,
) -> None:
    import streamlit as st

    title = str(finding.get("title") or "Untitled finding")
    agent = display_agent_name(finding.get("agent_name"))
    severity = _normalize_severity(finding.get("severity"))
    location = str(finding.get("file_path") or "File path unavailable")
    if finding.get("line_number") is not None:
        location += f":{finding['line_number']}"
    finding_key = (
        finding.get("id")
        or finding.get("finding_id")
        or f"{title}-{finding.get('file_path')}-{index}"
    )
    with st.expander(
        f"{severity} · {title} — {agent} · {location}",
        key=f"finding_{finding_key}",
    ):
        severity_color = SEVERITY_MARKDOWN_COLORS.get(severity, "gray")
        st.markdown(f":{severity_color}[**{severity}**]")
        st.caption(f"Source agent: {agent}")
        is_code_review = "codereview" in _agent_key(finding.get("agent_name"))
        language = _review_language(finding)
        if is_code_review:
            st.markdown("### Finding summary")
            st.write(
                {
                    "Classification": finding.get("classification", "Not recorded"),
                    "Analysis source": _review_source(finding),
                    "Language": language,
                    "Line range": (
                        f"{finding.get('line_number')}–{finding.get('line_end')}"
                        if finding.get("line_end")
                        and finding.get("line_end") != finding.get("line_number")
                        else finding.get("line_number")
                    ),
                    "Rule ID": finding.get("rule_id"),
                }
            )
            st.markdown("### Original source code")
            original_code = finding.get("original_code")
            if original_code:
                st.code(
                    str(original_code),
                    language=_code_highlighting_language(language),
                )
            else:
                st.info("Original source text was not retained for this finding.")

            st.markdown("### Explanation")
            st.markdown("**What is wrong?**")
            st.write(
                finding.get("what_is_wrong")
                or finding.get("description")
                or "No explanation was recorded."
            )
            if finding.get("why_is_wrong"):
                st.markdown("**Why is it wrong?**")
                st.write(finding["why_is_wrong"])
            elif finding.get("description") and finding.get("what_is_wrong"):
                st.write(finding["description"])

            st.markdown("### Recommended fix")
            st.write(
                finding.get("recommended_fix")
                or "No recommendation was recorded."
            )
            st.markdown("### Corrected code")
            corrected_code = finding.get("corrected_code")
            if corrected_code:
                st.code(
                    str(corrected_code),
                    language=_code_highlighting_language(language),
                )
            else:
                st.info(
                    "No corrected code was proposed. Review the recommendation and "
                    "implement it manually."
                )
            st.markdown("### Why this works")
            st.write(
                finding.get("correction_explanation")
                or "The recommendation is based on the recorded diagnostic; no separate correction explanation was returned."
            )
            assumptions = finding.get("assumptions")
            if assumptions:
                st.warning("Assumptions: " + "; ".join(map(str, assumptions)))

            st.markdown("### Proposed patch and review action")
            if original_code and corrected_code:
                st.write(
                    "This patch replaces only the original source excerpt shown "
                    "above; surrounding repository code is left unchanged."
                )
                line_number = finding.get("line_number")
                patch = make_unified_patch(
                    str(finding.get("file_path") or "source"),
                    str(original_code),
                    str(corrected_code),
                    line_number=(
                        line_number
                        if isinstance(line_number, int)
                        and not isinstance(line_number, bool)
                        and line_number > 0
                        else 1
                    ),
                )
                if patch:
                    st.code(patch, language="diff")
                    st.download_button(
                        "Download proposed patch",
                        data=patch.encode("utf-8"),
                        file_name=f"{_slug(str(finding.get('file_path') or 'review'))}.patch",
                        mime="text/x-diff; charset=utf-8",
                        key=f"patch_download_{finding_key}",
                    )
                else:
                    st.info("The proposed replacement is identical to the original code.")
                if not finding.get("source_sha256"):
                    st.info("This finding has no reviewed file hash; application is disabled.")
                elif not user_id or not db_path:
                    st.info("Authenticated repository context is required to apply a patch.")
                else:
                    confirmed = st.checkbox(
                        "I reviewed the proposed patch and explicitly approve applying it.",
                        key=f"patch_confirm_{finding_key}",
                    )
                    if st.button(
                        "Apply confirmed patch",
                        key=f"patch_apply_{finding_key}",
                        disabled=not confirmed,
                    ):
                        try:
                            patched_path, backup_path = apply_review_patch(
                                db_path,
                                user_id=user_id,
                                run_id=run_id,
                                file_path=str(finding.get("file_path") or ""),
                                original_code=str(original_code),
                                replacement_code=str(corrected_code),
                                reviewed_sha256=str(finding["source_sha256"]),
                                confirmed=confirmed,
                            )
                        except (OSError, PermissionError, RuntimeError, ValueError) as exc:
                            st.error(f"Patch was not applied: {exc}")
                        else:
                            st.success(
                                f"Patch applied to {patched_path.name}. "
                                f"Backup: {backup_path}"
                            )
            else:
                st.info("No complete original/replacement pair is available for a patch.")
        detail_fields = (
            ("Finding ID", finding.get("id") or finding.get("finding_id")),
            ("Severity", severity),
            ("Source agent", agent),
            ("Category", finding.get("category") or finding.get("rule_id")),
            ("File path", finding.get("file_path")),
            ("Line number", finding.get("line_number")),
            ("Description", finding.get("description")),
            (
                "Suggested remediation",
                finding.get("recommended_fix")
                or finding.get("suggested_remediation")
                or finding.get("remediation"),
            ),
        )
        for label, value in detail_fields:
            if value is not None and value != "":
                st.markdown(f"**{label}:**")
                st.write(value)
        for label, value in (
            ("Technical evidence", finding.get("evidence")),
            (
                "Related documentation or references",
                finding.get("references")
                or finding.get("related_documentation")
                or finding.get("documentation"),
            ),
        ):
            if value is not None and value != "":
                st.markdown(f"**{label}:**")
                st.code(
                    _csv_value(value),
                    language="json" if isinstance(value, (dict, list)) else None,
                )
        known_fields = {
            "id",
            "finding_id",
            "run_id",
            "agent_name",
            "source_agent",
            "severity",
            "category",
            "rule_id",
            "file_path",
            "line_number",
            "title",
            "description",
            "recommended_fix",
            "suggested_remediation",
            "remediation",
            "evidence",
            "technical_evidence",
            "references",
            "related_documentation",
            "documentation",
            "timestamp",
            "analysis_source",
            "classification",
            "language",
            "line_end",
            "column_number",
            "original_code",
            "what_is_wrong",
            "why_is_wrong",
            "corrected_code",
            "correction_explanation",
            "assumptions",
            "safe_to_apply",
            "source_sha256",
        }
        additional = {
            key: value
            for key, value in finding.items()
            if key not in known_fields and value is not None
        }
        if additional:
            st.markdown("**Additional structured data**")
            st.json(_python_value(additional))
