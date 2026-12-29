import importlib.util
from dataclasses import dataclass
from html import escape

import plotly.graph_objects as go

COLORS = {
    "background": "#100D20",
    "component": "#24163F",
    "secondary": "#30204F",
    "border": "#493078",
    "accent": "#D946EF",
    "secondary_accent": "#8B5CF6",
    "text": "#F5F0FF",
    "secondary_text": "#B9A9D1",
    "control": "#D946EF",
    "integration": "#22D3EE",
    "persistence": "#8B5CF6",
    "configuration": "#B9A9D1",
}

LAYERS = (
    ("Presentation layer", "presentation"),
    ("Orchestration layer", "orchestration"),
    ("Agent layer", "agents"),
    ("Integration layer", "integrations"),
    ("Data and persistence layer", "data"),
)

NODE_PRESENTATION = {
    "preprocessing": ("Repository preprocessing", "agents"),
    "code_review": ("Code Review Agent", "agents"),
    "security": ("Security Agent", "agents"),
    "architecture": ("Architecture Agent", "agents"),
    "test_gen": ("Test Generation Agent", "agents"),
    "cicd": ("CI/CD Monitoring Agent", "agents"),
    "log_analysis": ("Log Analysis Agent", "agents"),
    "documentation": ("Documentation RAG Agent", "agents"),
    "diagnosis": ("Issue Diagnosis Agent", "agents"),
    "report": ("Report Generation Agent", "agents"),
    "persist": ("SQLite persistence", "data"),
}


@dataclass(frozen=True)
class Component:
    id: str
    name: str
    layer: str
    description: str
    stereotype: str = "component"
    x: float = 0.0
    y: float = 0.0


@dataclass(frozen=True)
class Dependency:
    source: str
    target: str
    relation: str
    kind: str


def build_architecture_model(
    *, skip_test_execution: bool = True
) -> tuple[list[Component], list[Dependency]]:
    from src.devopsmind.orchestration.graph import build_devops_graph

    graph_view = build_devops_graph(
        skip_test_execution=skip_test_execution
    ).get_graph()
    graph_nodes = set(graph_view.nodes)
    graph_edges = [
        (str(edge.source), str(edge.target))
        for edge in graph_view.edges
    ]

    component_data: dict[str, tuple[str, str, str, str]] = {
        "streamlit_ui": (
            "Streamlit UI",
            "presentation",
            "Shared application interface and page navigation.",
            "presentation",
        ),
        "settings": (
            "Configuration and settings",
            "orchestration",
            "Shared application settings imported by the UI and workflow.",
            "configuration",
        ),
        "langgraph": (
            "LangGraph workflow",
            "orchestration",
            "Compiles and controls the analysis stages and their transitions.",
            "orchestration",
        ),
        "ollama": (
            "Ollama service",
            "integrations",
            "Local model service used by model-backed analysis stages.",
            "external",
        ),
        "github_actions": (
            "GitHub Actions API",
            "integrations",
            "External workflow status and failed-log integration.",
            "external",
        ),
        "sqlite": (
            "SQLite database",
            "data",
            "Persists analysis runs, findings, architecture snapshots, and RAG chunks.",
            "database",
        ),
    }

    for node_id, (label, layer) in NODE_PRESENTATION.items():
        if node_id in graph_nodes:
            component_data[node_id] = (
                label,
                layer,
                f"LangGraph node: {node_id}.",
                "component",
            )

    agent_nodes = [
        node_id
        for node_id in NODE_PRESENTATION
        if node_id in graph_nodes and node_id != "persist"
    ]
    positions: dict[str, tuple[float, float]] = {
        "streamlit_ui": (0.0, 5.3),
        "settings": (-2.4, 4.0),
        "langgraph": (2.4, 4.0),
        "ollama": (-3.3, 0.25),
        "github_actions": (3.3, 0.25),
        "sqlite": (0.0, -1.25),
    }
    if "persist" in graph_nodes:
        positions["persist"] = (6.2, -1.25)
    for index, node_id in enumerate(agent_nodes):
        positions[node_id] = (
            (index - (len(agent_nodes) - 1) / 2) * 2.0,
            2.35,
        )

    components = [
        Component(
            id=node_id,
            name=details[0],
            layer=details[1],
            description=details[2],
            stereotype=details[3],
            x=positions[node_id][0],
            y=positions[node_id][1],
        )
        for node_id, details in component_data.items()
        if node_id in positions
    ]
    component_ids = {component.id for component in components}
    dependencies: list[Dependency] = [
        Dependency("streamlit_ui", "langgraph", "starts analysis", "control"),
        Dependency("streamlit_ui", "settings", "reads configuration", "configuration"),
        Dependency("langgraph", "settings", "reads configuration", "configuration"),
    ]

    start_nodes: list[str] = []
    for source, target in graph_edges:
        if source in component_ids and target in component_ids:
            dependencies.append(
                Dependency(
                    source,
                    target,
                    "LangGraph control-flow transition",
                    "control",
                )
            )
        elif source in {"__start__", "START", "start"} and target in component_ids:
            start_nodes.append(target)
    if start_nodes:
        dependencies.append(
            Dependency("langgraph", start_nodes[0], "enters workflow", "control")
        )
    if "cicd" in component_ids:
        dependencies.append(
            Dependency("cicd", "github_actions", "queries workflows and logs", "integration")
        )
    if "documentation" in component_ids:
        dependencies.extend(
            (
                Dependency(
                    "documentation",
                    "ollama",
                    "model-backed retrieval",
                    "integration",
                ),
                Dependency(
                    "documentation",
                    "sqlite",
                    "stores and retrieves document chunks",
                    "persistence",
                ),
            )
        )
    for node_id in ("code_review", "security", "log_analysis"):
        if node_id in component_ids:
            dependencies.append(
                Dependency(node_id, "ollama", "model service", "integration")
            )
    if "persist" in component_ids:
        dependencies.append(
            Dependency("persist", "sqlite", "writes analysis results", "persistence")
        )

    dependencies = [
        edge
        for edge in dependencies
        if edge.source in component_ids and edge.target in component_ids
    ]
    return components, dependencies


def build_uml_figure(
    components: list[Component], dependencies: list[Dependency]
) -> go.Figure:
    component_by_id = {component.id: component for component in components}
    figure = go.Figure()
    layer_shapes = {
        "presentation": (4.72, 5.88),
        "orchestration": (3.42, 4.58),
        "agents": (1.45, 3.2),
        "integrations": (-0.38, 0.88),
        "data": (-1.88, -0.62),
    }
    layer_colors = {
        "presentation": COLORS["accent"],
        "orchestration": COLORS["secondary_accent"],
        "agents": COLORS["border"],
        "integrations": COLORS["integration"],
        "data": COLORS["persistence"],
    }
    for label, layer in LAYERS:
        y0, y1 = layer_shapes[layer]
        figure.add_shape(
            type="rect",
            x0=-10.3,
            x1=10.3,
            y0=y0,
            y1=y1,
            fillcolor="rgba(36,22,63,0.12)",
            line={"color": layer_colors[layer], "width": 1, "dash": "dot"},
            layer="below",
        )
        figure.add_annotation(
            x=-9.95,
            y=y1 - 0.12,
            text=label,
            showarrow=False,
            xanchor="left",
            yanchor="top",
            font={"color": COLORS["secondary_text"], "size": 12},
        )

    for dependency in dependencies:
        source = component_by_id[dependency.source]
        target = component_by_id[dependency.target]
        source_width = 2.25 if source.layer == "agents" else 2.7
        target_width = 2.25 if target.layer == "agents" else 2.7
        start_x, start_y, end_x, end_y = _clip_connector(
            source.x,
            source.y,
            target.x,
            target.y,
            source_width / 2,
            0.72 / 2,
            target_width / 2,
            0.72 / 2,
        )
        color = {
            "control": COLORS["control"],
            "integration": COLORS["integration"],
            "persistence": COLORS["persistence"],
            "configuration": COLORS["configuration"],
        }[dependency.kind]
        figure.add_annotation(
            x=end_x,
            y=end_y,
            ax=start_x,
            ay=start_y,
            xref="x",
            yref="y",
            axref="x",
            ayref="y",
            text="",
            showarrow=True,
            arrowhead=3,
            arrowsize=1,
            arrowwidth=1.6,
            arrowcolor=color,
        )

    for component in components:
        width = 2.25 if component.layer == "agents" else 2.7
        height = 0.72
        color = (
            COLORS["secondary"]
            if component.stereotype in {"external", "database", "configuration"}
            else COLORS["component"]
        )
        figure.add_shape(
            type="rect",
            x0=component.x - width / 2,
            x1=component.x + width / 2,
            y0=component.y - height / 2,
            y1=component.y + height / 2,
            fillcolor=color,
            line={
                "color": _component_border(component),
                "width": 1.6,
            },
            layer="above",
        )
        figure.add_annotation(
            x=component.x,
            y=component.y + 0.13,
            text=f"«{component.stereotype}»",
            showarrow=False,
            font={"color": COLORS["secondary_text"], "size": 10},
        )
        figure.add_annotation(
            x=component.x,
            y=component.y - 0.12,
            text=escape(component.name),
            showarrow=False,
            font={"color": COLORS["text"], "size": 11},
        )

    for component in components:
        figure.add_trace(
            go.Scatter(
                x=[component.x],
                y=[component.y],
                mode="markers",
                marker={
                    "size": 28,
                    "color": "rgba(0,0,0,0.01)",
                    "line": {"width": 0},
                },
                customdata=[[component.id, component.layer, component.stereotype]],
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>"
                    f"{escape(component.name)}<br>"
                    "Layer: %{customdata[1]}<br>"
                    "Type: %{customdata[2]}<br>"
                    f"{escape(component.description)}<extra></extra>"
                ),
                showlegend=False,
            )
        )

    figure.update_layout(
        template="plotly_dark",
        paper_bgcolor=COLORS["background"],
        plot_bgcolor=COLORS["background"],
        font={"color": COLORS["text"]},
        height=760,
        margin={"l": 8, "r": 8, "t": 24, "b": 12},
        showlegend=False,
        hoverlabel={
            "bgcolor": COLORS["secondary"],
            "bordercolor": COLORS["border"],
            "font": {"color": COLORS["text"]},
        },
        xaxis={
            "visible": False,
            "range": [-10.6, 10.6],
            "fixedrange": False,
            "showgrid": False,
            "zeroline": False,
        },
        yaxis={
            "visible": False,
            "range": [-2.15, 6.15],
            "fixedrange": False,
            "showgrid": False,
            "zeroline": False,
        },
        dragmode="pan",
    )
    return figure


def architecture_svg(
    components: list[Component], dependencies: list[Dependency]
) -> str:
    component_by_id = {component.id: component for component in components}
    width, height = 1800, 780
    x_scale = 78
    origin_x = width / 2
    layer_centers = {
        "presentation": 214,
        "orchestration": 315,
        "agents": 448,
        "integrations": 564,
        "data": 664,
    }

    def point(component: Component) -> tuple[float, float]:
        return origin_x + component.x * x_scale, layer_centers[component.layer]

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        (
            "<defs>"
            "<marker id=\"arrow-control\" markerWidth=\"10\" markerHeight=\"8\" refX=\"9\" refY=\"4\" orient=\"auto\"><path d=\"M0,0 L10,4 L0,8 z\" fill=\"#D946EF\"/></marker>"
            "<marker id=\"arrow-integration\" markerWidth=\"10\" markerHeight=\"8\" refX=\"9\" refY=\"4\" orient=\"auto\"><path d=\"M0,0 L10,4 L0,8 z\" fill=\"#22D3EE\"/></marker>"
            "<marker id=\"arrow-persistence\" markerWidth=\"10\" markerHeight=\"8\" refX=\"9\" refY=\"4\" orient=\"auto\"><path d=\"M0,0 L10,4 L0,8 z\" fill=\"#8B5CF6\"/></marker>"
            "<marker id=\"arrow-configuration\" markerWidth=\"10\" markerHeight=\"8\" refX=\"9\" refY=\"4\" orient=\"auto\"><path d=\"M0,0 L10,4 L0,8 z\" fill=\"#B9A9D1\"/></marker>"
            "</defs>"
        ),
        f'<rect width="{width}" height="{height}" fill="{COLORS["background"]}"/>',
    ]
    bands = (
        ("Presentation layer", 176, 76, COLORS["accent"]),
        ("Orchestration layer", 277, 76, COLORS["secondary_accent"]),
        ("Agent layer", 384, 128, COLORS["border"]),
        ("Integration layer", 526, 76, COLORS["integration"]),
        ("Data and persistence layer", 626, 76, COLORS["persistence"]),
    )
    for label, y, band_height, color in bands:
        lines.extend(
            (
                f'<rect x="30" y="{y}" width="1740" height="{band_height}" rx="14" fill="#24163F" fill-opacity=".12" stroke="{color}" stroke-dasharray="4 6"/>',
                f'<text x="48" y="{y + 22}" fill="{COLORS["secondary_text"]}" font-family="sans-serif" font-size="16">{escape(label)}</text>',
            )
        )
    for dependency in dependencies:
        source = component_by_id[dependency.source]
        target = component_by_id[dependency.target]
        x1, y1 = point(source)
        x2, y2 = point(target)
        source_width = 172 if source.layer == "agents" else 208
        target_width = 172 if target.layer == "agents" else 208
        x1, y1, x2, y2 = _clip_connector(
            x1,
            y1,
            x2,
            y2,
            source_width / 2,
            56 / 2,
            target_width / 2,
            56 / 2,
        )
        color = {
            "control": COLORS["control"],
            "integration": COLORS["integration"],
            "persistence": COLORS["persistence"],
            "configuration": COLORS["configuration"],
        }[dependency.kind]
        marker_id = {
            "control": "arrow-control",
            "integration": "arrow-integration",
            "persistence": "arrow-persistence",
            "configuration": "arrow-configuration",
        }[dependency.kind]
        lines.append(
            f'<path d="M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}" fill="none" stroke="{color}" stroke-width="2" marker-end="url(#{marker_id})"><title>{escape(dependency.relation)}</title></path>'
        )
    for component in components:
        x, y = point(component)
        node_width = 172 if component.layer == "agents" else 208
        node_height = 56
        border = _component_border(component)
        fill = (
            COLORS["secondary"]
            if component.stereotype in {"external", "database", "configuration"}
            else COLORS["component"]
        )
        lines.extend(
            (
                f'<g><title>{escape(component.description)}</title>',
                f'<rect x="{x - node_width / 2:.1f}" y="{y - node_height / 2:.1f}" width="{node_width}" height="{node_height}" rx="9" fill="{fill}" stroke="{border}" stroke-width="2"/>',
                f'<text x="{x:.1f}" y="{y - 7:.1f}" text-anchor="middle" fill="{COLORS["secondary_text"]}" font-family="sans-serif" font-size="11">«{escape(component.stereotype)}»</text>',
                f'<text x="{x:.1f}" y="{y + 13:.1f}" text-anchor="middle" fill="{COLORS["text"]}" font-family="sans-serif" font-size="12">{escape(component.name)}</text>',
                "</g>",
            )
        )
    lines.extend(
        (
            f'<text x="40" y="752" fill="{COLORS["secondary_text"]}" font-family="sans-serif" font-size="13">Dashed pink arrows show LangGraph control-flow transitions, not direct agent-to-agent calls.</text>',
            "</svg>",
        )
    )
    return "\n".join(lines)


def _component_border(component: Component) -> str:
    return {
        "external": COLORS["integration"],
        "database": COLORS["persistence"],
        "configuration": COLORS["configuration"],
        "orchestration": COLORS["accent"],
        "presentation": COLORS["accent"],
    }.get(component.stereotype, COLORS["border"])


def _clip_connector(
    source_x: float,
    source_y: float,
    target_x: float,
    target_y: float,
    source_half_width: float,
    source_half_height: float,
    target_half_width: float,
    target_half_height: float,
) -> tuple[float, float, float, float]:
    delta_x = target_x - source_x
    delta_y = target_y - source_y
    if delta_x == 0 and delta_y == 0:
        return source_x, source_y, target_x, target_y

    def boundary_scale(half_width: float, half_height: float) -> float:
        x_scale = half_width / abs(delta_x) if delta_x else float("inf")
        y_scale = half_height / abs(delta_y) if delta_y else float("inf")
        return min(x_scale, y_scale)

    source_scale = boundary_scale(source_half_width, source_half_height)
    target_scale = boundary_scale(target_half_width, target_half_height)
    return (
        source_x + delta_x * source_scale,
        source_y + delta_y * source_scale,
        target_x - delta_x * target_scale,
        target_y - delta_y * target_scale,
    )


def render_uml_architecture() -> None:
    import streamlit as st

    include_tests = st.toggle(
        "Include the optional test-generation stage",
        value=False,
        key="uml_include_test_generation",
    )
    components, dependencies = build_architecture_model(
        skip_test_execution=not include_tests
    )
    st.caption(
        "DevOpsMind AI implementation architecture. Workflow nodes and control-flow "
        "edges are read from the compiled LangGraph; the repository dependency graph "
        "remains available in the other visualization mode. Pink = workflow control, "
        "cyan = external integration, violet = persistence, and gray = configuration."
    )
    st.plotly_chart(
        build_uml_figure(components, dependencies),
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
        alt="UML component diagram of the DevOpsMind AI application workflow",
    )
    component_by_name = {
        component.name: component for component in components
    }
    component_by_id = {component.id: component for component in components}
    selected_name = st.selectbox(
        "Inspect a component",
        list(component_by_name),
        key="uml_selected_component",
    )
    selected = component_by_name[selected_name]
    with st.container(border=True):
        st.markdown(f"**{selected.name}** · «{selected.stereotype}»")
        st.caption(f"Layer: {selected.layer.title()}")
        st.write(selected.description)
        relations = [
            f"{edge.relation}: {component_by_id[edge.target].name}"
            for edge in dependencies
            if edge.source == selected.id
        ]
        if relations:
            st.markdown("**Dependencies and workflow transitions**")
            for relation in relations:
                st.markdown(f"- {relation}")
    svg_data = architecture_svg(components, dependencies).encode("utf-8")
    st.download_button(
        "Download UML diagram as SVG",
        data=svg_data,
        file_name="devopsmind-ai-uml-architecture.svg",
        mime="image/svg+xml",
    )
    if importlib.util.find_spec("kaleido") is not None:
        image_bytes = build_uml_figure(components, dependencies).to_image(
            format="png"
        )
        st.download_button(
            "Download UML diagram as PNG",
            data=image_bytes,
            file_name="devopsmind-ai-uml-architecture.png",
            mime="image/png",
        )
    else:
        st.caption("PNG export is unavailable because Plotly's Kaleido image exporter is not installed.")
