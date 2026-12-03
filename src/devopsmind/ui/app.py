"""DevOpsMind AI dashboard. Run: streamlit run src/devopsmind/ui/app.py"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx
import networkx as nx
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from ollama import ResponseError

# Supports both running from repository root and editable package installs.
ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.devopsmind.agents.architecture_agent import (
    architecture_snapshot,
    build_architecture_graph,
)
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.analysis_reporting import (
    AnalysisDataError,
    build_analysis_report,
    compare_analysis_runs,
    generate_json_report,
    generate_markdown_report,
    load_stored_analysis,
)
from src.devopsmind.config import settings
from src.devopsmind.ingestion.repository import (
    clone_github_repository,
    import_zip_bytes,
    imported_repository_root,
    validate_local_repository,
)

st.set_page_config(page_title="DevOpsMind AI", page_icon="ðŸ§ ", layout="wide")
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]


def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Read only. SQLite database is never initialized or modified by dashboard reads."""
    db = Path(settings.DB_PATH)
    if not db.is_file():
        return pd.DataFrame()
    try:
        with sqlite3.connect(
            f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5
        ) as conn:
            return pd.read_sql_query(sql, conn, params=params)
    except (sqlite3.Error, pd.errors.DatabaseError) as exc:
        st.error(f"Could not read the database: {exc}")
        return pd.DataFrame()


def health_gauge(value: float) -> go.Figure:
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=float(value),
            number={"suffix": "/100"},
            gauge={"axis": {"range": [0, 100]}, "bar": {"color": "#3878c6"}},
            title={"text": "Recorded health score"},
        )
    )
    fig.update_layout(height=260, margin={"l": 25, "r": 25, "t": 65, "b": 15})
    return fig


def load_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    runs = query(
        "SELECT run_id, project_name, timestamp, health_score, status FROM analysis_runs ORDER BY timestamp DESC"
    )
    findings = query("""SELECT finding_id, run_id, agent_name, severity, file_path,
                        line_number, title, description, recommended_fix, timestamp
                        FROM agent_findings ORDER BY timestamp DESC""")
    return runs, findings


def load_architecture_snapshots() -> dict[str, dict]:
    tables = query(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'architecture_snapshots'"
    )
    if tables.empty:
        return {}
    rows = query(
        """SELECT run_id, graph_json, metrics_json
           FROM architecture_snapshots ORDER BY timestamp DESC"""
    )
    snapshots = {}
    for _, row in rows.iterrows():
        try:
            graph_data = json.loads(row["graph_json"])
            metrics = json.loads(row["metrics_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            st.error(f"Could not read architecture snapshot {row['run_id']}: {exc}")
            continue
        if not isinstance(graph_data, dict) or not isinstance(metrics, dict):
            st.error(
                f"Architecture snapshot {row['run_id']} has an unexpected data shape."
            )
            continue
        snapshots[str(row["run_id"])] = {"graph": graph_data, "metrics": metrics}
    return snapshots


@st.cache_data(ttl=300, show_spinner=False)
def scan_current_architecture(target_path: str) -> dict:
    graph, module_stats, parse_errors = build_architecture_graph(target_path)
    return architecture_snapshot(graph, module_stats, parse_errors)


def architecture_figure(snapshot: dict) -> go.Figure | None:
    graph_data = snapshot.get("graph", snapshot)
    graph = nx.DiGraph()
    modules = graph_data.get("modules", [])
    for module in modules:
        if isinstance(module, dict) and isinstance(module.get("module"), str):
            graph.add_node(module["module"], **module)
    for edge in graph_data.get("edges", []):
        if (
            isinstance(edge, dict)
            and edge.get("source") in graph
            and edge.get("target") in graph
        ):
            graph.add_edge(edge["source"], edge["target"])
    if graph.number_of_nodes() == 0:
        return None

    positions = nx.spring_layout(graph, seed=17)
    edge_x: list[float | None] = []
    edge_y: list[float | None] = []
    arrows = []
    for source, target in graph.edges:
        x0, y0 = positions[source]
        x1, y1 = positions[target]
        edge_x.extend([float(x0), float(x1), None])
        edge_y.extend([float(y0), float(y1), None])
        arrows.append(
            {
                "x": float(x1),
                "y": float(y1),
                "ax": float(x0),
                "ay": float(y0),
                "xref": "x",
                "yref": "y",
                "axref": "x",
                "ayref": "y",
                "showarrow": True,
                "arrowhead": 2,
                "arrowsize": 1,
                "arrowwidth": 1,
                "arrowcolor": "#7792b8",
            }
        )

    node_names = list(graph.nodes)
    node_x = [float(positions[node][0]) for node in node_names]
    node_y = [float(positions[node][1]) for node in node_names]
    hover_text = [
        (
            f"<b>{node}</b><br>"
            f"Dependencies: {graph.out_degree(node)}<br>"
            f"Dependents: {graph.in_degree(node)}<br>"
            f"File: {graph.nodes[node].get('file_path', 'Not recorded')}"
        )
        for node in node_names
    ]
    connected = {
        item.get("module")
        for item in snapshot.get("metrics", {}).get("highly_connected_modules", [])
        if isinstance(item, dict)
    }
    colors = ["#f0a35e" if node in connected else "#4b8bd8" for node in node_names]
    sizes = [18 + min(graph.degree(node) * 3, 24) for node in node_names]

    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=edge_x,
            y=edge_y,
            mode="lines",
            line={"color": "#526781", "width": 1},
            hoverinfo="skip",
            showlegend=False,
        )
    )
    figure.add_trace(
        go.Scatter(
            x=node_x,
            y=node_y,
            mode="markers+text",
            text=node_names,
            textposition="top center",
            hovertext=hover_text,
            hoverinfo="text",
            marker={
                "size": sizes,
                "color": colors,
                "line": {"width": 1, "color": "#d6e4f0"},
            },
            showlegend=False,
        )
    )
    figure.update_layout(
        template="plotly_dark",
        height=650,
        margin={"l": 10, "r": 10, "t": 20, "b": 10},
        annotations=arrows,
        xaxis={"visible": False},
        yaxis={"visible": False},
        dragmode="pan",
    )
    return figure


def diagnosis_figure(diagnosis: dict) -> go.Figure | None:
    graph = nx.Graph()
    candidates = {
        candidate.get("candidate_finding_id")
        for candidate in diagnosis.get("root_cause_candidates", [])
        if candidate.get("candidate_finding_id")
    }
    for relation in diagnosis.get("correlations", []):
        source = relation.get("source_finding_id")
        target = relation.get("target_finding_id")
        if source and target:
            graph.add_edge(source, target, relation=relation.get("relation", "related"))
    if not graph.number_of_nodes():
        return None

    positions = nx.spring_layout(graph, seed=23)
    edge_x: list[float | None] = []
    edge_y: list[float | None] = []
    for source, target in graph.edges:
        edge_x.extend(
            [
                float(positions[source][0]),
                float(positions[target][0]),
                None,
            ]
        )
        edge_y.extend(
            [
                float(positions[source][1]),
                float(positions[target][1]),
                None,
            ]
        )

    nodes = list(graph.nodes)
    figure = go.Figure()
    figure.add_trace(
        go.Scatter(
            x=edge_x,
            y=edge_y,
            mode="lines",
            line={"color": "#65748b", "width": 2},
            hoverinfo="skip",
            showlegend=False,
        )
    )
    figure.add_trace(
        go.Scatter(
            x=[float(positions[node][0]) for node in nodes],
            y=[float(positions[node][1]) for node in nodes],
            mode="markers+text",
            text=nodes,
            textposition="top center",
            marker={
                "size": 24,
                "color": [
                    "#e6a04b" if node in candidates else "#4b8bd8" for node in nodes
                ],
            },
            hovertext=[
                f"Finding {node}" + (" (candidate cause)" if node in candidates else "")
                for node in nodes
            ],
            hoverinfo="text",
            showlegend=False,
        )
    )
    figure.update_layout(
        template="plotly_dark",
        height=400,
        xaxis={"visible": False},
        yaxis={"visible": False},
        margin={"l": 10, "r": 10, "t": 20, "b": 10},
    )
    return figure


def trigger_analysis(
    repo_path: Path,
    log_path: str | Path | None,
    github_repository: str | None = None,
    project_name: str | None = None,
    progress_callback: Callable[[str], None] | None = None,
    execute_generated_tests: bool = False,
) -> dict:
    """Invoke the real graph, with untrusted test execution disabled."""
    from src.devopsmind.orchestration.graph import build_devops_graph

    repo = validate_local_repository(repo_path)
    log_value = str(log_path).strip() if log_path is not None else ""
    log = Path(log_value).expanduser().resolve() if log_value else None
    if log is not None and not log.is_file():
        raise ValueError("Log path must identify an existing file")

    initial_state = {
        "run_id": str(uuid.uuid4()),
        "target_path": str(repo),
        "log_path": str(log) if log is not None else "",
        "findings": [],
        "graph_metadata": {},
        "status": "INITIALIZED",
        "github_repository": github_repository,
        "project_name": project_name or repo.name,
    }
    graph = build_devops_graph(skip_test_execution=not execute_generated_tests)
    state = dict(initial_state)
    for update in graph.stream(initial_state, stream_mode="updates"):
        for node_name, node_state in update.items():
            state.update(node_state)
            if progress_callback is not None:
                progress_callback(node_name)
    return state


st.title("DevOpsMind AI")
st.caption("Local-first software engineering and CI/CD intelligence")

if not Path(settings.DB_PATH).is_file():
    st.warning(
        f"Database not found: {settings.DB_PATH}. Run your existing initialization/analysis first."
    )

runs, findings = load_data()
architecture_snapshots = load_architecture_snapshots()
latest = runs.iloc[0] if not runs.empty else None
latest_findings = (
    findings[findings["run_id"] == latest["run_id"]]
    if latest is not None and not findings.empty
    else pd.DataFrame()
)

overview, explorer, history, new_run, architecture_tab, reports, integrations_tab = (
    st.tabs(
        [
            "Overview",
            "Findings Explorer",
            "Analysis History",
            "New Analysis",
            "Architecture",
            "Reports & Comparison",
            "Integrations & Diagnosis",
        ]
    )
)

with overview:
    if latest is None:
        st.info("No analysis runs recorded yet.")
    else:
        a, b, c, d = st.columns(4)
        a.metric("Latest project", str(latest["project_name"]))
        b.metric("Run status", str(latest["status"]))
        c.metric("Findings in latest run", len(latest_findings))
        d.metric("Run timestamp", str(latest["timestamp"]))
        left, right = st.columns(2)
        with left:
            score = pd.to_numeric(
                pd.Series([latest["health_score"]]), errors="coerce"
            ).iloc[0]
            if pd.notna(score) and 0 <= score <= 100:
                st.plotly_chart(health_gauge(score), width="stretch")
                st.caption(
                    "Value loaded from SQLite. Scoring methodology must be validated separately."
                )
            else:
                st.info("No valid recorded health score for this run.")
        with right:
            st.subheader("Findings by severity")
            if latest_findings.empty:
                st.info("No findings stored for the latest run.")
            else:
                counts = (
                    latest_findings["severity"]
                    .value_counts()
                    .reindex(SEVERITIES, fill_value=0)
                )
                st.bar_chart(counts)
        if not latest_findings.empty:
            st.subheader("Findings by agent")
            st.bar_chart(latest_findings["agent_name"].value_counts())

with explorer:
    st.subheader("Consolidated findings")
    if findings.empty:
        st.info("No findings recorded.")
    else:
        f1, f2, f3 = st.columns(3)
        run_choices = (
            runs["run_id"].tolist()
            if not runs.empty
            else findings["run_id"].dropna().unique().tolist()
        )
        selected_run = f1.selectbox("Analysis run", ["All runs"] + run_choices)
        severity_choices = f2.multiselect("Severity", SEVERITIES, default=SEVERITIES)
        agent_choices = sorted(findings["agent_name"].dropna().unique().tolist())
        selected_agents = f3.multiselect("Agent", agent_choices, default=agent_choices)
        filtered = findings[
            findings["severity"].isin(severity_choices)
            & findings["agent_name"].isin(selected_agents)
        ]
        if selected_run != "All runs":
            filtered = filtered[filtered["run_id"] == selected_run]
        st.caption(f"{len(filtered)} finding(s)")
        st.dataframe(
            filtered[
                [
                    "severity",
                    "agent_name",
                    "title",
                    "file_path",
                    "line_number",
                    "timestamp",
                ]
            ],
            width="stretch",
            hide_index=True,
        )
        for _, item in filtered.head(100).iterrows():
            with st.expander(
                f"[{item['severity']}] {item['title']} â€” {item['agent_name']}"
            ):
                st.write(
                    "**File:**", item["file_path"], "**Line:**", item["line_number"]
                )
                st.write("**Description:**", item["description"])
                st.write(
                    "**Recommended fix:**", item["recommended_fix"] or "Not provided"
                )
                st.caption(
                    f"Run ID: {item['run_id']} | Finding ID: {item['finding_id']}"
                )

with history:
    st.subheader("Analysis history")
    if runs.empty:
        st.info("No previous runs available.")
    else:
        st.dataframe(runs, width="stretch", hide_index=True)
        st.download_button(
            "Export run history (CSV)",
            runs.to_csv(index=False),
            file_name="devopsmind_run_history.csv",
            mime="text/csv",
        )
        if not findings.empty:
            st.download_button(
                "Export findings (CSV)",
                findings.to_csv(index=False),
                file_name="devopsmind_findings.csv",
                mime="text/csv",
            )

with architecture_tab:
    st.subheader("Python module architecture")
    run_options = runs["run_id"].astype(str).tolist() if not runs.empty else []
    if run_options:
        selected_architecture_run = st.selectbox(
            "Analysis run",
            run_options,
            format_func=lambda run_id: (
                f"{runs.loc[runs['run_id'].astype(str) == run_id, 'project_name'].iloc[0]} — {run_id}"
            ),
            key="architecture_run",
        )
        snapshot = architecture_snapshots.get(selected_architecture_run)
        if snapshot is None:
            snapshot = scan_current_architecture(str(settings.BASE_DIR / "src"))
            st.info(
                "This run predates stored architecture snapshots. The graph below is a fresh scan "
                "of the current src directory, not a reconstruction of that historical run."
            )
        else:
            st.caption("Showing the architecture graph stored with this analysis run.")
    else:
        snapshot = scan_current_architecture(str(settings.BASE_DIR / "src"))
        st.caption(
            "No stored analysis runs are available; showing a fresh scan of the current src directory."
        )

    architecture_data = snapshot.get("graph", snapshot)
    metrics = snapshot.get("metrics", {})
    metric_columns = st.columns(4)
    metric_columns[0].metric("Python modules", metrics.get("node_count", 0))
    metric_columns[1].metric("Internal dependencies", metrics.get("edge_count", 0))
    metric_columns[2].metric("Circular dependencies", metrics.get("cycles_count", 0))
    metric_columns[3].metric("AST errors", metrics.get("parse_error_count", 0))
    figure = architecture_figure(snapshot)
    if figure is None:
        st.info("No Python modules were found in this architecture snapshot.")
    else:
        st.caption(
            "Directed edges point from an importing module to its dependency. Drag to pan; use the chart controls to zoom."
        )
        st.plotly_chart(figure, width="stretch")

    modules = architecture_data.get("modules", [])
    module_names = [
        item["module"]
        for item in modules
        if isinstance(item, dict) and isinstance(item.get("module"), str)
    ]
    if module_names:
        selected_module_name = st.selectbox(
            "Inspect a module",
            module_names,
            key="architecture_module",
        )
        selected_module = next(
            item for item in modules if item.get("module") == selected_module_name
        )
        left, right = st.columns(2)
        left.write(
            f"**Source file:** {selected_module.get('file_path', 'Not recorded')}"
        )
        left.write(f"**Lines:** {selected_module.get('line_count', 0)}")
        left.write(f"**Imports:** {selected_module.get('imports_count', 0)}")
        right.write(f"**Dependencies:** {selected_module.get('dependencies', [])}")
        right.write(f"**Dependents:** {selected_module.get('dependents', [])}")
        right.write(
            "**Dependency counts:** "
            + json.dumps(
                {
                    "outgoing": selected_module.get("dependency_count", 0),
                    "incoming": selected_module.get("dependent_count", 0),
                }
            )
        )

    highly_connected = metrics.get("highly_connected_modules", [])
    if highly_connected:
        st.subheader("Highly connected modules")
        st.dataframe(pd.DataFrame(highly_connected), width="stretch", hide_index=True)
    cycles = architecture_data.get("cycles", [])
    st.subheader("Circular dependencies")
    if cycles:
        for cycle in cycles:
            st.write(" → ".join(cycle + [cycle[0]]))
    else:
        st.info("No circular dependencies were detected.")
    parse_errors = architecture_data.get("parse_errors", [])
    if parse_errors:
        with st.expander(f"AST parsing issues ({len(parse_errors)})"):
            st.dataframe(pd.DataFrame(parse_errors), width="stretch", hide_index=True)

with reports:
    st.subheader("Analysis report export")
    report_run_ids = runs["run_id"].astype(str).tolist() if not runs.empty else []
    if not report_run_ids:
        st.info("No stored analysis runs are available to report.")
    else:
        selected_report_run = st.selectbox(
            "Run to export",
            report_run_ids,
            format_func=lambda run_id: (
                f"{runs.loc[runs['run_id'].astype(str) == run_id, 'project_name'].iloc[0]} — {run_id}"
            ),
            key="report_run",
        )
        try:
            stored = load_stored_analysis(settings.DB_PATH, selected_report_run)
            report_data = build_analysis_report(
                stored["run"],
                stored["findings"],
                stored["architecture"],
                stored.get("artifacts", {}).get("integrations", {}).get("content", {}),
            )
            st.download_button(
                "Download Markdown report",
                generate_markdown_report(report_data),
                file_name=f"devopsmind_report_{selected_report_run}.md",
                mime="text/markdown",
                key="markdown_report_download",
            )
            st.download_button(
                "Download JSON report",
                generate_json_report(report_data),
                file_name=f"devopsmind_report_{selected_report_run}.json",
                mime="application/json",
                key="json_report_download",
            )
            st.caption(
                f"Report contains {report_data['total_findings']} stored finding(s). "
                "Architecture metrics are included only when a snapshot was recorded for that run."
            )
        except AnalysisDataError as exc:
            st.error(f"Could not generate report: {exc}")

    st.divider()
    st.subheader("Historical comparison")
    if len(report_run_ids) < 2:
        st.info("At least two stored analysis runs are required for comparison.")
    else:
        previous_index = 1
        previous_run_id = st.selectbox(
            "Previous run",
            report_run_ids,
            index=previous_index,
            key="comparison_previous_run",
        )
        current_run_id = st.selectbox(
            "Current run",
            report_run_ids,
            index=0,
            key="comparison_current_run",
        )
        if previous_run_id == current_run_id:
            st.warning("Choose two different analysis runs to compare.")
        else:
            try:
                previous = load_stored_analysis(settings.DB_PATH, previous_run_id)
                current = load_stored_analysis(settings.DB_PATH, current_run_id)
                comparison = compare_analysis_runs(
                    previous["run"],
                    current["run"],
                    previous["findings"],
                    current["findings"],
                )
                previous_col, current_col = st.columns(2)
                previous_col.metric(
                    "Previous findings", comparison["previous_total_findings"]
                )
                current_col.metric(
                    "Current findings", comparison["current_total_findings"]
                )
                severity_columns = st.columns(4)
                for column, severity in zip(
                    severity_columns, ("CRITICAL", "HIGH", "MEDIUM", "LOW")
                ):
                    before = comparison["previous_severity_distribution"][severity]
                    after = comparison["current_severity_distribution"][severity]
                    column.metric(severity.title(), after, delta=after - before)

                for title, key in (
                    ("Newly detected", "newly_detected"),
                    ("Resolved", "resolved"),
                ):
                    st.markdown(f"**{title} ({len(comparison[key])})**")
                    if comparison[key]:
                        st.dataframe(
                            pd.DataFrame(comparison[key]),
                            width="stretch",
                            hide_index=True,
                        )
                    else:
                        st.caption("None")

                unchanged_rows = [
                    {"fingerprint": item["fingerprint"], **item["current"]}
                    for item in comparison["unchanged"]
                ]
                st.markdown(f"**Unchanged ({len(unchanged_rows)})**")
                if unchanged_rows:
                    st.dataframe(
                        pd.DataFrame(unchanged_rows),
                        width="stretch",
                        hide_index=True,
                    )
                else:
                    st.caption("None")
            except AnalysisDataError as exc:
                st.error(f"Could not compare runs: {exc}")

with integrations_tab:
    st.subheader("GitHub Actions, documentation retrieval, and diagnosis")
    integration_run_ids = runs["run_id"].astype(str).tolist() if not runs.empty else []
    selected_integration_run = None
    integration_data: dict = {}
    if integration_run_ids:
        selected_integration_run = st.selectbox(
            "Analysis run for integration results",
            integration_run_ids,
            key="integration_run",
        )
        try:
            stored = load_stored_analysis(settings.DB_PATH, selected_integration_run)
            integration_data = (
                stored.get("artifacts", {}).get("integrations", {}).get("content", {})
            )
        except AnalysisDataError as exc:
            st.error(f"Could not load integration results: {exc}")
    else:
        st.info("Run an analysis to view stored integration results.")

    cicd = integration_data.get("cicd", {})
    preprocessing = integration_data.get("preprocessing", {})
    if preprocessing:
        st.markdown("### Repository preprocessing")
        st.caption(
            f"{preprocessing.get('supported_file_count', 0)} supported files "
            f"({preprocessing.get('python_file_count', 0)} Python); "
            f"{preprocessing.get('python_ast_error_count', 0)} AST errors or size skips."
        )
        if preprocessing.get("status") == "error":
            st.error(preprocessing.get("error", "Repository preprocessing failed."))

    st.markdown("### GitHub Actions")
    st.caption(
        f"Collection status: {cicd.get('status', 'Not recorded')} — "
        f"repository: {cicd.get('repository') or 'not configured'}"
    )
    if cicd.get("error"):
        st.error(f"GitHub Actions retrieval failed: {cicd['error']}")
    pipeline_runs = cicd.get("runs", [])
    if pipeline_runs:
        st.dataframe(pd.DataFrame(pipeline_runs), width="stretch", hide_index=True)
    elif cicd.get("status") == "no_runs":
        st.info("The authorized repository returned no GitHub Actions runs.")
    elif cicd.get("status") == "skipped":
        st.info("No GitHub repository was configured for this analysis.")
    pipeline_logs = integration_data.get("pipeline_log_sources", [])
    st.caption(f"Failed workflow log excerpts analysed: {len(pipeline_logs)}")

    st.markdown("### Correlated evidence")
    diagnosis = integration_data.get("diagnosis", {})
    figure = diagnosis_figure(diagnosis)
    if figure is not None:
        st.plotly_chart(figure, width="stretch")
    candidates = diagnosis.get("root_cause_candidates", [])
    if candidates:
        st.warning(
            "Root-cause candidates are correlations only, not verified causal conclusions."
        )
        st.dataframe(pd.DataFrame(candidates), width="stretch", hide_index=True)
    else:
        st.info("No same-file cross-agent correlations were recorded.")

    correlations = diagnosis.get("correlations", [])
    if correlations:
        st.dataframe(pd.DataFrame(correlations), width="stretch", hide_index=True)
    test_results = integration_data.get("test_execution", [])
    st.markdown("### Generated-test execution")
    if test_results:
        st.dataframe(pd.DataFrame(test_results), width="stretch", hide_index=True)
    else:
        st.info("No generated-test execution results were recorded for this run.")

    agent_status = integration_data.get("agent_status", {})
    if agent_status:
        st.markdown("### Agent status")
        status_rows = [
            {"agent": name, **details}
            for name, details in agent_status.items()
        ]
        st.dataframe(pd.DataFrame(status_rows), width="stretch", hide_index=True)

    docs_matches = integration_data.get("documentation", {}).get("matches", [])
    if docs_matches:
        st.markdown("### Documentation retrieved for this run")
        for match in docs_matches:
            with st.expander(
                f"{match.get('source_path', 'Unknown source')} "
                f"(similarity: {match.get('similarity', 'not recorded')})"
            ):
                st.write(match.get("content", ""))

    st.markdown("### Search local project documentation")
    rag_repository = st.text_input(
        "Local repository path for RAG",
        value=str(settings.BASE_DIR),
        key="rag_repository_path",
    )
    rag_question = st.text_input(
        "Documentation question",
        placeholder="How do I run the test suite?",
        key="rag_question",
    )
    if st.button("Retrieve documentation", key="retrieve_documentation"):
        if not rag_question.strip():
            st.error("Enter a question to retrieve documentation.")
        else:
            try:
                root = validate_local_repository(rag_repository)
                with st.spinner("Embedding local documentation with Ollama..."):
                    retrieval = DocumentationRAGAgent().index_and_retrieve(
                        root, rag_question
                    )
                if retrieval["status"] == "no_documents":
                    st.info("No supported local documentation files were found.")
                elif retrieval["matches"]:
                    for match in retrieval["matches"]:
                        st.markdown(
                            f"**{match['source_path']}** "
                            f"(similarity: {match['similarity']:.3f})"
                        )
                        st.write(match["content"])
                else:
                    st.info(f"Retrieval status: {retrieval['status']}")
            except (
                httpx.HTTPError,
                ResponseError,
                OSError,
                sqlite3.Error,
                ValueError,
                RuntimeError,
            ) as exc:
                st.error(f"Documentation retrieval failed: {type(exc).__name__}: {exc}")

with new_run:
    st.subheader("Choose an analysis source")
    st.info(
        "Analysis is read-only. Source, log, and documentation contents stay local; "
        "GitHub Actions metadata is fetched only when a repository is provided."
    )
    source_type = st.radio(
        "Repository source",
        ("Local folder", "GitHub repository", "ZIP archive"),
        horizontal=True,
        key="analysis_source_type",
    )
    repository: Path | None = None
    github_repository: str | None = None
    project_name: str | None = None
    uploaded_archive = None
    if source_type == "Local folder":
        local_path = st.text_input(
            "Local repository path",
            value=str(settings.BASE_DIR),
            key="local_repository_path",
        )
    elif source_type == "GitHub repository":
        github_repository = st.text_input(
            "GitHub repository (owner/repository)",
            placeholder="owner/repository",
            key="github_repository",
        ).strip()
        local_path = ""
    else:
        uploaded_archive = st.file_uploader(
            "Project ZIP archive",
            type=("zip",),
            key="repository_zip_upload",
        )
        local_path = ""

    ci_repository = st.text_input(
        "GitHub Actions repository (optional)",
        value=github_repository or "",
        placeholder="owner/repository",
        key="cicd_repository",
        disabled=source_type == "GitHub repository",
    ).strip()
    if source_type != "GitHub repository":
        github_repository = ci_repository or None

    log_file = st.text_input(
        "Build, deployment, or application log (optional)",
        value=str(settings.BASE_DIR / "logs" / "build_error.log"),
        key="analysis_log_path",
    ).strip()
    execute_generated_tests = st.checkbox(
        "Generate and run tests in the restricted Docker sandbox",
        value=False,
        disabled=not bool(settings.TEST_SANDBOX_IMAGE),
        key="execute_generated_tests",
    )
    if not settings.TEST_SANDBOX_IMAGE:
        st.caption(
            "Generated-test execution is disabled until TEST_SANDBOX_IMAGE points to "
            "a trusted local image containing Python and pytest."
        )
    if st.button("Run analysis", type="primary"):
        try:
            if source_type == "Local folder":
                repository = validate_local_repository(local_path)
                project_name = repository.name
            elif source_type == "GitHub repository":
                if not github_repository:
                    raise ValueError("Provide a GitHub owner/repository identifier")
                with st.spinner("Cloning with the authenticated GitHub CLI..."):
                    repository = clone_github_repository(
                        github_repository, imported_repository_root()
                    )
                project_name = github_repository.rsplit("/", 1)[-1]
            else:
                if uploaded_archive is None:
                    raise ValueError(
                        "Choose a ZIP archive before starting the analysis"
                    )
                repository = import_zip_bytes(
                    uploaded_archive.getvalue(), imported_repository_root()
                )
                children = list(repository.iterdir())
                if len(children) == 1 and children[0].is_dir():
                    repository = children[0]
                project_name = repository.name

            if repository is None:
                raise ValueError("No repository source was selected")

            progress_area = st.status("Running integrated analysis...", expanded=True)
            with progress_area:
                result = trigger_analysis(
                    repository,
                    log_file or None,
                    github_repository=github_repository,
                    project_name=project_name,
                    progress_callback=lambda node: st.write(f"Completed: {node}"),
                    execute_generated_tests=execute_generated_tests,
                )
            if result["status"] == "COMPLETED":
                st.success(
                    f"Analysis completed. Run ID: {result['run_id']}; "
                    f"stored findings: {len(result['findings'])}"
                )
            else:
                st.warning(
                    f"Analysis finished with unavailable or failed agents. "
                    f"Run ID: {result['run_id']}; findings: {len(result['findings'])}"
                )
                st.json(result.get("agent_status", {}))
            st.caption("Refresh results to display the newly persisted run.")
        except (
            httpx.HTTPError,
            ResponseError,
            OSError,
            ValueError,
            RuntimeError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            st.error(f"Analysis failed: {type(exc).__name__}: {exc}")
    if st.button("Refresh database results"):
        st.rerun()
