from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

_SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}


def _normalize_path(value: Any) -> str:
    return str(value or "").replace("\\", "/").strip().casefold()


class IssueDiagnosisAgent:
    """Create evidence-backed correlations without presenting hypotheses as facts."""

    def analyze(
        self,
        findings: Sequence[Mapping[str, Any]],
        pipeline_runs: Sequence[Mapping[str, Any]] = (),
        knowledge_matches: Sequence[Mapping[str, Any]] = (),
        language_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        by_path: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for finding in findings:
            path = _normalize_path(finding.get("file_path"))
            if path:
                by_path[path].append(finding)

        links: list[dict[str, Any]] = []
        candidates: list[dict[str, Any]] = []
        for path, related in sorted(by_path.items()):
            if len(related) < 2:
                continue
            related_ids = [str(item.get("id") or "") for item in related]
            for left_index, source in enumerate(related):
                for target in related[left_index + 1 :]:
                    links.append(
                        {
                            "source_finding_id": str(source.get("id") or ""),
                            "target_finding_id": str(target.get("id") or ""),
                            "relation": "same_file",
                            "evidence": path,
                        }
                    )
            ranked = sorted(
                related,
                key=lambda item: (
                    _SEVERITY_ORDER.get(str(item.get("severity", "")).upper(), 5),
                    str(item.get("agent_name") or ""),
                    str(item.get("title") or ""),
                ),
            )
            candidates.append(
                {
                    "candidate_type": "shared_file_findings",
                    "candidate_finding_id": str(ranked[0].get("id") or ""),
                    "related_finding_ids": related_ids,
                    "evidence": {"file_path": path, "finding_count": len(related)},
                    "interpretation": (
                        "Potential root-cause candidate based on multiple agents reporting "
                        "the same file; this correlation is not proof of causation."
                    ),
                }
            )

        return {
            "status": "success",
            "language_context": {
                "languages": [
                    item.get("language")
                    for item in language_context.get("detected_languages", [])
                ],
                "frameworks": [
                    item.get("name")
                    for item in language_context.get("detected_frameworks", [])
                ],
                "project_types": language_context.get("project_types", []),
            } if language_context is not None else {},
            "root_cause_candidates": candidates,
            "correlations": links,
            "pipeline_failure_count": sum(
                1
                for run in pipeline_runs
                if str(run.get("conclusion") or "").casefold()
                in {"failure", "timed_out", "action_required"}
            ),
            "knowledge_context": [
                {
                    "source_path": match.get("source_path"),
                    "similarity": match.get("similarity"),
                }
                for match in knowledge_matches
            ],
        }
