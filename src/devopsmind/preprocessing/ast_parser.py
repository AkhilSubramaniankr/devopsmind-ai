import ast
from pathlib import Path
from typing import Any

from src.devopsmind.ingestion.file_parser import scan_repository
from src.devopsmind.languages.analyzers import ANALYZERS
from src.devopsmind.languages.detector import detect_repository
from src.devopsmind.languages.tool_registry import detect_tools

SUPPORTED_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".sql",
    ".md",
    ".markdown",
    ".rst",
    ".txt",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".java",
    ".cs",
    ".go",
    ".c",
    ".h",
    ".cpp",
    ".cc",
    ".cxx",
    ".hpp",
    ".hh",
    ".hxx",
    ".php",
}


def parse_python_file(file_path: str) -> dict[str, Any]:
    """Parses a Python file using AST to extract imports, classes, functions, and docstrings."""
    path = Path(file_path)
    if not path.exists() or path.suffix.lower() != ".py":
        return {"error": "Invalid or non-Python file"}

    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        code = f.read()

    try:
        tree = ast.parse(code, filename=str(path))
    except SyntaxError as e:
        return {"error": f"SyntaxError during AST parsing: {e}"}

    imports = []
    functions = []
    classes = []

    for node in ast.iter_child_nodes(tree):
        # Extract Imports
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append({"name": alias.name, "as": alias.asname})
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                imports.append({"from": module, "name": alias.name, "as": alias.asname})

        # Extract Top-level Functions
        elif isinstance(node, ast.FunctionDef):
            functions.append(
                {
                    "name": node.name,
                    "line": node.lineno,
                    "args": [arg.arg for arg in node.args.args],
                    "docstring": ast.get_docstring(node),
                }
            )

        # Extract Classes and Method Metadata
        elif isinstance(node, ast.ClassDef):
            class_methods = []
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    class_methods.append(
                        {
                            "name": item.name,
                            "line": item.lineno,
                            "args": [arg.arg for arg in item.args.args],
                            "docstring": ast.get_docstring(item),
                        }
                    )
            classes.append(
                {
                    "name": node.name,
                    "line": node.lineno,
                    "docstring": ast.get_docstring(node),
                    "methods": class_methods,
                }
            )

    return {
        "file_path": str(path),
        "module_docstring": ast.get_docstring(tree),
        "imports": imports,
        "classes": classes,
        "functions": functions,
        "line_count": len(code.splitlines()),
    }


def preprocess_repository(
    repository_path: str,
    *,
    max_files: int = 20_000,
    max_python_file_bytes: int = 1_000_000,
    max_total_ast_bytes: int = 50_000_000,
) -> dict[str, Any]:
    """Inventory supported project files and extract metadata from bounded Python files."""
    inventory = scan_repository(repository_path, max_files=max_files)

    supported = [
        item for item in inventory if item["extension"] in SUPPORTED_EXTENSIONS
    ]
    python_ast: list[dict[str, Any]] = []
    total_ast_bytes = 0
    for item in supported:
        if item["extension"] != ".py":
            continue
        if (
            item["size_bytes"] > max_python_file_bytes
            or total_ast_bytes + item["size_bytes"] > max_total_ast_bytes
        ):
            python_ast.append(
                {
                    "file_path": item["full_path"],
                    "error": (
                        "Python file skipped by the per-file or aggregate AST size limit"
                    ),
                }
            )
            continue
        total_ast_bytes += item["size_bytes"]
        try:
            python_ast.append(parse_python_file(item["full_path"]))
        except OSError as exc:
            python_ast.append(
                {
                    "file_path": item["full_path"],
                    "error": f"Could not read Python source: {exc}",
                }
            )

    language_profile = detect_repository(repository_path, max_files=max_files)
    language_languages = [item.language for item in language_profile.languages]
    language_analysis = []
    for item in supported:
        suffix = item["extension"]
        analyzer_registration = {
            ".py": "Python",
            ".java": "Java",
            ".js": "JavaScript",
            ".jsx": "JavaScript",
            ".mjs": "JavaScript",
            ".ts": "TypeScript",
            ".tsx": "TypeScript",
            ".cs": "C#",
            ".go": "Go",
            ".c": "C",
            ".h": "C",
            ".cpp": "C++",
            ".cc": "C++",
            ".cxx": "C++",
            ".hpp": "C++",
            ".hh": "C++",
            ".hxx": "C++",
            ".php": "PHP",
        }.get(suffix)
        if analyzer_registration:
            analyzed = ANALYZERS[analyzer_registration].analyze_file(item["full_path"])
            language_analysis.append({
                "language": analyzed.language,
                "file_path": analyzed.file_path,
                "functions": analyzed.functions,
                "classes": analyzed.classes,
                "interfaces": analyzed.interfaces,
                "imports": analyzed.imports,
                "dependencies": analyzed.dependencies,
                "symbols": analyzed.symbols,
                "relationships": analyzed.relationships,
                "parse_errors": [
                    {"file_path": error.file_path, "error": error.error}
                    for error in analyzed.parse_errors
                ],
                "metadata": analyzed.metadata,
            })

    return {
        "status": "completed",
        "file_count": len(inventory),
        "supported_file_count": len(supported),
        "python_file_count": sum(item["extension"] == ".py" for item in supported),
        "python_ast_error_count": sum("error" in item for item in python_ast),
        "language_profile": {
            "languages": [
                {"language": item.language, "file_count": item.file_count, "confidence": item.confidence, "evidence": item.evidence}
                for item in language_profile.languages
            ],
            "frameworks": language_profile.frameworks,
            "build_systems": language_profile.build_systems,
            "test_frameworks": language_profile.test_frameworks,
            "package_managers": language_profile.package_managers,
            "excluded_file_count": len(language_profile.excluded_files),
            "no_recognized_source": language_profile.no_recognized_source,
        },
        "available_tools": detect_tools(language_languages),
        "language_analysis": language_analysis,
        "inventory": supported,
        "python_ast": python_ast,
    }
