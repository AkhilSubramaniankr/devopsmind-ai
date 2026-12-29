"""DevOpsMind AI dashboard. Run: streamlit run src/devopsmind/ui/app.py"""

from __future__ import annotations

import json
import logging
import sqlite3
import zipfile
from io import BytesIO
import subprocess
import shutil
import sys
import time
import uuid
from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import Any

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
    build_architecture_graph,
)
from src.devopsmind.agents.knowledge_agent import DocumentationRAGAgent
from src.devopsmind.analysis_reporting import (
    AnalysisDataError,
    build_analysis_report,
    compare_analysis_runs,
    generate_json_report,
    generate_markdown_report,
    generate_findings_csv,
    generate_findings_json,
    generate_html_dashboard,
    generate_pdf_report,
    load_stored_analysis,
)
from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.auth import AuthenticationService, UserService
from src.devopsmind.storage.workspace import UserWorkspace
from src.devopsmind.analysis_history import get_latest_completed_run_id as get_history_latest_completed_run_id
from src.devopsmind.rag.ollama_health import OllamaHealthService
from src.devopsmind.ingestion.repository import (
    clone_github_repository,
    import_zip_bytes,
    imported_repository_root,
    list_github_branches,
    parse_github_repository,
    validate_local_repository,
    validate_repository_log,
)
from src.devopsmind.ui.components.severity import severity_badge, severity_card
from src.devopsmind.ui.components.theme import plotly_theme_config, theme_css
from src.devopsmind.ui.execution_monitor import (
    build_execution_stages,
    compiled_workflow_nodes,
    current_running_stage,
    mark_stage_completed,
    mark_stage_failed,
    mark_stage_started,
    progress_metrics,
)
from src.devopsmind.ui.findings_explorer import render_findings_explorer
from src.devopsmind.ui.login_health import (
    HealthCheck,
    LoginHealthSnapshot,
    get_login_health,
)
from src.devopsmind.ui.repository_uml import render_repository_uml

st.set_page_config(page_title="DevOpsMind AI", page_icon="🧠", layout="wide")

init_db(settings.DB_PATH)
auth = AuthenticationService(settings.DB_PATH)
st.session_state.setdefault("dm_auth_token", None)
st.session_state.setdefault("dm_active_user_id", None)
if st.session_state.pop("dm_clear_login_fields", False):
    st.session_state.pop("dm_login_user_id", None)
    st.session_state.pop("dm_login_password", None)
auth_token = st.session_state.get("dm_auth_token")
auth_user_id = auth.sessions.validate_session(auth_token)

if auth_user_id:
    auth_user = auth.users.get_user(auth_user_id)
else:
    auth_user = None


def reset_authenticated_user_state() -> None:
    """Clear dashboard state before rendering widgets for a different account."""
    st.session_state.pop("dm_selected_run", None)
    st.session_state.pop("dm_run_selector", None)
    st.session_state.pop("dm_refresh_requested", None)
    st.session_state.pop("dm_select_latest_after_analysis", None)
    st.session_state["primary_navigation"] = "Overview"
    for key in (
        "finding_run_filter",
        "finding_severity_filter",
        "finding_agent_filter",
        "finding_search",
        "finding_sort",
        "priority_recommendation_agent_filter",
        "history_search",
        "history_status_filter",
        "architecture_visualization_mode",
        "architecture_layout",
        "architecture_labels",
        "architecture_search",
        "architecture_category",
        "architecture_language",
        "architecture_indirect",
        "comparison_previous_run",
        "comparison_current_run",
        "integration_run",
        "markdown_report_download",
        "json_report_download",
        "rag_repository_id",
        "rag_question",
        "check_ollama_models",
        "retry_rag_indexing",
        "retrieve_documentation",
        "agent_center_run",
        "agent_center_selection",
        "analysis_source_type",
        "local_repository_path",
        "github_repository_url",
        "load_github_branches",
        "github_branch_choice",
        "github_branch_manual",
        "repository_zip_upload",
        "cicd_repository",
        "analysis_log_path",
        "allow_external_application_log",
        "execute_generated_tests",
        "findings_search",
        "findings_agents",
        "findings_severities",
        "findings_categories",
        "findings_sort",
        "findings_group_by",
        "findings_page",
        "findings_export_scope",
        "findings_clear_filters",
        "clear_finding_filters",
        "uml_include_test_generation",
        "uml_selected_component",
        "analyze_repository",
        "refresh_database_results",
        "github_branch_choices",
        "github_branch_repository",
        "github_branch_error",
    ):
        st.session_state.pop(key, None)
    for key in tuple(st.session_state):
        if key.startswith(
            (
                "uml_class_search_",
                "uml_class_package_",
                "uml_class_source_",
                "repository_uml_component_",
                "repository_uml_chart_",
                "architecture_selected_module_",
                "finding_",
                "active_",
                "role_",
                "rolebtn_",
                "reset_",
                "confirm_reset_",
                "resetbtn_",
                "complete_report_",
                "pdf_",
                "html_",
                "csv_",
                "findings_json_",
                "md_",
            )
        ):
            st.session_state.pop(key, None)


def logout_current_user() -> None:
    auth.logout(st.session_state.get("dm_auth_token"))
    st.session_state["dm_auth_token"] = None
    st.session_state["dm_active_user_id"] = None
    st.session_state.pop("dm_login_user_id", None)
    st.session_state.pop("dm_login_password", None)
    reset_authenticated_user_state()


def _render_login_health_terminal(snapshot: LoginHealthSnapshot) -> str:
    labels = (
        ("ollama", "Ollama connectivity"),
        ("chat_model", "Configured chat model"),
        ("embedding_model", "Configured embedding model"),
        ("sqlite", "SQLite database"),
        ("language_intelligence", "Language Intelligence Layer"),
        ("agents", "Engineering agent execution readiness"),
    )
    timestamp = (
        time.strftime("%H:%M:%S", time.localtime(snapshot.checked_at))
        if snapshot.checked_at is not None
        else "pending"
    )
    rows = []
    for key, label in labels:
        check: HealthCheck = snapshot.checks[key]
        status_class = check.status.casefold().replace(" ", "-")
        detail = (
            f'<span class="dm-health-detail">{escape(check.detail)}</span>'
            if check.status not in {"Available", "Checking"}
            else ""
        )
        rows.append(
            '<div class="dm-health-line">'
            f'<span class="dm-health-time">[{timestamp}]</span>'
            f'<span class="dm-health-name">{escape(label)}:</span>'
            f'<span class="dm-health-status dm-health-{escape(status_class)}">'
            f'{escape(check.status)}</span>'
            f"{detail}"
            "</div>"
        )
    update_message = (
        "Checks are running in the background; sign-in is available."
        if snapshot.checking
        else f"Last checked at {timestamp}."
    )
    return (
        '<div class="dm-health-terminal-output" role="status" aria-live="polite">'
        f'<div class="dm-health-lines">{"".join(rows)}</div>'
        f'<div class="dm-health-updated">{escape(update_message)}</div>'
        "</div>"
    )


if auth_user is not None:
    if st.session_state.get("dm_active_user_id") != auth_user["user_id"]:
        reset_authenticated_user_state()
        st.session_state["dm_active_user_id"] = auth_user["user_id"]
elif st.session_state.get("dm_active_user_id") is not None:
    reset_authenticated_user_state()
    st.session_state["dm_active_user_id"] = None

if auth_user is None:
    st.markdown(
        """
        <style>
        [data-testid="stAppViewContainer"], .stApp {
            background:
                radial-gradient(ellipse at 12% 8%, rgba(116, 63, 193, .18), transparent 38%),
                radial-gradient(ellipse at 92% 78%, rgba(217, 70, 239, .10), transparent 34%),
                #0B0914 !important;
        }
        [data-testid="stMainBlockContainer"] {
            max-width: 1480px;
            padding: clamp(1.25rem, 3vw, 2rem) clamp(1rem, 4vw, 3rem) 2rem;
        }
        .st-key-dm-login-brand-panel {
            position: relative;
            isolation: isolate;
            display: flex;
            flex-direction: column;
            overflow: hidden;
            padding: clamp(1.25rem, 3vw, 2rem) !important;
            border: 1px solid rgba(168, 130, 219, .22);
            border-radius: 24px;
            background:
                radial-gradient(circle at 82% 25%, rgba(151, 87, 240, .24), transparent 34%),
                linear-gradient(145deg, rgba(33, 23, 55, .98), rgba(15, 12, 27, .98) 66%);
            box-shadow: 0 28px 80px rgba(0, 0, 0, .34);
        }
        .st-key-dm-login-brand-panel::before {
            position: absolute;
            z-index: -1;
            top: 8%;
            right: -14%;
            width: 65%;
            height: 48%;
            border: 1px solid rgba(183, 142, 255, .16);
            border-radius: 50%;
            content: "";
            transform: rotate(-24deg);
            box-shadow: 0 0 0 28px rgba(183, 142, 255, .025),
                        0 0 0 58px rgba(183, 142, 255, .02);
        }
        .dm-login-brand-header {
            display: flex;
            align-items: center;
            gap: .85rem;
        }
        .dm-login-mark {
            display: grid;
            width: 3.2rem;
            height: 3.2rem;
            place-items: center;
            border: 1px solid rgba(221, 175, 255, .48);
            border-radius: 15px;
            background: linear-gradient(145deg, #6F43C0, #B63BD1 78%);
            box-shadow: 0 10px 32px rgba(161, 67, 210, .28);
            color: #fff;
            font-size: 1rem;
            font-weight: 850;
            letter-spacing: -.06em;
        }
        .dm-login-brand-name {
            color: #FAF7FF;
            font-size: 1rem;
            font-weight: 760;
            letter-spacing: .015em;
        }
        .dm-login-brand-tagline {
            display: block;
            margin-top: .18rem;
            color: #BBA9D4;
            font-size: .66rem;
            font-weight: 750;
            letter-spacing: .15em;
            text-transform: uppercase;
        }
        .dm-login-copy { max-width: 560px; margin: 2.1rem 0 1rem; }
        .dm-login-eyebrow {
            color: #D98BF5;
            font-size: .71rem;
            font-weight: 800;
            letter-spacing: .15em;
            text-transform: uppercase;
        }
        .dm-login-copy h1 {
            margin: .8rem 0 1rem;
            color: #FBF9FF;
            font-size: clamp(2.1rem, 4vw, 3.65rem);
            font-weight: 780;
            letter-spacing: -.055em;
            line-height: 1.06;
        }
        .dm-login-copy h1 span {
            color: #C78AF4;
            background: linear-gradient(95deg, #CBA1FF, #E77AE8);
            background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .dm-login-description {
            max-width: 490px;
            color: #C4B8D5;
            font-size: 1rem;
            line-height: 1.75;
        }
        .dm-login-footnote {
            margin-top: 1rem;
            color: #8E80A4;
            font-size: .64rem;
            font-weight: 750;
            letter-spacing: .16em;
        }
        .st-key-dm-login-terminal {
            padding: .75rem !important;
            border: 1px solid rgba(168, 130, 219, .20);
            border-radius: 13px;
            background: #0B0B12;
            box-shadow: 0 14px 36px rgba(0, 0, 0, .24);
        }
        .dm-health-terminal {
            color: #DDD6E8;
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
            font-size: .73rem;
        }
        .dm-health-terminal-head {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: .42rem;
            color: #BBAACF;
            font-size: .68rem;
        }
        .dm-health-window-dot { width: .48rem; height: .48rem; border-radius: 50%; }
        .dm-health-prompt { margin-left: .35rem; color: #D7B5F8; }
        .dm-health-prompt-code { color: #D7B5F8; }
        .dm-health-terminal-output {
            overflow: hidden;
            border: 1px solid rgba(139, 112, 174, .24);
            border-radius: 10px;
            background: #08080E;
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
        }
        .dm-health-lines { display: grid; gap: .4rem; padding: .78rem; }
        .dm-health-line { display: flex; flex-wrap: wrap; gap: .2rem .55rem; line-height: 1.45; }
        .dm-health-time { color: #7E748E; }
        .dm-health-name { color: #BFA6DA; }
        .dm-health-status { font-weight: 750; }
        .dm-health-status, .dm-health-detail { transition: color .2s ease; }
        .dm-health-detail { color: #A59AAF; }
        .dm-health-available { color: #67D7A0; }
        .dm-health-unavailable { color: #FF8293; }
        .dm-health-degraded, .dm-health-model-missing, .dm-health-check-failed { color: #F2BB72; }
        .dm-health-not-configured { color: #A89BB7; }
        .dm-health-checking { color: #B99AF3; }
        .dm-health-updated { padding: 0 .82rem .72rem; color: #766D83; font-size: .64rem; }
        .st-key-dm-login-terminal [data-testid="stButton"] button {
            min-height: 2rem;
            border: 1px solid rgba(172, 139, 211, .28);
            border-radius: 8px;
            background: rgba(104, 67, 151, .18);
            color: #E4D5F4;
            font-size: .75rem;
        }
        .st-key-dm-login-terminal [data-testid="stButton"] button:hover {
            border-color: rgba(215, 181, 248, .58);
            background: rgba(137, 82, 192, .3);
        }
        .st-key-dm-login-card [data-testid="stVerticalBlockBorderWrapper"] {
            border: 1px solid rgba(168, 130, 219, .22);
            border-radius: 22px;
            background: linear-gradient(150deg, rgba(30, 24, 45, .97), rgba(17, 14, 27, .99));
            box-shadow: 0 24px 70px rgba(0, 0, 0, .32);
        }
        .st-key-dm-login-card [data-testid="stMarkdownContainer"] h2 {
            margin: .25rem 0 .45rem;
            color: #FAF7FF;
            font-size: 1.85rem;
            letter-spacing: -.04em;
        }
        .st-key-dm-login-card [data-testid="stMarkdownContainer"] p {
            color: #BBAFCB;
            line-height: 1.6;
        }
        .st-key-dm-login-card [data-testid="stTextInput"] label,
        .st-key-dm-login-card [data-testid="stCheckbox"] label,
        .st-key-dm-login-card [data-testid="stToggle"] label {
            color: #E6DFF0 !important;
            font-weight: 620;
        }
        .st-key-dm-login-card [data-baseweb="input"] {
            border: 1px solid rgba(174, 148, 207, .27);
            border-radius: 11px;
            background: #171322 !important;
            transition: border-color .16s ease, box-shadow .16s ease;
        }
        .st-key-dm-login-card [data-baseweb="input"]:focus-within {
            border-color: #C77AF0;
            box-shadow: 0 0 0 3px rgba(199, 122, 240, .16);
        }
        .st-key-dm-login-card [data-testid="stFormSubmitButton"] button {
            min-height: 3rem;
            border: 1px solid rgba(236, 166, 255, .55);
            border-radius: 11px;
            background: linear-gradient(105deg, #713FC3, #A743C7 65%, #C44BAF);
            box-shadow: 0 10px 28px rgba(155, 62, 187, .22);
            color: #fff;
            font-weight: 760;
            transition: filter .16s ease, transform .16s ease, box-shadow .16s ease;
        }
        .st-key-dm-login-card [data-testid="stFormSubmitButton"] button:hover:not(:disabled) {
            filter: brightness(1.12);
            transform: translateY(-1px);
            box-shadow: 0 14px 32px rgba(155, 62, 187, .32);
        }
        .st-key-dm-login-card [data-testid="stFormSubmitButton"] button:focus-visible {
            outline: 3px solid #E5B1FF;
            outline-offset: 3px;
        }
        @media (max-width: 760px) {
            .dm-login-copy { margin-top: 2.2rem; }
        }
        @media (max-width: 640px) {
            [data-testid="stMainBlockContainer"] { padding: 1rem .75rem 1.5rem; }
            .st-key-dm-login-brand-panel {
                padding: 1.15rem !important;
                border-radius: 18px;
            }
            .st-key-dm-login-brand-panel::before {
                top: -12%;
                right: -24%;
            }
            .dm-login-copy { margin: 1.6rem 0 .6rem; }
            .dm-login-copy h1 { font-size: 2rem; }
            .dm-login-description { font-size: .9rem; }
            .dm-health-terminal { font-size: .66rem; }
            .dm-health-lines { gap: .3rem; padding: .62rem; }
            .dm-health-detail { flex-basis: 100%; padding-left: 1.5rem; }
        }
        @media (prefers-reduced-motion: reduce) {
            *, *::before, *::after { scroll-behavior: auto !important; transition-duration: .01ms !important; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    brand_column, login_column = st.columns([1.16, 0.84], gap="large", vertical_alignment="center")
    with brand_column, st.container(
        border=True, key="dm-login-brand-panel"
    ):
        st.markdown(
            """
            <section aria-label="DevOpsMind AI engineering intelligence">
              <div class="dm-login-brand-header">
                <div class="dm-login-mark" aria-hidden="true">DM</div>
                <div>
                  <div class="dm-login-brand-name">DevOpsMind AI</div>
                  <span class="dm-login-brand-tagline">Engineering Intelligence</span>
                </div>
              </div>
              <div class="dm-login-copy">
                <div class="dm-login-eyebrow">ENGINEERING INTELLIGENCE PLATFORM</div>
                <h1>Build with clarity.<br><span>Ship with confidence.</span></h1>
                <div class="dm-login-description">AI-powered engineering intelligence for code quality, security, architecture, CI/CD and operational insights.</div>
              </div>
            </section>
            """,
            unsafe_allow_html=True,
        )
        @st.fragment(run_every="2s")
        def render_login_health_panel() -> None:
            snapshot = get_login_health(
                settings.DB_PATH,
                settings.OLLAMA_BASE_URL,
                settings.OLLAMA_MODEL,
                settings.OLLAMA_EMBEDDING_MODEL,
                cache_ttl_seconds=settings.LOGIN_HEALTH_CACHE_TTL_SECONDS,
                timeout_seconds=settings.LOGIN_HEALTH_TIMEOUT_SECONDS,
            )
            with st.container(border=True, key="dm-login-terminal"):
                command_column, refresh_column = st.columns(
                    [0.78, 0.22], vertical_alignment="center"
                )
                with command_column:
                    st.markdown(
                        """
                        <div class="dm-health-terminal-head">
                          <span class="dm-health-window-dot" style="background:#FF6A72"></span>
                          <span class="dm-health-window-dot" style="background:#F4C15D"></span>
                          <span class="dm-health-window-dot" style="background:#62CC91"></span>
                          <span class="dm-health-prompt">devopsmind@local:~$</span>
                          <code class="dm-health-prompt-code">system health --check</code>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                with refresh_column:
                    refresh_clicked = st.button(
                        "Refresh checks",
                        key="dm_login_health_refresh",
                        help="Refresh service status without affecting sign-in.",
                        width="stretch",
                    )
                if refresh_clicked:
                    snapshot = get_login_health(
                        settings.DB_PATH,
                        settings.OLLAMA_BASE_URL,
                        settings.OLLAMA_MODEL,
                        settings.OLLAMA_EMBEDDING_MODEL,
                        cache_ttl_seconds=settings.LOGIN_HEALTH_CACHE_TTL_SECONDS,
                        timeout_seconds=settings.LOGIN_HEALTH_TIMEOUT_SECONDS,
                        refresh=True,
                    )
                with st.expander("System Diagnostics", expanded=False):
                    st.markdown(
                        _render_login_health_terminal(snapshot),
                        unsafe_allow_html=True,
                    )

        render_login_health_panel()
        st.markdown(
            '<div class="dm-login-footnote">LOCAL-FIRST &nbsp;·&nbsp; '
            "PRIVATE BY DESIGN</div>",
            unsafe_allow_html=True,
        )
    with login_column, st.container(border=True, key="dm-login-card"):
        user_count = len(auth.users.list_users())
        if user_count == 0:
            st.markdown("## Create your administrator")
            st.write("Set up the first administrator for this local workspace.")
            login_id = st.text_input("Admin User ID", key="dm_first_admin_user_id")
            password = st.text_input(
                "Password",
                type="password",
                key="dm_first_admin_password",
                autocomplete="new-password",
            )
            confirm = st.text_input(
                "Confirm password",
                type="password",
                key="dm_first_admin_confirm",
                autocomplete="new-password",
            )
            st.caption("Choose any non-empty password; there is no length limit.")
            if st.button(
                "Create administrator",
                key="dm_first_admin_submit",
                type="primary",
                width="stretch",
            ):
                if not login_id.strip() or not password:
                    st.error("Enter an Admin User ID and password.")
                elif password != confirm:
                    st.error("Passwords do not match.")
                else:
                    try:
                        with st.spinner("Creating your administrator account..."):
                            auth.users.bootstrap_admin(login_id, password)
                        st.success("Administrator created. Sign in to continue.")
                    except ValueError as exc:
                        st.error(str(exc))
                    except sqlite3.Error:
                        logging.getLogger(__name__).exception(
                            "Administrator bootstrap database operation failed"
                        )
                        st.error(
                            "Account setup is temporarily unavailable. Please try again."
                        )
        else:
            st.markdown("## Sign In to Command Center")
            st.write(
                "Enter your credentials to access your engineering intelligence workspace."
            )
            with st.form("dm_local_login", clear_on_submit=False):
                login_id = st.text_input(
                    "User ID",
                    key="dm_login_user_id",
                    autocomplete="username",
                )
                password = st.text_input(
                    "Password",
                    type="password",
                    key="dm_login_password",
                    autocomplete="current-password",
                )
                submit_clicked = st.form_submit_button(
                    "Launch Command Center →",
                    key="dm_login_submit",
                    type="primary",
                    width="stretch",
                )
            if submit_clicked:
                if not login_id.strip() or not password:
                    st.error("Enter your User ID and password.")
                else:
                    try:
                        with st.spinner("Verifying your credentials..."):
                            token, _ = auth.authenticate(login_id, password)
                    except sqlite3.Error:
                        logging.getLogger(__name__).exception(
                            "Authentication database operation failed"
                        )
                        st.error("Sign-in is temporarily unavailable. Please try again.")
                    else:
                        if token:
                            st.session_state["dm_auth_token"] = token
                            st.session_state["dm_clear_login_fields"] = True
                            st.rerun()
                        else:
                            st.error(
                                "Sign-in failed. Check your User ID and password. "
                                "If your account is inactive, contact an administrator."
                            )
    st.stop()

auth_user_id = auth_user["user_id"]
auth_role = auth_user["role"]

SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
AGENT_CATALOG = (
    ("code_review", "Code review", "Ruff findings and actionable source feedback."),
    ("security", "Security", "Bandit and local secret-pattern findings."),
    ("architecture", "Architecture", "Python dependency graph, cycles, and module metrics."),
    ("test_generation", "Test generation", "Optional test generation and sandbox results."),
    ("cicd", "CI/CD monitoring", "GitHub Actions runs, jobs, and failed logs."),
    ("log_analysis", "Log analysis", "Findings from local or failed workflow logs."),
    ("documentation_rag", "Documentation RAG", "Local documentation indexing and retrieval."),
    ("issue_diagnosis", "Issue diagnosis", "Evidence-based finding correlations."),
    ("report_generation", "Report generation", "Consolidated report based on this run's results."),
)
EXECUTION_STATUSES = (
    "COMPLETED",
    "RUNNING",
    "FAILED",
    "NO DATA",
    "NOT CONFIGURED",
    "SKIPPED",
)


def normalize_execution_status(status: Any) -> str:
    value = str(status or "").strip().replace("_", " ").upper()
    return {
        "SUCCESS": "COMPLETED",
        "ERROR": "FAILED",
        "PARTIAL": "FAILED",
        "NO RUNS": "NO DATA",
        "NO DOCUMENTS": "NO DATA",
        "NOT RECORDED": "NOT CONFIGURED",
    }.get(value, value if value in EXECUTION_STATUSES else "NOT RECORDED")


def execution_status_message(status: str) -> str:
    return {
        "COMPLETED": "Component completed successfully.",
        "RUNNING": "Component is still running.",
        "FAILED": "Inspect the error details and verify required services or permissions.",
        "NO DATA": "The component ran, but no applicable data was available.",
        "NOT CONFIGURED": "Configure this integration or add its required repository files.",
        "SKIPPED": "This component was intentionally skipped for this analysis.",
    }.get(status, "No execution status was recorded for this component.")


def render_repository_intelligence(intelligence: dict[str, Any]) -> None:
    """Render language planning separately from the engineering-agent catalog."""
    st.markdown("#### Detected languages")
    language_rows = intelligence.get("detected_languages", [])
    if language_rows:
        st.dataframe(
            pd.DataFrame(language_rows),
            width="stretch",
            hide_index=True,
            alt="Detected languages, source file counts, confidence, and evidence",
        )
    else:
        st.info("No supported source languages were detected.")

    st.markdown("#### Project context")
    st.write(
        {
            "Project types": intelligence.get("project_types", []),
            "Frameworks": intelligence.get("framework_details")
            or intelligence.get("detected_frameworks", []),
            "Build systems": intelligence.get("detected_build_systems", {}),
            "Package managers": intelligence.get("package_managers", {}),
            "Test frameworks": intelligence.get("test_frameworks", {}),
        }
    )
    parser_rows = [
        parser
        for entries in intelligence.get("parser_selection", {}).values()
        for parser in entries
    ]
    if parser_rows:
        st.markdown("#### Selected parsers")
        st.dataframe(
            pd.DataFrame(parser_rows),
            width="stretch",
            hide_index=True,
            alt="Parser selection and capability per source file",
        )
    tool_rows = [
        {"language": language, "tool": tool, "available": available}
        for language, toolset in intelligence.get("tool_availability", {}).items()
        for tool, available in toolset.items()
    ]
    if tool_rows:
        st.markdown("#### External tools")
        st.caption("Tools marked unavailable are not installed or not discoverable.")
        st.dataframe(
            pd.DataFrame(tool_rows),
            width="stretch",
            hide_index=True,
            alt="External analysis tools available for detected languages",
        )
    missing_tools = intelligence.get("missing_tools", {})
    if missing_tools:
        st.write({"Missing tools": missing_tools})

    capability_rows = [
        {"language": language, "capability": capability, **details}
        for language, capability_set in intelligence.get("capability_matrix", {}).items()
        for capability, details in capability_set.items()
    ]
    if capability_rows:
        st.markdown("#### Analysis capabilities")
        st.dataframe(
            pd.DataFrame(capability_rows),
            width="stretch",
            hide_index=True,
            alt="Capability status and limitations for each detected language",
        )
    execution_plan = intelligence.get("execution_plan", [])
    if execution_plan:
        with st.expander("Planned agent execution", expanded=False):
            st.json(execution_plan)
    diagnostics = intelligence.get("diagnostics", [])
    if diagnostics:
        st.warning(
            f"{len(diagnostics)} language-planning diagnostic(s) were recorded."
        )
        st.json(diagnostics)
    if intelligence.get("status") == "FAILED":
        st.error("Repository intelligence planning failed for this analysis run.")

st.session_state["dm_theme"] = "Dark"
st.session_state.setdefault("primary_navigation", "Overview")
st.session_state.setdefault("dm_selected_run", None)
st.markdown(theme_css("Dark"), unsafe_allow_html=True)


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


def health_gauge(value: float, theme: str = "Dark") -> go.Figure:
    fig = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=float(value),
            number={"suffix": "/100"},
            gauge={"axis": {"range": [0, 100]}, "bar": {"color": "#3878c6"}},
            title={"text": "Recorded health score"},
        )
    )
    plot_theme = plotly_theme_config(theme)
    fig.update_layout(
        template=plot_theme["template"],
        height=260,
        margin={"l": 25, "r": 25, "t": 65, "b": 15},
        paper_bgcolor=plot_theme["paper_bgcolor"],
        plot_bgcolor=plot_theme["plot_bgcolor"],
        font={"color": plot_theme["font_color"]},
    )
    return fig


def load_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    runs = query(
        "SELECT run_id, project_name, timestamp, health_score, status FROM analysis_runs WHERE user_id = ? ORDER BY timestamp DESC",
        (auth_user_id,),
    )
    finding_columns = query("PRAGMA table_info(agent_findings)")
    details_column = (
        ", details_json"
        if not finding_columns.empty
        and "details_json" in finding_columns["name"].astype(str).tolist()
        else ""
    )
    findings = query(
        """SELECT finding_id, run_id, agent_name, severity, file_path,
                  line_number, title, description, recommended_fix, timestamp"""
        + details_column
        + " FROM agent_findings WHERE user_id = ? ORDER BY timestamp DESC",
        (auth_user_id,),
    )
    return runs, findings


def load_database_runs(db_path: str | Path, user_id: str) -> pd.DataFrame:
    """Read the authenticated user's complete analysis history in a fresh database read."""
    db = Path(db_path)
    if not db.is_file():
        return pd.DataFrame()
    try:
        with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5) as conn:
            return pd.read_sql_query(
                """SELECT run_id, project_name, timestamp, health_score, status
                   FROM analysis_runs WHERE user_id = ?
                   ORDER BY timestamp DESC, run_id DESC""",
                conn,
                params=(user_id,),
            )
    except (sqlite3.Error, pd.errors.DatabaseError):
        return pd.DataFrame()


def get_latest_completed_run_id(db_path: str | Path, user_id: str) -> str | None:
    """Return the newest completed run using persisted timestamp and run_id tie-breaker."""
    db = Path(db_path)
    if not db.is_file():
        return None
    try:
        with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5) as conn:
            row = conn.execute(
                """SELECT run_id
                   FROM analysis_runs
                   WHERE user_id = ? AND UPPER(TRIM(status)) = 'COMPLETED'
                   ORDER BY timestamp DESC, run_id DESC
                   LIMIT 1""",
                (user_id,),
            ).fetchone()
        return str(row[0]) if row else None
    except sqlite3.Error:
        return None


def refresh_database_selection(db_path: str | Path, user_id: str) -> None:
    """Explicit Refresh Database callback: invalidate the local view and select the latest completed run."""
    latest_completed = get_latest_completed_run_id(db_path, user_id)
    st.session_state["dm_selected_run"] = latest_completed
    st.session_state.pop("dm_run_selector", None)
    st.session_state["dm_refresh_requested"] = True


def load_architecture_snapshots() -> dict[str, dict]:
    tables = query(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'architecture_snapshots'"
    )
    if tables.empty:
        return {}
    rows = query(
        """SELECT run_id, graph_json, metrics_json
           FROM architecture_snapshots WHERE user_id = ? ORDER BY timestamp DESC""",
        (auth_user_id,),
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


def architecture_figure(
    snapshot: dict,
    layout: str = "Force-directed",
    selected_module: str | None = None,
    show_labels: bool = True,
    theme: str = "Dark",
    indirect_depth: bool = False,
) -> go.Figure | None:
    graph_data = snapshot.get("graph", snapshot)
    graph = nx.DiGraph()
    modules = graph_data.get("modules", [])
    for module in modules:
        if isinstance(module, dict) and isinstance(module.get("module"), str):
            graph.add_node(module["module"], **module)
    internal_names = set(graph.nodes)
    for module in modules:
        if not isinstance(module, dict):
            continue
        source = module.get("module")
        if not isinstance(source, str):
            continue
        for imported in module.get("imports", []):
            if not isinstance(imported, str) or not imported:
                continue
            if imported.startswith("."):
                continue
            root_import = imported.split(".", 1)[0]
            if root_import in sys.stdlib_module_names:
                continue
            resolved = any(
                candidate == imported
                or candidate.endswith("." + imported)
                or candidate.rsplit(".", 1)[-1].casefold() == root_import.casefold()
                for candidate in internal_names
            )
            if resolved:
                continue
            external_id = f"external:{root_import}"
            if external_id not in graph:
                graph.add_node(external_id, module=external_id, name=root_import, external=True, language="External library", file_path="External dependency")
            graph.add_edge(source, external_id, type="IMPORTS_EXTERNAL")
    for edge in graph_data.get("edges", []):
        if (
            isinstance(edge, dict)
            and edge.get("source") in graph
            and edge.get("target") in graph
        ):
            graph.add_edge(edge["source"], edge["target"])
    if graph.number_of_nodes() == 0:
        return None

    if layout == "Hierarchical":
        positions = {}
        roots = [node for node in graph if graph.in_degree(node) == 0]
        if roots:
            ordered = list(nx.lexicographical_topological_sort(graph))
        else:
            ordered = list(graph.nodes)
        levels: dict[str, int] = {}
        for node in ordered:
            predecessors = list(graph.predecessors(node))
            levels[node] = max((levels[parent] + 1 for parent in predecessors), default=0)
        grouped: dict[int, list[str]] = {}
        for node, level in levels.items():
            grouped.setdefault(level, []).append(node)
        for level, nodes in grouped.items():
            for index, node in enumerate(nodes):
                positions[node] = (
                    index - (len(nodes) - 1) / 2,
                    -level,
                )
    elif layout == "Radial":
        positions = nx.shell_layout(graph, nlist=[list(graph.nodes())])
    else:
        positions = nx.spring_layout(graph, k=0.72, iterations=80, seed=17)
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
    related = set()
    if selected_module:
        related.add(selected_module)
        related.update(graph.successors(selected_module))
        related.update(graph.predecessors(selected_module))
        if indirect_depth:
            try:
                descendants = nx.descendants(graph, selected_module)
                ancestors = nx.ancestors(graph, selected_module)
                related.update(descendants)
                related.update(ancestors)
            except (nx.NetworkXError, KeyError):
                pass
    colors = []
    sizes = []
    for node in node_names:
        if str(graph.nodes[node].get("external")) == "True" or node.startswith("external:"):
            colors.append("rgba(148,163,184,.75)")
            sizes.append(18)
            continue
        file_path = str(graph.nodes[node].get("file_path") or "").replace("\\", "/")
        is_test_module = file_path.startswith("tests/") or "/tests/" in file_path
        if selected_module:
            if node == selected_module:
                colors.append("#53D6C8")
                sizes.append(34)
            elif node in related:
                colors.append(
                    "#4ADE80"
                    if is_test_module
                    else "#F0A35E"
                    if node in connected
                    else "#66A8FF"
                )
                sizes.append(24)
            else:
                colors.append("rgba(100,116,139,.25)")
                sizes.append(14)
        else:
            colors.append(
                "#4ADE80"
                if is_test_module
                else "#F0A35E"
                if node in connected
                else "#66A8FF"
            )
            sizes.append(18 + min(graph.degree(node) * 3, 24))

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
            text=node_names if show_labels else [""] * len(node_names),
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
    plot_theme = plotly_theme_config(theme)
    figure.update_layout(
        template=plot_theme["template"],
        height=650,
        paper_bgcolor=plot_theme["paper_bgcolor"],
        plot_bgcolor=plot_theme["plot_bgcolor"],
        font={"color": plot_theme["font_color"]},
        margin={"l": 10, "r": 10, "t": 20, "b": 10},
        annotations=arrows,
        xaxis={"visible": False},
        yaxis={"visible": False},
        dragmode="pan",
    )
    return figure


def diagnosis_figure(diagnosis: dict, theme: str = "Dark") -> go.Figure | None:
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
    plot_theme = plotly_theme_config(theme)
    figure.update_layout(
        template=plot_theme["template"],
        height=400,
        paper_bgcolor=plot_theme["paper_bgcolor"],
        plot_bgcolor=plot_theme["plot_bgcolor"],
        font={"color": plot_theme["font_color"]},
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
    repository_url: str | None = None,
    repository_branch: str | None = None,
    progress_callback: Callable[[str, dict[str, Any]], None] | None = None,
    execute_generated_tests: bool = False,
    allow_external_log: bool = False,
    user_id: str | None = None,
    repository_id: str | None = None,
) -> dict:
    """Invoke the real graph, with untrusted test execution disabled."""
    from src.devopsmind.orchestration.graph import build_devops_graph

    repo = validate_local_repository(repo_path)
    log_value = str(log_path).strip() if log_path is not None else ""
    log = None
    log_source_scope = "repository"
    if log_value:
        log, log_source_scope = validate_repository_log(
            log_value,
            repo,
            allow_external=allow_external_log,
        )

    initial_state = {
        "run_id": str(uuid.uuid4()),
        "user_id": user_id,
        "repository_id": repository_id,
        "target_path": str(repo),
        "log_path": str(log) if log is not None else "",
        "findings": [],
        "graph_metadata": {},
        "status": "RUNNING",
        "github_repository": github_repository,
        "project_name": project_name or repo.name,
        "repository_url": repository_url,
        "repository_branch": repository_branch,
        "log_source_scope": log_source_scope,
        "analysis_timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    graph = build_devops_graph(skip_test_execution=not execute_generated_tests)
    stage_order = compiled_workflow_nodes(graph)
    state = dict(initial_state)
    updates = graph.stream(initial_state, stream_mode="updates")
    if progress_callback is not None:
        progress_callback(
            "__workflow__",
            {
                "_execution_event": "workflow_started",
                "workflow_nodes": stage_order,
            },
        )
    for node_name in stage_order:
        if progress_callback is not None:
            started_state = dict(state)
            started_state["_execution_event"] = "started"
            progress_callback(node_name, started_state)
        try:
            update = next(updates)
        except StopIteration:
            break
        except Exception as exc:
            if progress_callback is not None:
                failed_state = dict(state)
                failed_state["_execution_event"] = "failed"
                failed_state["_execution_error"] = str(exc)
                progress_callback(node_name, failed_state)
            raise
        for emitted_node, node_state in update.items():
            state.update(node_state)
            if progress_callback is not None:
                if emitted_node != node_name:
                    started_state = dict(state)
                    started_state["_execution_event"] = "started"
                    progress_callback(emitted_node, started_state)
                completed_state = dict(state)
                completed_state["_execution_event"] = "completed"
                progress_callback(emitted_node, completed_state)
    return state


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
latest_integrations: dict = {}
latest_stored: dict = {}
if latest is not None:
    try:
        latest_stored = load_stored_analysis(settings.DB_PATH, str(latest["run_id"]), user_id=auth_user_id)
        latest_integrations = (
            latest_stored.get("artifacts", {})
            .get("integrations", {})
            .get("content", {})
        )
    except AnalysisDataError as exc:
        st.warning(f"Some latest-run details could not be loaded: {exc}")

st.markdown(
    '<div class="dm-eyebrow">Repository intelligence platform</div>'
    '<div class="dm-title">DevOpsMind AI</div>'
    '<div class="dm-subtitle">Local-first engineering insights across code, security, architecture, CI/CD, and operational signals.</div>',
    unsafe_allow_html=True,
)

navigation_groups = (
    (
        "Workspace",
        (
            ("Overview", "material/dashboard"),
            ("New Analysis", "material/add_circle"),
            ("Analysis History", "material/history"),
        ),
    ),
    (
        "Analysis & Insights",
        (
            ("Findings Explorer", "material/troubleshoot"),
            ("Architecture Explorer", "material/account_tree"),
        ),
    ),
    (
        "Reporting",
        (("Reports & Comparisons", "material/description"),),
    ),
    (
        "Platform Management",
        (
            ("Integrations & Diagnostics", "material/settings_ethernet"),
            ("Agent Center", "material/smart_toy"),
            ("Profile & Password", "material/account_circle"),
            *((("Account Administration", "material/admin_panel_settings"),) if auth_role == "admin" else ()),
        ),
    ),
)


def select_navigation(destination: str) -> None:
    st.session_state["primary_navigation"] = destination


run_options = runs["run_id"].astype(str).tolist() if not runs.empty else []
if st.session_state.pop("dm_select_latest_after_analysis", False):
    latest_after_analysis = get_latest_completed_run_id(settings.DB_PATH, auth_user_id)
    st.session_state["dm_selected_run"] = (
        latest_after_analysis if latest_after_analysis in run_options else None
    )
refresh_requested = st.session_state.pop("dm_refresh_requested", False)
if refresh_requested:
    latest_after_refresh = get_latest_completed_run_id(settings.DB_PATH, auth_user_id)
    st.session_state["dm_selected_run"] = (
        latest_after_refresh if latest_after_refresh in run_options else None
    )
selected_run = st.session_state.get("dm_selected_run")
if selected_run not in run_options:
    completed_run = get_latest_completed_run_id(settings.DB_PATH, auth_user_id)
    if refresh_requested:
        selected_run = completed_run if completed_run in run_options else None
    else:
        selected_run = completed_run if completed_run in run_options else (run_options[0] if run_options else None)
    st.session_state["dm_selected_run"] = selected_run
if not run_options:
    st.session_state.pop("dm_run_selector", None)

with st.sidebar:
    st.markdown(
        '<div class="dm-sidebar-brand"><span class="dm-sidebar-mark">DM</span>'
        '<span><strong>DevOpsMind AI</strong><small>ENGINEERING INTELLIGENCE</small></span></div>',
        unsafe_allow_html=True,
    )
    st.markdown('<div class="dm-sidebar-context-label">PROJECT CONTEXT</div>', unsafe_allow_html=True)
    if run_options and selected_run is not None:
        selected_run = st.selectbox(
            "Selected project and run",
            run_options,
            index=run_options.index(selected_run),
            format_func=lambda run_id: (
                f"{runs.loc[runs['run_id'].astype(str) == run_id, 'project_name'].iloc[0]} · {run_id}"
            ),
            key="dm_run_selector",
            label_visibility="collapsed",
        )
        st.session_state["dm_selected_run"] = selected_run
    elif run_options:
        st.caption("No successfully completed analysis is available")
    else:
        st.caption("No analysis runs yet")
    st.markdown('<div class="dm-sidebar-divider"></div>', unsafe_allow_html=True)
    for group_name, destinations in navigation_groups:
        st.markdown(
            f'<div class="dm-nav-group-label">{escape(group_name)}</div>',
            unsafe_allow_html=True,
        )
        for destination, icon in destinations:
            label = destination
            if destination == "Findings Explorer" and not findings.empty:
                label += f" · {len(findings)}"
            elif destination == "Analysis History" and not runs.empty:
                label += f" · {len(runs)}"
            elif destination == "Agent Center":
                label += f" · {len(AGENT_CATALOG)}"
            is_selected = st.session_state["primary_navigation"] == destination
            is_primary_action = destination == "New Analysis"
            st.button(
                label,
                key=f"navigate_{destination.lower().replace(' ', '_').replace('&', 'and')}",
                icon=f":{icon}:",
                type="primary" if is_selected or is_primary_action else "secondary",
                width="stretch",
                on_click=select_navigation,
                args=(destination,),
            )
    st.markdown('<div class="dm-sidebar-divider"></div>', unsafe_allow_html=True)
    st.caption(f"Signed in as {auth_user['login_id']} ({auth_role})")
    st.button(
        "Log out",
        key="dm_logout",
        width="stretch",
        on_click=logout_current_user,
    )
    selected_page = st.session_state["primary_navigation"]

if selected_page == "Profile & Password":
    st.subheader("Profile")
    st.write({"User ID": auth_user["login_id"], "Role": auth_role, "Status": "Active"})
    st.subheader("Change password")
    with st.form("change_password"):
        current = st.text_input("Current password", type="password")
        new = st.text_input("New password", type="password")
        confirm = st.text_input("Confirm new password", type="password")
        st.caption("Choose any non-empty password; there is no length limit.")
        submitted = st.form_submit_button("Change password")
    if submitted:
        if new != confirm:
            st.error("Passwords do not match")
        else:
            try:
                auth.users.change_password(auth_user_id, current, new, actor_user_id=auth_user_id)
                auth.sessions.revoke_user_sessions(auth_user_id)
                st.session_state["dm_auth_token"] = None
                st.success("Password changed. Sign in again.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))

elif selected_page == "Account Administration" and auth_role == "admin":
    st.subheader("Account Administration")
    with st.expander("Create user", expanded=True):
        with st.form("create_local_user"):
            login_id = st.text_input("User ID")
            password = st.text_input("Password", type="password")
            confirm = st.text_input("Confirm password", type="password")
            role = st.selectbox("Role", ("user", "admin"))
            st.caption("Choose any non-empty password; there is no length limit.")
            submitted = st.form_submit_button("Create account")
        if submitted:
            if password != confirm:
                st.error("Passwords do not match")
            else:
                try:
                    auth.users.create_user(login_id, password, role=role, active=True, actor_user_id=auth_user_id)
                    st.success("Account created")
                except ValueError as exc:
                    st.error(str(exc))

    users = auth.users.list_users()
    if users:
        st.dataframe(pd.DataFrame(users), width="stretch", hide_index=True)
        for account in users:
            with st.container(border=True):
                st.write(f"{account['login_id']} · {account['role']} · {'Active' if account['is_active'] else 'Inactive'}")
                col1, col2, col3 = st.columns(3)
                with col1:
                    if st.button("Deactivate" if account["is_active"] else "Activate", key=f"active_{account['user_id']}"):
                        auth.users.set_active(account["user_id"], not bool(account["is_active"]), actor_user_id=auth_user_id)
                        if account["is_active"]:
                            auth.sessions.revoke_user_sessions(account["user_id"])
                        st.rerun()
                with col2:
                    new_role = st.selectbox("Role", ("user", "admin"), index=(0 if account["role"] == "user" else 1), key=f"role_{account['user_id']}")
                    if st.button("Update role", key=f"rolebtn_{account['user_id']}"):
                        auth.users.set_role(account["user_id"], new_role, actor_user_id=auth_user_id)
                        st.rerun()
                with col3:
                    reset = st.text_input("New password", type="password", key=f"reset_{account['user_id']}")
                    confirm_reset = st.text_input(
                        "Confirm new password",
                        type="password",
                        key=f"confirm_reset_{account['user_id']}",
                    )
                    st.caption("Any non-empty length is allowed.")
                    if st.button("Reset password", key=f"resetbtn_{account['user_id']}"):
                        if reset != confirm_reset:
                            st.error("Passwords do not match")
                        else:
                            try:
                                auth.users.reset_password(account["user_id"], reset, actor_user_id=auth_user_id)
                                auth.sessions.revoke_user_sessions(account["user_id"])
                                st.success("Password reset")
                            except ValueError as exc:
                                st.error(str(exc))

elif selected_page == "Overview":
    if latest is None or selected_run is None:
        if runs.empty:
            st.info("No analysis runs recorded yet. Start with a GitHub repository, local folder, or ZIP archive in New Analysis.")
        else:
            st.info("No successfully completed analysis is available. Failed or incomplete runs are not selected for Overview.")
    else:
        selected_overview_run = str(selected_run)
        latest = runs[runs["run_id"].astype(str) == selected_overview_run].iloc[0]
        try:
            latest_stored = load_stored_analysis(settings.DB_PATH, str(selected_overview_run), user_id=auth_user_id)
            latest_findings = pd.DataFrame(latest_stored["findings"])
            latest_integrations = latest_stored.get("artifacts", {}).get("integrations", {}).get("content", {})
        except AnalysisDataError as exc:
            latest_findings = pd.DataFrame()
            latest_integrations = {}
            st.warning(f"Could not load the selected run: {exc}")
        repository_info = latest_integrations.get("repository", {})
        repo_col, branch_col, status_col, run_col = st.columns(4)
        with repo_col.container(border=True):
            st.caption("Selected project")
            st.write(str(latest["project_name"]))
        with branch_col.container(border=True):
            st.caption("Analyzed branch")
            st.write(repository_info.get("branch") or "Not recorded")
        with status_col.container(border=True):
            st.caption("Run status")
            overall_status = normalize_execution_status(latest["status"])
            overall_completed = overall_status == "COMPLETED"
            status_color = "#4ADE80" if overall_completed else "#FB7185"
            st.markdown(
                f'<span style="color:{status_color};font-weight:700">● {escape(overall_status.title())}</span>',
                unsafe_allow_html=True,
            )
        timestamp_value = pd.to_datetime(latest["timestamp"], errors="coerce")
        timestamp_display = (
            timestamp_value.strftime("%Y-%m-%d %H:%M")
            if pd.notna(timestamp_value)
            else str(latest["timestamp"])
        )
        with run_col.container(border=True):
            st.caption("Selected run")
            st.write(timestamp_display)
        if repository_info.get("url"):
            st.caption(f"GitHub source: `{repository_info['url']}`")

        severity_counts = {
            severity: (
                int((latest_findings["severity"].str.upper() == severity).sum())
                if not latest_findings.empty
                else 0
            )
            for severity in ("CRITICAL", "HIGH", "MEDIUM", "LOW")
        }
        st.markdown(
            '<div class="dm-kpi-grid">'
            + severity_card("Critical issues", severity_counts["CRITICAL"], "CRITICAL")
            + severity_card("High issues", severity_counts["HIGH"], "HIGH")
            + severity_card("Medium issues", severity_counts["MEDIUM"], "MEDIUM")
            + severity_card("Low issues", severity_counts["LOW"], "LOW")
            + "</div>",
            unsafe_allow_html=True,
        )

        security_count = (
            int(
                (
                    latest_findings["agent_name"].str.contains(
                        "security", case=False, na=False
                    )
                    & latest_findings["severity"].str.upper().isin(
                        ("CRITICAL", "HIGH")
                    )
                ).sum()
            )
            if not latest_findings.empty
            else 0
        )
        review_count = (
            int(
                latest_findings["agent_name"]
                .str.contains("code.review", case=False, na=False)
                .sum()
            )
            if not latest_findings.empty
            else 0
        )
        cicd_status = normalize_execution_status(
            latest_integrations.get("cicd", {}).get("status")
        )
        test_status = latest_integrations.get("agent_status", {}).get(
            "test_generation", {}
        ).get("status", "Not recorded")
        context_columns = st.columns(4)
        context_columns[0].metric("Critical security findings", security_count)
        context_columns[1].metric("Code review findings", review_count)
        context_columns[2].metric("Test generation", str(test_status).replace("_", " ").title())
        context_columns[3].metric("GitHub Actions", cicd_status.title())
        agent_status_values = [
            normalize_execution_status(item.get("status"))
            for item in latest_integrations.get("agent_status", {}).values()
            if isinstance(item, dict)
        ]
        if agent_status_values:
            finished_count = sum(
                status != "RUNNING" for status in agent_status_values
            )
            st.markdown("### Analysis execution")
            st.progress(
                finished_count / len(agent_status_values),
                text=f"{finished_count} of {len(agent_status_values)} components finished",
            )
            status_columns = st.columns(6)
            execution_summary = (
                ("COMPLETED", "Completed"),
                ("FAILED", "Failed"),
                ("NO DATA", "No data"),
                ("NOT CONFIGURED", "Not configured"),
                ("SKIPPED", "Skipped"),
                ("RUNNING", "Running"),
            )
            for column, (status, label) in zip(status_columns, execution_summary):
                column.metric(label, sum(value == status for value in agent_status_values))
            timeline = [
                {"component": name.replace("_", " ").title(), **details}
                for name, details in latest_integrations.get(
                    "agent_status", {}
                ).items()
                if isinstance(details, dict)
            ]
            if timeline:
                st.dataframe(
                    pd.DataFrame(timeline),
                    width="stretch",
                    hide_index=True,
                    alt="Recorded execution status and duration by component",
                )
        st.caption("Test coverage: Not recorded by the current analysis workflow.")

        left, right = st.columns(2)
        with left:
            score = pd.to_numeric(
                pd.Series([latest["health_score"]]), errors="coerce"
            ).iloc[0]
            if pd.notna(score) and 0 <= score <= 100:
                st.plotly_chart(health_gauge(score, st.session_state["dm_theme"]), width="stretch")
                st.caption(
                    "Stored value from SQLite. No health score is calculated or inferred by this dashboard."
                )
            else:
                st.info("No health score was recorded for this run.")
        with right:
            st.subheader("Finding distribution by severity")
            if latest_findings.empty:
                st.info("No findings stored for the selected run.")
            else:
                normalized_severity = latest_findings["severity"].fillna("").astype(str).str.upper()
                severity_counts = normalized_severity.value_counts().reindex(SEVERITIES, fill_value=0)
                severity_colors = {
                    "CRITICAL": "#991B1B", "HIGH": "#EF4444", "MEDIUM": "#F59E0B",
                    "LOW": "#3B82F6", "INFO": "#9CA3AF",
                }
                severity_figure = go.Figure(go.Bar(
                    x=[severity.title() for severity in SEVERITIES],
                    y=[int(severity_counts[severity]) for severity in SEVERITIES],
                    marker_color=[severity_colors[severity] for severity in SEVERITIES],
                    text=[int(severity_counts[severity]) for severity in SEVERITIES],
                    textposition="outside",
                ))
                severity_figure.update_layout(
                    template="plotly_dark",
                    height=320,
                    margin={"l": 45, "r": 20, "t": 35, "b": 55},
                    yaxis={"title": "Exact finding count", "rangemode": "tozero", "dtick": 1},
                    xaxis={"title": "Severity", "fixedrange": False},
                    showlegend=False,
                )
                st.plotly_chart(severity_figure, width="stretch", alt="Finding count by severity for the selected analysis run")
        if not latest_findings.empty:
            st.subheader("Findings by analysis agent")
            agent_counts = latest_findings["agent_name"].fillna("Not recorded").value_counts().sort_index()
            agent_figure = go.Figure(go.Bar(
                x=[int(value) for value in agent_counts.tolist()],
                y=[str(name).replace("Agent", " Agent") for name in agent_counts.index],
                orientation="h",
                marker_color="#8B5CF6",
                text=[int(value) for value in agent_counts.tolist()],
                textposition="outside",
            ))
            agent_figure.update_layout(
                template="plotly_dark",
                height=max(300, 35 * len(agent_counts) + 80),
                margin={"l": 170, "r": 40, "t": 40, "b": 55},
                xaxis={"title": "Exact finding count", "rangemode": "tozero", "dtick": 1},
                yaxis={"title": "Analysis agent", "autorange": "reversed"},
                showlegend=False,
            )
            st.plotly_chart(agent_figure, width="stretch", alt="Finding count by analysis agent for the selected analysis run")
        if latest_findings.empty:
            st.info("The latest run has no stored findings.")

        st.subheader("Download analysis report")
        try:
            overview_report = build_analysis_report(
                latest.to_dict(),
                latest_stored.get("findings", []),
                latest_stored.get("architecture"),
                latest_integrations,
            )
            markdown_bytes = generate_markdown_report(overview_report).encode("utf-8")
            pdf_bytes = generate_pdf_report(overview_report)
            html_bytes = generate_html_dashboard(overview_report).encode("utf-8")
            csv_bytes = generate_findings_csv(overview_report).encode("utf-8")
            json_bytes = generate_findings_json(overview_report).encode("utf-8")
            full_json_bytes = generate_json_report(overview_report).encode("utf-8")

            zip_buffer = BytesIO()
            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as package:
                package.writestr("analysis-report/README.md", markdown_bytes)
                package.writestr("analysis-report/dashboard/dashboard.html", html_bytes)
                package.writestr("analysis-report/reports/full-report.pdf", pdf_bytes)
                package.writestr("analysis-report/reports/technical-report.md", markdown_bytes)
                package.writestr("analysis-report/findings/findings.csv", csv_bytes)
                package.writestr("analysis-report/findings/findings.json", json_bytes)
                package.writestr("analysis-report/metadata/analysis-summary.json", full_json_bytes)
                if latest_stored.get("architecture"):
                    package.writestr(
                        "analysis-report/architecture/architecture-metadata.json",
                        json.dumps(latest_stored["architecture"], indent=2, ensure_ascii=False).encode("utf-8"),
                    )
            st.download_button(
                "Download Complete Report Package",
                zip_buffer.getvalue(),
                file_name=f"devopsmind_analysis_{selected_overview_run}.zip",
                mime="application/zip",
                width="stretch",
                key=f"complete_report_{selected_overview_run}",
            )
            download_columns = st.columns(5)
            download_columns[0].download_button("Full PDF report", pdf_bytes, f"devopsmind_report_{selected_overview_run}.pdf", "application/pdf", key=f"pdf_{selected_overview_run}")
            download_columns[1].download_button("Interactive HTML dashboard", html_bytes, f"devopsmind_dashboard_{selected_overview_run}.html", "text/html", key=f"html_{selected_overview_run}")
            download_columns[2].download_button("Findings CSV", csv_bytes, f"devopsmind_findings_{selected_overview_run}.csv", "text/csv", key=f"csv_{selected_overview_run}")
            download_columns[3].download_button("Findings JSON", json_bytes, f"devopsmind_findings_{selected_overview_run}.json", "application/json", key=f"findings_json_{selected_overview_run}")
            download_columns[4].download_button("Technical Markdown report", markdown_bytes, f"devopsmind_report_{selected_overview_run}.md", "text/markdown", key=f"md_{selected_overview_run}")
            st.caption("All downloads are generated from the persisted, run-scoped data selected above. Architecture diagram sources are omitted when no snapshot was recorded.")
        except (AnalysisDataError, ValueError, OSError) as exc:
            st.error(f"Report package could not be generated: {exc}")

        st.subheader("Priority recommendations")
        if latest_findings.empty:
            st.caption("No stored findings have recommendations for this run.")
        else:
            recommendation_filter = st.selectbox(
                "Filter recommendations by agent",
                (
                    "All agents",
                    "Code Review",
                    "Security",
                    "Architecture",
                    "Log Analysis",
                    "CI/CD",
                    "Test Generation",
                    "Issue Diagnosis",
                    "Other",
                ),
                key="priority_recommendation_agent_filter",
            )

            recommendations = latest_findings[
                latest_findings["recommended_fix"].fillna("").str.strip() != ""
            ].copy()

            def recommendation_category(agent_name: Any) -> str:
                value = str(agent_name or "").casefold()
                if "codereview" in value:
                    return "Code Review"
                if "security" in value:
                    return "Security"
                if "architecture" in value:
                    return "Architecture"
                if "log" in value:
                    return "Log Analysis"
                if "cicd" in value:
                    return "CI/CD"
                if "test" in value:
                    return "Test Generation"
                if "diagnosis" in value:
                    return "Issue Diagnosis"
                return "Other"

            recommendations["_agent_category"] = recommendations["agent_name"].map(recommendation_category)
            if recommendation_filter != "All agents":
                recommendations = recommendations[
                    recommendations["_agent_category"] == recommendation_filter
                ]

            severity_order = {
                severity: index for index, severity in enumerate(SEVERITIES)
            }
            recommendations = recommendations.assign(
                _severity_order=recommendations["severity"]
                .str.upper()
                .map(severity_order)
                .fillna(len(severity_order))
            ).sort_values(["_severity_order", "timestamp"])

            if recommendations.empty:
                st.caption("No stored recommendations match this agent filter.")
            else:
                for _, recommendation in recommendations.head(20).iterrows():
                    severity = str(recommendation["severity"] or "INFO").upper()
                    prominent = severity in {"CRITICAL", "HIGH"}
                    border_color = "#FB7185" if severity == "CRITICAL" else "#FBBF24" if severity == "HIGH" else "#493078"
                    with st.container(border=True):
                        st.markdown(
                            severity_badge(severity),
                            unsafe_allow_html=True,
                        )
                        if prominent:
                            st.markdown(
                                f'<div style="border-left:3px solid {border_color};padding-left:.65rem"><strong>{recommendation["title"]}</strong></div>',
                                unsafe_allow_html=True,
                            )
                        else:
                            st.markdown(f"**{recommendation['title']}**")
                        st.caption(
                            f"Source: {recommendation['agent_name']}"
                        )
                        location = str(recommendation["file_path"] or "File not recorded")
                        line_number = recommendation["line_number"]
                        st.caption(f"Location: `{location}:{line_number or '—'}`")
                        with st.expander("Explanation and suggested remediation"):
                            st.write(recommendation["description"] or "No explanation was stored.")
                            st.markdown("**Suggested remediation**")
                            st.write(recommendation["recommended_fix"])

    if not runs.empty:
        st.subheader("Recent analysis activity")
        st.dataframe(
            runs.head(5),
            width="stretch",
            hide_index=True,
            alt="Five most recent persisted analysis runs",
        )

if selected_page == "Findings Explorer":
    render_findings_explorer(
        findings,
        runs,
        db_path=settings.DB_PATH,
        selected_run_id=selected_run,
        user_id=auth_user_id,
    )
    st.stop()
    st.subheader("Findings explorer")
    st.caption("Filter the actual findings stored for completed analysis runs.")
    if findings.empty:
        st.info("No findings recorded.")
    else:
        summary_counts = {
            severity: int(findings["severity"].fillna("").str.upper().eq(severity).sum())
            for severity in SEVERITIES
        }
        st.markdown(
            '<div class="dm-kpi-grid">'
            + severity_card("Total findings", len(findings), "INFO")
            + severity_card("Critical", summary_counts["CRITICAL"], "CRITICAL")
            + severity_card("High", summary_counts["HIGH"], "HIGH")
            + severity_card("Medium", summary_counts["MEDIUM"], "MEDIUM")
            + "</div>",
            unsafe_allow_html=True,
        )
        low_info_columns = st.columns(2)
        low_info_columns[0].metric("Low", summary_counts["LOW"])
        low_info_columns[1].metric("Info", summary_counts["INFO"])

        f1, f2, f3 = st.columns(3)
        run_choices = (
            runs["run_id"].tolist()
            if not runs.empty
            else findings["run_id"].dropna().unique().tolist()
        )
        selected_run = f1.selectbox("Analysis run", ["All runs"] + run_choices, key="finding_run_filter")
        severity_choices = f2.multiselect("Severity", SEVERITIES, default=SEVERITIES, key="finding_severity_filter")
        agent_choices = sorted(findings["agent_name"].dropna().unique().tolist())
        selected_agents = f3.multiselect("Agent", agent_choices, default=agent_choices, key="finding_agent_filter")
        search_col, sort_col = st.columns(2)
        issue_search = search_col.text_input(
            "Search findings",
            placeholder="Search title, file, description, or recommendation",
            key="finding_search",
        ).strip().casefold()
        sort_choice = sort_col.selectbox(
            "Sort findings",
            ("Newest first", "Oldest first", "Severity", "Title"),
            key="finding_sort",
        )
        filtered = findings[
            findings["severity"].isin(severity_choices)
            & findings["agent_name"].isin(selected_agents)
        ]
        if selected_run != "All runs":
            filtered = filtered[filtered["run_id"] == selected_run]
        if issue_search:
            searchable = filtered[
                ["title", "file_path", "description", "recommended_fix"]
            ].fillna("").astype(str)
            matches = searchable.apply(
                lambda row: row.str.casefold().str.contains(
                    issue_search, regex=False
                ).any(),
                axis=1,
            )
            filtered = filtered[matches]
        if sort_choice == "Oldest first":
            filtered = filtered.sort_values("timestamp", ascending=True)
        elif sort_choice == "Severity":
            severity_order = {
                severity: index for index, severity in enumerate(SEVERITIES)
            }
            filtered = filtered.assign(
                _severity_order=filtered["severity"]
                .str.upper()
                .map(severity_order)
                .fillna(len(severity_order))
            ).sort_values(["_severity_order", "timestamp"]).drop(
                columns="_severity_order"
            )
        elif sort_choice == "Title":
            filtered = filtered.sort_values("title", key=lambda values: values.str.casefold())
        else:
            filtered = filtered.sort_values("timestamp", ascending=False)
        st.caption(f"{len(filtered)} finding(s)")
        if st.button("Clear finding filters", key="clear_finding_filters"):
            st.session_state["finding_run_filter"] = "All runs"
            st.session_state["finding_severity_filter"] = SEVERITIES
            st.session_state["finding_agent_filter"] = agent_choices
            st.session_state["finding_search"] = ""
            st.session_state["finding_sort"] = "Newest first"
            st.rerun()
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
            alt="Filtered findings from stored analysis runs",
        )
        for _, item in filtered.head(100).iterrows():
            severity = str(item["severity"]).upper()
            st.markdown(severity_badge(severity), unsafe_allow_html=True)
            with st.expander(f"{item['title']}  ·  {item['agent_name']}"):
                location = str(item["file_path"] or "File not recorded")
                line_number = item["line_number"]
                st.markdown(f"**Location:** `{location}:{line_number or '—'}`")
                st.caption(f"Category: {item['agent_name']} · Run: {item['run_id']}")
                st.write(item["description"] or "No additional explanation was stored.")
                if item["recommended_fix"]:
                    st.markdown("**Recommended action**")
                    st.code(str(item["recommended_fix"]))
                diff = item.get("code_diff")
                if isinstance(diff, str) and diff.strip():
                    st.markdown("**Recorded code diff**")
                    st.code(diff, language="diff")
                else:
                    st.caption(
                        "A before/after code diff was not recorded for this finding; no code change is inferred."
                    )
                st.caption(f"Finding ID: {item['finding_id']}")

if selected_page == "Analysis History":
    st.subheader("Analysis history")
    if runs.empty:
        st.info("No previous runs available.")
    else:
        history_columns = st.columns(4)
        history_columns[0].metric("Recorded runs", len(runs))
        history_columns[1].metric("Completed", int(runs["status"].astype(str).str.upper().eq("COMPLETED").sum()))
        history_columns[2].metric("Failed", int(runs["status"].astype(str).str.upper().isin(("FAILED", "PARTIAL")).sum()))
        history_columns[3].metric("Stored findings", len(findings))
        history_filter_col, history_status_col = st.columns(2)
        history_search = history_filter_col.text_input(
            "Search runs",
            placeholder="Project name or run ID",
            key="history_search",
        ).strip().casefold()
        history_statuses = sorted(runs["status"].fillna("Not recorded").astype(str).unique())
        history_status = history_status_col.selectbox(
            "Filter by status",
            ["All statuses", *history_statuses],
            key="history_status_filter",
        )
        visible_runs = runs.copy()
        if history_search:
            mask = (
                visible_runs["project_name"].fillna("").astype(str).str.casefold().str.contains(history_search, regex=False)
                | visible_runs["run_id"].fillna("").astype(str).str.casefold().str.contains(history_search, regex=False)
            )
            visible_runs = visible_runs[mask]
        if history_status != "All statuses":
            visible_runs = visible_runs[
                visible_runs["status"].fillna("Not recorded").astype(str) == history_status
            ]
        st.dataframe(visible_runs, width="stretch", hide_index=True, alt="Persisted analysis run history")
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

if selected_page == "Architecture Explorer":
    architecture_view = st.segmented_control(
        "Architecture visualization",
        (
            "Uploaded Repository Dependency Graph",
            "Uploaded Repository UML Component Diagram",
            "Repository UML Class Diagram",
            "Repository Activity / Sequence Diagrams",
            "Package / Database / Deployment / API",
        ),
        default="Uploaded Repository Dependency Graph",
        key="architecture_visualization_mode",
    )
    st.subheader(architecture_view)
    if not run_options:
        st.info("Select an analysis run with a stored repository architecture snapshot.")
        st.stop()
    selected_architecture_run = str(selected_run)
    snapshot = architecture_snapshots.get(selected_architecture_run)
    if snapshot is None:
        st.info(
            "No architecture data was found for this selected run. "
            "It may contain no recognized source files, parsing failed, or persistence did not complete."
        )
        st.stop()
    try:
        selected_run_data = load_stored_analysis(
            settings.DB_PATH, selected_architecture_run, user_id=auth_user_id
        )
    except AnalysisDataError as exc:
        st.error(f"Could not load architecture metadata for this run: {exc}")
        st.stop()
    selected_integrations = (
        selected_run_data.get("artifacts", {})
        .get("integrations", {})
        .get("content", {})
    )
    target_metadata = selected_integrations.get("analysis_target", {})
    target_root = (
        target_metadata.get("path")
        if isinstance(target_metadata, dict)
        else None
    )
    if architecture_view == "Repository UML Class Diagram":
        preprocessing_for_classes = selected_integrations.get("preprocessing", {})
        ast_entries = preprocessing_for_classes.get("python_ast", [])
        language_entries = preprocessing_for_classes.get("language_analysis", [])
        class_entries: list[dict[str, Any]] = []

        def collect_class_items(entries: list[Any], *, source_key: str) -> None:
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                source_file = entry.get(source_key) or entry.get("file_path")
                for kind in ("classes", "interfaces", "enums"):
                    values = entry.get(kind, [])
                    for cls in values if isinstance(values, list) else []:
                        if isinstance(cls, dict) and cls.get("name"):
                            class_entries.append({
                                "name": str(cls.get("name")),
                                "source_file": str(source_file or "unknown"),
                                "kind": kind.rstrip("s"),
                                "fields": cls.get("fields", []) if isinstance(cls.get("fields", []), list) else [],
                                "methods": cls.get("methods", []) if isinstance(cls.get("methods", []), list) else [],
                                "bases": cls.get("bases", []) if isinstance(cls.get("bases", []), list) else [],
                            })

        collect_class_items(ast_entries, source_key="file_path")
        collect_class_items(language_entries, source_key="file_path")
        for node in snapshot.get("graph", snapshot).get("nodes", []):
            if isinstance(node, dict) and node.get("name") and not any(item["name"] == str(node["name"]) for item in class_entries):
                class_entries.append({
                    "name": str(node["name"]),
                    "source_file": str(node.get("file_path") or "unknown"),
                    "kind": str(node.get("node_type") or "class"),
                    "fields": node.get("fields", []) if isinstance(node.get("fields", []), list) else [],
                    "methods": node.get("methods", []) if isinstance(node.get("methods", []), list) else [],
                    "bases": [],
                })

        if not class_entries:
            st.info("UML class diagram unavailable: no classes or interfaces were recorded for this analysis run.")
        else:
            search = st.text_input("Search classes", key=f"uml_class_search_{selected_architecture_run}").strip().casefold()
            packages = sorted({str(item["source_file"]).rsplit("/", 1)[0] for item in class_entries})
            package_filter = st.selectbox("Package or source folder", ["All", *packages], key=f"uml_class_package_{selected_architecture_run}")
            visible = [
                item for item in class_entries
                if (not search or search in item["name"].casefold())
                and (package_filter == "All" or str(item["source_file"]).rsplit("/", 1)[0] == package_filter)
            ]
            if not visible:
                st.info("No classes match the selected search or package filter.")
            else:
                columns = min(4, max(1, len(visible)))
                class_fig = go.Figure()
                x_positions: dict[str, float] = {}
                y_positions: dict[str, float] = {}
                for index, item in enumerate(visible):
                    row, column = divmod(index, columns)
                    x_positions[item["name"]] = column * 3.2
                    y_positions[item["name"]] = -row * 2.4
                    fields = [str(value) for value in item["fields"][:8]]
                    methods = [str(value) for value in item["methods"][:8]]
                    body = "\n".join(["- " + value for value in fields] + ["+ " + value + "()" for value in methods])
                    label = f"<b>{escape(item['name'])}</b>\n«{escape(item['kind'])}»" + ("\n" + escape(body) if body else "")
                    class_fig.add_annotation(
                        x=x_positions[item["name"]], y=y_positions[item["name"]], text=label,
                        showarrow=False, xref="x", yref="y", align="left", xanchor="center", yanchor="middle",
                        bgcolor="#24163F", bordercolor="#8B5CF6", borderwidth=1.5,
                        font={"color": "#F5F0FF", "size": 11}, width=240,
                        height=max(70, 55 + 18 * (len(fields) + len(methods))),
                    )
                for item in visible:
                    for base in item["bases"]:
                        base_name = str(base).rsplit(".", 1)[-1]
                        if base_name in x_positions:
                            class_fig.add_annotation(
                                x=x_positions[item["name"]], y=y_positions[item["name"]],
                                ax=x_positions[base_name], ay=y_positions[base_name],
                                xref="x", yref="y", axref="x", ayref="y",
                                showarrow=True, arrowhead=1, arrowwidth=1.5, arrowcolor="#22D3EE",
                            )
                class_fig.add_trace(go.Scatter(
                    x=[x_positions[item["name"]] for item in visible],
                    y=[y_positions[item["name"]] for item in visible], mode="markers",
                    marker={"size": 1, "opacity": 0},
                    customdata=[[item["source_file"]] for item in visible],
                    hovertemplate="Source: %{customdata[0]}<extra></extra>",
                ))
                class_fig.update_layout(
                    template="plotly_dark", height=max(650, 320 + (len(visible) // columns + 1) * 260),
                    paper_bgcolor="#100D20", plot_bgcolor="#100D20",
                    margin={"l": 20, "r": 20, "t": 20, "b": 20}, dragmode="pan",
                    xaxis={"visible": False, "fixedrange": False}, yaxis={"visible": False, "fixedrange": False},
                )
                st.plotly_chart(class_fig, config={"scrollZoom": True, "displaylogo": False}, width="stretch", alt="Repository UML class diagram")
                st.dataframe(
                    pd.DataFrame([{"Class": item["name"], "Source": item["source_file"], "Kind": item["kind"], "Attributes": len(item["fields"]), "Methods": len(item["methods"])} for item in visible]),
                    width="stretch", hide_index=True,
                )
                mermaid_lines = ["classDiagram"]
                for item in visible:
                    mermaid_lines.append(f"  class {str(item['name']).replace(' ', '_')} {{")
                    mermaid_lines.append("    <<source file: " + str(item["source_file"]) + ">>")
                    mermaid_lines.append("  }")
                st.download_button("Download Mermaid source", "\n".join(mermaid_lines), file_name=f"uml-class-{selected_architecture_run}.mmd", mime="text/plain", key=f"uml_class_source_{selected_architecture_run}")
        st.stop()

    if architecture_view == "Repository Activity / Sequence Diagrams":
        preprocessing = selected_integrations.get("preprocessing", {})
        ast_entries = preprocessing.get("python_ast", [])
        language_entries = preprocessing.get("language_analysis", [])
        inspected_files = sorted({
            str(item.get("file_path") or item.get("path"))
            for item in ([*(ast_entries if isinstance(ast_entries, list) else []), *(language_entries if isinstance(language_entries, list) else [])])
            if isinstance(item, dict) and (item.get("file_path") or item.get("path"))
        })
        functions = [
            item for item in ast_entries if isinstance(item, dict)
            if isinstance(item.get("functions"), list) and item.get("functions")
        ]
        call_evidence = bool(preprocessing.get("call_graph") or preprocessing.get("call_flow") or any(item.get("calls") for item in ast_entries if isinstance(item, dict)))
        st.write({"Parser capabilities": "Python AST" if ast_entries else "Language Intelligence inventory", "Files inspected": len(inspected_files)})
        if inspected_files:
            st.caption("Inspected files: " + ", ".join(inspected_files[:50]))
        if not functions:
            st.info("Activity and sequence diagrams unavailable: no sufficient function evidence was recorded.")
        elif not call_evidence:
            st.warning("Activity and sequence diagrams unavailable: function inventory exists, but persisted call-flow or execution-evidence is missing.")
        else:
            st.info("Call-flow evidence exists, but this view is not inferred automatically; import relationships are not execution paths.")
        st.caption("Additional evidence needed: resolved call targets, control-flow branches, and runtime or trace information.")
        st.stop()

    if architecture_view == "Package / Database / Deployment / API":
        graph_snapshot = snapshot.get("graph", snapshot)
        modules = graph_snapshot.get("modules", [])
        nodes = graph_snapshot.get("nodes", [])
        package_names = sorted({
            str(item.get("package_or_module") or item.get("module", "")).rsplit(".", 1)[0]
            for item in ([*modules, *nodes])
            if isinstance(item, dict) and (item.get("package_or_module") or item.get("module"))
        })
        if package_names:
            st.subheader("Package diagram")
            st.markdown("```mermaid\nflowchart TB\n" + "\n".join(f"  package_{index}[\"{name}\"]" for index, name in enumerate(package_names)) + "\n```")
        else:
            st.info("Package diagram unavailable: no package or module information was recorded.")

        preprocessing = selected_integrations.get("preprocessing", {})
        file_inventory = preprocessing.get("file_inventory", []) if isinstance(preprocessing, dict) else []
        file_paths = [str(item.get("path", "")) if isinstance(item, dict) else str(item) for item in file_inventory]
        lowered = [path.lower().replace("\\", "/") for path in file_paths]
        db_evidence = any(any(marker in path for marker in ("models.py", "schema.sql", "alembic", "migrations", "orm")) for path in lowered)
        deployment_evidence = any(any(marker in path for marker in ("dockerfile", "docker-compose", ".github/workflows", "kubernetes", "helm", "deployment.yml", "deployment.yaml")) for path in lowered)
        api_evidence = any(any(marker in path for marker in ("routes.py", "router.py", "views.py", "api.py", "openapi", "swagger")) for path in lowered)
        st.subheader("Database ER diagram")
        st.info("Database ER diagram unavailable: no database model or schema evidence was recorded." if not db_evidence else "Database model/schema evidence was recorded; detailed ER relationships require persisted model metadata.")
        st.subheader("Deployment diagram")
        st.info("Deployment diagram unavailable: no deployment configuration was recorded." if not deployment_evidence else "Deployment configuration files were recorded, but an explicit diagram requires deployment topology metadata.")
        st.subheader("API architecture diagram")
        st.info("API architecture diagram unavailable: no API route or integration evidence was recorded." if not api_evidence else "API evidence was recorded; route and integration relationships require persisted API metadata.")
        st.stop()

    if architecture_view == "Uploaded Repository UML Component Diagram":
        st.caption(
            f"Repository: {selected_run_data['run']['project_name']} · "
            "UML components are derived from this run's stored import graph and AST metadata."
        )
        render_repository_uml(
            snapshot,
            selected_integrations.get("preprocessing"),
            target_root=target_root,
            run_id=selected_architecture_run,
        )
        st.stop()
    st.caption(
        f"Uploaded repository dependency graph for "
        f"{selected_run_data['run']['project_name']} · {selected_architecture_run}"
    )

    architecture_data = snapshot.get("graph", snapshot)
    metrics = snapshot.get("metrics", {})
    modules = architecture_data.get("modules", [])
    module_names = [
        item["module"]
        for item in modules
        if isinstance(item, dict) and isinstance(item.get("module"), str)
    ]
    isolated_count = sum(
        int(item.get("dependency_count", 0)) == 0
        and int(item.get("dependent_count", 0)) == 0
        for item in modules
        if isinstance(item, dict)
    )
    highly_connected_count = len(metrics.get("highly_connected_modules", []))
    language_profile = architecture_data.get("language_profile", {})
    detected_languages = language_profile.get("languages", [])
    language_labels = sorted({
        str(item.get("language"))
        for item in detected_languages
        if isinstance(item, dict) and item.get("language")
    })
    if not language_labels:
        language_labels = sorted({
            str(item.get("language"))
            for item in modules
            if isinstance(item, dict) and item.get("language")
        })
    st.caption("Languages: " + (", ".join(language_labels) if language_labels else "Not detected"))
    parser_selection = selected_run_data.get("intelligence", {}).get("parser_selection", {})
    if not parser_selection:
        parser_selection = selected_run_data.get("intelligence", {}).get("parser_selection", {})
    parser_rows = []
    for language, entries in parser_selection.items() if isinstance(parser_selection, dict) else []:
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    parser_rows.append({"Language": language, **entry})
    if parser_rows:
        with st.expander("Parser coverage and extraction status", expanded=False):
            st.dataframe(pd.DataFrame(parser_rows), width="stretch", hide_index=True)
    parse_errors = architecture_data.get("parse_errors", [])
    if parse_errors:
        with st.expander("Partially parsed files / parser diagnostics", expanded=False):
            st.dataframe(pd.DataFrame(parse_errors), width="stretch", hide_index=True)
    metric_columns = st.columns(6)
    architecture_summary = (
        ("Modules", metrics.get("node_count", 0)),
        ("Dependency edges", metrics.get("edge_count", 0)),
        ("Highly connected", highly_connected_count),
        ("Isolated modules", isolated_count),
        ("Circular dependencies", metrics.get("cycles_count", 0)),
        ("AST errors", metrics.get("parse_error_count", 0)),
    )
    for column, (label, value) in zip(metric_columns, architecture_summary):
        column.metric(label, value)
    if int(metrics.get("edge_count", 0)) == 0:
        if parse_errors:
            st.info("No resolved dependency edges were recorded. Files were found, but parsing was partial or unresolved imports could not be matched.")
        elif language_labels:
            st.info("No internal dependency edges were resolved. This may mean the repository contains successfully parsed files with no internal dependencies, or dependencies are external and unresolved.")
        else:
            st.info("No dependency evidence was recorded. Parser coverage or recognized source files may be unavailable.")

    control_col1, control_col2, control_col3, control_col4, control_col5 = st.columns(5)
    graph_layout = control_col1.selectbox(
        "Graph layout",
        ("Force-directed", "Hierarchical", "Radial"),
        key="architecture_layout",
    )
    show_labels = control_col2.toggle("Show labels", value=True, key="architecture_labels")
    module_search = control_col3.text_input(
        "Search modules",
        placeholder="Filter module names",
        key="architecture_search",
    ).strip().casefold()

    def module_category(module: dict) -> str:
        file_path = str(module.get("file_path") or "").casefold().replace("\\", "/")
        for category in ("agents", "ui", "tools", "ingestion", "orchestration", "preprocessing", "database", "tests"):
            if f"/{category}/" in f"/{file_path}" or file_path.startswith(f"{category}/"):
                return category.title()
        return "Other"

    categories = sorted({module_category(item) for item in modules if isinstance(item, dict)})
    category_filter = control_col4.selectbox(
        "Category",
        ["All", *categories],
        key="architecture_category",
    )
    language_filter = control_col5.selectbox(
        "Language",
        ["All", *language_labels],
        key="architecture_language",
    )

    filtered_module_names = []
    for item in modules:
        if not isinstance(item, dict) or not isinstance(item.get("module"), str):
            continue
        if module_search and module_search not in item["module"].casefold():
            continue
        if category_filter != "All" and module_category(item) != category_filter:
            continue
        if language_filter != "All" and str(item.get("language") or "") != language_filter:
            continue
        filtered_module_names.append(item["module"])

    selected_module_name = None
    if module_names:
        choices = filtered_module_names or module_names
        selected_module_name = st.selectbox(
            "Select a module",
            choices,
            key=f"architecture_selected_module_{selected_architecture_run}",
        )

    indirect_depth = st.toggle(
        "Highlight indirect dependencies",
        value=False,
        key="architecture_indirect",
    )
    figure = architecture_figure(
        snapshot,
        layout=graph_layout,
        selected_module=selected_module_name,
        show_labels=show_labels,
        theme=st.session_state["dm_theme"],
        indirect_depth=indirect_depth,
    )
    if figure is None:
        st.info("No Python modules were found in this architecture snapshot.")
    else:
        st.caption(
            "Directed edges point from an importing module to its dependency. "
            "Green nodes are test modules; orange nodes are highly connected source modules."
        )
        st.plotly_chart(
            figure,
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
            alt="Uploaded repository dependency graph",
        )

    if selected_module_name:
        selected_module = next(
            item for item in modules if item.get("module") == selected_module_name
        )
        st.subheader("Selected module")
        left, right = st.columns(2)
        left.write(f"**Module:** `{selected_module_name}`")
        left.write(
            f"**Source file:** `{selected_module.get('file_path', 'Not recorded')}`"
        )
        left.write(f"**Lines:** {selected_module.get('line_count', 0)}")
        left.write(f"**Imports:** {selected_module.get('imports_count', 0)}")
        right.write(f"**Dependencies:** {selected_module.get('dependencies', [])}")
        right.write(f"**Dependents:** {selected_module.get('dependents', [])}")
        right.write(
            "**Graph degree:** "
            + json.dumps(
                {
                    "outgoing": selected_module.get("dependency_count", 0),
                    "incoming": selected_module.get("dependent_count", 0),
                }
            )
        )

        source_path = selected_module.get("file_path")
        absolute_source_path = selected_module.get("absolute_file_path")
        if isinstance(source_path, str):
            source_file = Path(absolute_source_path or source_path)
            if source_file.is_file():
                try:
                    source_text = source_file.read_text(encoding="utf-8", errors="replace")
                    with st.expander("Source preview", expanded=False):
                        st.code(source_text[:12000], language="python")
                except OSError:
                    st.caption("Source preview is unavailable for this stored module.")

        module_findings = findings[
            findings["file_path"].fillna("").astype(str).str.casefold()
            == str(source_path or "").casefold()
        ] if not findings.empty else pd.DataFrame()
        if not module_findings.empty:
            with st.expander(f"Related findings ({len(module_findings)})", expanded=False):
                st.dataframe(
                    module_findings[["severity", "title", "agent_name", "recommended_fix"]],
                    width="stretch",
                    hide_index=True,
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

if selected_page == "Reports & Comparisons":
    st.subheader("Analysis report export")
    report_run_ids = runs["run_id"].astype(str).tolist() if not runs.empty else []
    if not report_run_ids:
        st.info("No stored analysis runs are available to report.")
    else:
        selected_report_run = str(selected_run)
        try:
            stored = load_stored_analysis(settings.DB_PATH, selected_report_run, user_id=auth_user_id)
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
                previous = load_stored_analysis(settings.DB_PATH, previous_run_id, user_id=auth_user_id)
                current = load_stored_analysis(settings.DB_PATH, current_run_id, user_id=auth_user_id)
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
                comparison_chart = pd.DataFrame(
                    {
                        "Previous": comparison["previous_severity_distribution"],
                        "Current": comparison["current_severity_distribution"],
                    }
                ).loc[["CRITICAL", "HIGH", "MEDIUM", "LOW"]]
                st.bar_chart(comparison_chart)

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

if selected_page == "Integrations & Diagnostics":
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
            stored = load_stored_analysis(settings.DB_PATH, selected_integration_run, user_id=auth_user_id)
            integration_data = (
                stored.get("artifacts", {}).get("integrations", {}).get("content", {})
            )
        except AnalysisDataError as exc:
            st.error(f"Could not load integration results: {exc}")
    else:
        st.info("Run an analysis to view stored integration results.")

    cicd = integration_data.get("cicd", {})
    documentation = integration_data.get("documentation", {})
    documentation_status = normalize_execution_status(documentation.get("status"))
    ollama_status = "AVAILABLE" if documentation_status in {"COMPLETED", "NO DATA", "SKIPPED"} else "FAILED" if documentation_status == "FAILED" else "NOT CONFIGURED"
    gh_status = normalize_execution_status(cicd.get("status"))
    docker_status = "AVAILABLE" if settings.TEST_SANDBOX_IMAGE else "NOT CONFIGURED"
    st.markdown("### Integration health")
    health_columns = st.columns(4)
    health_items = (
        ("Ollama RAG", ollama_status),
        ("GitHub Actions", gh_status),
        ("Docker sandbox", docker_status),
        ("SQLite history", "AVAILABLE" if integration_data else "NO DATA"),
    )
    for column, (label, status) in zip(health_columns, health_items):
        normalized = normalize_execution_status(status)
        if normalized == "COMPLETED" or status == "AVAILABLE":
            color = "#22C55E"
        elif normalized == "FAILED":
            color = "#EF4444"
        elif normalized in {"NO DATA", "NOT CONFIGURED"}:
            color = "#EAB308"
        else:
            color = "#94A3B8"
        column.markdown(
            f'<div class="dm-kpi" style="--dm-kpi-color:{color};--dm-kpi-bg:{color}14;--dm-kpi-border:{color}55">'
            f'<div class="dm-kpi-label">{label}</div>'
            f'<div class="dm-kpi-value" style="font-size:1.15rem">{status}</div></div>',
            unsafe_allow_html=True,
        )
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
        language_profile = preprocessing.get("language_profile", {})
        languages = language_profile.get("languages", [])
        if languages:
            st.markdown("### Detected languages")
            st.dataframe(
                pd.DataFrame(languages),
                width="stretch",
                hide_index=True,
                alt="Programming languages detected in the analyzed repository",
            )
        project_metadata = {
            "Frameworks": language_profile.get("frameworks", []),
            "Build systems": language_profile.get("build_systems", []),
            "Test frameworks": language_profile.get("test_frameworks", []),
            "Package managers": language_profile.get("package_managers", []),
        }
        if any(project_metadata.values()):
            st.dataframe(
                pd.DataFrame([{key: ", ".join(value) if value else "None" for key, value in project_metadata.items()}]),
                width="stretch",
                hide_index=True,
                alt="Detected frameworks, build systems, test frameworks, and package managers",
            )
        available_tools = preprocessing.get("available_tools", {})
        if available_tools:
            tool_rows = []
            for language, tools in available_tools.items():
                for tool, available in tools.items():
                    tool_rows.append({"language": language, "tool": tool, "available": available})
            st.dataframe(
                pd.DataFrame(tool_rows),
                width="stretch",
                hide_index=True,
                alt="Availability of language-specific analysis tools",
            )

    st.markdown("### GitHub Actions")
    cicd_status = normalize_execution_status(cicd.get("status"))
    st.caption(
        f"Collection status: {cicd_status} — "
        f"repository: {cicd.get('repository') or 'not configured'}"
    )
    if cicd.get("branch"):
        st.caption(f"Selected branch: {cicd['branch']}")
    workflow_count = cicd.get("workflow_count")
    if workflow_count is not None:
        st.caption(f"Discovered workflow files: {workflow_count}")
    if cicd.get("workflows"):
        st.dataframe(
            pd.DataFrame(cicd["workflows"]),
            width="stretch",
            hide_index=True,
            alt="GitHub Actions workflow files discovered in the analyzed repository",
        )
    if cicd.get("error"):
        reason = cicd.get("reason", "MONITORING_ERROR")
        heading = "ACCESS DENIED" if reason == "ACCESS_DENIED" else "MONITORING ERROR"
        st.error(f"{heading}: {cicd['error']}")
    pipeline_runs = cicd.get("runs", [])
    if pipeline_runs:
        st.dataframe(pd.DataFrame(pipeline_runs), width="stretch", hide_index=True)
    elif cicd_status == "NO DATA":
        st.info(
            "Workflow files are configured, but GitHub returned no runs"
            + (f" for branch `{cicd['branch']}`." if cicd.get("branch") else ".")
        )
    elif cicd_status == "NOT CONFIGURED":
        st.info(
            "No GitHub Actions workflows were found in this repository."
            if cicd.get("reason") == "NO_WORKFLOWS"
            else "No GitHub repository was configured for Actions monitoring."
        )
    elif cicd_status == "SKIPPED":
        st.info("GitHub Actions monitoring was skipped for this analysis.")
    pipeline_logs = integration_data.get("pipeline_log_sources", [])
    st.caption(f"Failed workflow log excerpts analysed: {len(pipeline_logs)}")

    st.markdown("### Correlated evidence")
    diagnosis = integration_data.get("diagnosis", {})
    figure = diagnosis_figure(diagnosis, st.session_state["dm_theme"])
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

    rag_documentation = integration_data.get("documentation", {})
    rag_stages = rag_documentation.get("stages", [])
    if rag_stages:
        st.markdown("### RAG stage diagnostics")
        st.dataframe(
            pd.DataFrame(rag_stages),
            width="stretch",
            hide_index=True,
            alt="Stage-by-stage Ollama RAG execution diagnostics",
        )

    docs_matches = rag_documentation.get("matches", [])
    if docs_matches:
        st.markdown("### Documentation retrieved for this run")
        for match in docs_matches:
            with st.expander(
                f"{match.get('source_path', 'Unknown source')} "
                f"(similarity: {match.get('similarity', 'not recorded')})"
            ):
                st.write(match.get("content", ""))

    st.markdown("### Search local project documentation")
    owned_repositories = query(
        "SELECT repository_id, name, path FROM repositories WHERE user_id = ? ORDER BY created_at DESC",
        (auth_user_id,),
    )
    if owned_repositories.empty:
        st.info("Analyze a repository before using RAG.")
        rag_repository = ""
        rag_repository_id = None
    else:
        rag_repository_id = st.selectbox(
            "Your repository",
            owned_repositories["repository_id"].astype(str).tolist(),
            format_func=lambda repository_id: owned_repositories.loc[
                owned_repositories["repository_id"].astype(str) == repository_id, "name"
            ].iloc[0],
            key="rag_repository_id",
        )
        rag_repository = owned_repositories.loc[
            owned_repositories["repository_id"].astype(str) == rag_repository_id, "path"
        ].iloc[0]
    rag_question = st.text_input(
        "Documentation question",
        placeholder="How do I run the test suite?",
        key="rag_question",
    )
    if st.button("Check Ollama and models", key="check_ollama_models"):
        health = OllamaHealthService(
            settings.OLLAMA_BASE_URL,
            settings.OLLAMA_MODEL,
            settings.OLLAMA_EMBEDDING_MODEL,
        ).check()
        if health.available and health.chat_model_available:
            st.success("Ollama, chat model, and embedding model are available.")
        elif health.available:
            st.warning("Embedding endpoint is available, but the chat model is unavailable.")
        else:
            st.error("Ollama RAG health check failed.")
        for detail in health.details:
            st.caption(detail)

    retry_failed = st.button("Retry failed indexing", key="retry_rag_indexing")
    retrieve_now = st.button("Retrieve and answer", key="retrieve_documentation")
    if retry_failed or retrieve_now:
        if not rag_question.strip():
            st.error("Enter a question to retrieve documentation.")
        else:
            try:
                if not rag_repository or rag_repository_id is None:
                    raise ValueError("Select one of your repositories")
                workspace = UserWorkspace(settings.DATA_DIR, auth_user_id)
                owned = workspace.verify_repository(settings.DB_PATH, rag_repository_id)
                if owned is None:
                    raise PermissionError("Repository access denied")
                root = validate_local_repository(owned["path"])
                with st.spinner("Embedding local documentation with Ollama..."):
                    retrieval = DocumentationRAGAgent().index_and_retrieve(
                        root,
                        rag_question,
                        user_id=auth_user_id,
                        repository_id=rag_repository_id,
                        analysis_run_id=None,
                    )
                if normalize_execution_status(retrieval["status"]) == "NO DATA":
                    st.info("No supported local documentation files were found.")
                elif retrieval["matches"]:
                    st.caption(
                        f"Index status: {retrieval['status']} · "
                        f"Chunks indexed: {retrieval.get('chunks_indexed', 0)} · "
                        f"Embedding model: {retrieval.get('embedding_model', 'unknown')}"
                    )
                    if retrieval.get("embedding_errors"):
                        st.warning("Some documents could not be embedded:")
                        for detail in retrieval["embedding_errors"]:
                            st.caption(detail)
                    agent = DocumentationRAGAgent()
                    answer = agent.generate_grounded_answer(rag_question, retrieval["matches"])
                    if answer["status"] == "COMPLETED":
                        st.markdown("### Grounded answer")
                        st.write(answer["answer"])
                        st.caption("Sources: " + ", ".join(answer["sources"]))
                    else:
                        st.error(answer["answer"])
                    st.markdown("### Retrieved evidence")
                    for match in retrieval["matches"]:
                        st.markdown(
                            f"**{match['source_path']}** "
                            f"(similarity: {match['similarity']:.3f})"
                        )
                        st.write(match["content"])
                else:
                    st.info(f"Retrieval status: {retrieval['status']}")
                    if retrieval.get("embedding_errors"):
                        for detail in retrieval["embedding_errors"]:
                            st.caption(detail)
            except (
                httpx.HTTPError,
                ResponseError,
                OSError,
                sqlite3.Error,
                ValueError,
                RuntimeError,
            ) as exc:
                if isinstance(exc, ValueError):
                    st.error(str(exc))
                else:
                    st.error(f"Documentation retrieval failed: {type(exc).__name__}: {exc}")

if selected_page == "Agent Center":
    st.subheader("Specialized agent center")
    st.caption(
        "Each status and output below is loaded from the selected persisted analysis run."
    )
    agent_run_ids = runs["run_id"].astype(str).tolist() if not runs.empty else []
    if not agent_run_ids:
        st.info("Run an analysis to view agent execution and outputs.")
    else:
        selected_agent_run = st.selectbox(
            "Analysis run for agent details",
            agent_run_ids,
            key="agent_center_run",
        )
        try:
            agent_run_data = load_stored_analysis(settings.DB_PATH, selected_agent_run, user_id=auth_user_id)
            agent_integrations = (
                agent_run_data.get("artifacts", {})
                .get("integrations", {})
                .get("content", {})
            )
            st.markdown("### Repository Intelligence / Language Analysis")
            render_repository_intelligence(
                agent_integrations.get("language_intelligence", {})
            )
            agent_statuses = {
                name: details
                for name, details in agent_integrations.get("agent_status", {}).items()
                if name != "language_intelligence"
            }
            run_findings = findings[
                findings["run_id"].astype(str) == selected_agent_run
            ]
            component_statuses = {
                name: normalize_execution_status(details.get("status"))
                for name, details in agent_statuses.items()
                if isinstance(details, dict)
            }
            if component_statuses:
                finished = sum(
                    status != "RUNNING" and status != "NOT RECORDED"
                    for status in component_statuses.values()
                )
                st.progress(
                    finished / len(component_statuses),
                    text=f"{finished} of {len(component_statuses)} recorded components finished",
                )
                status_counts = st.columns(4)
                for column, status in zip(
                    status_counts,
                    ("COMPLETED", "FAILED", "NO DATA", "NOT CONFIGURED"),
                ):
                    column.metric(
                        status.title(),
                        sum(value == status for value in component_statuses.values()),
                    )
                timeline_rows = [
                    {
                        "component": name.replace("_", " ").title(),
                        **details,
                        "status": normalize_execution_status(details.get("status")),
                    }
                    for name, details in agent_statuses.items()
                    if isinstance(details, dict)
                ]
                with st.expander("Execution timeline", expanded=False):
                    if timeline_rows:
                        st.dataframe(
                            pd.DataFrame(timeline_rows),
                            width="stretch",
                            hide_index=True,
                            alt="Execution status, timestamps, and durations for this analysis",
                        )
            agent_cards = st.columns(3)
            for index, (agent_key, agent_name, description) in enumerate(
                AGENT_CATALOG
            ):
                status_data = agent_statuses.get(agent_key, {})
                status_value = status_data.get("status", "not recorded")
                agent_name_fragments = {
                    "code_review": "codereview",
                    "security": "security",
                    "architecture": "architecture",
                    "test_generation": "testgeneration",
                    "cicd": "cicdmonitoring",
                    "log_analysis": "loganalysis",
                    "documentation_rag": "documentation",
                    "issue_diagnosis": "diagnosis",
                    "report_generation": "report",
                }
                fragment = agent_name_fragments[agent_key]
                finding_count = int(
                    run_findings["agent_name"]
                    .astype(str)
                    .str.casefold()
                    .str.contains(fragment, regex=False)
                    .sum()
                )
                with agent_cards[index % 3].container(border=True):
                    st.markdown(f"**{agent_name}**")
                    st.caption(description)
                    normalized_status = normalize_execution_status(status_value)
                    if normalized_status == "COMPLETED":
                        st.success("Completed")
                    elif normalized_status == "FAILED":
                        st.error("Failed")
                    elif normalized_status == "SKIPPED":
                        st.info("Skipped")
                    elif normalized_status == "NO DATA":
                        st.info("No data")
                    elif normalized_status == "NOT CONFIGURED":
                        st.warning("Not configured")
                    elif normalized_status == "RUNNING":
                        st.info("Running")
                    else:
                        st.caption(normalized_status.title())
                    st.caption(f"{finding_count} stored finding(s)")

            agent_labels = [entry[1] for entry in AGENT_CATALOG]
            selected_agent_label = st.selectbox(
                "Inspect agent output",
                agent_labels,
                key="agent_center_selection",
            )
            selected_agent_key, _, selected_agent_description = next(
                entry for entry in AGENT_CATALOG if entry[1] == selected_agent_label
            )
            selected_agent_status = agent_statuses.get(selected_agent_key, {})
            selected_status = normalize_execution_status(
                selected_agent_status.get("status")
            )
            st.markdown(f"### {selected_agent_label}")
            st.caption(selected_agent_description)
            st.caption(execution_status_message(selected_status))
            if selected_status == "FAILED" and selected_agent_status.get("error"):
                st.error(selected_agent_status["error"])
            elif not selected_agent_status:
                st.info("This run did not store an execution status for this agent.")
            if selected_agent_status:
                st.caption(
                    f"Started: {selected_agent_status.get('started_at', 'Not recorded')} · "
                    f"Finished: {selected_agent_status.get('completed_at', 'Not recorded')} · "
                    f"Duration: {selected_agent_status.get('duration_ms', 'Not recorded')} ms"
                )

            repository_input = agent_integrations.get("repository", {})
            if selected_agent_key == "cicd":
                agent_output = agent_integrations.get("cicd", {})
            elif selected_agent_key == "documentation_rag":
                agent_output = agent_integrations.get("documentation", {})
            elif selected_agent_key == "issue_diagnosis":
                agent_output = agent_integrations.get("diagnosis", {})
            elif selected_agent_key == "test_generation":
                agent_output = agent_integrations.get("test_execution", [])
            elif selected_agent_key == "log_analysis":
                agent_output = agent_integrations.get("pipeline_log_sources", [])
            elif selected_agent_key == "code_review":
                agent_output = {
                    "findings": int(
                        run_findings["agent_name"]
                        .astype(str)
                        .str.casefold()
                        .str.contains("codereview", regex=False)
                        .sum()
                    )
                }
            elif selected_agent_key == "security":
                agent_output = {
                    "findings": int(
                        run_findings["agent_name"]
                        .astype(str)
                        .str.casefold()
                        .str.contains("security", regex=False)
                        .sum()
                    )
                }
            elif selected_agent_key == "architecture":
                agent_output = agent_run_data.get("architecture", {})
            else:
                agent_output = agent_run_data.get("artifacts", {}).get(
                    "report", {}
                ).get("content", {})
            with st.expander("Execution details", expanded=False):
                st.markdown("**Input**")
                st.json(
                    {
                        "project": agent_run_data.get("run", {}).get(
                            "project_name", "Not recorded"
                        ),
                        "repository_url": repository_input.get("url"),
                        "branch": repository_input.get("branch"),
                    }
                )
                st.markdown("**Output**")
                st.json(agent_output)
                if selected_agent_key == "documentation_rag" and selected_status == "FAILED":
                    st.markdown("**Suggested action**")
                    st.info(
                        "Start the configured local Ollama service and pull the embedding "
                        f"model ({settings.OLLAMA_EMBEDDING_MODEL}), then rerun analysis."
                    )
                elif selected_agent_key == "cicd" and selected_status == "FAILED":
                    st.markdown("**Suggested action**")
                    st.info(
                        "Check `gh auth status`, repository Actions permissions, and "
                        "the selected branch."
                    )

            agent_finding_fragment = agent_name_fragments[selected_agent_key]
            selected_agent_findings = run_findings[
                run_findings["agent_name"]
                .astype(str)
                .str.casefold()
                .str.contains(agent_finding_fragment, regex=False)
            ]
            if not selected_agent_findings.empty:
                st.dataframe(
                    selected_agent_findings[
                        [
                            "severity",
                            "title",
                            "file_path",
                            "line_number",
                            "recommended_fix",
                        ]
                    ],
                    width="stretch",
                    hide_index=True,
                    alt=f"Stored findings from {selected_agent_label}",
                )
            elif selected_agent_key not in {
                "documentation_rag",
                "issue_diagnosis",
                "report_generation",
            }:
                st.info("No findings from this agent were stored for the selected run.")

            if selected_agent_key == "cicd":
                cicd_output = agent_integrations.get("cicd", {})
                st.write(
                    f"GitHub Actions collection: {cicd_output.get('status', 'Not recorded')}"
                )
                if cicd_output.get("runs"):
                    st.dataframe(
                        pd.DataFrame(cicd_output["runs"]),
                        width="stretch",
                        hide_index=True,
                        alt="GitHub Actions runs recorded for this analysis",
                    )
            elif selected_agent_key == "test_generation":
                test_output = agent_integrations.get("test_execution", [])
                if test_output:
                    st.dataframe(
                        pd.DataFrame(test_output),
                        width="stretch",
                        hide_index=True,
                        alt="Generated-test execution results",
                    )
                else:
                    st.info("No test execution results were recorded.")
            elif selected_agent_key == "documentation_rag":
                matches = agent_integrations.get("documentation", {}).get(
                    "matches", []
                )
                if matches:
                    for match in matches:
                        with st.expander(match.get("source_path", "Retrieved document")):
                            st.write(match.get("content", ""))
                else:
                    st.info("No documentation passages were recorded for this run.")
            elif selected_agent_key == "issue_diagnosis":
                diagnosis_output = agent_integrations.get("diagnosis", {})
                correlations = diagnosis_output.get("correlations", [])
                candidates = diagnosis_output.get("root_cause_candidates", [])
                if correlations:
                    st.dataframe(
                        pd.DataFrame(correlations),
                        width="stretch",
                        hide_index=True,
                        alt="Finding correlations recorded for this analysis",
                    )
                if candidates:
                    st.warning(
                        "Candidate causes are correlations, not verified causal conclusions."
                    )
                    st.dataframe(
                        pd.DataFrame(candidates),
                        width="stretch",
                        hide_index=True,
                        alt="Candidate causes from same-file evidence",
                    )
                if not correlations and not candidates:
                    st.info("No correlated evidence was recorded.")
            elif selected_agent_key == "report_generation":
                report_artifact = agent_run_data.get("artifacts", {}).get(
                    "report", {}
                )
                report_content = report_artifact.get("content")
                if report_content:
                    st.json(report_content)
                else:
                    st.info("No consolidated report artifact was stored for this run.")
        except AnalysisDataError as exc:
            st.error(f"Could not load agent details: {exc}")

if selected_page == "New Analysis":
    st.subheader("Analyze a repository")
    st.caption(
        "Choose a source. Repository contents stay local; GitHub credentials are handled by the authenticated GitHub CLI."
    )
    source_type = st.radio(
        "Repository source",
        ("Local folder", "GitHub repository", "ZIP archive"),
        horizontal=True,
        key="analysis_source_type",
    )
    repository: Path | None = None
    github_repository: str | None = None
    github_branch: str | None = None
    repository_url_for_analysis: str | None = None
    project_name: str | None = None
    uploaded_archive = None
    if source_type == "Local folder":
        local_path = st.text_input(
            "Local repository path",
            value=str(settings.BASE_DIR),
            key="local_repository_path",
        )
    elif source_type == "GitHub repository":
        github_url = st.text_input(
            "GitHub repository URL",
            placeholder="https://github.com/owner/repository",
            key="github_repository_url",
        ).strip()
        try:
            github_repository = (
                parse_github_repository(github_url) if github_url else None
            )
        except ValueError as exc:
            st.error(str(exc))
        if github_repository:
            repository_url_for_analysis = (
                f"https://github.com/{github_repository}"
            )
            with st.container(border=True):
                st.markdown("**Repository preview**")
                st.write(f"`{repository_url_for_analysis}`")
                st.caption(
                    "Private repositories are accessed through `gh auth login`."
                )

            branch_cache_key = "github_branch_choices"
            branch_repository_key = "github_branch_repository"
            branch_error_key = "github_branch_error"
            if st.session_state.get(branch_repository_key) != github_repository:
                st.session_state.pop(branch_cache_key, None)
                st.session_state.pop(branch_error_key, None)
                st.session_state[branch_repository_key] = github_repository
            if st.button(
                "Load repository branches",
                key="load_github_branches",
                disabled=not github_repository,
            ):
                try:
                    st.session_state[branch_cache_key] = list_github_branches(
                        github_repository
                    )
                    st.session_state.pop(branch_error_key, None)
                except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                    st.session_state[branch_error_key] = (
                        f"{type(exc).__name__}: {exc}"
                    )
            if st.session_state.get(branch_error_key):
                st.warning(
                    "Branch listing is unavailable. You can still enter a branch manually. "
                    + st.session_state[branch_error_key]
                )
            branches = st.session_state.get(branch_cache_key, [])
            if branches and st.session_state.get(branch_repository_key) == github_repository:
                branch_choice = st.selectbox(
                    "Branch",
                    ["Repository default", *branches],
                    key="github_branch_choice",
                )
                github_branch = (
                    branch_choice if branch_choice != "Repository default" else None
                )
            else:
                branch_text = st.text_input(
                    "Branch (optional)",
                    placeholder="Leave blank to use the repository default",
                    key="github_branch_manual",
                ).strip()
                github_branch = branch_text or None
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
        placeholder="owner/repository or GitHub URL",
        key="cicd_repository",
        disabled=source_type == "GitHub repository",
    ).strip()
    if source_type != "GitHub repository" and ci_repository:
        try:
            github_repository = parse_github_repository(ci_repository)
        except ValueError as exc:
            st.error(f"GitHub Actions repository: {exc}")
            github_repository = None

    log_file = st.text_input(
        "Repository build or deployment log path (optional)",
        placeholder="Path to a log file inside the selected repository",
        key="analysis_log_path",
    ).strip()
    allow_external_log = st.checkbox(
        "I explicitly want to analyze an external application/runtime log",
        value=False,
        key="allow_external_application_log",
    )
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
    if st.button(
        "Analyze repository",
        type="primary",
        icon=":material/rocket_launch:",
        key="analyze_repository",
    ):
        try:
            if source_type == "Local folder":
                selected_repository = validate_local_repository(local_path)
                workspace = UserWorkspace(settings.DATA_DIR, auth_user_id)
                repository = workspace.create_repository_directory(selected_repository.name)
                shutil.copytree(selected_repository, repository, dirs_exist_ok=True)
                project_name = selected_repository.name
            elif source_type == "GitHub repository":
                if not github_repository:
                    raise ValueError(
                        "Enter a valid GitHub repository URL before analysis"
                    )
                with st.spinner("Cloning with the authenticated GitHub CLI..."):
                    workspace = UserWorkspace(settings.DATA_DIR, auth_user_id)
                    repository = clone_github_repository(
                        github_repository,
                        workspace.resolve_owned("repositories", "github"),
                        branch=github_branch,
                    )
                project_name = github_repository.rsplit("/", 1)[-1]
            else:
                if uploaded_archive is None:
                    raise ValueError(
                        "Choose a ZIP archive before starting the analysis"
                    )
                workspace = UserWorkspace(settings.DATA_DIR, auth_user_id)
                repository = workspace.extract_zip_owned(
                    uploaded_archive.getvalue(), "uploaded-project"
                )
                children = list(repository.iterdir())
                if len(children) == 1 and children[0].is_dir():
                    repository = children[0]
                project_name = repository.name

            if repository is None:
                raise ValueError("No repository source was selected")

            stages: dict[str, dict[str, Any]] = {}
            analysis_started_at = time.monotonic()
            progress_area = st.status(
                "Analysis progress",
                expanded=True,
            )
            with progress_area:
                progress = st.progress(
                    0,
                    text="Preparing analysis workflow",
                )
                stage_list = st.empty()

                def format_duration(duration_ms: Any) -> str:
                    if duration_ms is None:
                        return "Duration pending"
                    seconds = max(0, int(duration_ms) / 1000)
                    return f"{seconds:.1f}s"

                def render_monitor() -> None:
                    metrics = progress_metrics(stages)
                    running = current_running_stage(stages)
                    elapsed_seconds = max(0.0, time.monotonic() - analysis_started_at)
                    progress.progress(
                        metrics["percent"],
                        text=(
                            f"{metrics['terminal']} of {metrics['total']} stages finished · "
                            f"{metrics['percent']}% · {elapsed_seconds:.1f}s elapsed"
                        ),
                    )

                    status_colors = {
                        "PENDING": "#85769F",
                        "RUNNING": "#D946EF",
                        "COMPLETED": "#4ADE80",
                        "FAILED": "#FB7185",
                        "SKIPPED": "#85769F",
                    }
                    cards: list[str] = []
                    for stage in (item for item in stages.values() if item.get("kind") == "agent"):
                        status = stage["status"]
                        color = status_colors.get(status, "#85769F")
                        pulse = " dm-agent-running" if status == "RUNNING" else ""
                        error = stage.get("error")
                        if status == "RUNNING" and stage.get("started_at") is not None:
                            live_duration_ms = max(0, int((time.monotonic() - stage["started_at"]) * 1000))
                        else:
                            live_duration_ms = stage.get("duration_ms")
                        details = (
                            f"Duration: {format_duration(live_duration_ms)} · "
                            f"Findings: {stage.get('findings', 0)}"
                        )
                        if stage.get("detail_status"):
                            details += f" · Integration outcome: {stage['detail_status']}"
                        cards.append(
                            f'<div class="dm-agent-card{pulse}" style="--dm-agent-status:{color}">'
                            '<div class="dm-agent-card-head">'
                            f'<strong>{escape(stage["name"])}</strong>'
                            f'<span class="dm-agent-status">{escape(status.title())}</span>'
                            '</div>'
                            f'<div class="dm-agent-activity">{escape(stage["activity"])}</div>'
                            f'<div class="dm-agent-details">{escape(details)}</div>'
                            + (f'<div class="dm-agent-error">Error: {escape(str(error))}</div>' if error else "")
                            + '</div>'
                        )
                    stage_list.markdown(
                        '<div class="dm-agent-grid">' + "".join(cards) + '</div>',
                        unsafe_allow_html=True,
                    )

                def on_stage_completed(
                    node: str, stage_state: dict[str, Any]
                ) -> None:
                    event = stage_state.get("_execution_event")
                    if event == "workflow_started":
                        stages.update(
                            build_execution_stages(
                                stage_state.get("workflow_nodes", [])
                            )
                        )
                    elif event == "started":
                        mark_stage_started(stages, node)
                    elif event == "failed":
                        mark_stage_failed(
                            stages,
                            node,
                            str(stage_state.get("_execution_error") or "Workflow stage raised an exception."),
                        )
                    else:
                        mark_stage_completed(
                            stages,
                            node,
                            stage_state.get("agent_status", {}),
                            stage_state.get("findings", []),
                        )
                    render_monitor()

                render_monitor()
                repository_id = str(uuid.uuid4())
                workspace = UserWorkspace(settings.DATA_DIR, auth_user_id)
                workspace.register_repository(
                    settings.DB_PATH,
                    repository_id,
                    project_name or repository.name,
                    repository,
                    source_type,
                )
                result = trigger_analysis(
                    repository,
                    log_file or None,
                    github_repository=github_repository,
                    project_name=project_name,
                    repository_url=repository_url_for_analysis,
                    repository_branch=(
                        github_branch
                        if github_branch
                        else "Repository default"
                        if source_type == "GitHub repository"
                        else None
                    ),
                    progress_callback=on_stage_completed,
                    execute_generated_tests=execute_generated_tests,
                    allow_external_log=allow_external_log,
                    user_id=auth_user_id,
                    repository_id=repository_id,
                )
                render_monitor()
                progress_area.update(
                    label=(
                        "Analysis completed"
                        if result["status"] == "COMPLETED"
                        else "Analysis completed with unavailable or failed stages"
                    ),
                    state="complete",
                    expanded=False,
                )
            if result["status"] == "COMPLETED":
                st.session_state["dm_select_latest_after_analysis"] = True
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
            if isinstance(exc, ValueError):
                st.error(str(exc))
            else:
                st.error(f"Analysis failed: {type(exc).__name__}: {exc}")
    st.button(
        "Refresh database results",
        key="refresh_database_results",
        on_click=refresh_database_selection,
        args=(settings.DB_PATH, auth_user_id),
    )
