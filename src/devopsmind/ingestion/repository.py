from __future__ import annotations

import hashlib
import re
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path

from src.devopsmind.config import settings
from src.devopsmind.ingestion.file_parser import extract_zip

_REPOSITORY_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$"
)


def validate_local_repository(path: str | Path) -> Path:
    repository = Path(path).expanduser().resolve(strict=True)
    if not repository.is_dir():
        raise ValueError("Selected repository path must be a directory")
    return repository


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
) -> Path:
    if not _REPOSITORY_PATTERN.fullmatch(repository):
        raise ValueError("GitHub repository must use the owner/repository format")

    root = Path(destination_root).resolve()
    destination = root / repository.replace("/", "__")
    root.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(f"Repository destination already exists: {destination}")

    with tempfile.TemporaryDirectory(
        prefix=".devopsmind-clone-", dir=root
    ) as temp_dir:
        staging = Path(temp_dir) / "repository"
        result = subprocess.run(
            [gh_executable, "repo", "clone", repository, str(staging)],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if result.returncode:
            detail = result.stderr.strip() or "GitHub CLI returned a non-zero status"
            raise RuntimeError(f"Could not clone GitHub repository: {detail}")
        if not staging.is_dir():
            raise RuntimeError(
                "GitHub CLI reported success but the destination is missing"
            )
        staging.replace(destination)
    return destination


def imported_repository_root() -> Path:
    return settings.DATA_DIR / "imported_projects"
