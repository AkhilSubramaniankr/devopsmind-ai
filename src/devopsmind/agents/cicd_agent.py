from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

import yaml

from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text

_REPOSITORY_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$"
)
_RUN_FIELDS = (
    "databaseId",
    "workflowName",
    "displayTitle",
    "status",
    "conclusion",
    "event",
    "createdAt",
    "updatedAt",
    "url",
)
_MAX_FAILED_LOGS = 3
_MAX_LOG_BYTES = 100_000


class CICDMonitoringAgent:
    """Read GitHub Actions run metadata through the authenticated GitHub CLI."""

    def __init__(self, run_id: str, gh_executable: str = "gh") -> None:
        self.run_id = run_id
        self.gh_executable = gh_executable

    @staticmethod
    def discover_workflows(repository_path: str | Path) -> list[dict[str, str]]:
        root = Path(repository_path).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Repository path must be a directory")
        workflow_dir = root / ".github" / "workflows"
        if not workflow_dir.exists():
            return []
        if workflow_dir.is_symlink() or not workflow_dir.resolve().is_relative_to(root):
            raise ValueError("GitHub workflow directory must stay inside the repository")

        workflows: list[dict[str, str]] = []
        for path in sorted(workflow_dir.iterdir()):
            if (
                path.suffix.casefold() not in {".yml", ".yaml"}
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, yaml.YAMLError) as exc:
                raise ValueError(
                    f"Could not read GitHub workflow {path.relative_to(root)}: {exc}"
                ) from exc
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("jobs"), dict)
                or not (data.get("on") is not None or data.get(True) is not None)
            ):
                raise ValueError(
                    f"GitHub workflow {path.relative_to(root)} is missing valid 'on' or 'jobs' configuration"
                )
            workflows.append(
                {
                    "name": str(data.get("name") or path.stem),
                    "path": path.relative_to(root).as_posix(),
                }
            )
        return workflows

    def analyze(
        self,
        repository: str | None,
        repository_path: str | Path | None = None,
        branch: str | None = None,
    ) -> dict[str, Any]:
        workflows: list[dict[str, str]] = []
        if repository_path is not None:
            workflows = self.discover_workflows(repository_path)
            if not workflows:
                return {
                    "status": "NOT CONFIGURED",
                    "reason": "NO_WORKFLOWS",
                    "repository": repository,
                    "branch": branch,
                    "workflows": [],
                    "workflow_count": 0,
                    "runs": [],
                    "failed_logs": [],
                    "findings": [],
                    "error": None,
                }
        if not repository:
            return {
                "status": "NOT CONFIGURED",
                "reason": "REPOSITORY_NOT_CONFIGURED",
                "repository": None,
                "branch": branch,
                "workflows": workflows,
                "workflow_count": len(workflows),
                "runs": [],
                "failed_logs": [],
                "findings": [],
                "error": None,
            }
        if not _REPOSITORY_PATTERN.fullmatch(repository):
            raise ValueError("GitHub repository must use the owner/repository format")

        command = [
            self.gh_executable,
            "run",
            "list",
            "--repo",
            repository,
            "--limit",
            "20",
            "--json",
            ",".join(_RUN_FIELDS),
        ]
        if branch and branch != "Repository default":
            if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or ".." in branch:
                raise ValueError("GitHub Actions branch name is invalid")
            command.extend(["--branch", branch])
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return self._failure(
                repository, branch, workflows, "MONITORING_ERROR", str(exc)
            )
        if result.returncode:
            message = redact_sensitive_text(
                result.stderr.strip() or "GitHub CLI returned a non-zero status"
            )
            reason = (
                "ACCESS_DENIED"
                if any(
                    marker in message.casefold()
                    for marker in (
                        "http 401",
                        "http 403",
                        "http 404",
                        "resource not accessible",
                        "not authorized",
                        "authentication",
                        "must authenticate",
                    )
                )
                else "MONITORING_ERROR"
            )
            return self._failure(repository, branch, workflows, reason, message)

        try:
            raw_runs = json.loads(result.stdout)
        except json.JSONDecodeError:
            return self._failure(
                repository,
                branch,
                workflows,
                "MONITORING_ERROR",
                "GitHub CLI returned malformed run data",
            )
        if not isinstance(raw_runs, list):
            return self._failure(
                repository,
                branch,
                workflows,
                "MONITORING_ERROR",
                "GitHub CLI returned an unexpected run data shape",
            )

        runs: list[dict[str, Any]] = []
        findings: list[Finding] = []
        failed_logs: list[dict[str, Any]] = []
        collection_errors: list[str] = []
        for raw in raw_runs:
            if not isinstance(raw, dict):
                collection_errors.append(
                    "GitHub CLI returned a malformed workflow entry"
                )
                continue
            run = {key: raw.get(key) for key in _RUN_FIELDS}
            conclusion = str(run.get("conclusion") or "").casefold()
            status = str(run.get("status") or "").casefold()
            if conclusion in {"failure", "timed_out", "action_required"}:
                run["log_status"] = "limit_reached" if len(failed_logs) >= _MAX_FAILED_LOGS else "pending"
                try:
                    run_id = str(run.get("databaseId") or "")
                    if not re.fullmatch(r"\d+", run_id):
                        raise ValueError(
                            "GitHub Actions run did not include a valid numeric ID"
                        )
                    jobs_result = subprocess.run(
                        [
                            self.gh_executable,
                            "run",
                            "view",
                            run_id,
                            "--repo",
                            repository,
                            "--json",
                            "jobs",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    if jobs_result.returncode:
                        raise RuntimeError(
                            jobs_result.stderr.strip()
                            or "GitHub CLI could not retrieve workflow jobs"
                        )
                    jobs_payload = json.loads(jobs_result.stdout)
                    if not isinstance(jobs_payload, dict) or not isinstance(
                        jobs_payload.get("jobs"), list
                    ):
                        raise TypeError("GitHub CLI returned malformed workflow jobs")
                    run["jobs"] = [
                        {
                            "name": job.get("name"),
                            "status": job.get("status"),
                            "conclusion": job.get("conclusion"),
                            "url": job.get("url"),
                            "steps": [
                                {
                                    "name": step.get("name"),
                                    "status": step.get("status"),
                                    "conclusion": step.get("conclusion"),
                                }
                                for step in job.get("steps", [])
                                if isinstance(step, dict)
                            ],
                        }
                        for job in jobs_payload["jobs"]
                        if isinstance(job, dict)
                    ]
                    if len(failed_logs) < _MAX_FAILED_LOGS:
                        with tempfile.TemporaryFile() as log_file:
                            logs_result = subprocess.run(
                                [
                                    self.gh_executable,
                                    "run",
                                    "view",
                                    run_id,
                                    "--repo",
                                    repository,
                                    "--log-failed",
                                ],
                                stdout=log_file,
                                stderr=subprocess.PIPE,
                                timeout=60,
                                check=False,
                            )
                            if logs_result.returncode:
                                stderr = (
                                    logs_result.stderr or b""
                                ).decode("utf-8", errors="replace").strip()
                                raise RuntimeError(
                                    stderr or "GitHub CLI could not retrieve failed logs"
                                )
                            log_file.seek(0, 2)
                            log_size = log_file.tell()
                            log_file.seek(max(0, log_size - _MAX_LOG_BYTES))
                            log_file.seek(0)
                            total_newlines = 0
                            while block := log_file.read(1_048_576):
                                total_newlines += block.count(b"\n")
                            log_file.seek(max(0, log_size - _MAX_LOG_BYTES))
                            log_bytes = log_file.read(_MAX_LOG_BYTES)
                            log_content = log_bytes.decode(
                                "utf-8", errors="replace"
                            )
                            failed_logs.append({
                                "run_id": run_id,
                                "source": str(run.get("url") or repository),
                                "content": redact_sensitive_text(log_content),
                                "truncated": log_size > _MAX_LOG_BYTES,
                                "line_offset": max(
                                    0, total_newlines - log_bytes.count(b"\n")
                                ),
                            })
                            run["log_status"] = "truncated" if log_size > _MAX_LOG_BYTES else "success"
                except (
                    OSError,
                    subprocess.SubprocessError,
                    json.JSONDecodeError,
                    ValueError,
                    RuntimeError,
                    TypeError,
                ) as exc:
                    run["details_error"] = redact_sensitive_text(str(exc))
                    if run["log_status"] == "pending":
                        run["log_status"] = "error"
                    collection_errors.append(redact_sensitive_text(str(exc)))
            else:
                run["jobs"] = []
                run["log_status"] = "not_applicable"
            runs.append(run)

            if conclusion in {"failure", "timed_out", "action_required"}:
                failed_job_names = [
                    str(job.get("name"))
                    for job in run["jobs"]
                    if str(job.get("conclusion") or "").casefold() == "failure"
                    and job.get("name")
                ]
                failed_stage_text = (
                    f" Failed job(s): {', '.join(failed_job_names)}."
                    if failed_job_names
                    else ""
                )
                findings.append(
                    Finding(
                        id=str(uuid.uuid4()),
                        run_id=self.run_id,
                        agent_name="CICDMonitoringAgent",
                        severity="HIGH",
                        file_path=str(run.get("url") or repository),
                        title=(
                            f"[GITHUB_ACTIONS_{conclusion.upper()}] "
                            f"{run.get('workflowName') or 'Workflow'}"
                        ),
                        description=(
                            f"GitHub Actions run {run.get('databaseId')} for "
                            f"{run.get('displayTitle') or 'untitled run'} concluded "
                            f"'{conclusion}' (status: {status or 'unknown'}). "
                            f"{failed_stage_text} "
                            f"Run URL: {run.get('url') or 'not supplied'}."
                        ),
                        recommended_fix=(
                            "Inspect the failed workflow job and its logs in GitHub Actions."
                        ),
                        category="external_ci",
                        source_scope="external_ci",
                    )
                )

        return {
            "status": "FAILED" if collection_errors else "COMPLETED" if runs else "NO DATA",
            "reason": "MONITORING_ERROR" if collection_errors else None,
            "repository": repository,
            "branch": branch,
            "workflows": workflows,
            "workflow_count": len(workflows) if repository_path is not None else None,
            "runs": runs,
            "failed_logs": failed_logs,
            "findings": findings,
            "error": (
                redact_sensitive_text("; ".join(collection_errors))
                if collection_errors
                else None
            ),
        }

    @staticmethod
    def _failure(
        repository: str,
        branch: str | None,
        workflows: list[dict[str, str]],
        reason: str,
        error: str,
    ) -> dict[str, Any]:
        return {
            "status": "FAILED",
            "reason": reason,
            "repository": repository,
            "branch": branch,
            "workflows": workflows,
            "workflow_count": len(workflows),
            "runs": [],
            "failed_logs": [],
            "findings": [],
            "error": redact_sensitive_text(error),
        }
