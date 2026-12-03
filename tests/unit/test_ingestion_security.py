import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from src.devopsmind.ingestion.file_parser import extract_zip, scan_repository
from src.devopsmind.ingestion.repository import (
    clone_github_repository,
    import_zip_bytes,
    validate_local_repository,
)


def test_extract_zip_accepts_normal_project_archive(tmp_path: Path) -> None:
    archive = tmp_path / "project.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("project/README.md", "Project docs")
        bundle.writestr("project/src/app.py", "print('safe')\n")

    extracted = extract_zip(str(archive), str(tmp_path / "extracted"))

    assert (extracted / "project" / "README.md").read_text(
        encoding="utf-8"
    ) == "Project docs"
    assert (extracted / "project" / "src" / "app.py").is_file()


@pytest.mark.parametrize(
    "filename", ["../outside.txt", "/outside.txt", "C:/outside.txt"]
)
def test_extract_zip_rejects_traversal_paths(tmp_path: Path, filename: str) -> None:
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(filename, "must not escape")

    with pytest.raises(ValueError, match="path|escapes"):
        extract_zip(str(archive), str(tmp_path / "output"))

    assert not (tmp_path / "outside.txt").exists()


def test_extract_zip_rejects_symlink_entries_and_resource_overages(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "symlink.zip"
    info = zipfile.ZipInfo("project/link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(info, "../../outside")

    with pytest.raises(ValueError, match="symlink"):
        extract_zip(str(archive), str(tmp_path / "output"))

    with pytest.raises(ValueError, match="entries"):
        extract_zip(str(archive), str(tmp_path / "limited"), max_files=0)


def test_repository_scan_does_not_follow_symlinked_files(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("secret = True\n", encoding="utf-8")
    try:
        (project / "linked.py").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Windows symlink permission is unavailable: {exc}")

    assert scan_repository(str(project)) == []


def test_import_zip_bytes_uses_content_addressed_directory(tmp_path: Path) -> None:
    archive_bytes_path = tmp_path / "source.zip"
    with zipfile.ZipFile(archive_bytes_path, "w") as bundle:
        bundle.writestr("README.md", "Local")
    content = archive_bytes_path.read_bytes()

    first = import_zip_bytes(content, tmp_path / "imports")
    second = import_zip_bytes(content, tmp_path / "imports")

    assert first == second
    assert (first / "README.md").read_text(encoding="utf-8") == "Local"


def test_validate_local_repository_requires_directory(tmp_path: Path) -> None:
    assert validate_local_repository(tmp_path) == tmp_path.resolve()
    file_path = tmp_path / "not-a-directory"
    file_path.write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="directory"):
        validate_local_repository(file_path)


def test_clone_github_repository_uses_gh_without_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.devopsmind.ingestion.repository as repository_module

    def fake_run(
        command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        Path(command[-1]).mkdir()
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(repository_module.subprocess, "run", fake_run)

    destination = clone_github_repository("owner/project", tmp_path / "clones")

    assert destination.is_dir()


def test_clone_github_repository_rejects_untrusted_repository_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.devopsmind.ingestion.repository as repository_module

    monkeypatch.setattr(
        repository_module.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("clone must not run"),
    )
    with pytest.raises(ValueError, match="owner/repository"):
        clone_github_repository("owner/project; whoami", tmp_path)
