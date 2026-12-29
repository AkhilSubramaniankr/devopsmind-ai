from __future__ import annotations

SEVERITY_COLORS = {
    "CRITICAL": ("#EF4444", "rgba(239, 68, 68, .12)"),
    "HIGH": ("#F97316", "rgba(249, 115, 22, .12)"),
    "MEDIUM": ("#EAB308", "rgba(234, 179, 8, .14)"),
    "LOW": ("#3B82F6", "rgba(59, 130, 246, .12)"),
    "INFO": ("#06B6D4", "rgba(6, 182, 212, .12)"),
    "SUCCESS": ("#22C55E", "rgba(34, 197, 94, .12)"),
}


def normalize_severity(severity: object) -> str:
    value = str(severity or "INFO").strip().upper()
    return value if value in SEVERITY_COLORS else "INFO"


def severity_badge(severity: object) -> str:
    normalized = normalize_severity(severity)
    foreground, background = SEVERITY_COLORS[normalized]
    return (
        f'<span class="dm-badge" style="color:{foreground};'
        f'background:{background};border:1px solid {foreground}55">'
        f'{normalized}</span>'
    )


def severity_card(label: str, count: int, severity: str) -> str:
    foreground, background = SEVERITY_COLORS[normalize_severity(severity)]
    return (
        '<div class="dm-kpi" '
        f'style="--dm-kpi-color:{foreground};--dm-kpi-bg:{background};'
        f'--dm-kpi-border:{foreground}55">'
        f'<div class="dm-kpi-label">{label}</div>'
        f'<div class="dm-kpi-value">{count}</div>'
        '</div>'
    )
