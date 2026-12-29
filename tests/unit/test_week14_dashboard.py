import json
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.auth import AuthenticationService, UserService
from src.devopsmind.ui.components.theme import plotly_theme_config

REPO_ROOT = Path(__file__).resolve().parents[2]


def _create_dashboard_test_session(db_path: Path) -> tuple[str, str]:
    user = UserService(db_path).bootstrap_admin("dashboard-admin", "dashboard-pass-123")
    token = AuthenticationService(db_path).sessions.create_session(user["user_id"])
    return user["user_id"], token


def test_plotly_theme_configuration_uses_premium_dark_palette() -> None:
    dark = plotly_theme_config("Dark")

    assert dark["template"] == "plotly_dark"
    assert dark["font_color"] == "#F5F0FF"
    assert dark["paper_bgcolor"] == "#100D20"
    assert dark["plot_bgcolor"] == "#100D20"


def test_dashboard_renders_existing_and_week14_tabs_with_temporary_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    init_db()
    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status)
               VALUES (?, ?, ?, ?, ?)""",
            (
                "status-ui-run",
                "dashboard-fixture",
                "2026-12-03T12:00:00",
                None,
                "FAILED",
            ),
        )
        connection.execute(
            """INSERT INTO architecture_snapshots
               (run_id, graph_json, metrics_json, timestamp)
               VALUES (?, ?, ?, ?)""",

            (
                "status-ui-run",
                json.dumps(
                    {
                        "modules": [
                            {
                                "module": "src/main.py",
                                "dependencies": [],
                                "category": "python",
                            }
                        ],
                        "edges": [],
                    }
                ),
                "{}",
                "2026-12-03T12:00:00",
            ),
        )
        connection.execute(
            """INSERT INTO agent_findings
               (finding_id, run_id, agent_name, severity, file_path, line_number,
                title, description, recommended_fix, details_json, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "ui-finding",
                "status-ui-run",
                "CodeReviewAgent",
                "HIGH",
                "src/main.py",
                7,
                "Open finding",
                "A searchable dashboard finding",
                "Apply the safe fix",
                json.dumps(
                    {
                        "category": "input-validation",
                        "evidence": {"matched": "user input"},
                        "references": ["https://example.test/docs"],
                    }
                ),
                "2026-12-03T12:00:00",
            ),
        )
        connection.execute(
            """INSERT INTO agent_findings
               (finding_id, run_id, agent_name, severity, file_path, line_number,
                title, description, recommended_fix, details_json, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "ui-finding-info",
                "status-ui-run",
                "LogAnalysisAgent",
                "INFO",
                "logs/build.log",
                None,
                "Informational finding",
                "A second finding for grouping coverage",
                None,
                None,
                "2026-12-03T12:00:01",
            ),
        )
        connection.execute(
            """INSERT INTO analysis_artifacts
               (run_id, artifact_type, content_json, content_text, timestamp)
               VALUES (?, ?, ?, ?, ?)""",
            (
                "status-ui-run",
                "integrations",
                json.dumps(
                    {
                        "repository": {
                            "url": "https://github.com/acme/project",
                            "branch": "main",
                        },
                        "cicd": {
                            "status": "NOT CONFIGURED",
                            "reason": "NO_WORKFLOWS",
                            "workflow_count": 0,
                            "runs": [],
                            "workflows": [],
                        },
                        "documentation": {
                            "status": "FAILED",
                            "chunks_indexed": 0,
                            "matches": [],
                            "error": "Ollama endpoint unavailable",
                        },
                        "language_intelligence": {
                            "status": "COMPLETED",
                            "detected_languages": [
                                {
                                    "language": "Python",
                                    "file_count": 1,
                                    "confidence": 1.0,
                                    "classification": "CONFIRMED",
                                    "evidence": ["extension:.py"],
                                }
                            ],
                            "detected_frameworks": [],
                            "framework_details": {},
                            "detected_build_systems": {},
                            "package_managers": {},
                            "test_frameworks": {},
                            "project_types": [],
                            "parser_selection": {
                                "Python": [
                                    {
                                        "file_path": "src/main.py",
                                        "parser": "Python AST",
                                        "parser_version": "stdlib",
                                        "capability": "FULL_SYNTAX_TREE",
                                    }
                                ]
                            },
                            "tool_availability": {},
                            "missing_tools": {},
                            "capability_matrix": {
                                "Python": {
                                    "parsing": {
                                        "status": "PASS",
                                        "reason": "AST parsing available",
                                    }
                                }
                            },
                            "execution_plan": [],
                            "diagnostics": [],
                        },
                        "agent_status": {
                            "language_intelligence": {
                                "status": "COMPLETED",
                                "duration_ms": 2,
                            },
                            "documentation_rag": {
                                "status": "FAILED",
                                "error": "Ollama endpoint unavailable",
                                "duration_ms": 12,
                            },
                            "cicd": {
                                "status": "NOT CONFIGURED",
                                "duration_ms": 4,
                            },
                            "sqlite_persistence": {
                                "status": "COMPLETED",
                                "duration_ms": 3,
                            },
                        },
                    }
                ),
                None,
                "2026-12-03T12:00:00",
            ),
        )

    test_user_id, test_token = _create_dashboard_test_session(settings.DB_PATH)
    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.execute("UPDATE analysis_runs SET user_id=?", (test_user_id,))
        connection.execute("UPDATE architecture_snapshots SET user_id=?", (test_user_id,))
        connection.execute("UPDATE agent_findings SET user_id=?", (test_user_id,))
    app = AppTest.from_file(
        REPO_ROOT / "src" / "devopsmind" / "ui" / "app.py",
        default_timeout=60,
    )
    app.session_state["dm_auth_token"] = test_token
    app.run()

    assert not app.exception
    rendered_markdown = "\n".join(str(element.value) for element in app.markdown)
    assert "Open finding" in rendered_markdown
    assert "A searchable dashboard finding" in rendered_markdown
    assert "Apply the safe fix" in rendered_markdown
    assert "Appearance" not in rendered_markdown
    assert "Dark Mode" not in rendered_markdown
    assert app.session_state["dm_theme"] == "Dark"
    assert app.session_state["primary_navigation"] == "Overview"
    assert [app.get_by_key(f"navigate_{key}").label for key in (
        "overview",
        "new_analysis",
        "analysis_history",
        "findings_explorer",
        "architecture_explorer",
        "reports_and_comparisons",
        "integrations_and_diagnostics",
        "agent_center",
    )] == [
        "Overview",
        "New Analysis",
        "Analysis History · 1",
        "Findings Explorer · 2",
        "Architecture Explorer",
        "Reports & Comparisons",
        "Integrations & Diagnostics",
        "Agent Center · 9",
    ]

    app.get_by_key("navigate_agent_center").click().run()
    assert not app.exception
    agent_center_text = "\n".join(
        str(element.value) for element in app.markdown
    )
    assert "Repository Intelligence / Language Analysis" in agent_center_text
    assert "**Language intelligence**" not in agent_center_text

    app.get_by_key("navigate_new_analysis").click().run()
    assert not app.exception
    assert app.session_state["dm_theme"] == "Dark"
    assert app.get_by_key("refresh_database_results") is not None
    assert not any(str(button.label) == "Refresh Database" for button in app.button)
    rendered_markdown = "\n".join(str(element.value) for element in app.markdown)
    assert "Appearance" not in rendered_markdown
    assert "Dark Mode" not in rendered_markdown
    source_radio = app.radio(key="analysis_source_type")
    assert source_radio.value == "Local folder"
    assert app.get_by_key("analysis_log_path").value == ""

    source_radio.set_value("GitHub repository").run()
    assert not app.exception
    github_url_input = next(
        widget for widget in app.text_input if widget.label == "GitHub repository URL"
    )
    github_url_input.set_value("https://github.com/acme/project").run()
    assert not app.exception
    assert any(widget.label == "Branch (optional)" for widget in app.text_input)
    assert any(widget.label == "Analyze repository" for widget in app.button)

    app.radio(key="analysis_source_type").set_value("ZIP archive").run()
    assert not app.exception
    assert any(
        widget.label == "Project ZIP archive" for widget in app.get("file_uploader")
    )

    app.get_by_key("navigate_findings_explorer").click().run()
    assert not app.exception
    assert app.session_state["dm_theme"] == "Dark"
    assert app.get_by_key("findings_export_scope").value == "All findings"
    assert any(widget.label == "Download JSON" for widget in app.get("download_button"))
    assert any(widget.label == "Download CSV" for widget in app.get("download_button"))
    assert any(
        widget.label == "Download Markdown" for widget in app.get("download_button")
    )
    assert len(app.expander) == 2
    assert any("Open finding" in widget.label for widget in app.expander)
    app.get_by_key("findings_group_by").set_value("Source agent").run()
    assert not app.exception
    assert len(app.expander) == 2

    app.get_by_key("navigate_architecture_explorer").click().run()
    assert not app.exception
    visualization_mode = app.get_by_key("architecture_visualization_mode")
    assert visualization_mode.value == "Uploaded Repository Dependency Graph"
    assert list(visualization_mode.options) == [
        "Uploaded Repository Dependency Graph",
        "Uploaded Repository UML Component Diagram",
        "Repository UML Class Diagram",
        "Repository Activity / Sequence Diagrams",
        "Package / Database / Deployment / API",
    ]
    assert app.get("plotly_chart")
    visualization_mode = app.get_by_key("architecture_visualization_mode")
    visualization_mode.set_value("Uploaded Repository UML Component Diagram").run()
    assert not app.exception
    assert app.get("plotly_chart")
    assert app.get_by_key("repository_uml_component_status-ui-run").value == "src/main.py"

    for destination_key, destination in (
        ("analysis_history", "Analysis History"),
        ("reports_and_comparisons", "Reports & Comparisons"),
        ("integrations_and_diagnostics", "Integrations & Diagnostics"),
        ("agent_center", "Agent Center"),
        ("overview", "Overview"),
    ):
        app.get_by_key(f"navigate_{destination_key}").click().run()
        assert not app.exception
        assert app.session_state["primary_navigation"] == destination
        assert app.session_state["dm_selected_run"] == "status-ui-run"

    app.get_by_key("navigate_agent_center").click().run()
    assert not app.exception
    rendered_agent_center = "\n".join(
        str(element.value) for element in app.markdown
    )
    assert "Detected languages" in rendered_agent_center
    assert app.dataframe


def test_refresh_selects_latest_completed_run_and_preserves_manual_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    init_db()
    user_id, token = _create_dashboard_test_session(settings.DB_PATH)
    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.executemany(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [
                (
                    "selection-old",
                    "selection-old",
                    "2026-12-01T10:00:00",
                    None,
                    "COMPLETED",
                    user_id,
                ),
                (
                    "selection-new",
                    "selection-new",
                    "2026-12-02T10:00:00",
                    None,
                    "COMPLETED",
                    user_id,
                ),
            ],
        )

    app = AppTest.from_file(
        REPO_ROOT / "src" / "devopsmind" / "ui" / "app.py",
        default_timeout=60,
    )
    app.session_state["dm_auth_token"] = token
    app.run()
    assert not app.exception
    assert app.session_state["dm_selected_run"] == "selection-new"

    app.get_by_key("dm_run_selector").set_value("selection-old").run()
    assert not app.exception
    assert app.session_state["dm_selected_run"] == "selection-old"

    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.execute(
            """INSERT INTO analysis_runs
               (run_id, project_name, timestamp, health_score, status, user_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                "selection-latest",
                "selection-latest",
                "2026-12-03T10:00:00",
                None,
                "COMPLETED",
                user_id,
            ),
        )
    app.get_by_key("navigate_new_analysis").click().run()
    app.get_by_key("refresh_database_results").click().run()
    assert not app.exception
    assert app.session_state["dm_selected_run"] == "selection-latest"
    assert app.get_by_key("dm_run_selector").value == "selection-latest"

    app.get_by_key("dm_run_selector").set_value("selection-old").run()
    app.get_by_key("navigate_overview").click().run()
    assert not app.exception
    assert app.session_state["dm_selected_run"] == "selection-old"


def test_repository_uml_switches_with_the_selected_analysis_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    init_db()
    with sqlite3.connect(settings.DB_PATH) as connection:
        for run_id, timestamp, module_name in (
            ("uml-old-run", "2026-12-01T10:00:00", "old_component"),
            ("uml-new-run", "2026-12-02T10:00:00", "new_component"),
        ):
            connection.execute(
                """INSERT INTO analysis_runs
                   (run_id, project_name, timestamp, health_score, status)
                   VALUES (?, ?, ?, ?, ?)""",
                (run_id, run_id, timestamp, None, "COMPLETED"),
            )
            connection.execute(
                """INSERT INTO architecture_snapshots
                   (run_id, graph_json, metrics_json, timestamp)
                   VALUES (?, ?, ?, ?)""",

                (
                    run_id,
                    json.dumps(
                        {
                            "modules": [
                                {
                                    "module": module_name,
                                    "file_path": f"{module_name}.py",
                                    "imports": [],
                                    "dependencies": [],
                                    "dependents": [],
                                }
                            ],
                            "edges": [],
                            "parse_errors": [],
                        }
                    ),
                    "{}",
                    timestamp,
                ),
            )

    test_user_id, test_token = _create_dashboard_test_session(settings.DB_PATH)
    with sqlite3.connect(settings.DB_PATH) as connection:
        connection.execute("UPDATE analysis_runs SET user_id=?", (test_user_id,))
        connection.execute("UPDATE architecture_snapshots SET user_id=?", (test_user_id,))
    app = AppTest.from_file(
        REPO_ROOT / "src" / "devopsmind" / "ui" / "app.py",
        default_timeout=60,
    )
    app.session_state["dm_auth_token"] = test_token
    app.run()
    app.get_by_key("navigate_architecture_explorer").click().run()
    app.get_by_key("architecture_visualization_mode").set_value(
        "Uploaded Repository UML Component Diagram"
    ).run()
    selected_run = app.get_by_key("dm_run_selector")
    assert selected_run.value == "uml-new-run"
    assert any("new_component" in str(option) for option in app.get_by_key("repository_uml_component_uml-new-run").options)

    selected_run.set_value("uml-old-run").run()
    assert not app.exception
    assert any("old_component" in str(option) for option in app.get_by_key("repository_uml_component_uml-old-run").options)
    assert all("new_component" not in str(option) for option in app.get_by_key("repository_uml_component_uml-old-run").options)
