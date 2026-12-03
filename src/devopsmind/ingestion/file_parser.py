import os
import stat
import zipfile
from pathlib import Path
from typing import Any

import pathspec

DEFAULT_EXCLUSIONS = [
    ".git/",
    ".venv/",
    "venv/",
    "node_modules/",
    "__pycache__/",
    "*.pyc",
    "*.pyo",
    ".pytest_cache/",
    ".mypy_cache/",
    "dist/",
    "build/",
]


def load_gitignore_patterns(repo_path: Path) -> pathspec.PathSpec:
    """Loads .gitignore patterns along with default exclusions."""
    patterns = list(DEFAULT_EXCLUSIONS)
    gitignore_file = repo_path / ".gitignore"
    if gitignore_file.exists():
        with open(gitignore_file, "r", encoding="utf-8", errors="ignore") as f:
            patterns.extend(f.readlines())
    return pathspec.PathSpec.from_lines("gitignore", patterns)


def extract_zip(
    zip_path: str,
    extract_to: str,
    *,
    max_files: int = 10_000,
    max_uncompressed_bytes: int = 1_073_741_824,
) -> Path:
    """Extract a ZIP after rejecting traversal, symlinks, and oversized archives."""
    target_dir = Path(extract_to)
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_target = target_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zip_ref:
        entries = zip_ref.infolist()
        if len(entries) > max_files:
            raise ValueError(f"ZIP contains more than {max_files} entries")

        total_size = sum(entry.file_size for entry in entries)
        if total_size > max_uncompressed_bytes:
            raise ValueError(
                f"ZIP expands beyond the {max_uncompressed_bytes}-byte limit"
            )

        for entry in entries:
            raw_name = entry.filename
            if "\x00" in raw_name or "\\" in raw_name:
                raise ValueError(f"ZIP contains an invalid path: {raw_name!r}")
            member = Path(raw_name)
            if member.is_absolute() or any(part in {"..", ""} for part in member.parts):
                raise ValueError(f"ZIP contains a path traversal entry: {raw_name!r}")
            destination = (resolved_target / member).resolve()
            if not destination.is_relative_to(resolved_target):
                raise ValueError(
                    f"ZIP entry escapes extraction directory: {raw_name!r}"
                )
            mode = entry.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError(f"ZIP symlink entries are not allowed: {raw_name!r}")

        zip_ref.extractall(resolved_target)
    return target_dir


def scan_repository(
    repo_path: str, *, max_files: int | None = None
) -> list[dict[str, Any]]:
    """Scans the repository directory and returns a list of valid source files."""
    base_path = Path(repo_path).resolve()
    spec = load_gitignore_patterns(base_path)

    file_inventory = []

    for root, dirs, files in os.walk(base_path):
        rel_root = Path(root).relative_to(base_path)
        relative_directory = "" if str(rel_root) == "." else rel_root.as_posix()

        # Prune ignored directories in-place
        dirs[:] = [
            d
            for d in dirs
            if not (Path(root) / d).is_symlink()
            and not spec.match_file(
                f"{relative_directory + '/' if relative_directory else ''}{d}/"
            )
        ]

        for file in files:
            rel_file_path = (
                f"{relative_directory}/{file}" if relative_directory else file
            )
            full_path = base_path / rel_file_path
            if not full_path.is_symlink() and not spec.match_file(rel_file_path):
                file_inventory.append(
                    {
                        "relative_path": rel_file_path,
                        "full_path": str(full_path),
                        "extension": full_path.suffix.lower(),
                        "size_bytes": full_path.stat().st_size,
                    }
                )
                if max_files is not None and len(file_inventory) > max_files:
                    raise ValueError(f"Repository contains more than {max_files} files")

    return file_inventory
