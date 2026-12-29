from pathlib import Path

from src.devopsmind.languages.detector import detect_repository
from src.devopsmind.languages.analyzers import ANALYZERS
from src.devopsmind.preprocessing.ast_parser import preprocess_repository
import sqlite3

from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.agents.architecture_agent import build_architecture_graph


def test_detects_mixed_language_repository(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text("<project />", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts":{"test":"jest"}}', encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Main.java").write_text("public class Main { public void run() {} }", encoding="utf-8")
    (tmp_path / "src" / "app.ts").write_text("export interface App { id: number }\nexport function start(): void {}", encoding="utf-8")

    profile = detect_repository(tmp_path)

    names = {item.language for item in profile.languages}
    assert "Java" in names
    assert "TypeScript" in names
    assert "Maven" in profile.build_systems
    assert "npm" in profile.package_managers


def test_regex_analyzer_reports_partial_metadata(tmp_path: Path) -> None:
    source = tmp_path / "App.cs"
    source.write_text("using System;\npublic class App { public void Run() {} }", encoding="utf-8")

    result = ANALYZERS["C#"].analyze_file(source)

    assert result.language == "C#"
    assert any(item["name"] == "App" for item in result.classes)
    assert result.metadata["semantic_analysis"] == "partial"


def test_preprocessing_adds_language_profile(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (tmp_path / "main.go").write_text("package main\nfunc main() {}\n", encoding="utf-8")

    result = preprocess_repository(str(tmp_path))

    assert result["language_profile"]["languages"]
    assert "available_tools" in result
    assert any(item["language"] == "Go" for item in result["language_analysis"])


def test_repository_without_recognized_source_is_graceful(tmp_path: Path) -> None:
    (tmp_path / "README.txt").write_text("No source here", encoding="utf-8")

    profile = detect_repository(tmp_path)

    assert profile.no_recognized_source is True


def test_rag_indexes_source_metadata_and_reuses_unchanged_chunks(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    project = tmp_path / "project"
    project.mkdir()
    source = project / "main.py"
    source.write_text("def main():\n    return 1\n", encoding="utf-8")

    class FakeEmbedder:
        def __init__(self) -> None:
            self.document_calls = 0

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            self.document_calls += 1
            return [[1.0, 0.5] for _ in texts]

        def embed_query(self, _text: str) -> list[float]:
            return [1.0, 0.5]

    embedder = FakeEmbedder()
    agent = DocumentationRAGAgent(database, embedder)
    first = agent.index_and_retrieve(project, "main")
    second = agent.index_and_retrieve(project, "main")

    assert first["status"] == "COMPLETED"
    assert second["status"] == "COMPLETED"
    assert embedder.document_calls == 1
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT language, document_type, start_line, end_line, embedding_model FROM knowledge_chunks LIMIT 1"
        ).fetchone()
    assert row[0] == "Python"
    assert row[1] == "source"
    assert row[2] == 1
    assert row[4] == "nomic-embed-text"


def test_rag_rejects_empty_or_misaligned_embeddings(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("A useful document", encoding="utf-8")

    class EmptyEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[] for _ in texts]

        def embed_query(self, _text: str) -> list[float]:
            return [1.0]

    import pytest
    with pytest.raises(RuntimeError, match="empty vector"):
        DocumentationRAGAgent(database, EmptyEmbedder()).index_and_retrieve(project, "document")


def test_java_health_checker_fixture_parses_architecture_and_rag(tmp_path: Path) -> None:
    project = tmp_path / "HealthChecker"
    (project / "src" / "main" / "java" / "com" / "example").mkdir(parents=True)
    source = project / "src" / "main" / "java" / "com" / "example" / "HealthChecker.java"
    source.write_text(
        "package com.example;\n"
        "import java.net.HttpURLConnection;\n"
        "public class HealthChecker extends BaseChecker implements HealthMonitor {\n"
        "  private int timeout;\n"
        "  public HealthChecker(int timeout) { this.timeout = timeout; }\n"
        "  public boolean isHealthy(String url) { return true; }\n"
        "}\n"
        "interface HealthMonitor {}\n"
        "class BaseChecker {}\n",
        encoding="utf-8",
    )

    profile = detect_repository(project)
    java_detection = next(item for item in profile.languages if item.language == "Java")
    assert java_detection.file_count == 1

    result = ANALYZERS["Java"].analyze_file(source)
    assert result.metadata["parser"] == "javalang"
    assert result.metadata["package"] == "com.example"
    assert any(item["name"] == "HealthChecker" for item in result.classes)
    assert any(item["name"] == "isHealthy" for item in result.functions)
    assert "java.net.HttpURLConnection" in result.imports

    graph, modules, parse_errors = build_architecture_graph(project)
    assert parse_errors == []
    java_modules = [item for item in modules if item.get("language") == "Java"]
    assert java_modules
    assert any(item["name"] == "HealthChecker" for item in java_modules)
    assert any(item["package_or_module"] == "com.example" for item in java_modules)

    database = tmp_path / "rag.db"

    class FakeEmbedder:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, float(len(text))] for text in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, float(len(text))]

    rag = DocumentationRAGAgent(database, FakeEmbedder())
    retrieval = rag.index_and_retrieve(project, "Which classes are responsible for health checking?")
    assert retrieval["chunks_discovered"] > 0
    assert retrieval["chunks_indexed"] > 0
    assert retrieval["matches"]
    assert any(match["source_path"].endswith(".java") for match in retrieval["matches"])
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT count(*), sum(language='Java'), sum(source_path LIKE '%.java') FROM knowledge_chunks"
        ).fetchone()
    assert row[0] > 0
    assert row[1] > 0
    assert row[2] > 0
