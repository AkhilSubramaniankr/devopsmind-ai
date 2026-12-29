from __future__ import annotations

import importlib.metadata
import json
import os
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from src.devopsmind.languages.analyzers import ANALYZERS
from src.devopsmind.languages.detector import detect_repository
from src.devopsmind.languages.registry import LANGUAGE_REGISTRY
from src.devopsmind.languages.tool_registry import detect_tools

_IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "vendor", "build", "dist",
    "target", "bin", "obj", "__pycache__",
}
_MANIFEST_NAMES = {
    "requirements.txt", "pyproject.toml", "Pipfile", "setup.py", "pom.xml",
    "build.gradle", "build.gradle.kts", "package.json", "tsconfig.json",
    "composer.json", "go.mod", "CMakeLists.txt", "Makefile",
    "manage.py", "angular.json", "phpunit.xml", "phpunit.xml.dist",
    "pytest.ini", "tox.ini", "jest.config.js", "jest.config.ts",
    "vitest.config.js", "vitest.config.ts", "next.config.js",
    "next.config.mjs", "vue.config.js", "vite.config.ts",
    "yarn.lock", "pnpm-lock.yaml", "package-lock.json",
}
_DEPENDENCY_FRAMEWORKS = {
    "django": ("Django", "Python"), "flask": ("Flask", "Python"),
    "fastapi": ("FastAPI", "Python"), "spring-boot": ("Spring Boot", "Java"),
    "springframework.boot": ("Spring Boot", "Java"),
    "react": ("React", "JavaScript"), "react-dom": ("React", "JavaScript"),
    "angular": ("Angular", "TypeScript"), "vue": ("Vue", "JavaScript"),
    "express": ("Express", "JavaScript"), "next": ("Next.js", "JavaScript"),
    "microsoft.aspnetcore": ("ASP.NET Core", "C#"),
    "gin-gonic/gin": ("Gin", "Go"), "labstack/echo": ("Echo", "Go"),
    "laravel/framework": ("Laravel", "PHP"), "symfony/": ("Symfony", "PHP"),
}
_TEST_DEPENDENCIES = {
    "pytest": "pytest", "unittest": "unittest", "junit": "JUnit",
    "jest": "Jest", "vitest": "Vitest", "mocha": "Mocha",
    "xunit": "xUnit", "nunit": "NUnit", "mstest": "MSTest",
    "phpunit": "PHPUnit", "testify": "testify",
}
_TEST_FRAMEWORK_LANGUAGES = {
    "pytest": "Python", "unittest": "Python", "JUnit": "Java",
    "Jest": "JavaScript", "Vitest": "JavaScript", "Mocha": "JavaScript",
    "xUnit": "C#", "NUnit": "C#", "MSTest": "C#",
    "PHPUnit": "PHP", "testify": "Go",
}
_TEST_CONFIGS = {
    "pytest.ini": "pytest",
    "tox.ini": "tox",
    "phpunit.xml": "PHPUnit",
    "phpunit.xml.dist": "PHPUnit",
    "jest.config.js": "Jest",
    "jest.config.ts": "Jest",
    "vitest.config.js": "Vitest",
    "vitest.config.ts": "Vitest",
}


def _read_manifest(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 1_000_000:
        raise ValueError("manifest exceeds the 1 MB inspection limit")
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.name == "package.json" or path.name == "composer.json":
        value = json.loads(text)
        if not isinstance(value, dict):
            raise ValueError("manifest root must be an object")
        return value
    if path.name == "pyproject.toml":
        return tomllib.loads(text)
    if path.name == "pom.xml" or path.suffix == ".csproj":
        root = ET.fromstring(text)
        return {
            "xml_text": text,
            "xml_root": root.tag.rsplit("}", 1)[-1],
            "package_names": [
                node.text.strip()
                for node in root.iter()
                if node.tag.rsplit("}", 1)[-1] in {"artifactId", "PackageReference"}
                and node.text and node.text.strip()
            ],
        }
    return {"text": text}


def _find_manifests(root: Path) -> list[Path]:
    paths: list[Path] = []
    scanned = 0
    for current, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = sorted(
            name for name in directories
            if name.casefold() not in _IGNORED_DIRS
            and not (Path(current) / name).is_symlink()
        )
        for filename in filenames:
            scanned += 1
            if scanned > 20_000:
                return sorted(paths)
            path = Path(current) / filename
            if filename in _MANIFEST_NAMES or filename.endswith(".csproj"):
                paths.append(path)
                if len(paths) >= 500:
                    return sorted(paths)
    return sorted(paths)


def _dependencies(manifest: dict[str, Any]) -> set[str]:
    found = {str(item).casefold() for item in manifest.get("package_names", [])}
    for key in ("dependencies", "devDependencies", "peerDependencies", "require", "require-dev"):
        value = manifest.get(key, {})
        if isinstance(value, dict):
            found.update(str(name).casefold() for name in value)
    project = manifest.get("project", {})
    if isinstance(project, dict):
        found.update(str(item).casefold() for item in project.get("dependencies", []))
        optional = project.get("optional-dependencies", {})
        if isinstance(optional, dict):
            for entries in optional.values():
                found.update(str(item).casefold() for item in entries)
    tool = manifest.get("tool", {})
    poetry = tool.get("poetry", {}) if isinstance(tool, dict) else {}
    if isinstance(poetry, dict):
        for key in ("dependencies", "dev-dependencies", "group"):
            section = poetry.get(key, {})
            if isinstance(section, dict):
                found.update(str(name).casefold() for name in section)
    text = str(manifest.get("text", "")).casefold()
    if text:
        found.update(text.split())
    return found


def _parser_details(language: str) -> dict[str, Any]:
    if language == "Python":
        return {
            "name": "Python AST",
            "version": "stdlib",
            "availability": "AVAILABLE",
            "capability": "FULL_SYNTAX_TREE",
            "fallback_available": False,
            "limitations": [],
        }
    if language == "Java":
        try:
            version = importlib.metadata.version("javalang")
            return {
                "name": "javalang",
                "version": version,
                "availability": "AVAILABLE",
                "capability": "STRUCTURAL",
                "fallback_available": True,
                "limitations": ["Does not support every modern Java language feature."],
            }
        except importlib.metadata.PackageNotFoundError:
            return {
                "name": "regex-fallback",
                "version": "built-in",
                "availability": "AVAILABLE",
                "capability": "PARTIAL",
                "fallback_available": True,
                "limitations": ["No grammar-based Java parser is installed."],
            }
    return {
        "name": "regex-fallback",
        "version": "built-in",
        "availability": "AVAILABLE",
        "capability": "PARTIAL",
        "fallback_available": False,
        "limitations": ["Structural matches are not compiler-grade parsing."],
    }


def _capability(status: str, reason: str) -> dict[str, str]:
    return {"status": status, "reason": reason}


class LanguageIntelligencePlanner:
    """Build deterministic repository language evidence and an execution plan."""

    def analyze(
        self,
        repository_id: str,
        analysis_run_id: str,
        repository_path: str | Path,
        *,
        file_inventory: list[dict[str, Any]] | None = None,
        detected_language_candidates: list[dict[str, Any]] | None = None,
        parser_registry: dict[str, Any] | None = None,
        tool_availability_registry: dict[str, Any] | None = None,
        parsed_results: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        root = Path(repository_path).resolve(strict=True)
        profile = (
            detect_repository(root)
            if detected_language_candidates is None
            else None
        )
        candidates = (
            [
                {
                    "language": item.language,
                    "file_count": item.file_count,
                    "confidence": item.confidence,
                    "evidence": item.evidence,
                }
                for item in profile.languages
            ]
            if profile is not None
            else detected_language_candidates or []
        )
        detections = [
            {
                "language": str(item["language"]),
                "file_count": int(item.get("file_count", 0)),
                "confidence": float(item.get("confidence", 0.5)),
                "classification": str(item.get("classification", "CONFIRMED")),
                "evidence": list(item.get("evidence", [])),
            }
            for item in candidates
            if item.get("language") in ANALYZERS
        ]
        detected_names = [item["language"] for item in detections]
        inventory = file_inventory or []
        language_file_paths: dict[str, list[str]] = {name: [] for name in detected_names}
        parsers = parser_registry if parser_registry is not None else ANALYZERS
        for item in inventory:
            path = str(item.get("full_path") or "")
            extension = str(item.get("extension") or Path(path).suffix).lower()
            registration = LANGUAGE_REGISTRY.get(extension)
            if registration and registration[0] in language_file_paths:
                language_file_paths[registration[0]].append(
                    str(item.get("relative_path") or path)
                )
        if not inventory:
            for language in detected_names:
                parser = parsers.get(language)
                discover = getattr(parser, "detect_source_files", None)
                if discover is None:
                    continue
                for source in discover(root):
                    if source.is_symlink():
                        continue
                    relative_parts = source.relative_to(root).parts
                    if any(part.casefold() in _IGNORED_DIRS for part in relative_parts[:-1]):
                        continue
                    language_file_paths[language].append(
                        source.relative_to(root).as_posix()
                    )

        parser_selection: dict[str, list[dict[str, Any]]] = {}
        for language in detected_names:
            details = _parser_details(language)
            parser = parsers.get(language)
            selected = details["name"] if parser is not None else "unavailable"
            parser_selection[language] = [
                {
                    "file_path": file_path,
                    "language": language,
                    "parser": selected,
                    "parser_version": details["version"],
                    "parser_available": parser is not None,
                    "capability": details["capability"] if parser is not None else "UNAVAILABLE",
                    "fallback_available": details["fallback_available"],
                    "limitations": details["limitations"],
                }
                for file_path in sorted(language_file_paths.get(language, []))
            ]

        manifests: list[dict[str, Any]] = []
        manifest_errors: list[dict[str, str]] = []
        frameworks: dict[str, dict[str, Any]] = {}
        build_systems: dict[str, dict[str, Any]] = {}
        package_managers: dict[str, dict[str, Any]] = {}
        test_frameworks: dict[str, dict[str, Any]] = {}
        manifest_languages: set[str] = set()
        for path in _find_manifests(root):
            relative = path.relative_to(root).as_posix()
            try:
                manifest = _read_manifest(path)
            except (OSError, ValueError, json.JSONDecodeError, tomllib.TOMLDecodeError, ET.ParseError) as exc:
                manifest_errors.append({"path": relative, "error": str(exc)})
                continue
            manifests.append({"path": relative, "name": path.name})
            evidence = f"manifest:{relative}"
            name = path.name.casefold()
            if name in {"requirements.txt", "pipfile", "setup.py"} or name == "pyproject.toml":
                manifest_languages.add("Python")
                poetry = manifest.get("tool", {}).get("poetry", {})
                manager = "Poetry" if isinstance(poetry, dict) else "pip"
                if name == "pipfile":
                    manager = "Pipenv"
                if name == "setup.py":
                    manager = "setuptools"
                package_managers[manager] = {"classification": "CONFIRMED", "evidence": [evidence]}
                build_systems["setuptools" if name == "requirements.txt" else "Python project"] = {
                    "classification": "PROBABLE", "evidence": [evidence]
                }
            if name in {"pom.xml", "build.gradle", "build.gradle.kts"}:
                manifest_languages.add("Java")
                build = "Maven" if name == "pom.xml" else "Gradle"
                build_systems[build] = {"classification": "CONFIRMED", "evidence": [evidence]}
                if name == "pom.xml":
                    package_managers["Maven"] = {"classification": "CONFIRMED", "evidence": [evidence]}
            if name == "package.json":
                package = manifest.get("packageManager", "")
                manager = str(package).split("@", 1)[0] if package else "npm"
                package_managers[manager] = {
                    "classification": "CONFIRMED" if package else "PROBABLE",
                    "evidence": [evidence],
                }
                build_systems["Node.js"] = {"classification": "PROBABLE", "evidence": [evidence]}
                manifest_languages.update({"JavaScript", "TypeScript"})
            if name in {"yarn.lock", "pnpm-lock.yaml", "package-lock.json"}:
                manager = {"yarn.lock": "yarn", "pnpm-lock.yaml": "pnpm", "package-lock.json": "npm"}[name]
                package_managers[manager] = {"classification": "CONFIRMED", "evidence": [evidence]}
                manifest_languages.update({"JavaScript", "TypeScript"})
            if name == "tsconfig.json":
                manifest_languages.add("TypeScript")
            if name == "go.mod":
                manifest_languages.add("Go")
                build_systems["Go modules"] = {"classification": "CONFIRMED", "evidence": [evidence]}
                package_managers["Go modules"] = {"classification": "CONFIRMED", "evidence": [evidence]}
            if name in {"cmakelists.txt", "makefile"}:
                build = "CMake" if name == "cmakelists.txt" else "Make"
                build_systems[build] = {"classification": "CONFIRMED", "evidence": [evidence]}
                manifest_languages.update({"C", "C++"})
            if name.endswith(".csproj"):
                manifest_languages.add("C#")
                build_systems[".NET"] = {"classification": "CONFIRMED", "evidence": [evidence]}
                package_managers["NuGet"] = {"classification": "CONFIRMED", "evidence": [evidence]}
            if name == "composer.json":
                manifest_languages.add("PHP")
                package_managers["Composer"] = {"classification": "CONFIRMED", "evidence": [evidence]}

            dependency_set = _dependencies(manifest)
            for dependency, (framework, language) in _DEPENDENCY_FRAMEWORKS.items():
                if any(dependency in item for item in dependency_set):
                    framework_languages = [language]
                    if language == "JavaScript" and "TypeScript" in detected_names:
                        framework_languages.append("TypeScript")
                    frameworks[framework] = {
                        "classification": "CONFIRMED",
                        "evidence": [evidence, f"dependency:{dependency}"],
                        "languages": framework_languages,
                    }
                    manifest_languages.add(language)
            for dependency, test_framework in _TEST_DEPENDENCIES.items():
                if any(dependency in item for item in dependency_set):
                    test_frameworks[test_framework] = {
                        "classification": "CONFIRMED",
                        "evidence": [evidence, f"dependency:{dependency}"],
                        "languages": [_TEST_FRAMEWORK_LANGUAGES[test_framework]],
                    }
            scripts = manifest.get("scripts", {})
            test_script = scripts.get("test", "") if isinstance(scripts, dict) else ""
            for dependency, test_framework in _TEST_DEPENDENCIES.items():
                if dependency in str(test_script).casefold():
                    test_frameworks.setdefault(
                        test_framework,
                        {
                            "classification": "PROBABLE",
                            "evidence": [evidence, "script:test"],
                            "languages": [_TEST_FRAMEWORK_LANGUAGES[test_framework]],
                        },
                    )

        for manifest in manifests:
            test_framework = _TEST_CONFIGS.get(manifest["name"])
            if test_framework:
                test_frameworks[test_framework] = {
                    "classification": "CONFIRMED",
                    "evidence": [f"config:{manifest['path']}"],
                    "languages": [
                        _TEST_FRAMEWORK_LANGUAGES.get(test_framework, "Python")
                    ],
                }

        framework_markers = {
            "manage.py": ("Django", "Python"),
            "angular.json": ("Angular", "TypeScript"),
            "next.config.js": ("Next.js", "JavaScript"),
            "next.config.mjs": ("Next.js", "JavaScript"),
            "vue.config.js": ("Vue", "JavaScript"),
            "vite.config.ts": ("Vite", "TypeScript"),
        }
        for manifest in manifests:
            marker = framework_markers.get(manifest["name"])
            if marker:
                framework, language = marker
                frameworks.setdefault(
                    framework,
                    {
                        "classification": "PROBABLE",
                        "evidence": [f"config:{manifest['path']}"],
                        "languages": [language],
                    },
                )
                manifest_languages.add(language)

        for language in sorted(manifest_languages - set(detected_names)):
            detections.append({
                "language": language,
                "file_count": 0,
                "confidence": 0.6,
                "classification": "PROBABLE",
                "evidence": sorted(
                    f"manifest:{item['path']}" for item in manifests
                    if language in item["name"] or item["name"] in {
                        "package.json", "pyproject.toml", "requirements.txt",
                        "go.mod", "pom.xml", "composer.json", "cmakelists.txt",
                        "makefile",
                    }
                ),
            })
        detected_names = sorted({item["language"] for item in detections})

        tools = (
            tool_availability_registry
            if tool_availability_registry is not None
            else detect_tools(detected_names)
        )
        analysis_results = parsed_results or []
        parse_errors_by_language = {
            language: sum(
                len(item.get("parse_errors", []))
                for item in analysis_results
                if item.get("language") == language
            )
            for language in detected_names
        }
        capabilities: dict[str, dict[str, dict[str, str]]] = {}
        for language in detected_names:
            tool_set = tools.get(language, {})
            parser_rows = parser_selection.get(language, [])
            has_source = any(
                item["language"] == language and item["file_count"] > 0
                for item in detections
            )
            parser_status = "NOT TESTED" if not has_source else (
                "FAIL" if not parser_rows else
                "PARTIAL" if any(not item["parser_available"] and item["fallback_available"] for item in parser_rows) else
                "FAIL" if any(not item["parser_available"] for item in parser_rows) else
                "PARTIAL" if parse_errors_by_language[language] else
                "PASS" if all(item["capability"] in {"FULL_SYNTAX_TREE", "STRUCTURAL"} for item in parser_rows) else "PARTIAL"
            )
            language_capabilities = {
                "detection": _capability("PASS", "Source extensions or manifest evidence detected."),
                "parsing": _capability(parser_status, f"Parser output already produced by preprocessing; {parse_errors_by_language[language]} parse error(s)."),
                "code_review": _capability(
                    "NOT TESTED" if not has_source else "PASS" if language == "Python" and tool_set.get("ruff") else "PARTIAL",
                    "Ruff is used for Python; other languages have no integrated language-specific review scanner.",
                ),
                "security": _capability(
                    "NOT TESTED" if not has_source else "PASS" if language == "Python" and tool_set.get("bandit") else "PARTIAL",
                    "Python Bandit and generic secret-pattern scanning are available; dedicated scanners are not run for every language.",
                ),
                "architecture": _capability(
                    "NOT TESTED" if not has_source else "PASS" if language in {"Python", "Java"} else "PARTIAL",
                    "Python AST and Java structural extraction are available; other languages use regex-derived structure.",
                ),
                "test_generation": _capability(
                    "PARTIAL" if language == "Python" and has_source else "NOT APPLICABLE",
                    "Test generation currently targets Python functions and requires configured sandbox execution.",
                ),
                "rag": _capability(
                    "PARTIAL",
                    "Shared source/document indexing is implemented; successful embeddings require the configured local Ollama service.",
                ),
            }
            capabilities[language] = language_capabilities

        framework_names = sorted(frameworks)
        project_types: list[dict[str, Any]] = []
        if any(value in framework_names for value in ("React", "Angular", "Vue", "Next.js")):
            project_types.append({"type": "web_frontend", "classification": "CONFIRMED", "evidence": framework_names})
        if any(value in framework_names for value in ("Django", "Flask", "FastAPI", "Spring Boot", "Express", "ASP.NET Core", "Gin", "Echo", "Laravel", "Symfony")):
            project_types.append({"type": "web_backend", "classification": "CONFIRMED", "evidence": framework_names})
        if len([item for item in detections if item["file_count"] > 0]) > 1:
            project_types.append({"type": "mixed_language_repository", "classification": "CONFIRMED", "evidence": [item["language"] for item in detections if item["file_count"] > 0]})
        if not project_types and detected_names:
            project_types.append({"type": "general_software_project", "classification": "PROBABLE", "evidence": [item["path"] for item in manifests]})
        if not detected_names:
            project_types.append({"type": "unknown_or_empty", "classification": "CONFIRMED", "evidence": []})

        execution_plan: list[dict[str, Any]] = []
        python_test_frameworks = [
            name
            for name, details in test_frameworks.items()
            if "Python" in details.get("languages", [])
        ]
        python_test_framework = next(
            (name for name in python_test_frameworks if name.casefold() == "pytest"),
            None,
        )
        if not python_test_frameworks:
            python_test_framework = "pytest"
        for language in detected_names:
            has_source = any(
                item["language"] == language and item["file_count"] > 0
                for item in detections
            )
            language_tools = [
                name for name, available in tools.get(language, {}).items()
                if available
            ]
            execution_plan.append({
                "target": language,
                "files": len(language_file_paths.get(language, [])),
                "actions": [
                    {"agent": "parser", "action": "consume_preprocessing_results", "parser": rows[0]["parser"] if (rows := parser_selection.get(language, [])) else "unavailable"},
                    {
                        "agent": "code_review",
                        "action": "run_ruff" if language == "Python" and "ruff" in language_tools else "report_tool_availability_and_partial_coverage",
                        "tools": ["ruff"] if language == "Python" and "ruff" in language_tools else [],
                    },
                    {
                        "agent": "security",
                        "action": "run_bandit_and_secret_fallback"
                        if language == "Python" and "bandit" in language_tools
                        else "run_generic_secret_fallback",
                        "tools": ["bandit"] if language == "Python" and "bandit" in language_tools else [],
                    },
                    {"agent": "architecture", "action": "consume_normalized_parser_output"},
                    {
                        "agent": "test_generation",
                        "action": (
                            "python_only"
                            if language == "Python" and has_source and python_test_framework
                            else "unsupported_detected_framework"
                            if language == "Python" and has_source
                            else "not_applicable"
                        ),
                        "test_framework": (
                            python_test_framework if language == "Python" and has_source else None
                        ),
                    },
                    {
                        "agent": "log_analysis",
                        "action": "use_language_runtime_context",
                    },
                    {"agent": "documentation_rag", "action": "index_source_and_documentation"},
                ],
            })
        execution_plan.append({
            "target": "repository",
            "actions": [{
                "agent": "cicd",
                "action": "use_detected_build_systems_as_workflow_context",
                "build_systems": sorted(build_systems),
            }],
        })

        return {
            "status": "PARTIAL" if manifest_errors else "COMPLETED",
            "repository_id": repository_id,
            "analysis_run_id": analysis_run_id,
            "detected_languages": detections,
            "detected_frameworks": [
                {"name": name, **details} for name, details in sorted(frameworks.items())
            ],
            "framework_details": frameworks,
            "detected_build_systems": build_systems,
            "package_managers": package_managers,
            "test_frameworks": test_frameworks,
            "project_types": project_types,
            "manifests": manifests,
            "manifest_diagnostics": manifest_errors,
            "parser_selection": parser_selection,
            "tool_availability": tools,
            "missing_tools": {
                language: sorted(
                    tool for tool, available in toolset.items() if not available
                )
                for language, toolset in tools.items()
                if any(not available for available in toolset.values())
            },
            "capability_matrix": capabilities,
            "execution_plan": execution_plan,
            "diagnostics": [
                {"severity": "WARNING", **item} for item in manifest_errors
            ],
            "parsed_file_count": len(analysis_results),
        }
