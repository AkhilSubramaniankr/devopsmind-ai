import re
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
from langchain_ollama import OllamaLLM
from ollama import ResponseError

from src.devopsmind.config import settings
from src.devopsmind.schemas.findings import Finding
from src.devopsmind.utils.redaction import redact_sensitive_text


class LogAnalysisAgent:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.agent_name = "LogAnalysisAgent"
        self.llm = OllamaLLM(
            base_url=settings.OLLAMA_BASE_URL, model=settings.OLLAMA_MODEL
        )

    def parse_log_file(self, log_file_path: str) -> list[dict[str, Any]]:
        """Parses raw build, test, or deployment logs for stack traces and errors."""
        path = Path(log_file_path)
        if not path.exists():
            raise FileNotFoundError(f"Log file does not exist: {path}")

        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
        return self.parse_log_content(content)

    @staticmethod
    def parse_log_content(
        content: str, line_offset: int = 0
    ) -> list[dict[str, Any]]:
        content = redact_sensitive_text(content)
        errors = []
        traceback_pattern = re.compile(
            r"(Traceback \(most recent call last\):[\s\S]*?\n\w+Error: .+)",
            re.MULTILINE,
        )
        matches = list(traceback_pattern.finditer(content))
        if matches:
            for match in matches:
                errors.append(
                    {
                        "type": "Python Traceback",
                        "snippet": match.group(0).strip()[:1000],
                        "line_number": (
                            line_offset
                            + content[:match.start()].count("\n")
                            + 1
                        ),
                    }
                )
        else:
            for line_no, line in enumerate(content.splitlines(), start=1):
                if any(
                    keyword in line.lower()
                    for keyword in ["error", "fail", "exception", "fatal"]
                ):
                    errors.append(
                        {
                            "type": "Log Error Line",
                            "snippet": line.strip(),
                            "line_number": line_offset + line_no,
                        }
                    )

        return errors[:5]  # Limit to top 5 errors

    def analyze_content(
        self,
        content: str,
        source: str,
        line_offset: int = 0,
        *,
        source_scope: str = "external_ci",
        language_context: Mapping[str, Any] | None = None,
    ) -> list[Finding]:
        raw_errors = self.parse_log_content(content, line_offset)
        print(
            f"[{self.agent_name}] Detected {len(raw_errors)} error signatures in logs."
        )

        findings: list[Finding] = []
        technology_context = {
            "languages": [
                item.get("language")
                for item in (language_context or {}).get("detected_languages", [])
            ],
            "frameworks": [
                item.get("name")
                for item in (language_context or {}).get("detected_frameworks", [])
            ],
            "build_systems": list(
                (language_context or {}).get("detected_build_systems", {})
            ),
        }

        for err in raw_errors:
            snippet = err["snippet"]
            line_no = err["line_number"]

            prompt = f"""You are a DevOps Incident Response and Log Troubleshooting Expert.
Analyze this error trace extracted from build/test logs:
{snippet}

Repository technology context (use only when relevant): {technology_context}

Provide a 2-sentence root cause explanation and a recommended operational fix.
"""
            try:
                explanation = self.llm.invoke(prompt).strip()
            except (httpx.HTTPError, ResponseError) as exc:
                explanation = (
                    f"Log anomaly detected: {err['type']}. "
                    f"(LLM diagnosis unavailable: {type(exc).__name__}: {exc})"
                )

            finding = Finding(
                id=str(uuid.uuid4()),
                run_id=self.run_id,
                agent_name=self.agent_name,
                severity="HIGH",
                file_path=source,
                line_number=line_no,
                title=f"[LOG_ERROR] {err['type']} detected",
                description=explanation,
                recommended_fix="Review build configuration or correct failing test/runtime parameters.",
                category=(
                    "external_application_log"
                    if source_scope == "external_application"
                    else "repository_log"
                    if source_scope == "repository"
                    else "external_ci_log"
                ),
                evidence={
                    "log_excerpt": snippet,
                    "source_scope": source_scope,
                    "repository_technology_context": technology_context,
                },
                source_scope=source_scope,
            )
            findings.append(finding)

        return findings

    def analyze(
        self,
        log_file_path: str,
        *,
        source_scope: str = "repository",
        language_context: Mapping[str, Any] | None = None,
    ) -> list[Finding]:
        print(f"[{self.agent_name}] Analyzing log file: {log_file_path}...")
        return self.analyze_content(
            Path(log_file_path).read_text(encoding="utf-8", errors="ignore"),
            log_file_path,
            source_scope=source_scope,
            language_context=language_context,
        )
