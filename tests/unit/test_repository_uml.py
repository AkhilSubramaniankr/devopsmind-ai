from pathlib import Path

from src.devopsmind.ui.repository_uml import (
    build_repository_uml_figure,
    build_repository_uml_model,
    repository_uml_svg,
)


def test_repository_uml_uses_ast_modules_import_edges_and_displays_groups(
    tmp_path: Path,
) -> None:
    (tmp_path / "main.py").write_text(
        '"""Application entry point."""\nimport calculator\n', encoding="utf-8"
    )
    (tmp_path / "calculator.py").write_text(
        '"""Core calculator operations."""\nimport scientific\nimport numpy\n'
        "class Calculator: pass\n\ndef add(a, b): return a + b\n",
        encoding="utf-8",
    )
    modules = [
        {
            "module": "main",
            "file_path": "main.py",
            "imports": ["calculator"],
            "dependencies": ["calculator"],
            "dependents": [],
        },
        {
            "module": "calculator",
            "file_path": "calculator.py",
            "imports": ["scientific", "numpy"],
            "dependencies": ["scientific"],
            "dependents": ["main"],
        },
        {
            "module": "scientific",
            "file_path": "scientific.py",
            "imports": [],
            "dependencies": [],
            "dependents": ["calculator"],
        },
        {
            "module": "history",
            "file_path": "history.py",
            "imports": [],
            "dependencies": [],
            "dependents": [],
        },
        {
            "module": "validators",
            "file_path": "validators.py",
            "imports": [],
            "dependencies": [],
            "dependents": [],
        },
        {
            "module": "utils",
            "file_path": "utils/__init__.py",
            "imports": [],
            "dependencies": [],
            "dependents": [],
        },
        {
            "module": "tests.test_calculator",
            "file_path": "tests/test_calculator.py",
            "imports": ["calculator"],
            "dependencies": ["calculator"],
            "dependents": [],
        },
    ]
    ast_entries = [
        {
            "file_path": str(tmp_path / "main.py"),
            "module_docstring": "Application entry point.",
            "functions": [],
            "classes": [],
            "imports": [{"name": "calculator"}],
        },
        {
            "file_path": str(tmp_path / "calculator.py"),
            "module_docstring": "Core calculator operations.",
            "functions": [{"name": "add", "line": 5}],
            "classes": [{"name": "Calculator", "line": 3}],
            "imports": [{"name": "scientific"}, {"name": "numpy"}],
        },
    ]

    components, dependencies, parse_errors = build_repository_uml_model(
        {
            "graph": {
                "modules": modules,
                "edges": [
                    {"source": "main", "target": "calculator"},
                    {"source": "calculator", "target": "scientific"},
                    {"source": "tests.test_calculator", "target": "calculator"},
                ],
                "parse_errors": [],
            }
        },
        {"python_ast": ast_entries},
        target_root=tmp_path,
    )

    component_by_id = {component.id: component for component in components}
    dependency_pairs = {(edge.source, edge.target) for edge in dependencies}
    assert not parse_errors
    assert component_by_id["main"].group == "Entry points"
    assert component_by_id["calculator"].group == "Core modules"
    assert component_by_id["history"].group == "Data and persistence"
    assert component_by_id["validators"].group == "Utilities"
    assert component_by_id["tests.test_calculator"].group == "Tests"
    assert component_by_id["calculator"].source_file == "calculator.py"
    assert component_by_id["calculator"].description == "Core calculator operations."
    assert component_by_id["calculator"].functions == ("add",)
    assert component_by_id["calculator"].classes == ("Calculator",)
    assert dependency_pairs == {
        ("main", "calculator"),
        ("calculator", "scientific"),
        ("tests.test_calculator", "calculator"),
        ("calculator", "external:numpy"),
    }

    figure = build_repository_uml_figure(components, dependencies)
    svg = repository_uml_svg(components, dependencies)
    assert figure.data
    assert len(figure.layout.shapes) >= len(components)
    assert "<svg " in svg
    assert "calculator" in svg


def test_repository_uml_reports_empty_and_partially_parsed_snapshots() -> None:
    empty, empty_edges, empty_errors = build_repository_uml_model(
        {"graph": {"modules": [], "edges": [], "parse_errors": []}}
    )
    partial, _, partial_errors = build_repository_uml_model(
        {
            "graph": {
                "modules": [
                    {
                        "module": "valid",
                        "file_path": "valid.py",
                        "imports": [],
                        "dependencies": [],
                        "dependents": [],
                    }
                ],
                "edges": [],
                "parse_errors": [
                    {"module": "broken", "file_path": "broken.py", "error": "SyntaxError"}
                ],
            }
        },
        {
            "python_ast": [
                {"file_path": "valid.py", "functions": [], "classes": []},
                {"file_path": "broken.py", "error": "SyntaxError"},
            ]
        },
    )

    assert empty == []
    assert empty_edges == []
    assert empty_errors == []
    assert [component.id for component in partial] == ["valid"]
    assert len(partial_errors) == 1
