from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from pathlib import Path


_SAFE_PART = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class UserWorkspace:
    def __init__(self, base_dir: str | Path, user_id: str) -> None:
        if not _SAFE_PART.fullmatch(user_id):
            raise ValueError("Invalid internal user ID")
        self.base_dir = Path(base_dir).resolve()
        self.user_id = user_id
        self.root = (self.base_dir / "users" / user_id).resolve()
        for name in ("repositories", "analyses", "reports", "logs", "rag", "artifacts", "tmp"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def resolve_owned(self, category: str, relative_path: str | Path) -> Path:
        if category not in {"repositories", "analyses", "reports", "logs", "rag", "artifacts", "tmp"}:
            raise ValueError("Invalid workspace category")
        candidate = (self.root / category / Path(relative_path)).resolve()
        allowed = (self.root / category).resolve()
        if candidate != allowed and allowed not in candidate.parents:
            raise PermissionError("Path escapes the user workspace")
        return candidate

    def create_repository_directory(self, name: str) -> Path:
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", name).strip("._")[:80] or "repository"
        destination = self.resolve_owned("repositories", f"{safe_name}-{uuid.uuid4().hex[:8]}")
        destination.mkdir(parents=False)
        return destination

    def extract_zip_owned(self, content: bytes, name: str, max_bytes: int = 100_000_000) -> Path:
        if len(content) > max_bytes:
            raise ValueError("Uploaded ZIP archive exceeds the size limit")
        repository = self.create_repository_directory(name)
        staging_parent = self.resolve_owned("tmp", uuid.uuid4().hex)
        staging_parent.mkdir()
        archive = staging_parent / "upload.zip"
        archive.write_bytes(content)
        try:
            with zipfile.ZipFile(archive, "r") as zf:
                for member in zf.infolist():
                    if member.file_size > max_bytes:
                        raise ValueError("ZIP member exceeds the size limit")
                    member_path = (staging_parent / member.filename).resolve()
                    if staging_parent not in member_path.parents:
                        raise ValueError("ZIP path traversal detected")
                    if member.filename.endswith(("/", "\\")):
                        member_path.mkdir(parents=True, exist_ok=True)
                        continue
                    member_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as source, member_path.open("wb") as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
            if staging_parent != repository:
                for item in staging_parent.iterdir():
                    if item.name == "upload.zip":
                        continue
                    destination = repository / item.name
                    if item.is_dir():
                        shutil.copytree(item, destination, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, destination)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, OSError):
            shutil.rmtree(repository, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(staging_parent, ignore_errors=True)
        return repository

    def register_repository(self, db_path: str | Path, repository_id: str, name: str, path: Path, source_type: str) -> None:
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        with sqlite3.connect(db_path, timeout=10) as connection:
            connection.execute(
                """INSERT INTO repositories
                   (repository_id, user_id, name, path, source_type, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (repository_id, self.user_id, name, str(path.resolve()), source_type, now, now),
            )

    def verify_repository(self, db_path: str | Path, repository_id: str) -> dict | None:
        with sqlite3.connect(db_path, timeout=10) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM repositories WHERE repository_id=? AND user_id=?",
                (repository_id, self.user_id),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        path = Path(result["path"]).resolve()
        if not path.is_relative_to(self.root):
            return None
        return result
