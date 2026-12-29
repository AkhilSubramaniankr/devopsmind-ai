from pathlib import Path

import pytest

from src.devopsmind.ingestion.repository import validate_repository_log
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.finding_provenance import normalize_finding_provenance


def _finding(file_path: str, **extra: object) -> Finding:
    return Finding(
        id="finding-1",
        run_id="run-1",
        agent_name="CodeReviewAgent",
        severity="HIGH",
        file_path=file_path,
        title="Finding",
        description="Details",
        **extra,
    )


def test_findings_are_stored_relative_to_the_selected_repository(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "SmartCalc-Clean"
    source = repository / "src" / "calculator.py"
    source.parent.mkdir(parents=True)
    source.write_text("def add(a, b): return a + b\n", encoding="utf-8")

    finding = normalize_finding_provenance([_finding(str(source))], repository)[0]

    assert finding.file_path == "src/calculator.py"
    assert finding.absolute_file_path == str(source.resolve())
    assert finding.source_scope == "repository"


def test_unclassified_external_finding_path_is_rejected(tmp_path: Path) -> None:
    repository = tmp_path / "SmartCalc-Clean"
    repository.mkdir()
    with pytest.raises(ValueError, match="outside the selected repository"):
        normalize_finding_provenance(
            [_finding(str(tmp_path / "devopsmind-ai" / "logs" / "build_error.log"))],
            repository,
        )


def test_explicit_external_application_findings_remain_classified(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "SmartCalc-Clean"
    repository.mkdir()
    external_path = tmp_path / "devopsmind-ai" / "logs" / "build_error.log"

    finding = normalize_finding_provenance(
        [
            _finding(
                str(external_path),
                category="external_application_log",
                source_scope="external_application",
                evidence={"log_excerpt": "ERROR: test failed"},
            )
        ],
        repository,
    )[0]

    assert finding.file_path == str(external_path)
    assert finding.absolute_file_path == str(external_path)
    assert finding.source_scope == "external_application"
    assert finding.category == "external_application_log"


def test_log_paths_require_repository_scope_or_explicit_external_opt_in(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "SmartCalc-Clean"
    repository.mkdir()
    repository_log = repository / "build.log"
    repository_log.write_text("ERROR: test failed", encoding="utf-8")
    application_log = tmp_path / "devopsmind-ai" / "logs" / "build_error.log"
    application_log.parent.mkdir(parents=True)
    application_log.write_text("ERROR: app failed", encoding="utf-8")

    assert validate_repository_log(repository_log, repository) == (
        repository_log.resolve(),
        "repository",
    )
    with pytest.raises(ValueError, match="outside the analyzed repository"):
        validate_repository_log(application_log, repository)
    assert validate_repository_log(
        application_log, repository, allow_external=True
    ) == (application_log.resolve(), "external_application")
