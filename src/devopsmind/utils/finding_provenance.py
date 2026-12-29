from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from src.devopsmind.schemas.findings import Finding

EXTERNAL_SCOPES = {"external_application", "external_ci"}


def normalize_finding_provenance(
    findings: list[Finding], target_root: str | Path
) -> list[Finding]:
    """Keep local finding paths repository-relative and classify allowed external sources."""
    root = Path(target_root).resolve(strict=False)
    normalized: list[Finding] = []
    for finding in findings:
        values = finding.model_dump()
        file_path = str(values.get("file_path") or "").strip()
        if not file_path:
            normalized.append(finding)
            continue
        source_scope = str(values.get("source_scope") or "").casefold()
        parsed = urlparse(file_path)

        if source_scope in EXTERNAL_SCOPES:
            values["category"] = values.get("category") or (
                "external_application_log"
                if source_scope == "external_application"
                else "external_ci"
            )
            if Path(file_path).is_absolute():
                values["absolute_file_path"] = file_path
            normalized.append(Finding.model_validate(values))
            continue

        if parsed.scheme in {"http", "https"}:
            raise ValueError(
                f"Finding {finding.id} has an external URL path without an explicit "
                "external source classification"
            )

        path = Path(file_path).expanduser()
        candidate = path.resolve(strict=False) if path.is_absolute() else (root / path).resolve(strict=False)
        try:
            relative_path = candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(
                f"Finding {finding.id} refers to a file outside the selected repository "
                "without an external source classification"
            ) from exc

        values["absolute_file_path"] = str(candidate)
        values["file_path"] = relative_path.as_posix()
        values["source_scope"] = "repository"
        normalized.append(Finding.model_validate(values))

    return normalized
