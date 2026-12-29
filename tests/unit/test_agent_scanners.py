import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest

from src.devopsmind.agents.code_review_agent import run_ruff_linter
from src.devopsmind.agents.security_agent import run_bandit_scanner


@pytest.mark.parametrize(
    ("scanner", "module", "stdout"),
    [
        (run_ruff_linter, "ruff", "[]"),
        (run_bandit_scanner, "bandit", '{"results": []}'),
    ],
)
def test_scanner_uses_current_python_environment(
    monkeypatch: pytest.MonkeyPatch,
    scanner: Callable[[str], list[dict[str, Any]]],
    module: str,
    stdout: str,
) -> None:
    commands: list[list[str]] = []

    def fake_run(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert scanner("temporary-project") == []
    assert commands[0][:3] == [sys.executable, "-m", module]


@pytest.mark.parametrize(
    ("scanner", "error"),
    [
        (run_ruff_linter, "Ruff linter exited with code 1"),
        (run_bandit_scanner, "Bandit scanner exited with code 1"),
    ],
)
def test_scanner_reports_nonzero_exit_without_json_output(
    monkeypatch: pytest.MonkeyPatch,
    scanner: Callable[[str], list[dict[str, Any]]],
    error: str,
) -> None:
    def fake_run(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "", "module not found")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(RuntimeError, match=error):
        scanner("temporary-project")
