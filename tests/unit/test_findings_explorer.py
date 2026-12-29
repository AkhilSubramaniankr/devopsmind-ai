import csv
import json
from io import StringIO

from src.devopsmind.ui.findings_explorer import (
    canonical_findings,
    display_agent_name,
    export_csv,
    export_json,
    export_markdown,
    filter_findings,
    severity_summary,
)


def _finding(
    finding_id: str,
    severity: str,
    agent_name: str,
    *,
    title: str = "Finding",
    file_path: str = "src/file.py",
    line_number: int | None = 10,
    **extra: object,
) -> dict[str, object]:
    return {
        "id": finding_id,
        "run_id": "run-1",
        "agent_name": agent_name,
        "severity": severity,
        "file_path": file_path,
        "line_number": line_number,
        "title": title,
        "description": "A detailed description",
        **extra,
    }


def test_canonical_findings_merges_structured_details_without_losing_agent() -> None:
    record = _finding(
        "f-1",
        "INFO",
        "SecurityAgent",
        details_json=json.dumps(
            {
                "evidence": {"matched": 'ü, quoted "value"'},
                "references": ["https://example.test/docs"],
                "custom_metadata": {"origin": "agent"},
                "agent_name": "SecurityAgent",
            },
            ensure_ascii=False,
        ),
    )

    findings = canonical_findings([record])

    assert findings[0]["evidence"]["matched"] == 'ü, quoted "value"'
    assert findings[0]["references"] == ["https://example.test/docs"]
    assert findings[0]["custom_metadata"] == {"origin": "agent"}
    assert findings[0]["agent_name"] == "SecurityAgent"
    assert findings[0]["severity"] == "INFO"
    assert display_agent_name("SecurityAgent") == "Security Agent"


def test_severity_summary_counts_canonical_findings_once() -> None:
    findings = [
        _finding("1", "CRITICAL", "CodeReviewAgent"),
        _finding("2", "HIGH", "SecurityAgent"),
        _finding("3", "MEDIUM", "ArchitectureAgent"),
        _finding("4", "LOW", "LogAnalysisAgent"),
        _finding("5", "INFO", "CICDMonitoringAgent"),
        _finding("6", "INFORMATIONAL", "UnknownFindingAgent"),
    ]

    assert severity_summary(findings) == {
        "total": 6,
        "critical": 1,
        "high": 1,
        "medium": 1,
        "low": 1,
        "informational": 2,
    }


def test_filtering_search_sort_and_groupable_records_are_not_duplicated() -> None:
    findings = [
        _finding("f-high", "HIGH", "SecurityAgent", title="Header injection"),
        _finding(
            "f-critical",
            "CRITICAL",
            "CodeReviewAgent",
            title="Unsafe parser",
            file_path="src/special, file.py",
            line_number=2,
            category="input-validation",
        ),
        _finding("f-low", "LOW", "SecurityAgent", title="Old header rule"),
    ]

    assert [
        item["id"]
        for item in filter_findings(
            findings, search="SPECIAL, FILE", sort_by="file path"
        )
    ] == ["f-critical"]
    assert [
        item["id"]
        for item in filter_findings(findings, agents=["SecurityAgent"], search="header")
    ] == ["f-high", "f-low"]
    assert [
        item["id"]
        for item in filter_findings(
            findings,
            severities=["CRITICAL"],
            categories=["input-validation"],
        )
    ] == ["f-critical"]
    assert [item["id"] for item in filter_findings(findings, sort_by="severity")] == [
        "f-critical",
        "f-high",
        "f-low",
    ]
    assert [item["id"] for item in filter_findings(findings, sort_by="agent")] == [
        "f-critical",
        "f-high",
        "f-low",
    ]
    assert [
        item["id"] for item in filter_findings(findings, sort_by="line number")
    ] == ["f-critical", "f-high", "f-low"]
    assert len(findings) == 3


def test_csv_export_escapes_special_characters_and_contains_every_finding() -> None:
    findings = [
        _finding(
            "f-1",
            "HIGH",
            "CodeReviewAgent",
            title='Comma, quote " and newline\nUnicode: café',
            description="line one,\nline two",
            evidence={"snippet": 'x = "a,b"'},
            recommended_fix="Use a safe parser",
        ),
        _finding("f-2", "INFO", "DocumentationRAGAgent"),
    ]

    rows = list(csv.DictReader(StringIO(export_csv(findings))))

    assert len(rows) == 2
    assert rows[0]["Title"] == 'Comma, quote " and newline\nUnicode: café'
    assert rows[0]["Evidence"] == '{"snippet": "x = \\"a,b\\""}'
    assert rows[0]["Suggested remediation"] == "Use a safe parser"
    assert rows[1]["Finding ID"] == "f-2"


def test_json_and_markdown_exports_preserve_all_structured_unicode_data() -> None:
    findings = [
        _finding(
            "f-1",
            "INFO",
            "TestGenerationAgent",
            title="Unicode review – café",
            evidence={"observed": "雪が降る"},
            references={"docs": ["https://example.test/reference"]},
            recommended_fix="Avoid `unsafe()`",
        ),
        _finding("f-2", "LOW", "UnknownAgent"),
    ]

    json_text = export_json(
        findings,
        run_id="run-1",
        project_name="DevOps Café",
        analysis_target_path="C:/work/DevOps Cafe",
        analysis_target_display="DevOps Cafe",
        analysis_timestamp="2026-12-11T12:00:00+05:30",
        agent_execution_statuses={
            "security": {"status": "COMPLETED"},
            "log_analysis": {"status": "SKIPPED"},
        },
        exported_at="2026-12-11T12:00:00+05:30",
    )
    payload = json.loads(json_text)
    markdown = export_markdown(
        findings,
        run_id="run-1",
        project_name="DevOps Café",
        exported_at="2026-12-11T12:00:00+05:30",
    )

    assert payload["run_id"] == "run-1"
    assert payload["project_name"] == "DevOps Café"
    assert payload["summary"]["total"] == 2
    assert payload["findings"][0]["evidence"]["observed"] == "雪が降る"
    assert len(payload["findings"]) == 2
    assert payload["analysis_target_path"] == "C:/work/DevOps Cafe"
    assert payload["analysis_target_display"] == "DevOps Cafe"
    assert payload["analysis_timestamp"] == "2026-12-11T12:00:00+05:30"
    assert payload["agent_execution_statuses"]["security"]["status"] == "COMPLETED"
    assert payload["summary"]["total"] == 2
    filtered = filter_findings(findings, severities=["INFO"])
    filtered_payload = json.loads(
        export_json(
            filtered,
            run_id="run-1",
            project_name="DevOps Café",
            exported_at="2026-12-11T12:00:00+05:30",
        )
    )
    assert len(filtered_payload["findings"]) == 1
    assert filtered_payload["findings"][0]["id"] == "f-1"
    assert "Unicode review – café" in markdown
    assert "Suggested remediation" in markdown
    assert "雪が降る" in markdown
    assert "UnknownAgent" in markdown


def test_missing_optional_finding_fields_are_supported() -> None:
    findings = canonical_findings(
        [
            {
                "finding_id": "legacy-1",
                "severity": "LOW",
                "agent_name": "UnknownAgent",
                "title": "Legacy record",
                "description": "No optional metadata",
                "details_json": None,
            }
        ]
    )

    assert findings[0]["id"] == "legacy-1"
    assert findings[0]["category"] is None
    assert findings[0]["recommended_fix"] is None
    assert findings[0]["evidence"] is None
