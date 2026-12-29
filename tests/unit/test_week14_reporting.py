import json
import sqlite3
from pathlib import Path

import pytest

from src.devopsmind.analysis_reporting import (
    AnalysisDataError,
    build_analysis_report,
    compare_analysis_runs,
    finding_fingerprint,
    generate_findings_csv,
    generate_findings_json,
    generate_html_dashboard,
    generate_json_report,
    generate_markdown_report,
    generate_pdf_report,
    load_stored_analysis,
)
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.orchestration.graph import persist_results_node


def _finding(
    finding_id: str,
    agent_name: str,
    severity: str,
    title: str,
    file_path: str = "src/example.py",
) -> dict[str, object]:
    return {
        "finding_id": finding_id,
        "run_id": "run-1",
        "agent_name": agent_name,
        "severity": severity,
        "file_path": file_path,
        "line_number": 12,
        "title": title,
        "description": f"Details for {title}",
        "recommended_fix": f"Fix {title}",
        "timestamp": "2026-01-01T10:00:00",
    }


def _create_database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE analysis_runs (
                run_id TEXT PRIMARY KEY,
                project_name TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                health_score INTEGER,
                status TEXT NOT NULL
            );
            CREATE TABLE agent_findings (
                finding_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                severity TEXT NOT NULL,
                file_path TEXT NOT NULL,
                line_number INTEGER,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                recommended_fix TEXT,
                timestamp TEXT NOT NULL
            );
            INSERT INTO analysis_runs VALUES
                ('run-1', 'Stored Project', '2026-01-01T10:00:00', NULL, 'COMPLETED');
            """
        )


def test_markdown_and_json_reports_use_stored_analysis_fields() -> None:
    run = {
        "run_id": "run-1",
        "project_name": "Stored Project",
        "timestamp": "2026-01-01T10:00:00",
        "status": "COMPLETED",
    }
    findings = [
        _finding("id-1", "CodeReviewAgent", "HIGH", "Ruff finding"),
        _finding("id-2", "SecurityAgent", "CRITICAL", "Bandit finding"),
        _finding("id-3", "LogAnalysisAgent", "LOW", "Log finding"),
    ]
    architecture = {
        "metrics": {
            "node_count": 4,
            "edge_count": 3,
            "cycles_count": 1,
            "highly_connected_modules": [{"module": "core", "connection_count": 3}],
        }
    }

    report = build_analysis_report(run, findings, architecture)
    markdown = generate_markdown_report(report)
    json_report = json.loads(generate_json_report(report))

    assert "Stored Project" in markdown
    assert "Ruff finding" in markdown
    assert "Bandit finding" in markdown
    assert "Log finding" in markdown
    assert "Cycles Count:** 1" in markdown
    assert json_report["analysis_run_id"] == "run-1"
    assert json_report["severity_distribution"]["CRITICAL"] == 1
    assert json_report["findings"]["code_review"][0]["finding_id"] == "id-1"
    assert json_report["findings"]["security"][0]["title"] == "Bandit finding"
    assert json_report["architecture_metrics"]["edge_count"] == 3
    assert len(json_report["recommended_actions"]) == 3


def test_historical_comparison_uses_stable_fingerprints_not_finding_ids() -> None:
    old_kept = _finding("old-database-id", "CodeReviewAgent", "HIGH", "Lint issue")
    current_kept = {
        **old_kept,
        "finding_id": "new-database-id",
        "line_number": 28,
        "description": "Updated explanation",
        "timestamp": "2026-02-01T10:00:00",
    }
    old_resolved = _finding("old-2", "SecurityAgent", "CRITICAL", "Resolved issue")
    new_finding = _finding("new-2", "LogAnalysisAgent", "MEDIUM", "New log issue")

    assert finding_fingerprint(old_kept) == finding_fingerprint(current_kept)
    comparison = compare_analysis_runs(
        {"run_id": "older"},
        {"run_id": "newer"},
        [old_kept, old_resolved],
        [current_kept, new_finding],
    )

    assert comparison["previous_total_findings"] == 2
    assert comparison["current_total_findings"] == 2
    assert comparison["previous_severity_distribution"]["CRITICAL"] == 1
    assert comparison["current_severity_distribution"]["MEDIUM"] == 1
    assert [item["title"] for item in comparison["newly_detected"]] == ["New log issue"]
    assert [item["title"] for item in comparison["resolved"]] == ["Resolved issue"]
    assert len(comparison["unchanged"]) == 1
    assert comparison["unchanged"][0]["previous"]["finding_id"] == "old-database-id"


def test_comparison_handles_duplicate_fingerprints_as_a_multiset() -> None:
    old = _finding("old-1", "SecurityAgent", "HIGH", "Same issue")
    old_duplicate = {**old, "finding_id": "old-2", "line_number": 40}
    current = {**old, "finding_id": "current-1"}

    comparison = compare_analysis_runs(
        {"run_id": "older"},
        {"run_id": "newer"},
        [old, old_duplicate],
        [current],
    )

    assert len(comparison["unchanged"]) == 1
    assert len(comparison["resolved"]) == 1
    assert comparison["newly_detected"] == []


def test_database_loader_reads_stored_findings_and_optional_architecture(tmp_path: Path) -> None:
    database = tmp_path / "analysis.db"
    _create_database(database)
    finding = _finding("finding-1", "SecurityAgent", "CRITICAL", "Stored secret")
    with sqlite3.connect(database) as connection:
        connection.execute(
            """INSERT INTO agent_findings VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            tuple(finding[column] for column in (
                "finding_id", "run_id", "agent_name", "severity", "file_path",
                "line_number", "title", "description", "recommended_fix", "timestamp",
            )),
        )

    loaded = load_stored_analysis(database, "run-1")

    assert loaded["run"]["project_name"] == "Stored Project"
    assert loaded["findings"][0]["title"] == "Stored secret"
    assert loaded["architecture"] is None


def test_database_loader_accepts_allowlisted_finding_columns(tmp_path: Path) -> None:
    database = tmp_path / "analysis.db"
    _create_database(database)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """INSERT INTO agent_findings VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("finding-1", "run-1", "SecurityAgent", "HIGH", "src/a.py", 3,
             "Allowed title", "Details", "Fix", "2026-01-01T10:00:00"),
        )

    loaded = load_stored_analysis(
        database,
        "run-1",
        finding_columns=("title", "severity"),
    )

    assert loaded["findings"] == [{"title": "Allowed title", "severity": "HIGH"}]


@pytest.mark.parametrize(
    "column",
    [
        "not_a_database_column",
        "title; DROP TABLE agent_findings; --",
    ],
)
def test_database_loader_rejects_unallowlisted_or_injection_style_columns(
    tmp_path: Path, column: str
) -> None:
    database = tmp_path / "analysis.db"
    _create_database(database)

    with pytest.raises(ValueError, match="Unsupported finding column"):
        load_stored_analysis(database, "run-1", finding_columns=(column,))

    with sqlite3.connect(database) as connection:
        table_exists = connection.execute(
            """SELECT 1 FROM sqlite_master
               WHERE type = 'table' AND name = 'agent_findings'"""
        ).fetchone()
    assert table_exists == (1,)


def test_database_loader_reports_missing_or_malformed_data(tmp_path: Path) -> None:
    missing_database = tmp_path / "missing.db"
    with pytest.raises(AnalysisDataError, match="does not exist"):
        load_stored_analysis(missing_database, "run-1")

    malformed_database = tmp_path / "malformed.db"
    with sqlite3.connect(malformed_database) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    with pytest.raises(AnalysisDataError, match="missing required table"):
        load_stored_analysis(malformed_database, "run-1")


def test_database_loader_rejects_malformed_architecture_snapshot(tmp_path: Path) -> None:
    database = tmp_path / "snapshot.db"
    _create_database(database)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE architecture_snapshots (
                run_id TEXT PRIMARY KEY,
                graph_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                timestamp TEXT NOT NULL
            )"""
        )
        connection.execute(
            "INSERT INTO architecture_snapshots VALUES (?, ?, ?, ?)",
            ("run-1", "{invalid", "{}", "2026-01-01T10:00:00"),
        )

    with pytest.raises(AnalysisDataError, match="snapshot.*malformed"):
        load_stored_analysis(database, "run-1")


def test_init_db_adds_snapshot_table_without_replacing_existing_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    database = data_dir / "devopsmind.db"
    _create_database(database)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO agent_findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("existing", "run-1", "CodeReviewAgent", "LOW", "old.py", 2,
             "Existing finding", "Existing details", None, "2026-01-01T10:00:00"),
        )
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", database)

    init_db()

    with sqlite3.connect(database) as connection:
        run_count = connection.execute("SELECT COUNT(*) FROM analysis_runs").fetchone()[0]
        finding = connection.execute(
            "SELECT title FROM agent_findings WHERE finding_id = 'existing'"
        ).fetchone()
        snapshot_table = connection.execute(
            """SELECT COUNT(*) FROM sqlite_master
               WHERE type = 'table' AND name = 'architecture_snapshots'"""
        ).fetchone()[0]
    assert run_count == 1
    assert finding == ("Existing finding",)
    assert snapshot_table == 1


def test_pipeline_persists_actual_architecture_snapshot_without_fake_health_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    state = {
        "run_id": "new-run",
        "target_path": str(tmp_path / "sample-project"),
        "log_path": "",
        "findings": [],
        "graph_metadata": {
            "node_count": 2,
            "edge_count": 1,
            "cycles_count": 0,
            "parse_error_count": 0,
            "isolated_module_count": 0,
            "average_dependency_count": 0.5,
            "highly_connected_modules": [
                {"module": "consumer", "connection_count": 1}
            ],
            "modules": [{"module": "consumer", "dependencies": ["provider"]}],
            "edges": [{"source": "consumer", "target": "provider"}],
            "cycles": [],
            "parse_errors": [],
        },
        "status": "COMPLETED",
    }

    persist_results_node(state)
    loaded = load_stored_analysis(settings.DB_PATH, "new-run")

    assert loaded["run"]["project_name"] == "sample-project"
    assert loaded["architecture"]["metrics"]["node_count"] == 2
    assert loaded["architecture"]["graph"]["edges"] == [
        {"source": "consumer", "target": "provider"}
    ]
    with sqlite3.connect(settings.DB_PATH) as connection:
        health_score = connection.execute(
            "SELECT health_score FROM analysis_runs WHERE run_id = 'new-run'"
        ).fetchone()[0]
    assert health_score is None


def test_pdf_html_csv_and_findings_json_use_run_scoped_report() -> None:
    run = {"project_name": "run-project", "run_id": "run-42", "timestamp": "2026-12-11", "status": "COMPLETED"}
    findings = [{
        "finding_id": "finding-1", "run_id": "run-42", "agent_name": "CodeReviewAgent",
        "severity": "HIGH", "file_path": "src/main.py", "line_number": 12,
        "title": "Scoped finding", "description": "Actual finding", "recommended_fix": "Fix it",
        "timestamp": "2026-12-11",
    }]
    report = build_analysis_report(run, findings)

    pdf = generate_pdf_report(report)
    assert pdf.startswith(b"%PDF-1.4")
    assert b"run-42" in pdf

    html = generate_html_dashboard(report)
    assert "run-42" in html
    assert "Scoped finding" in html

    csv_text = generate_findings_csv(report)
    assert "finding-1" in csv_text
    assert "src/main.py" in csv_text

    findings_json = json.loads(generate_findings_json(report))
    assert findings_json[0]["run_id"] == "run-42"
