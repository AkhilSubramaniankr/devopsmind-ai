from pathlib import Path
import json
import sqlite3

import pytest

from src.devopsmind.agents.architecture_agent import build_architecture_graph
from src.devopsmind.agents.code_review_agent import CodeReviewAgent
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.agents.security_agent import SecurityAgent
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.languages.analyzers import ANALYZERS
from src.devopsmind.languages.detector import detect_repository

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "multilang"

LANGUAGE_BY_FIXTURE = {
    "python": "Python", "java": "Java", "javascript": "JavaScript",
    "typescript": "TypeScript", "csharp": "C#", "go": "Go",
    "c": "C", "cpp": "C++", "php": "PHP",
}


@pytest.mark.parametrize(("fixture_name", "language"), LANGUAGE_BY_FIXTURE.items())
def test_language_fixture_detection_parsing_architecture_and_rag(tmp_path: Path, fixture_name: str, language: str) -> None:
    root = FIXTURES / fixture_name
    profile = detect_repository(root)
    assert language in {item.language for item in profile.languages}

    analyzer = ANALYZERS[language]
    source_files = analyzer.detect_source_files(root)
    assert source_files

    results = [analyzer.analyze_file(path) for path in source_files]
    assert any(not item.parse_errors or item.metadata.get("parser") == "javalang" for item in results)
    assert any(item.functions or item.classes or item.interfaces or item.imports or item.symbols for item in results)

    graph, modules, parse_errors = build_architecture_graph(root)
    assert graph.number_of_nodes() >= 1
    assert modules

    database = tmp_path / f"{fixture_name}.db"

    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, float(index + 1)] for index, _ in enumerate(texts)]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, float(len(text))]

    rag = DocumentationRAGAgent(database, FakeEmbedder())
    retrieval = rag.index_and_retrieve(root, "Explain the health service and dependencies")
    assert retrieval["chunks_discovered"] > 0
    assert retrieval["chunks_indexed"] > 0
    assert retrieval["matches"]
    assert all(match["source_path"] for match in retrieval["matches"])

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM knowledge_chunks").fetchone()[0] > 0


def test_mixed_fixture_detects_js_ts_and_java() -> None:
    root = FIXTURES / "mixed"
    profile = detect_repository(root)
    names = {item.language for item in profile.languages}
    assert {"JavaScript", "TypeScript", "Java"}.issubset(names)

    graph, modules, parse_errors = build_architecture_graph(root)
    assert graph.number_of_nodes() >= 3
    assert any(item.get("language") == "Java" for item in modules)
    assert any(item.get("language") == "JavaScript" for item in modules)
    assert any(item.get("language") == "TypeScript" for item in modules)


def test_code_review_and_security_agents_normalize_missing_tool_diagnostics(tmp_path: Path) -> None:
    root = FIXTURES / "javascript"
    code_findings = CodeReviewAgent("validation-run").analyze(str(root))
    security_findings = SecurityAgent("validation-run").analyze(str(root))

    assert any("PARTIAL_ANALYSIS" in finding.title or "TOOLING" in finding.title for finding in code_findings)
    assert any("TOOLING" in finding.title or finding.agent_name == "SecurityAgent" for finding in security_findings)


def test_architecture_persists_for_selected_run(tmp_path: Path) -> None:
    database = tmp_path / "architecture.db"
    init_db(database)
    root = FIXTURES / "mixed"
    graph, modules, parse_errors = build_architecture_graph(root)

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO analysis_runs(run_id, project_name, timestamp, health_score, status) VALUES (?, ?, ?, ?, ?)",
            ("mixed-run", "mixed", "2026-12-16T00:00:00", 0, "COMPLETED"),
        )
        connection.execute(
            "INSERT INTO architecture_snapshots(run_id, graph_json, metrics_json, timestamp) VALUES (?, ?, ?, ?)",
            (
                "mixed-run",
                json.dumps({"modules": modules, "edges": [{"source": source, "target": target} for source, target in graph.edges], "parse_errors": parse_errors}),
                json.dumps({"node_count": graph.number_of_nodes(), "edge_count": graph.number_of_edges()}),
                "2026-12-16T00:00:00",
            ),
        )
        snapshot = connection.execute(
            "SELECT graph_json, metrics_json FROM architecture_snapshots WHERE run_id=?",
            ("mixed-run",),
        ).fetchone()

    assert snapshot is not None
    assert json.loads(snapshot[0])["modules"]
    assert json.loads(snapshot[1])["node_count"] >= 3


def test_python_and_java_regression_fixtures() -> None:
    for fixture_name in ("python", "java"):
        root = FIXTURES / fixture_name
        graph, modules, parse_errors = build_architecture_graph(root)
        assert graph.number_of_nodes() > 0
        assert modules
        assert isinstance(parse_errors, list)
