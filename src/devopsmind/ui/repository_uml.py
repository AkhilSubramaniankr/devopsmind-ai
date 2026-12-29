from __future__ import annotations

import math
import sys
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path
from typing import Any

import plotly.graph_objects as go

from src.devopsmind.ui.architecture_uml import COLORS

GROUPS = (
    "Entry points",
    "Core modules",
    "Internal components",
    "Utilities",
    "Data and persistence",
    "Tests",
    "External libraries",
)

GROUP_COLORS = {
    "Entry points": "#D946EF",
    "Core modules": "#8B5CF6",
    "Internal components": "#A78BFA",
    "Utilities": "#22D3EE",
    "Data and persistence": "#F59E0B",
    "Tests": "#4ADE80",
    "External libraries": "#94A3B8",
}


@dataclass(frozen=True)
class RepositoryComponent:
    id: str
    name: str
    group: str
    source_file: str | None
    description: str
    functions: tuple[str, ...]
    classes: tuple[str, ...]
    imports: tuple[str, ...]
    x: float
    y: float


@dataclass(frozen=True)
class RepositoryDependency:
    source: str
    target: str


def _relative_path(file_path: str, target_root: str | Path | None) -> str:
    path = Path(file_path)
    if target_root is not None:
        root = Path(target_root).resolve(strict=False)
        candidate = path.resolve(strict=False) if path.is_absolute() else (root / path).resolve(strict=False)
        try:
            return candidate.relative_to(root).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _path_key(file_path: str, target_root: str | Path | None) -> str:
    return _relative_path(file_path, target_root).casefold().replace("\\", "/")


def _module_group(module: str, source_file: str) -> str:
    path = source_file.casefold().replace("\\", "/")
    filename = Path(path).name
    parts = {part for part in path.split("/") if part}
    if "tests" in parts or filename.startswith("test_") or filename.endswith("_test.py"):
        return "Tests"
    if filename in {"main.py", "__main__.py"}:
        return "Entry points"
    if any(part in {"data", "database", "db", "persistence", "storage"} for part in parts):
        return "Data and persistence"
    if filename in {"history.py", "repository.py", "database.py", "storage.py"}:
        return "Data and persistence"
    if any(part in {"utils", "util", "helpers", "validators"} for part in parts):
        return "Utilities"
    if Path(filename).stem in {"utils", "util", "helpers", "validators"}:
        return "Utilities"
    if len(Path(source_file).parts) == 1 or module.count(".") == 0:
        return "Core modules"
    return "Internal components"


def _is_internal_import(imported: str, module_names: set[str]) -> bool:
    if not imported or imported.startswith("."):
        return False
    parts = imported.split(".")
    return any(".".join(parts[:index]) in module_names for index in range(1, len(parts) + 1))


def build_repository_uml_model(
    architecture: dict[str, Any],
    preprocessing: dict[str, Any] | None = None,
    *,
    target_root: str | Path | None = None,
) -> tuple[list[RepositoryComponent], list[RepositoryDependency], list[dict[str, str]]]:
    """Build components from persisted Python modules and actual import edges."""
    graph_data = architecture.get("graph", architecture)
    modules = [
        item
        for item in graph_data.get("modules", [])
        if isinstance(item, dict) and isinstance(item.get("module"), str)
    ]
    if not modules:
        modules = [
            item
            for item in graph_data.get("nodes", [])
            if isinstance(item, dict) and isinstance(item.get("node_id"), str)
        ]
        modules = [{**item, "module": item["node_id"]} for item in modules]
    if not modules:
        return [], [], list(graph_data.get("parse_errors", []))

    ast_entries = (
        preprocessing.get("python_ast", [])
        if isinstance(preprocessing, dict)
        else []
    )
    ast_by_path: dict[str, dict[str, Any]] = {}
    parse_errors = [
        item
        for item in graph_data.get("parse_errors", [])
        if isinstance(item, dict)
    ]
    for item in ast_entries:
        if not isinstance(item, dict):
            continue
        file_path = item.get("file_path")
        if not isinstance(file_path, str):
            continue
        if item.get("error"):
            parse_errors.append(
                {
                    "file_path": _relative_path(file_path, target_root),
                    "error": str(item["error"]),
                }
            )
        else:
            ast_by_path[_path_key(file_path, target_root)] = item

    module_names = {str(item["module"]) for item in modules}
    components_by_id: dict[str, RepositoryComponent] = {}
    groups: dict[str, list[str]] = {group: [] for group in GROUPS}
    for module in modules:
        module_name = str(module["module"])
        stored_path = str(module.get("file_path") or "")
        source_file = _relative_path(stored_path, target_root) if stored_path else None
        ast_data = ast_by_path.get(_path_key(stored_path, target_root), {})
        module_docstring = str(ast_data.get("module_docstring") or "").strip()
        description = (
            module_docstring.splitlines()[0].strip()
            if module_docstring
            else "No module responsibility summary was recorded."
        )
        group = _module_group(module_name, source_file or module_name)
        functions = tuple(
            str(item.get("name"))
            for item in ast_data.get("functions", [])
            if isinstance(item, dict) and item.get("name")
        )
        if not functions:
            functions = tuple(str(name) for name in module.get("methods", []) if isinstance(name, str))
        classes = tuple(
            str(item.get("name"))
            for item in ast_data.get("classes", [])
            if isinstance(item, dict) and item.get("name")
        )
        if not classes and module.get("language") == "Java":
            classes = (str(module.get("name")),) if module.get("name") else ()
        imports = tuple(
            str(value)
            for value in module.get("imports", [])
            if isinstance(value, str) and value
        )
        components_by_id[module_name] = RepositoryComponent(
            id=module_name,
            name=module_name,
            group=group,
            source_file=source_file,
            description=description,
            functions=functions,
            classes=classes,
            imports=imports,
            x=0,
            y=0,
        )
        groups[group].append(module_name)

    dependency_pairs = {
        (str(edge.get("source")), str(edge.get("target")))
        for edge in graph_data.get("edges", [])
        if isinstance(edge, dict)
        and str(edge.get("source")) in components_by_id
        and str(edge.get("target")) in components_by_id
    }

    for module in modules:
        source = str(module["module"])
        for imported in module.get("imports", []):
            if not isinstance(imported, str) or _is_internal_import(imported, module_names):
                continue
            root_import = imported.lstrip(".").split(".", 1)[0]
            if not root_import or root_import in sys.stdlib_module_names:
                continue
            external_id = f"external:{root_import}"
            if external_id not in components_by_id:
                components_by_id[external_id] = RepositoryComponent(
                    id=external_id,
                    name=root_import,
                    group="External libraries",
                    source_file=None,
                    description="External import detected in repository source.",
                    functions=(),
                    classes=(),
                    imports=(),
                    x=0,
                    y=0,
                )
                groups["External libraries"].append(external_id)
            dependency_pairs.add((source, external_id))

    top = 0.0
    for group in GROUPS:
        ids = groups[group]
        if not ids:
            continue
        columns = min(4, max(1, len(ids)))
        rows = math.ceil(len(ids) / columns)
        lane_height = max(1.7, rows * 1.45 + 0.65)
        for index, component_id in enumerate(ids):
            row, column = divmod(index, columns)
            row_count = min(columns, len(ids) - row * columns)
            x = (column - (row_count - 1) / 2) * 3.2
            y = top - 0.72 - row * 1.45
            components_by_id[component_id] = replace(
                components_by_id[component_id], x=x, y=y
            )
        top -= lane_height + 0.28

    components = list(components_by_id.values())
    dependencies = [
        RepositoryDependency(source, target)
        for source, target in sorted(dependency_pairs)
    ]
    unique_parse_errors = {
        (
            str(item.get("file_path") or item.get("module") or "unknown"),
            str(item.get("error") or "Unknown AST error"),
        ): item
        for item in parse_errors
    }
    return components, dependencies, list(unique_parse_errors.values())


def build_repository_uml_figure(
    components: list[RepositoryComponent],
    dependencies: list[RepositoryDependency],
) -> go.Figure:
    figure = go.Figure()
    component_by_id = {component.id: component for component in components}
    grouped = {group: [item for item in components if item.group == group] for group in GROUPS}
    max_x = max((abs(component.x) for component in components), default=4.8) + 2.2
    max_y = max((component.y for component in components), default=0.0) + 1.25
    min_y = min((component.y for component in components), default=-2.0) - 1.25

    for group, items in grouped.items():
        if not items:
            continue
        center_y = sum(component.y for component in items) / len(items)
        row_count = max(
            1,
            len({round(component.y, 3) for component in items}),
        )
        half_height = max(0.82, row_count * 0.72)
        color = GROUP_COLORS[group]
        figure.add_shape(
            type="rect",
            x0=-max_x,
            x1=max_x,
            y0=center_y - half_height,
            y1=center_y + half_height,
            fillcolor="rgba(36,22,63,0.12)",
            line={"color": color, "width": 1, "dash": "dot"},
            layer="below",
        )
        figure.add_annotation(
            x=-max_x + 0.2,
            y=center_y + half_height - 0.08,
            text=escape(group),
            showarrow=False,
            xanchor="left",
            yanchor="top",
            font={"color": color, "size": 12},
        )

    for dependency in dependencies:
        source = component_by_id[dependency.source]
        target = component_by_id[dependency.target]
        figure.add_annotation(
            x=target.x,
            y=target.y,
            ax=source.x,
            ay=source.y,
            xref="x",
            yref="y",
            axref="x",
            ayref="y",
            text="",
            showarrow=True,
            arrowhead=3,
            arrowsize=1,
            arrowwidth=1.5,
            arrowcolor=GROUP_COLORS[target.group],
        )

    for component in components:
        color = GROUP_COLORS[component.group]
        figure.add_shape(
            type="rect",
            x0=component.x - 1.35,
            x1=component.x + 1.35,
            y0=component.y - 0.34,
            y1=component.y + 0.34,
            fillcolor=COLORS["component"],
            line={"color": color, "width": 1.7},
            layer="above",
        )
        figure.add_annotation(
            x=component.x,
            y=component.y,
            text=escape(component.name),
            showarrow=False,
            font={"color": COLORS["text"], "size": 11},
        )

    figure.add_trace(
        go.Scatter(
            x=[component.x for component in components],
            y=[component.y for component in components],
            mode="markers",
            marker={
                "size": 30,
                "color": "rgba(0,0,0,0.01)",
                "line": {"width": 0},
            },
            customdata=[
                [component.id, component.name, component.description]
                for component in components
            ],
            hovertemplate=(
                "<b>%{customdata[1]}</b><br>%{customdata[2]}<extra></extra>"
            ),
            showlegend=False,
        )
    )
    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor=COLORS["background"],
        plot_bgcolor=COLORS["background"],
        font={"color": COLORS["text"]},
        height=max(620, min(1400, 330 + len(components) * 20)),
        margin={"l": 8, "r": 8, "t": 20, "b": 10},
        showlegend=False,
        dragmode="pan",
        xaxis={"visible": False, "range": [-max_x - 0.25, max_x + 0.25], "fixedrange": False},
        yaxis={"visible": False, "range": [min_y, max_y], "fixedrange": False},
    )
    return figure


def repository_uml_svg(
    components: list[RepositoryComponent],
    dependencies: list[RepositoryDependency],
) -> str:
    component_by_id = {component.id: component for component in components}
    width = 1400
    min_y = min((item.y for item in components), default=-2.0)
    max_y = max((item.y for item in components), default=0.0)
    height = max(720, int((max_y - min_y + 2.5) * 105))
    x_scale = 95
    y_scale = 105
    origin_y = 80 - min_y * y_scale
    center_x = width / 2
    point = lambda item: (center_x + item.x * x_scale, origin_y - item.y * y_scale)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<defs><marker id="arrow" markerWidth="10" markerHeight="8" refX="9" refY="4" orient="auto"><path d="M0,0 L10,4 L0,8 z" fill="#D946EF"/></marker></defs>',
        f'<rect width="{width}" height="{height}" fill="{COLORS["background"]}"/>',
    ]
    for dependency in dependencies:
        source_x, source_y = point(component_by_id[dependency.source])
        target_x, target_y = point(component_by_id[dependency.target])
        lines.append(
            f'<path d="M {source_x:.1f} {source_y:.1f} L {target_x:.1f} {target_y:.1f}" fill="none" stroke="#D946EF" stroke-width="2" marker-end="url(#arrow)"/>'
        )
    for component in components:
        x, y = point(component)
        color = GROUP_COLORS[component.group]
        lines.extend(
            (
                f'<g><title>{escape(component.description)}</title>',
                f'<rect x="{x - 120:.1f}" y="{y - 28:.1f}" width="240" height="56" rx="8" fill="{COLORS["component"]}" stroke="{color}" stroke-width="2"/>',
                f'<text x="{x:.1f}" y="{y + 5:.1f}" text-anchor="middle" fill="{COLORS["text"]}" font-family="sans-serif" font-size="13">{escape(component.name)}</text>',
                "</g>",
            )
        )
    lines.append("</svg>")
    return "\n".join(lines)


def render_repository_uml(
    architecture: dict[str, Any],
    preprocessing: dict[str, Any] | None,
    *,
    target_root: str | Path | None,
    run_id: str,
) -> None:
    import streamlit as st

    components, dependencies, parse_errors = build_repository_uml_model(
        architecture,
        preprocessing,
        target_root=target_root,
    )
    st.caption(
        "Components and import edges are statically discovered from this analysis run. "
        "Group labels and entry-point classifications are inferred from source paths. "
        "No dependency is drawn unless an import was found in the repository snapshot."
    )
    if parse_errors:
        st.warning(
            f"{len(parse_errors)} Python source file(s) could not be fully parsed. "
            "The diagram includes successfully discovered modules only."
        )
        with st.expander("AST parsing issues", expanded=False):
            st.dataframe(parse_errors, width="stretch", hide_index=True, alt="Python AST parsing errors")
    if not components:
        st.info("This analysis run found no supported Python source modules for a UML diagram.")
        return

    chart_event = st.plotly_chart(
        build_repository_uml_figure(components, dependencies),
        key=f"repository_uml_chart_{run_id}",
        on_select="rerun",
        selection_mode="points",
        config={
            "scrollZoom": True,
            "displaylogo": False,
            "modeBarButtonsToAdd": [
                "zoomIn2d",
                "zoomOut2d",
                "pan2d",
                "autoscale2d",
                "resetScale2d",
            ],
        },
        width="stretch",
        alt="UML component diagram derived from uploaded repository Python imports",
    )
    st.caption(
        "Click a component to inspect it. Use the chart toolbar to zoom, pan, fit, or reset the view."
    )
    component_by_id = {component.id: component for component in components}
    selected_key = f"repository_uml_component_{run_id}"
    selected_points = chart_event.selection.points
    if selected_points:
        selected_id = selected_points[-1].get("customdata")
        if isinstance(selected_id, list) and selected_id:
            selected_id = selected_id[0]
        if isinstance(selected_id, str) and selected_id in component_by_id:
            st.session_state[selected_key] = selected_id
    st.session_state.setdefault(selected_key, components[0].id)
    selected_options = [component.id for component in components]
    if st.session_state[selected_key] not in component_by_id:
        st.session_state[selected_key] = selected_options[0]
    selected_id = st.selectbox(
        "Inspect a component",
        selected_options,
        format_func=lambda value: (
            f"{component_by_id[value].name} · {component_by_id[value].group}"
        ),
        key=selected_key,
    )
    selected = component_by_id[selected_id]
    dependencies_by_id = {
        item.id: item.name for item in components
    }
    with st.container(border=True):
        st.markdown(f"**{selected.name}** · {selected.group}")
        st.caption(f"Source file: {selected.source_file or 'External import; no repository source file'}")
        st.write(selected.description)
        incoming = [edge.source for edge in dependencies if edge.target == selected.id]
        outgoing = [edge.target for edge in dependencies if edge.source == selected.id]
        st.markdown("**Dependencies**")
        st.write(", ".join(dependencies_by_id[item] for item in outgoing) or "None discovered")
        st.markdown("**Dependents**")
        st.write(", ".join(dependencies_by_id[item] for item in incoming) or "None discovered")
        if selected.classes:
            st.markdown("**Classes discovered from AST**")
            st.write(", ".join(selected.classes))
        if selected.functions:
            st.markdown("**Functions discovered from AST**")
            st.write(", ".join(selected.functions))
        if selected.imports:
            st.markdown("**Import statements discovered from source**")
            st.write(", ".join(selected.imports))

    st.download_button(
        "Download UML diagram as SVG",
        data=repository_uml_svg(components, dependencies).encode("utf-8"),
        file_name=f"{run_id}-repository-uml.svg",
        mime="image/svg+xml",
    )
