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


def build_architecture_graph(
    target_path: str | Path,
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
                    "file_path": str(py_file),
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
                    "file_path": str(py_file),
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
        file_path = paths_by_module[module]
        dependencies = sorted(graph.successors(module))
        dependents = sorted(graph.predecessors(module))
        stats = {
            "module": module,
            "file_path": str(file_path),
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
        "edges": [
            {"source": source, "target": target}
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

    def analyze(self, target_path: str) -> tuple[list[Finding], dict[str, Any]]:
        print(f"[{self.agent_name}] Extracting dependency graph for {target_path}...")
        graph, module_stats, parse_errors = build_architecture_graph(target_path)
        snapshot = architecture_snapshot(graph, module_stats, parse_errors)
        cycles = snapshot["cycles"]

        findings: list[Finding] = []
        print(
            f"[{self.agent_name}] Total modules: {len(graph.nodes)}, Circular cycles detected: {len(cycles)}"
        )

        for cycle in cycles:
            cycle_str = " -> ".join(cycle) + f" -> {cycle[0]}"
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
                    file_path=cycle[0],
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

        metadata = {
            **snapshot["metrics"],
            "modules": snapshot["modules"],
            "edges": snapshot["edges"],
            "cycles": snapshot["cycles"],
            "parse_errors": snapshot["parse_errors"],
        }
        return findings, metadata
