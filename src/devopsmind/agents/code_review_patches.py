from __future__ import annotations

import os
import hashlib
import sqlite3
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from src.devopsmind.storage.workspace import UserWorkspace


def apply_review_patch(
    db_path: str | Path,
    *,
    user_id: str,
    run_id: str,
    file_path: str,
    original_code: str,
    replacement_code: str,
    reviewed_sha256: str,
    confirmed: bool,
) -> tuple[Path, Path]:
    """Apply one confirmed replacement after ownership and source-version checks."""
    if not confirmed:
        raise PermissionError("Explicit user confirmation is required to apply a patch.")
    if not original_code:
        raise ValueError("An empty source selection cannot be patched safely.")
    relative = PurePosixPath(file_path.replace("\\", "/"))
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Patch path must be a normalized repository-relative path.")

    database = Path(db_path).resolve()
    with sqlite3.connect(database, timeout=5) as connection:
        row = connection.execute(
            """SELECT a.repository_id, r.path
               FROM analysis_runs AS a
               JOIN repositories AS r ON r.repository_id = a.repository_id
               WHERE a.run_id = ? AND a.user_id = ? AND r.user_id = ?""",
            (run_id, user_id, user_id),
        ).fetchone()
    if row is None:
        raise PermissionError("The selected analysis or repository is not owned by this user.")

    repository_id, registered_path = row
    repository_root = Path(registered_path).resolve(strict=True)
    if not repository_root.is_dir():
        raise PermissionError("The registered repository path is unavailable.")
    workspace = UserWorkspace(database.parent, user_id)
    repository = workspace.verify_repository(database, str(repository_id))
    if repository is None or Path(repository["path"]).resolve() != repository_root:
        raise PermissionError("Repository ownership could not be verified.")

    candidate = repository_root.joinpath(*relative.parts)
    probe = repository_root
    for part in relative.parts:
        probe = probe / part
        if probe.is_symlink():
            raise PermissionError("Symbolic links cannot be patched.")
    path = candidate.resolve(strict=True)
    if path != repository_root and repository_root not in path.parents:
        raise PermissionError("Patch target escapes the owned repository.")
    if not path.is_file():
        raise ValueError("Patch target is not a regular file.")

    original_bytes = path.read_bytes()
    if hashlib.sha256(original_bytes).hexdigest() != reviewed_sha256:
        raise RuntimeError("The source file changed after review; rerun analysis before patching.")
    has_bom = original_bytes.startswith(b"\xef\xbb\xbf")
    try:
        current_text = original_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("Patch application supports UTF-8 source files only.") from exc
    occurrences = current_text.count(original_code)
    if occurrences != 1:
        raise RuntimeError(
            "The reviewed source snippet is no longer unique; inspect the patch and rerun analysis."
        )

    newline = "\r\n" if b"\r\n" in original_bytes else "\n"
    normalized_replacement = replacement_code.replace("\r\n", "\n").replace("\r", "\n")
    if newline != "\n":
        normalized_replacement = normalized_replacement.replace("\n", newline)
    updated_text = current_text.replace(original_code, normalized_replacement, 1)
    updated_bytes = updated_text.encode("utf-8-sig" if has_bom else "utf-8")

    backup_root = workspace.resolve_owned(
        "artifacts", Path("patch_backups") / run_id
    )
    backup_root.mkdir(parents=True, exist_ok=True)
    backup_path = backup_root / f"{uuid.uuid4().hex}-{path.name}.bak"
    backup_path.write_bytes(original_bytes)

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False
        ) as temporary:
            temporary.write(updated_bytes)
            temporary.flush()
            os.fsync(temporary.fileno())
            temporary_path = Path(temporary.name)
        os.replace(temporary_path, path)
    except OSError:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        raise
    return path, backup_path
