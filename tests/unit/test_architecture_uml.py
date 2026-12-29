from src.devopsmind.orchestration.graph import build_devops_graph
from src.devopsmind.ui.architecture_uml import (
    architecture_svg,
    build_architecture_model,
    build_uml_figure,
)


def test_uml_components_and_control_flow_follow_compiled_langgraph() -> None:
    graph_view = build_devops_graph(skip_test_execution=True).get_graph()
    components, dependencies = build_architecture_model(skip_test_execution=True)
    component_ids = {component.id for component in components}
    actual_transitions = {
        (str(edge.source), str(edge.target))
        for edge in graph_view.edges
        if str(edge.source) in component_ids and str(edge.target) in component_ids
    }
    rendered_transitions = {
        (edge.source, edge.target)
        for edge in dependencies
        if edge.kind == "control"
        and edge.relation == "LangGraph control-flow transition"
    }

    assert actual_transitions <= rendered_transitions
    assert {"streamlit_ui", "langgraph", "settings", "sqlite"} <= component_ids
    assert "test_gen" not in component_ids
    assert all(
        component.layer in {"presentation", "orchestration", "agents", "integrations", "data"}
        for component in components
    )


def test_optional_test_generation_appears_only_in_enabled_workflow() -> None:
    components, dependencies = build_architecture_model(skip_test_execution=False)
    component_ids = {component.id for component in components}

    assert "test_gen" in component_ids
    assert any(edge.source == "architecture" and edge.target == "test_gen" for edge in dependencies)
    assert any(edge.source == "test_gen" and edge.target == "cicd" for edge in dependencies)


def test_uml_figure_and_svg_export_render_the_same_components() -> None:
    components, dependencies = build_architecture_model(skip_test_execution=True)

    figure = build_uml_figure(components, dependencies)
    svg = architecture_svg(components, dependencies)

    assert figure.data
    assert len(figure.layout.shapes) >= len(components)
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "LangGraph workflow" in svg
    assert "SQLite database" in svg
    assert "control-flow transitions" in svg
