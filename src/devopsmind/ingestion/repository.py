from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import unicodedata
import uuid
import zipfile
import zlib
from pathlib import Path
from urllib.parse import urlsplit

from src.devopsmind.config import settings
from src.devopsmind.ingestion.file_parser import extract_zip
from src.devopsmind.utils.redaction import redact_sensitive_text

_REPOSITORY_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$"
)
_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def parse_github_repository(value: str) -> str:
    """Return a validated owner/repository identifier from a GitHub URL or slug."""
    candidate = value.strip()
    if _REPOSITORY_PATTERN.fullmatch(candidate):
        return candidate

    parsed = urlsplit(candidate)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Enter a public GitHub URL such as https://github.com/owner/repository"
        )

    parts = parsed.path.strip("/").split("/")
    if len(parts) != 2:
        raise ValueError(
            "GitHub repository URL must contain exactly an owner and repository"
        )
    repository = parts[1].removesuffix(".git")
    normalized = f"{parts[0]}/{repository}"
    if not _REPOSITORY_PATTERN.fullmatch(normalized):
        raise ValueError("GitHub URL contains an invalid owner or repository name")
    return normalized


def _validate_branch(branch: str | None) -> str | None:
    if branch is None or not branch.strip():
        return None
    candidate = branch.strip()
    components = candidate.split("/")
    if (
        len(candidate) > 255
        or not _BRANCH_PATTERN.fullmatch(candidate)
        or ".." in candidate
        or "@{" in candidate
        or candidate.endswith(("/", "."))
        or any(
            not component
            or component.startswith(".")
            or component.endswith(".lock")
            for component in components
        )
    ):
        raise ValueError("Enter a valid Git branch name")
    return candidate


def list_github_branches(
    repository: str, gh_executable: str = "gh"
) -> list[str]:
    """Fetch branch names through the user's authenticated GitHub CLI session."""
    repository = parse_github_repository(repository)
    result = subprocess.run(
        [
            gh_executable,
            "api",
            f"repos/{repository}/branches",
            "--paginate",
            "--jq",
            ".[].name",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        detail = redact_sensitive_text(result.stderr.strip()) or (
            "GitHub CLI returned a non-zero status"
        )
        raise RuntimeError(f"Could not retrieve GitHub branches: {detail}")
    branches = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    for branch in branches:
        _validate_branch(branch)
    if not branches:
        raise RuntimeError("GitHub returned no selectable branches for this repository")
    return branches


def normalize_local_repository_path(
    path: str | Path,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    """Sanitize and resolve a local repository path without altering directory names."""
    if not isinstance(path, (str, Path)):
        raise ValueError("The supplied folder path is invalid.")

    value = str(path).strip()
    while len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1].strip()

    value = "".join(
        character
        for character in value
        if unicodedata.category(character) != "Cf"
    ).strip()

    if not value:
        raise ValueError("The supplied folder path is invalid.")

    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return candidate

    relative_base = Path(base_dir or settings.BASE_DIR).expanduser()
    if not relative_base.is_absolute():
        relative_base = relative_base.resolve()
    return relative_base / candidate


def validate_local_repository(
    path: str | Path,
    *,
    base_dir: str | Path | None = None,
) -> Path:
    """Normalize and validate a local repository directory."""
    try:
        repository = normalize_local_repository_path(path, base_dir=base_dir).resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise ValueError("The selected folder does not exist.") from None
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"The supplied folder path is invalid: {exc}") from None

    if not repository.is_dir():
        raise ValueError("The selected path is not a directory.")

    if not os.access(repository, os.R_OK | os.X_OK):
        raise ValueError("The selected folder cannot be accessed.")

    return repository


def validate_repository_log(
    path: str | Path,
    repository_root: str | Path,
    *,
    allow_external: bool = False,
) -> tuple[Path, str]:
    """Resolve a log file and require explicit opt-in for paths outside the target repo."""
    repository = validate_local_repository(repository_root)
    try:
        log_file = Path(path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"Log path does not identify an existing file: {path}") from exc
    if not log_file.is_file():
        raise ValueError(f"Log path does not identify an existing file: {log_file}")
    if log_file.is_relative_to(repository):
        return log_file, "repository"
    if not allow_external:
        raise ValueError(
            "The selected log is outside the analyzed repository. Explicitly enable "
            "external application/runtime log analysis to include it."
        )
    return log_file, "external_application"


def import_zip_bytes(
    content: bytes,
    destination_root: str | Path,
    *,
    max_archive_bytes: int = 100_000_000,
) -> Path:
    if not content:
        raise ValueError("Uploaded ZIP archive is empty")
    if len(content) > max_archive_bytes:
        raise ValueError(
            f"Uploaded ZIP exceeds the {max_archive_bytes}-byte limit"
        )
    digest = hashlib.sha256(content).hexdigest()
    root = Path(destination_root).resolve()
    target = root / digest
    root.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if not target.is_dir():
            raise ValueError("Existing ZIP import destination is not a directory")
        return target

    with tempfile.TemporaryDirectory(prefix=".devopsmind-import-", dir=root) as temp_dir:
        temp_path = Path(temp_dir)
        archive = temp_path / "upload.zip"
        staging = temp_path / "extracted"
        archive.write_bytes(content)
        try:
            extract_zip(str(archive), str(staging))
        except (
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            RuntimeError,
            NotImplementedError,
            EOFError,
            zlib.error,
        ) as exc:
            raise ValueError(f"Uploaded file is not a valid supported ZIP: {exc}") from exc
        staging.replace(target)
    return target


def clone_github_repository(
    repository: str,
    destination_root: str | Path,
    gh_executable: str = "gh",
    branch: str | None = None,
) -> Path:
    repository = parse_github_repository(repository)
    branch = _validate_branch(branch)
    if not _REPOSITORY_PATTERN.fullmatch(repository):
        raise ValueError("GitHub repository must use the owner/repository format")

    root = Path(destination_root).resolve()
    branch_suffix = (
        f"__{hashlib.sha256(branch.encode()).hexdigest()[:10]}" if branch else ""
    )
    destination = root / (
        f"{repository.replace('/', '__')}{branch_suffix}__{uuid.uuid4().hex[:8]}"
    )
    root.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"Repository destination already exists: {destination}")

    with tempfile.TemporaryDirectory(
        prefix=".devopsmind-clone-", dir=root
    ) as temp_dir:
        staging = Path(temp_dir) / "repository"
        command = [gh_executable, "repo", "clone", repository, str(staging)]
        if branch:
            command.extend(["--", "--branch", branch, "--single-branch"])
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if result.returncode:
            detail = redact_sensitive_text(result.stderr.strip()) or (
                "GitHub CLI returned a non-zero status"
            )
            raise RuntimeError(f"Could not clone GitHub repository: {detail}")
        if not staging.is_dir():
            raise RuntimeError(
                "GitHub CLI reported success but the destination is missing"
            )
        staging.replace(destination)
    return destination


def imported_repository_root() -> Path:
    return settings.DATA_DIR / "imported_projects"
