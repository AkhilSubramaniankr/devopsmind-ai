from __future__ import annotations

import sqlite3
from pathlib import Path


def get_latest_completed_run_id(db_path: str | Path, user_id: str) -> str | None:
    """Get the newest successfully completed run for one internal user ID."""
    if not user_id:
        return None
    database = Path(db_path)
    if not database.is_file():
        return None
    try:
        with sqlite3.connect(database, timeout=5) as connection:
            row = connection.execute(
                """SELECT run_id
                   FROM analysis_runs
                   WHERE user_id = ? AND UPPER(TRIM(status)) = 'COMPLETED'
                   ORDER BY timestamp DESC, run_id DESC
                   LIMIT 1""",
                (user_id,),
            ).fetchone()
        return str(row[0]) if row else None
    except sqlite3.Error:
        return None
