from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from src.devopsmind.analysis_reporting import (
    build_analysis_report,
    generate_json_report,
    generate_markdown_report,
)


class ReportGenerationAgent:
    """Render reports from structured results collected for one analysis run."""

    def generate(
        self,
        run: Mapping[str, Any],
        findings: Sequence[Mapping[str, Any]],
        architecture: Mapping[str, Any] | None,
        integrations: Mapping[str, Any],
    ) -> dict[str, Any]:
        report = build_analysis_report(run, findings, architecture, integrations)
        markdown, json_text = self.render(report)
        return {
            "data": report,
            "markdown": markdown,
            "json": json_text,
        }

    @staticmethod
    def render(report: Mapping[str, Any]) -> tuple[str, str]:
        return generate_markdown_report(report), generate_json_report(report)
