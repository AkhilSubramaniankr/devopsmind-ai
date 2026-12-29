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
            details_json TEXT,
            timestamp TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES analysis_runs(run_id)
        )
    """)
    finding_columns = {
        row[1] for row in cursor.execute("PRAGMA table_info(agent_findings)")
    }
    if "details_json" not in finding_columns:
        cursor.execute("ALTER TABLE agent_findings ADD COLUMN details_json TEXT")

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

    knowledge_columns = {
        row[1] for row in cursor.execute("PRAGMA table_info(knowledge_chunks)")
    }
    knowledge_migrations = {
        "document_id": "TEXT",
        "repository_id": "TEXT",
        "analysis_run_id": "TEXT",
        "user_id": "TEXT",
        "file_name": "TEXT",
        "language": "TEXT",
        "framework": "TEXT",
        "start_line": "INTEGER",
        "end_line": "INTEGER",
        "document_type": "TEXT",
        "embedding_model": "TEXT",
        "chunking_version": "TEXT",
        "created_at": "TEXT",
    }
    for column, declaration in knowledge_migrations.items():
        if column not in knowledge_columns:
            cursor.execute(f"ALTER TABLE knowledge_chunks ADD COLUMN {column} {declaration}")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_repository_active ON knowledge_chunks(repository_path, is_active)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_content_hash ON knowledge_chunks(repository_path, content_hash)")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            login_id TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS repositories (
            repository_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            path TEXT NOT NULL,
            source_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(user_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(user_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS login_attempts (
            attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
            login_id TEXT NOT NULL,
            attempted_at TEXT NOT NULL,
            succeeded INTEGER NOT NULL DEFAULT 0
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

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS language_intelligence_results (
            analysis_run_id TEXT PRIMARY KEY,
            repository_id TEXT NOT NULL,
            detected_languages_json TEXT NOT NULL,
            frameworks_json TEXT NOT NULL,
            framework_details_json TEXT NOT NULL DEFAULT '{}',
            build_systems_json TEXT NOT NULL,
            project_types_json TEXT NOT NULL DEFAULT '[]',
            package_managers_json TEXT NOT NULL DEFAULT '{}',
            test_frameworks_json TEXT NOT NULL DEFAULT '{}',
            parser_selection_json TEXT NOT NULL,
            tool_availability_json TEXT NOT NULL,
            missing_tools_json TEXT NOT NULL DEFAULT '{}',
            capability_matrix_json TEXT NOT NULL,
            execution_plan_json TEXT NOT NULL,
            diagnostics_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'COMPLETED',
            created_at TEXT NOT NULL,
            FOREIGN KEY(analysis_run_id) REFERENCES analysis_runs(run_id)
        )
    """)
    language_result_columns = {
        row[1] for row in cursor.execute("PRAGMA table_info(language_intelligence_results)")
    }
    language_result_migrations = {
        "framework_details_json": "TEXT NOT NULL DEFAULT '{}'",
        "project_types_json": "TEXT NOT NULL DEFAULT '[]'",
        "package_managers_json": "TEXT NOT NULL DEFAULT '{}'",
        "test_frameworks_json": "TEXT NOT NULL DEFAULT '{}'",
        "missing_tools_json": "TEXT NOT NULL DEFAULT '{}'",
        "status": "TEXT NOT NULL DEFAULT 'COMPLETED'",
    }
    for column, declaration in language_result_migrations.items():
        if column not in language_result_columns:
            cursor.execute(
                f"ALTER TABLE language_intelligence_results ADD COLUMN {column} {declaration}"
            )

    ownership_columns = {
        "analysis_runs": ("user_id", "repository_id"),
        "agent_findings": ("user_id", "repository_id"),
        "architecture_snapshots": ("user_id", "repository_id"),
        "analysis_artifacts": ("user_id", "repository_id"),
        "language_intelligence_results": ("user_id",),
    }
    for table, columns in ownership_columns.items():
        existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS security_audit_logs (
            audit_id TEXT PRIMARY KEY,
            actor_user_id TEXT,
            action TEXT NOT NULL,
            target_user_id TEXT,
            success INTEGER NOT NULL DEFAULT 0,
            details TEXT,
            created_at TEXT NOT NULL
        )
    """)

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_login_id ON users(login_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, revoked, expires_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup ON login_attempts(login_id, succeeded, attempted_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_repositories_user ON repositories(user_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_analysis_runs_user ON analysis_runs(user_id, timestamp)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_agent_findings_user_run ON agent_findings(user_id, run_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_architecture_user_run ON architecture_snapshots(user_id, run_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_artifacts_user_run ON analysis_artifacts(user_id, run_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_language_user_run ON language_intelligence_results(user_id, analysis_run_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_user_repository ON knowledge_chunks(user_id, repository_id, is_active)")

    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database successfully initialized at {settings.DB_PATH}")
