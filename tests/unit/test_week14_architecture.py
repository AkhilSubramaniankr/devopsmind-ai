from pathlib import Path

from src.devopsmind.agents.architecture_agent import (
    architecture_snapshot,
    build_architecture_graph,
)


def test_architecture_graph_resolves_import_dependencies(tmp_path: Path) -> None:
    (tmp_path / "consumer.py").write_text(
        "import provider\nfrom provider import helper\n", encoding="utf-8"
    )
    (tmp_path / "provider.py").write_text("def helper():\n    return True\n", encoding="utf-8")

    graph, modules, errors = build_architecture_graph(tmp_path)

    assert errors == []
    assert set(graph.edges) == {("consumer", "provider")}
    consumer = next(module for module in modules if module["module"] == "consumer")
    assert consumer["dependencies"] == ["provider"]
    assert consumer["dependency_count"] == 1
    provider = next(module for module in modules if module["module"] == "provider")
    assert provider["dependents"] == ["consumer"]
    assert provider["dependent_count"] == 1


def test_architecture_graph_detects_circular_dependencies(tmp_path: Path) -> None:
    (tmp_path / "first.py").write_text("import second\n", encoding="utf-8")
    (tmp_path / "second.py").write_text("import first\n", encoding="utf-8")

    graph, modules, errors = build_architecture_graph(tmp_path)
    snapshot = architecture_snapshot(graph, modules, errors)

    assert snapshot["cycles"] == [["first", "second"]]
    assert snapshot["metrics"]["cycles_count"] == 1


def test_java_import_resolves_to_internal_package_type(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "HealthService.java").write_text(
        "package com.example; import com.example.Provider; public class HealthService { Provider provider; }",
        encoding="utf-8",
    )
    (source / "Provider.java").write_text(
        "package com.example; public class Provider {}",
        encoding="utf-8",
    )

    graph, modules, errors = build_architecture_graph(tmp_path)

    assert any(module.get("language") == "Java" for module in modules)
    assert ("com.example.HealthService", "com.example.Provider") in graph.edges


def test_architecture_graph_handles_empty_directory(tmp_path: Path) -> None:
    graph, modules, errors = build_architecture_graph(tmp_path)
    snapshot = architecture_snapshot(graph, modules, errors)

    assert graph.number_of_nodes() == 0
    assert modules == []
    assert errors == []
    assert snapshot["metrics"]["node_count"] == 0
    assert snapshot["metrics"]["average_dependency_count"] == 0


def test_architecture_graph_keeps_module_and_reports_ast_error(tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (tmp_path / "valid.py").write_text("import broken\n", encoding="utf-8")

    graph, modules, errors = build_architecture_graph(tmp_path)

    assert set(graph.nodes) == {"broken", "valid"}
    assert set(graph.edges) == {("valid", "broken")}
    assert [error["module"] for error in errors] == ["broken"]
    assert next(module for module in modules if module["module"] == "broken")["line_count"] == 1


def test_architecture_graph_resolves_relative_package_imports(tmp_path: Path) -> None:
    package = tmp_path / "sample"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "consumer.py").write_text("from . import provider\n", encoding="utf-8")
    (package / "provider.py").write_text("VALUE = 1\n", encoding="utf-8")

    graph, _, errors = build_architecture_graph(tmp_path)

    assert errors == []
    assert ("sample.consumer", "sample.provider") in graph.edges


def test_architecture_graph_resolves_src_prefixed_imports(tmp_path: Path) -> None:
    source = tmp_path / "src"
    package = source / "sample"
    package.mkdir(parents=True)
    (package / "consumer.py").write_text(
        "from src.sample.provider import VALUE\n", encoding="utf-8"
    )
    (package / "provider.py").write_text("VALUE = 1\n", encoding="utf-8")

    graph, _, errors = build_architecture_graph(source)

    assert errors == []
    assert ("sample.consumer", "sample.provider") in graph.edges
