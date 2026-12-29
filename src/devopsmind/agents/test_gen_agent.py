import ast
import subprocess
import uuid
from pathlib import Path
from typing import Any

import httpx
from langchain_ollama import OllamaLLM
from ollama import ResponseError

from src.devopsmind.config import settings
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text


class TestGenerationAgent:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.agent_name = "TestGenerationAgent"
        self.llm = OllamaLLM(
            base_url=settings.OLLAMA_BASE_URL, model=settings.OLLAMA_MODEL
        )
        self.sandbox_dir = settings.BASE_DIR / "data" / "sandbox_tests"
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)
        self.execution_results: list[dict[str, Any]] = []

    def extract_target_functions(self, target_path: str) -> list[dict[str, Any]]:
        """Scans Python files and extracts top-level functions for test generation."""
        functions = []
        base_dir = Path(target_path).resolve()

        for py_file in base_dir.glob("**/*.py"):
            # Skip test files themselves
            if (
                "test_" in py_file.name
                or py_file.is_symlink()
                or not py_file.resolve().is_relative_to(base_dir)
            ):
                continue
            try:
                with open(py_file, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                    tree = ast.parse(content, filename=str(py_file))

                for node in ast.walk(tree):
                    if isinstance(node, ast.FunctionDef):
                        # Extract source code snippet of the function
                        lines = content.splitlines()
                        func_code = (
                            "\n".join(lines[node.lineno - 1 : node.end_lineno])
                            if hasattr(node, "end_lineno")
                            else f"def {node.name}(): pass"
                        )

                        functions.append(
                            {
                                "name": node.name,
                                "file_path": str(py_file),
                                "code_snippet": func_code,
                            }
                        )
            except (OSError, SyntaxError) as exc:
                print(
                    f"[{self.agent_name}] Error extracting functions from "
                    f"{py_file}: {exc}"
                )

        return functions[:3]  # Limit to 3 functions per run to keep execution fast

    def generate_and_execute_tests(
        self, target_path: str, *, test_framework: str = "pytest"
    ) -> list[Finding]:
        if test_framework.casefold() != "pytest":
            raise ValueError(f"Unsupported Python test framework: {test_framework}")
        print(
            f"[{self.agent_name}] Inspecting functions for {test_framework} test generation..."
        )
        target_funcs = self.extract_target_functions(target_path)
        print(
            f"[{self.agent_name}] Selected {len(target_funcs)} functions for testing."
        )

        findings: list[Finding] = []
        if not settings.TEST_SANDBOX_IMAGE:
            print(
                f"[{self.agent_name}] Generated-test execution is disabled: "
                "TEST_SANDBOX_IMAGE is not configured."
            )

        for func in target_funcs:
            func_name = func["name"]
            func_code = func["code_snippet"]
            file_path = func["file_path"]
            test_file_name: str | None = None

            print(
                f"[{self.agent_name}] Generating {test_framework} cases for function '{func_name}'..."
            )

            prompt = f"""You are an Expert QA and Test Automation Engineer.
Write a complete, executable {test_framework} test file in Python for the following function.
Return ONLY valid Python code block using ```python ... ``` without extra conversational text.

Target Function Code:
{func_code}
"""
            try:
                response = self.llm.invoke(prompt).strip()
                # Extract python code block
                if "```python" in response:
                    test_code = response.split("```python")[1].split("```")[0].strip()
                elif "```" in response:
                    test_code = response.split("```")[1].split("```")[0].strip()
                else:
                    test_code = response

                # Save generated test into sandbox
                test_file_name = f"test_{func_name}_{uuid.uuid4().hex[:6]}.py"
                test_file_path = self.sandbox_dir / test_file_name
                with open(test_file_path, "w", encoding="utf-8") as tf:
                    tf.write(test_code)

                if not settings.TEST_SANDBOX_IMAGE:
                    self.execution_results.append(
                        {
                            "test_file": test_file_name,
                            "target_file": file_path,
                            "status": "not_configured",
                            "return_code": None,
                        }
                    )
                    continue

                repository = Path(target_path).resolve(strict=True)
                generated_file = test_file_path.resolve(strict=True)
                generated_file.relative_to(self.sandbox_dir.resolve(strict=True))
                container_name = f"devopsmind-test-{uuid.uuid4().hex}"
                print(
                    f"[{self.agent_name}] Executing generated test in Docker: {test_file_name}"
                )
                result = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--pull=never",
                        "--network=none",
                        "--read-only",
                        "--cap-drop=ALL",
                        "--security-opt=no-new-privileges",
                        f"--name={container_name}",
                        "--pids-limit=64",
                        "--memory=512m",
                        "--cpus=1",
                        "--user=65534:65534",
                        "--env=PYTHONDONTWRITEBYTECODE=1",
                        "--tmpfs=/tmp:rw,noexec,nosuid,size=64m",
                        "--volume",
                        f"{repository}:/workspace:ro",
                        "--volume",
                        f"{self.sandbox_dir.resolve(strict=True)}:/tests:ro",
                        "--workdir=/workspace",
                        settings.TEST_SANDBOX_IMAGE,
                        "python",
                        "-B",
                        "-m",
                        "pytest",
                        f"/tests/{test_file_name}",
                        "--no-header",
                        "-v",
                        "-p",
                        "no:cacheprovider",
                        "--basetemp=/tmp/pytest",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )

                passed = result.returncode == 0
                test_failed = result.returncode == 1
                output_log = result.stdout + result.stderr
                execution_status = (
                    "passed"
                    if passed
                    else "failed"
                    if test_failed
                    else "runner_error"
                    if result.returncode in {125, 126, 127}
                    else "execution_error"
                )
                self.execution_results.append(
                    {
                        "test_file": test_file_name,
                        "target_file": file_path,
                        "status": execution_status,
                        "return_code": result.returncode,
                        "detail": redact_sensitive_text(output_log[-2000:])
                        if not passed
                        else "",
                    }
                )

                if test_failed:
                    finding = Finding(
                        id=str(uuid.uuid4()),
                        run_id=self.run_id,
                        agent_name=self.agent_name,
                        severity="MEDIUM",
                        file_path=file_path,
                        line_number=1,
                        title=f"[TEST_FAILURE] Generated test failed for '{func_name}'",
                        description=f"Automated test execution failed.\nPyTest Output:\n{output_log[:500]}",
                        recommended_fix="Review function implementation or adjust boundary assertions in generated test.",
                    )
                    findings.append(finding)
                else:
                    print(
                        f"[{self.agent_name}] Test passed successfully for '{func_name}'!"
                    )

            except subprocess.TimeoutExpired:
                cleanup_error = ""
                try:
                    cleanup = subprocess.run(
                        ["docker", "stop", "--time=2", container_name],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    if cleanup.returncode:
                        cleanup_error = redact_sensitive_text(
                            cleanup.stderr.strip()
                            or "Docker did not confirm sandbox termination"
                        )
                except (OSError, subprocess.SubprocessError) as exc:
                    cleanup_error = redact_sensitive_text(str(exc))
                self.execution_results.append(
                    {
                        "test_file": test_file_name,
                        "target_file": file_path,
                        "status": "cleanup_error" if cleanup_error else "timed_out",
                        "return_code": None,
                        "detail": cleanup_error,
                    }
                )
                if cleanup_error:
                    print(
                        f"[{self.agent_name}] Test timed out and sandbox cleanup "
                        f"could not be confirmed: {cleanup_error}"
                    )
                else:
                    print(
                        f"[{self.agent_name}] Test execution timed out for "
                        f"{func_name}; the Docker sandbox was stopped."
                    )
            except (
                httpx.HTTPError,
                ResponseError,
                OSError,
                subprocess.SubprocessError,
            ) as exc:
                self.execution_results.append(
                    {
                        "test_file": test_file_name,
                        "target_file": file_path,
                        "status": "generation_error",
                        "return_code": None,
                        "detail": redact_sensitive_text(f"{type(exc).__name__}: {exc}"),
                    }
                )
                print(
                    f"[{self.agent_name}] Error during test generation/execution: "
                    f"{type(exc).__name__}: {redact_sensitive_text(str(exc))}"
                )

        return findings
