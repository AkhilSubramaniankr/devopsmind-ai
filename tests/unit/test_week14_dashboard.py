from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_dashboard_renders_existing_and_week14_tabs_with_temporary_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(settings, "DB_PATH", data_dir / "devopsmind.db")
    init_db()

    app = AppTest.from_file(
        REPO_ROOT / "src" / "devopsmind" / "ui" / "app.py",
        default_timeout=60,
    ).run()

    assert not app.exception
    assert [tab.label for tab in app.tabs] == [
        "Overview",
        "Findings Explorer",
        "Analysis History",
        "New Analysis",
        "Architecture",
        "Reports & Comparison",
        "Integrations & Diagnosis",
    ]
    assert app.radio[0].value == "Local folder"

    app.radio[0].set_value("GitHub repository").run()
    assert not app.exception
    assert any(
        widget.label == "GitHub repository (owner/repository)"
        for widget in app.text_input
    )

    app.radio[0].set_value("ZIP archive").run()
    assert not app.exception
    assert any(
        widget.label == "Project ZIP archive"
        for widget in app.get("file_uploader")
    )
