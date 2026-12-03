import sqlite3
from pathlib import Path

from src.devopsmind.config import settings


def init_db(db_path: str | Path | None = None) -> None:
    database_path = Path(db_path) if db_path is not None else settings.DB_PATH
    database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(database_path)
    cursor = conn.cursor()

    # Analysis Snapshots
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS analysis_runs (
            run_id TEXT PRIMARY KEY,
            project_name TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            health_score INTEGER DEFAULT 0,
            status TEXT NOT NULL
        )
    """)

    # Agent Findings
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS agent_findings (
            finding_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            agent_name TEXT NOT NULL,
            severity TEXT NOT NULL,
            file_path TEXT NOT NULL,
            line_number INTEGER,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            recommended_fix TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES analysis_runs(run_id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS architecture_snapshots (
            run_id TEXT PRIMARY KEY,
            graph_json TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES analysis_runs(run_id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS knowledge_chunks (
            repository_path TEXT NOT NULL,
            source_path TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            content TEXT NOT NULL,
            embedding_json TEXT NOT NULL,
            indexed_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(repository_path, source_path, chunk_index)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS analysis_artifacts (
            run_id TEXT NOT NULL,
            artifact_type TEXT NOT NULL,
            content_json TEXT NOT NULL,
            content_text TEXT,
            timestamp TEXT NOT NULL,
            PRIMARY KEY(run_id, artifact_type),
            FOREIGN KEY(run_id) REFERENCES analysis_runs(run_id)
        )
    """)

    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database successfully initialized at {settings.DB_PATH}")
