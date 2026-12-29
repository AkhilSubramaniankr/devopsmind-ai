from __future__ import annotations

DARK_TOKENS = {
    "bg_primary": "#100D20",
    "bg_secondary": "#17122B",
    "bg_card": "#24163F",
    "bg_elevated": "#30204F",
    "border": "#493078",
    "text_primary": "#F5F0FF",
    "text_secondary": "#B9A9D1",
    "accent": "#D946EF",
}

def plotly_theme_config(theme: str = "Dark") -> dict[str, str]:
    """Return the permanent dark Plotly layout defaults."""
    return {
        "template": "plotly_dark",
        "paper_bgcolor": "#100D20",
        "plot_bgcolor": "#100D20",
        "font_color": "#F5F0FF",
    }


def theme_css(theme: str = "Dark") -> str:
    tokens = DARK_TOKENS
    variables = "\n".join(f"--dm-{key.replace('_', '-')}: {value};" for key, value in tokens.items())
    card_background = tokens["bg_card"]
    elevated = tokens["bg_elevated"]
    border = tokens["border"]
    text = tokens["text_primary"]
    muted = tokens["text_secondary"]
    accent = tokens["accent"]
    return f"""
    <style>
    :root {{{variables}
    }}
    html, body, .stApp {{
        background: var(--dm-bg-primary) !important;
        color: var(--dm-text-primary) !important;
    }}
    [data-testid="stMainBlockContainer"] {{
        max-width: 1540px;
        padding: 1.25rem 2rem 3rem;
    }}
    [data-testid="stHeader"] {{
        background: var(--dm-bg-primary) !important;
        border-bottom: 1px solid var(--dm-border);
    }}
    [data-testid="stToolbar"] {{ background: transparent !important; }}
    [data-testid="stSidebar"] {{
        background: {tokens["bg_secondary"]} !important;
        border-right: 1px solid {border};
    }}
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] {{ color: {text}; }}
    [data-testid="stSidebar"] label {{ color: {text} !important; }}
    .dm-sidebar-brand {{
        display: flex;
        align-items: center;
        gap: .75rem;
        padding: .3rem .1rem .75rem;
    }}
    .dm-sidebar-mark {{
        display: grid;
        place-items: center;
        width: 2.45rem;
        height: 2.45rem;
        border: 1px solid {border};
        border-radius: 12px;
        background: linear-gradient(145deg, {card_background}, {elevated});
        color: {accent};
        font-size: .82rem;
        font-weight: 850;
        letter-spacing: .04em;
    }}
    .dm-sidebar-brand strong {{ display: block; color: {text}; font-size: .96rem; }}
    .dm-sidebar-brand small {{
        display: block;
        margin-top: .13rem;
        color: {muted};
        font-size: .57rem;
        font-weight: 750;
        letter-spacing: .11em;
    }}
    .dm-sidebar-context-label, .dm-nav-group-label {{
        margin: .7rem .1rem .25rem;
        color: {muted};
        font-size: .65rem;
        font-weight: 800;
        letter-spacing: .12em;
        text-transform: uppercase;
    }}
    .dm-sidebar-divider {{ border-top: 1px solid {border}; margin: .7rem 0 .45rem; }}
    [data-testid="stSidebar"] div[data-testid="stButton"] > button {{
        justify-content: flex-start;
        text-align: left;
        min-height: 2.65rem;
        padding-left: .72rem;
        font-size: .88rem;
        transition: background .16s ease, border-color .16s ease, color .16s ease;
    }}
    [data-testid="stSidebar"] div[data-testid="stButton"] > button[kind="secondary"] {{
        border-color: transparent;
        background: transparent;
        color: {muted};
    }}
    [data-testid="stSidebar"] div[data-testid="stButton"] > button[kind="secondary"]:hover {{
        border-color: {border};
        background: {card_background};
        color: {text};
    }}
    [data-testid="stSidebar"] div[data-testid="stButton"] > button[kind="primary"] {{
        border-color: {accent};
        background: linear-gradient(110deg, #7138C8, {accent});
        color: #FFFFFF;
    }}
    [data-testid="stAppViewContainer"] {{ background: var(--dm-bg-primary) !important; }}
    [data-testid="stApp"] {{ background: var(--dm-bg-primary) !important; }}
    [data-testid="stTabs"] {{ border-bottom: 1px solid {border}; gap: .25rem; }}
    [data-testid="stTabs"] button {{
        min-height: 56px;
        padding: 0 1rem;
        border-radius: 10px 10px 0 0;
        font-size: .94rem;
        font-weight: 650;
        color: {muted};
        transition: color .16s ease, background .16s ease, border-color .16s ease;
    }}
    [data-testid="stTabs"] button:hover {{ color: {accent}; background: {elevated}; }}
    [data-testid="stTabs"] button[aria-selected="true"] {{
        color: {text};
        background: {card_background};
        border-bottom: 3px solid {accent};
    }}
    [data-testid="stMetric"] {{
        border: 1px solid {border};
        border-radius: 14px;
        padding: 1rem 1.1rem;
        background: {card_background};
        min-height: 112px;
        box-shadow: 0 8px 24px rgba(2, 8, 23, .08);
    }}
    [data-testid="stMetricLabel"] {{ color: {muted}; font-weight: 650; }}
    [data-testid="stMetricValue"] {{
        color: {text};
        font-size: clamp(1.25rem, 1.8vw, 1.85rem);
        line-height: 1.15;
        letter-spacing: -.025em;
    }}
    [data-testid="stVerticalBlockBorderWrapper"] {{
        border: 1px solid {border};
        border-radius: 16px;
        background: {card_background};
        box-shadow: 0 10px 28px rgba(2, 8, 23, .06);
    }}
    [data-testid="stDataFrame"] {{ border: 1px solid {border}; border-radius: 12px; overflow: hidden; }}
    [data-testid="stExpander"] {{ border: 1px solid {border}; background: {card_background}; border-radius: 12px; }}
    [data-testid="stCodeBlock"] {{ border: 1px solid {border}; background: {tokens["bg_elevated"]}; }}
    [data-testid="stAlert"] {{ border: 1px solid {border}; color: {text}; }}
    [data-baseweb="input"] {{ background: {card_background} !important; color: {text} !important; }}
    textarea, input {{ color: {text} !important; }}
    [data-baseweb="select"] > div {{ background: {card_background} !important; border-color: {border} !important; }}
    div[data-testid="stButton"] > button,
    div[data-testid="stDownloadButton"] > button {{
        min-height: 42px;
        border-radius: 10px;
        border: 1px solid {border};
        background: {elevated};
        color: {text};
        font-weight: 650;
        transition: transform .16s ease, border-color .16s ease, background .16s ease;
    }}
    div[data-testid="stButton"] > button:hover,
    div[data-testid="stDownloadButton"] > button:hover {{
        transform: translateY(-1px);
        border-color: {accent};
        background: {card_background};
    }}
    [data-testid="stSidebar"] div[data-testid="stButton"] > button[kind="primary"]:hover {{
        background: linear-gradient(110deg, #7138C8, {accent});
    }}
    .dm-header {{
        display: flex;
        align-items: flex-end;
        justify-content: space-between;
        gap: 1rem;
        margin: .25rem 0 1.15rem;
    }}
    .dm-eyebrow {{ color: {accent}; font-size: .76rem; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; }}
    .dm-title {{ color: {text}; font-size: 2.25rem; line-height: 1.05; font-weight: 780; letter-spacing: -.045em; margin: .15rem 0; }}
    .dm-subtitle {{ color: {muted}; margin: 0; max-width: 760px; }}
    .dm-kpi-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: .75rem; }}
    .dm-kpi {{ border: 1px solid var(--dm-kpi-border); background: var(--dm-kpi-bg); border-radius: 14px; padding: 1rem; min-height: 118px; }}
    .dm-kpi-label {{ color: {muted}; font-size: .78rem; font-weight: 720; letter-spacing: .04em; text-transform: uppercase; }}
    .dm-kpi-value {{ color: var(--dm-kpi-color); font-size: 2rem; line-height: 1.1; font-weight: 800; margin-top: .35rem; }}
    .dm-badge {{ display: inline-flex; align-items: center; border-radius: 999px; padding: .28rem .58rem; font-size: .72rem; font-weight: 800; letter-spacing: .02em; }}
    .dm-agent-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .75rem; margin-top: .75rem; }}
    .dm-agent-card {{
        border: 1px solid {border};
        border-left: 4px solid var(--dm-agent-status);
        border-radius: 12px;
        background: {card_background};
        padding: .85rem;
        min-height: 132px;
    }}
    .dm-agent-card.dm-agent-running {{
        border-color: var(--dm-agent-status);
        box-shadow: 0 0 18px rgba(217, 70, 239, .18);
    }}
    .dm-agent-card-head {{ display: flex; align-items: center; justify-content: space-between; gap: .75rem; }}
    .dm-agent-card-head strong {{ color: {text}; }}
    .dm-agent-status {{ color: var(--dm-agent-status); font-size: .72rem; font-weight: 800; letter-spacing: .06em; }}
    .dm-agent-activity {{ color: {muted}; margin-top: .5rem; min-height: 2.2rem; }}
    .dm-agent-details {{ color: {text}; font-size: .82rem; margin-top: .55rem; }}
    .dm-agent-error {{ color: #FB7185; margin-top: .55rem; font-size: .82rem; word-break: break-word; }}
    @media (max-width: 900px) {{
        [data-testid="stMainBlockContainer"] {{ padding-left: 1rem; padding-right: 1rem; }}
        [data-testid="stTabs"] {{ overflow-x: auto; }}
        [data-testid="stTabs"] button {{ min-width: max-content; }}
        .dm-kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
        .dm-header {{ align-items: flex-start; }}
        .dm-title {{ font-size: 1.75rem; }}
    }}
    @media (max-width: 900px) {{ .dm-agent-grid {{ grid-template-columns: 1fr; }} }}
    @media (max-width: 540px) {{ .dm-kpi-grid {{ grid-template-columns: 1fr; }} }}
    @media (prefers-reduced-motion: reduce) {{ *, *::before, *::after {{ transition-duration: .01ms !important; }} }}
    </style>
    """
