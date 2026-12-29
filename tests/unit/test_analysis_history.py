from pathlib import Path
import sqlite3

from src.devopsmind.analysis_history import get_latest_completed_run_id


def test_latest_completed_is_user_scoped_and_deterministic(tmp_path: Path) -> None:
    db = tmp_path / "analysis.db"
    with sqlite3.connect(db) as connection:
        connection.execute("""CREATE TABLE analysis_runs (
            run_id TEXT PRIMARY KEY, project_name TEXT, timestamp TEXT,
            health_score INTEGER, status TEXT, user_id TEXT, repository_id TEXT
        )""")
        rows = [
            ("old-a", "A", "2026-12-17T09:00:00", "COMPLETED", "user-a"),
            ("tie-b", "B", "2026-12-17T10:00:00", "COMPLETED", "user-a"),
            ("tie-z", "Z", "2026-12-17T10:00:00", "COMPLETED", "user-a"),
            ("failed-new", "F", "2026-12-17T11:00:00", "FAILED", "user-a"),
            ("user-b-new", "B", "2026-12-17T12:00:00", "COMPLETED", "user-b"),
        ]
        connection.executemany(
            "INSERT INTO analysis_runs(run_id,project_name,timestamp,status,user_id) VALUES(?,?,?,?,?)",
            rows,
        )

    assert get_latest_completed_run_id(db, "user-a") == "tie-z"
    assert get_latest_completed_run_id(db, "user-b") == "user-b-new"
    assert get_latest_completed_run_id(db, "missing") is None
