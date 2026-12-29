import ast
import uuid
from pathlib import Path
from typing import Any

import httpx
import networkx as nx
from langchain_ollama import OllamaLLM
from ollama import ResponseError

from src.devopsmind.config import settings
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.languages.detector import detect_repository
from src.devopsmind.languages.analyzers import ANALYZERS

try:
    import javalang
except ImportError:
    javalang = None


def _module_name(path: Path, base_dir: Path) -> str:
    parts = list(path.relative_to(base_dir).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) or path.stem


def _resolve_internal_module(import_name: str, module_names: set[str]) -> str | None:
    import_names = [import_name]
    if import_name.startswith("src."):
        import_names.append(import_name.removeprefix("src."))
    for name in import_names:
        parts = name.split(".")
        for end in range(len(parts), 0, -1):
            candidate = ".".join(parts[:end])
            if candidate in module_names:
                return candidate
    return None


def _build_java_architecture(
    base_dir: Path,
    graph: nx.DiGraph,
    module_stats: list[dict[str, Any]],
    parse_errors: list[dict[str, str]],
) -> None:
    java_files = sorted(
        path for path in base_dir.rglob("*.java")
        if not path.is_symlink() and path.resolve().is_relative_to(base_dir)
    )
    if not java_files:
        return
    if javalang is None:
        parse_errors.append({
            "module": "Java",
            "file_path": "repository",
            "absolute_file_path": str(base_dir),
            "error": "Java parser unavailable: javalang is not installed",
        })
        return

    parsed_by_class: dict[str, dict[str, Any]] = {}
    for java_file in java_files:
        rel = java_file.relative_to(base_dir).as_posix()
        try:
            text = java_file.read_text(encoding="utf-8", errors="replace")
            tree = javalang.parse.parse(text)
        except (OSError, javalang.parser.JavaSyntaxError) as exc:
            parse_errors.append({"module": "Java", "file_path": rel, "absolute_file_path": str(java_file), "error": str(exc)})
            continue
        package = tree.package.name if tree.package else ""
        imports = [item.path for item in tree.imports]
        for _, type_decl in tree.filter(javalang.tree.TypeDeclaration):
            kind = "interface" if isinstance(type_decl, javalang.tree.InterfaceDeclaration) else "enum" if isinstance(type_decl, javalang.tree.EnumDeclaration) else "class"
            node_id = f"{package}.{type_decl.name}" if package else type_decl.name
            methods = [method.name for method in getattr(type_decl, "methods", [])]
            fields = [declarator.name for field in getattr(type_decl, "fields", []) for declarator in field.declarators]
            graph.add_node(node_id)
            relationships: list[dict[str, str]] = []
            if getattr(type_decl, "extends", None):
                relationships.append({"type": "EXTENDS", "source": node_id, "target": str(type_decl.extends), "evidence": rel})
            for interface in getattr(type_decl, "implements", None) or []:
                relationships.append({"type": "IMPLEMENTS", "source": node_id, "target": str(interface), "evidence": rel})
            for imported in imports:
                relationships.append({"type": "IMPORTS", "source": node_id, "target": imported, "evidence": rel})
            graph.nodes[node_id].update({
                "node_id": node_id,
                "node_type": kind,
                "name": type_decl.name,
                "file_path": rel,
                "absolute_file_path": str(java_file),
                "language": "Java",
                "package_or_module": package,
                "relationships": relationships,
                "methods": methods,
                "fields": fields,
                "imports": imports,
                "module": node_id,
                "line_count": len(text.splitlines()),
                "imports_count": len(imports),
                "dependencies": [],
                "dependents": [],
                "dependency_count": 0,
                "dependent_count": 0,
            })
            module_stats.append(dict(graph.nodes[node_id]))
            parsed_by_class[node_id] = graph.nodes[node_id]

    class_ids = set(parsed_by_class)
    simple_to_full = {node.rsplit(".", 1)[-1]: node for node in class_ids}
    for node_id, node in parsed_by_class.items():
        for relationship in node.get("relationships", []):
            if relationship["type"] in {"EXTENDS", "IMPLEMENTS"}:
                target_name = str(relationship["target"]).rsplit(".", 1)[-1]
                target_id = simple_to_full.get(target_name)
            else:
                target_id = None
                imported = relationship["target"]
                matches = [candidate for candidate in class_ids if candidate == imported or candidate.endswith("." + imported.rsplit(".", 1)[-1])]
                target_id = matches[0] if matches else None
            if target_id:
                graph.add_edge(node_id, target_id, type=relationship["type"])

    for node_id in graph.nodes:
        if graph.nodes[node_id].get("language") == "Java":
            dependencies = sorted(graph.successors(node_id))
            dependents = sorted(graph.predecessors(node_id))
            graph.nodes[node_id]["dependencies"] = dependencies
            graph.nodes[node_id]["dependents"] = dependents
            graph.nodes[node_id]["dependency_count"] = len(dependencies)
            graph.nodes[node_id]["dependent_count"] = len(dependents)


def _build_structural_language_architecture(
    base_dir: Path,
    graph: nx.DiGraph,
    module_stats: list[dict[str, Any]],
    parse_errors: list[dict[str, str]],
) -> None:
    suffix_languages = {
        ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript",
        ".ts": "TypeScript", ".tsx": "TypeScript", ".cs": "C#", ".go": "Go",
        ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
        ".hpp": "C++", ".hh": "C++", ".hxx": "C++", ".php": "PHP",
    }
    for source in sorted(base_dir.rglob("*")):
        if not source.is_file() or source.is_symlink():
            continue
        language = suffix_languages.get(source.suffix.lower())
        if language is None:
            continue
        try:
            source.resolve().relative_to(base_dir.resolve())
        except ValueError:
            continue
        rel = source.relative_to(base_dir).as_posix()
        analyzed = ANALYZERS[language].analyze_file(source)
        if analyzed.parse_errors:
            for parse_error in analyzed.parse_errors:
                parse_errors.append({"module": language, "file_path": rel, "absolute_file_path": str(source), "error": parse_error.error})

        types = [*analyzed.classes, *analyzed.interfaces]
        names = [str(item.get("name")) for item in types if isinstance(item, dict) and item.get("name")]
        if not names:
            names = [source.stem]
        package = str(analyzed.metadata.get("package") or source.parent.as_posix().replace("\\", "/")).strip("./")
        for name in names:
            node_id = f"{package}.{name}" if package else name
            if node_id in graph:
                continue
            relationships = [{"type": "IMPORTS", "source": node_id, "target": imported, "evidence": rel} for imported in analyzed.imports]
            graph.add_node(node_id)
            graph.nodes[node_id].update({
                "node_id": node_id,
                "node_type": "interface" if any(item.get("name") == name and item in analyzed.interfaces for item in types) else "class",
                "name": name,
                "file_path": rel,
                "absolute_file_path": str(source),
                "language": language,
                "package_or_module": package,
                "relationships": relationships,
                "methods": [item.get("name") for item in analyzed.functions if isinstance(item, dict) and item.get("name")],
                "fields": [item.get("name") for item in analyzed.symbols if isinstance(item, dict) and item.get("name")],
                "imports": analyzed.imports,
                "module": node_id,
                "line_count": len(source.read_text(encoding="utf-8", errors="replace").splitlines()),
                "imports_count": len(analyzed.imports),
                "dependencies": [],
                "dependents": [],
                "dependency_count": 0,
                "dependent_count": 0,
            })
            module_stats.append(dict(graph.nodes[node_id]))

    node_by_stem = {str(graph.nodes[node].get("name", "")).casefold(): node for node in graph.nodes}
    for node_id in list(graph.nodes):
        node = graph.nodes[node_id]
        if node.get("language") not in suffix_languages.values():
            continue
        for relationship in node.get("relationships", []):
            target = str(relationship["target"])
            target_name = target.rsplit("/", 1)[-1].rsplit(".", 1)[-1].casefold()
            target_id = node_by_stem.get(target_name)
            if target_id and target_id != node_id:
                graph.add_edge(node_id, target_id, type="IMPORTS")
        dependencies = sorted(graph.successors(node_id))
        dependents = sorted(graph.predecessors(node_id))
        node["dependencies"] = dependencies
        node["dependents"] = dependents
        node["dependency_count"] = len(dependencies)
        node["dependent_count"] = len(dependents)


def _build_normalized_language_architecture(
    base_dir: Path,
    graph: nx.DiGraph,
    module_stats: list[dict[str, Any]],
    parse_errors: list[dict[str, str]],
    language_analysis: list[dict[str, Any]],
) -> None:
    node_by_name: dict[str, str] = {}
    pending_relationships: list[tuple[str, dict[str, Any]]] = []
    for analyzed in language_analysis:
        language = str(analyzed.get("language") or "")
        if language == "Python":
            continue
        source = Path(str(analyzed.get("file_path") or ""))
        try:
            relative = source.resolve().relative_to(base_dir.resolve()).as_posix()
        except (OSError, ValueError):
            continue
        for error in analyzed.get("parse_errors", []):
            parse_errors.append({
                "module": language,
                "file_path": relative,
                "absolute_file_path": str(source),
                "error": str(error.get("error", "Parsing failed")),
            })
        types = [
            *((analyzed.get("classes") or [])),
            *((analyzed.get("interfaces") or [])),
        ]
        names = [
            str(item.get("name"))
            for item in types
            if isinstance(item, dict) and item.get("name")
        ] or [source.stem]
        metadata = analyzed.get("metadata") or {}
        package = str(
            metadata.get("package")
            or source.parent.as_posix().replace("\\", "/")
        ).strip("./")
        imports = [str(item) for item in analyzed.get("imports", [])]
        try:
            line_count = len(source.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            line_count = 0
        for name in names:
            node_id = f"{package}.{name}" if package else name
            if node_id in graph:
                continue
            relationships = [
                {"type": "IMPORTS", "source": node_id, "target": imported, "evidence": relative}
                for imported in imports
            ]
            relationships.extend(
                dict(item)
                for item in analyzed.get("relationships", [])
                if isinstance(item, dict)
            )
            interface_names = {
                str(item.get("name"))
                for item in analyzed.get("interfaces", [])
                if isinstance(item, dict)
            }
            graph.add_node(node_id)
            graph.nodes[node_id].update({
                "node_id": node_id,
                "node_type": "interface" if name in interface_names else "class",
                "name": name,
                "file_path": relative,
                "absolute_file_path": str(source),
                "language": language,
                "package_or_module": package,
                "relationships": relationships,
                "methods": [
                    item.get("name")
                    for item in analyzed.get("functions", [])
                    if isinstance(item, dict) and item.get("name")
                ],
                "fields": [
                    item.get("name")
                    for item in analyzed.get("symbols", [])
                    if isinstance(item, dict) and item.get("name")
                ],
                "imports": imports,
                "module": node_id,
                "line_count": line_count,
                "imports_count": len(imports),
                "dependencies": [],
                "dependents": [],
                "dependency_count": 0,
                "dependent_count": 0,
            })
            module_stats.append(dict(graph.nodes[node_id]))
            node_by_name[name.casefold()] = node_id
            pending_relationships.extend((node_id, relation) for relation in relationships)

    full_node_ids = set(node_by_name.values())
    for source_id, relationship in pending_relationships:
        target = str(relationship.get("target") or "").strip()
        target_name = target.rsplit("/", 1)[-1].rsplit(".", 1)[-1].casefold()
        target_id = node_by_name.get(target_name)
        if target_id is None:
            matches = [
                candidate for candidate in full_node_ids
                if candidate.casefold() == target.casefold()
                or candidate.casefold().endswith("." + target.casefold())
                or candidate.rsplit(".", 1)[-1].casefold() == target_name
            ]
            target_id = matches[0] if len(matches) == 1 else None
        if target_id and target_id != source_id:
            graph.add_edge(source_id, target_id, type=relationship.get("type", "IMPORTS"))

    for node_id in node_by_name.values():
        dependencies = sorted(graph.successors(node_id))
        dependents = sorted(graph.predecessors(node_id))
        graph.nodes[node_id]["dependencies"] = dependencies
        graph.nodes[node_id]["dependents"] = dependents
        graph.nodes[node_id]["dependency_count"] = len(dependencies)
        graph.nodes[node_id]["dependent_count"] = len(dependents)


def build_architecture_graph(
    target_path: str | Path,
    language_analysis: list[dict[str, Any]] | None = None,
) -> tuple[nx.DiGraph, list[dict[str, Any]], list[dict[str, str]]]:
    """Build a directed graph of imports that resolve to scanned Python modules."""
    base_dir = Path(target_path).resolve()
    graph = nx.DiGraph()
    py_files = sorted(
        path
        for path in base_dir.glob("**/*.py")
        if not path.is_symlink() and path.resolve().is_relative_to(base_dir)
    )
    paths_by_module = {_module_name(path, base_dir): path for path in py_files}
    module_names = set(paths_by_module)
    module_imports: dict[str, list[str]] = {}
    parse_errors: list[dict[str, str]] = []
    line_counts: dict[str, int] = {}

    for module, py_file in paths_by_module.items():
        graph.add_node(module)
        try:
            content = py_file.read_text(encoding="utf-8", errors="ignore")
        except (OSError, UnicodeError) as exc:
            parse_errors.append(
                {
                    "module": module,
                    "file_path": py_file.relative_to(base_dir).as_posix(),
                    "absolute_file_path": str(py_file),
                    "error": str(exc),
                }
            )
            module_imports[module] = []
            line_counts[module] = 0
            continue

        line_counts[module] = len(content.splitlines())
        try:
            tree = ast.parse(content, filename=str(py_file))
        except SyntaxError as exc:
            parse_errors.append(
                {
                    "module": module,
                    "file_path": py_file.relative_to(base_dir).as_posix(),
                    "absolute_file_path": str(py_file),
                    "error": str(exc),
                }
            )
            module_imports[module] = []
            continue

        imports: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
                    dependency = _resolve_internal_module(alias.name, module_names)
                    if dependency:
                        graph.add_edge(module, dependency)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    current_parts = module.split(".")
                    if py_file.stem == "__init__":
                        package_parts = current_parts
                    else:
                        package_parts = current_parts[:-1]
                    package_parts = package_parts[
                        : max(0, len(package_parts) - node.level + 1)
                    ]
                else:
                    package_parts = []
                base_import = ".".join(
                    [*package_parts, *([node.module] if node.module else [])]
                )
                imports.append("." * node.level + (node.module or ""))

                resolved_alias = False
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    candidate = ".".join(filter(None, [base_import, alias.name]))
                    dependency = _resolve_internal_module(candidate, module_names)
                    if dependency:
                        graph.add_edge(module, dependency)
                        resolved_alias = True
                if not resolved_alias and base_import:
                    dependency = _resolve_internal_module(base_import, module_names)
                    if dependency:
                        graph.add_edge(module, dependency)

        module_imports[module] = imports

    module_stats: list[dict[str, Any]] = []
    for module in sorted(graph.nodes):
        if graph.nodes[module].get("language") == "Java":
            continue
        file_path = paths_by_module[module]
        dependencies = sorted(graph.successors(module))
        dependents = sorted(graph.predecessors(module))
        stats = {
            "module": module,
            "file_path": file_path.relative_to(base_dir).as_posix(),
            "absolute_file_path": str(file_path),
            "line_count": line_counts[module],
            "imports_count": len(module_imports[module]),
            "imports": module_imports[module],
            "dependencies": dependencies,
            "dependents": dependents,
            "dependency_count": len(dependencies),
            "dependent_count": len(dependents),
        }
        graph.nodes[module].update(stats)
        module_stats.append(stats)

    if language_analysis is None:
        _build_java_architecture(base_dir, graph, module_stats, parse_errors)
        _build_structural_language_architecture(base_dir, graph, module_stats, parse_errors)
    else:
        _build_normalized_language_architecture(
            base_dir, graph, module_stats, parse_errors, language_analysis
        )
    return graph, module_stats, parse_errors


def _canonical_cycle(cycle: list[str]) -> list[str]:
    if not cycle:
        return cycle
    rotations = [cycle[index:] + cycle[:index] for index in range(len(cycle))]
    return min(rotations)


def architecture_snapshot(
    graph: nx.DiGraph,
    module_stats: list[dict[str, Any]],
    parse_errors: list[dict[str, str]],
) -> dict[str, Any]:
    cycles = sorted(
        (_canonical_cycle(cycle) for cycle in nx.simple_cycles(graph)),
        key=lambda cycle: tuple(cycle),
    )
    connected = [
        {
            "module": module,
            "dependency_count": graph.out_degree(module),
            "dependent_count": graph.in_degree(module),
            "connection_count": graph.degree(module),
        }
        for module in graph.nodes
        if graph.degree(module) > 0
    ]
    connected.sort(key=lambda item: (-item["connection_count"], item["module"]))
    metrics = {
        "node_count": graph.number_of_nodes(),
        "edge_count": graph.number_of_edges(),
        "cycles_count": len(cycles),
        "parse_error_count": len(parse_errors),
        "isolated_module_count": sum(1 for _, degree in graph.degree() if degree == 0),
        "average_dependency_count": (
            sum(graph.out_degree(node) for node in graph.nodes)
            / graph.number_of_nodes()
            if graph.number_of_nodes()
            else 0
        ),
        "highly_connected_modules": connected[:5],
    }
    return {
        "metrics": metrics,
        "modules": module_stats,
        "nodes": [
            {
                "node_id": node_id,
                **{key: value for key, value in graph.nodes[node_id].items() if key != "node_id"},
            }
            for node_id in sorted(graph.nodes)
        ],
        "edges": [
            {
                "source": source,
                "target": target,
                "relationship": graph.edges[source, target].get("type", "DEPENDS_ON"),
            }
            for source, target in sorted(graph.edges)
        ],
        "cycles": cycles,
        "parse_errors": parse_errors,
    }


class ArchitectureAgent:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.agent_name = "ArchitectureAgent"
        self.llm = OllamaLLM(
            base_url=settings.OLLAMA_BASE_URL, model=settings.OLLAMA_MODEL
        )

    def build_dependency_graph(
        self, target_path: str
    ) -> tuple[nx.DiGraph, list[dict[str, Any]]]:
        """Compatibility wrapper retaining the original two-value return shape."""
        graph, module_stats, _ = build_architecture_graph(target_path)
        return graph, module_stats

    def analyze(
        self,
        target_path: str,
        language_analysis: list[dict[str, Any]] | None = None,
        language_context: dict[str, Any] | None = None,
    ) -> tuple[list[Finding], dict[str, Any]]:
        print(f"[{self.agent_name}] Extracting dependency graph for {target_path}...")
        graph, module_stats, parse_errors = build_architecture_graph(
            target_path, language_analysis
        )
        snapshot = architecture_snapshot(graph, module_stats, parse_errors)
        cycles = snapshot["cycles"]

        findings: list[Finding] = []
        print(
            f"[{self.agent_name}] Total modules: {len(graph.nodes)}, Circular cycles detected: {len(cycles)}"
        )

        for cycle in cycles:
            cycle_str = " -> ".join(cycle) + f" -> {cycle[0]}"
            cycle_file = next(
                (
                    module["file_path"]
                    for module in module_stats
                    if module["module"] == cycle[0]
                ),
                cycle[0],
            )
            prompt = f"Explain why circular module dependencies like '{cycle_str}' degrade software maintainability in 2 sentences."
            try:
                explanation = self.llm.invoke(prompt).strip()
            except (httpx.HTTPError, ResponseError) as exc:
                explanation = (
                    "Circular import detected. This can cause runtime import errors and high "
                    f"coupling. LLM explanation unavailable: {type(exc).__name__}: {exc}"
                )

            findings.append(
                Finding(
                    id=str(uuid.uuid4()),
                    run_id=self.run_id,
                    agent_name=self.agent_name,
                    severity="HIGH",
                    file_path=cycle_file,
                    line_number=1,
                    title="[CIRCULAR_DEPENDENCY] Module import loop detected",
                    description=f"Circular cycle: {cycle_str}. {explanation}",
                    recommended_fix="Refactor shared components into a common utility module to break the cycle.",
                )
            )

        for stat in module_stats:
            if stat["line_count"] > 150:
                findings.append(
                    Finding(
                        id=str(uuid.uuid4()),
                        run_id=self.run_id,
                        agent_name=self.agent_name,
                        severity="MEDIUM",
                        file_path=stat["file_path"],
                        line_number=1,
                        title="[HIGH_COMPLEXITY] Large file detected",
                        description=f"Module '{stat['module']}' contains {stat['line_count']} lines. Consider splitting into sub-modules.",
                        recommended_fix="Decompose functions and classes into separate, single-responsibility files.",
                    )
                )

        profile = detect_repository(target_path) if language_context is None else None
        language_profile = {
            "languages": [
                {"language": item["language"], "file_count": item["file_count"], "confidence": item["confidence"], "evidence": item["evidence"]}
                for item in language_context.get("detected_languages", [])
            ] if language_context is not None else [
                {"language": item.language, "file_count": item.file_count, "confidence": item.confidence, "evidence": item.evidence}
                for item in profile.languages
            ],
            "frameworks": language_context.get("framework_details", {}) if language_context is not None else profile.frameworks,
            "build_systems": language_context.get("detected_build_systems", {}) if language_context is not None else profile.build_systems,
            "test_frameworks": language_context.get("test_frameworks", {}) if language_context is not None else profile.test_frameworks,
            "package_managers": language_context.get("package_managers", {}) if language_context is not None else profile.package_managers,
            "excluded_file_count": len(profile.excluded_files) if profile is not None else 0,
            "no_recognized_source": profile.no_recognized_source if profile is not None else not bool(language_context.get("detected_languages")),
        }
        metadata = {
            **snapshot["metrics"],
            "modules": snapshot["modules"],
            "edges": snapshot["edges"],
            "cycles": snapshot["cycles"],
            "parse_errors": snapshot["parse_errors"],
            "language_profile": language_profile,
        }
        return findings, metadata
