from __future__ import annotations

import ast
import difflib
import hashlib
import json
import logging
import re
import subprocess
import sys
import textwrap
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.devopsmind.config import settings
from src.devopsmind.languages.detector import detect_repository
from src.devopsmind.languages.tool_registry import detect_tools
from src.devopsmind.schemas.findings import Finding

logger = logging.getLogger(__name__)

SUPPORTED_SOURCE_LANGUAGES = {
    ".py": "Python",
    ".java": "Java",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".cs": "C#",
    ".go": "Go",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".hh": "C++",
    ".hxx": "C++",
    ".php": "PHP",
}
UNSUPPORTED_SOURCE_LANGUAGES = {
    ".rs": "Rust",
    ".rb": "Ruby",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".swift": "Swift",
    ".scala": "Scala",
    ".sc": "Scala",
    ".dart": "Dart",
    ".lua": "Lua",
    ".pl": "Perl",
    ".pm": "Perl",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".hs": "Haskell",
    ".sh": "Shell",
    ".bash": "Shell",
}
SUPPORTED_SOURCE_LANGUAGE_NAMES = frozenset(SUPPORTED_SOURCE_LANGUAGES.values())
CODE_REVIEW_STATIC_TOOLS = {"Python": ("ruff",)}
AI_MAX_FILES = 50
AI_MAX_FILE_CHARS = 12_000
OLLAMA_CONNECT_TIMEOUT_SECONDS = 3.0
OLLAMA_INVOKE_TIMEOUT_SECONDS = 60.0


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _StaticRecommendation(_StrictModel):
    issue_index: int = Field(ge=0)
    what_is_wrong: str
    why_is_wrong: str
    recommended_solution: str
    corrected_code: str | None = None
    correction_explanation: str
    assumptions: list[str] = Field(default_factory=list)


class _AIInsight(_StrictModel):
    title: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
    category: str
    classification: Literal["CONFIRMED", "POTENTIAL"]
    line_start: int = Field(ge=1)
    line_end: int | None = Field(default=None, ge=1)
    original_code: str
    what_is_wrong: str
    why_is_wrong: str
    recommended_solution: str
    corrected_code: str | None = None
    correction_explanation: str
    assumptions: list[str] = Field(default_factory=list)
    evidence: str


class _ReviewResponse(_StrictModel):
    static_recommendations: list[_StaticRecommendation] = Field(default_factory=list)
    additional_findings: list[_AIInsight] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


def run_ruff_linter(target_path: str) -> list[dict[str, Any]]:
    """Runs Ruff in JSON mode and preserves every diagnostic returned by it."""
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ruff",
                "check",
                target_path,
                "--output-format=json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.stdout.strip():
            payload = json.loads(result.stdout)
            if not isinstance(payload, list) or not all(
                isinstance(issue, Mapping) for issue in payload
            ):
                raise RuntimeError("Ruff returned an invalid JSON diagnostic list.")
            return payload
        if result.returncode != 0:
            raise RuntimeError(
                f"Ruff linter exited with code {result.returncode}: "
                f"{result.stderr.strip()}"
            )
        return []
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Ruff linter execution failed: {exc}") from exc


def _matching_model(model_names: set[str], configured_model: str) -> bool:
    return any(
        name == configured_model
        or name.startswith(configured_model.split(":", 1)[0] + ":")
        for name in model_names
    )


def _source_path(root: Path, relative_or_absolute: str) -> Path | None:
    candidate = Path(relative_or_absolute)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None
    if resolved != root and root not in resolved.parents:
        return None
    if not resolved.is_file() or resolved.is_symlink():
        return None
    return resolved


def _read_sources(
    root: Path, language_context: Mapping[str, Any] | None
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    inventory = (language_context or {}).get("file_inventory", [])
    if not isinstance(inventory, list):
        inventory = []
    parser_by_path: dict[str, str] = {}
    parsed_files = (language_context or {}).get("language_analysis_results", [])
    if isinstance(parsed_files, list):
        for parsed in parsed_files:
            if not isinstance(parsed, Mapping):
                continue
            parsed_path = _source_path(root, str(parsed.get("file_path") or ""))
            if parsed_path is None:
                continue
            try:
                relative = parsed_path.relative_to(root).as_posix()
            except ValueError:
                continue
            metadata = parsed.get("metadata")
            parser = metadata.get("parser") if isinstance(metadata, Mapping) else None
            semantic = (
                metadata.get("semantic_analysis")
                if isinstance(metadata, Mapping)
                else None
            )
            parser_by_path[relative] = str(
                parser or ("AST" if parsed.get("language") == "Python" else "unknown")
            ) + (f" ({semantic})" if semantic else "")

    sources: dict[str, dict[str, Any]] = {}
    limitations: list[str] = []
    unsupported_files: list[str] = []
    for item in inventory:
        if not isinstance(item, Mapping):
            continue
        extension = str(item.get("extension") or Path(str(item.get("relative_path", ""))).suffix).lower()
        language = SUPPORTED_SOURCE_LANGUAGES.get(extension)
        if language is None:
            unsupported_language = UNSUPPORTED_SOURCE_LANGUAGES.get(extension)
            if unsupported_language:
                unsupported_files.append(
                    f"{item.get('relative_path') or extension} ({unsupported_language})"
                )
            continue
        relative_path = str(item.get("relative_path") or "")
        full_path = _source_path(root, str(item.get("full_path") or relative_path))
        if not relative_path or full_path is None:
            continue
        try:
            content_bytes = full_path.read_bytes()
            content = content_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            limitations.append(f"Could not read {relative_path} as UTF-8 for AI review.")
            continue
        sources[relative_path.replace("\\", "/")] = {
            "path": full_path,
            "language": language,
            "content": content,
            "sha256": hashlib.sha256(content_bytes).hexdigest(),
            "lines": content.splitlines(),
            "parser_capability": parser_by_path.get(
                relative_path.replace("\\", "/"), "not recorded"
            ),
        }
    if unsupported_files:
        limitations.append(
            "AI code review does not currently support these source files; they were "
            "not analyzed: " + ", ".join(sorted(unsupported_files)) + "."
        )
    non_source_files = [
        item
        for item in inventory
        if isinstance(item, Mapping)
        and str(
            item.get("extension")
            or Path(str(item.get("relative_path", ""))).suffix
        ).lower()
        in {".sql", ".md", ".markdown", ".rst", ".txt"}
    ]
    if non_source_files:
        limitations.append(
            "AI code review does not analyze SQL or documentation files; "
            f"{len(non_source_files)} such file(s) were omitted."
        )
    return sources, limitations


def _line_excerpt(lines: list[str], start: int, end: int | None = None) -> str:
    if start < 1 or start > len(lines):
        return ""
    final = min(max(end or start, start), len(lines))
    return "\n".join(lines[start - 1 : final])


def _ruff_severity(rule_id: str) -> str:
    if rule_id.startswith(("E", "F")):
        return "HIGH"
    if rule_id.startswith(("I", "D")):
        return "LOW"
    return "MEDIUM"


def _category_for_rule(rule_id: str) -> str:
    if rule_id.startswith("S"):
        return "security"
    if rule_id.startswith(("E", "F")):
        return "correctness"
    if rule_id.startswith(("I", "D")):
        return "maintainability"
    return "code quality"


def _parse_ollama_response(response_text: str) -> _ReviewResponse:
    try:
        payload = json.loads(response_text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", response_text, flags=re.DOTALL)
        if not match:
            raise ValueError("Ollama returned no JSON review object.")
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError("Ollama returned malformed JSON review data.") from exc
    try:
        return _ReviewResponse.model_validate(payload)
    except ValidationError as exc:
        raise ValueError("Ollama review data did not match the required schema.") from exc


def _is_valid_python_replacement(language: str, replacement: str | None) -> bool:
    if not replacement or language != "Python":
        return True
    try:
        ast.parse(textwrap.dedent(replacement))
    except SyntaxError:
        return False
    return True


def _syntax_validation(language: str, replacement: str | None) -> str:
    if not replacement:
        return "NOT_PROVIDED"
    if language != "Python":
        return "NOT_AVAILABLE"
    return "PASSED" if _is_valid_python_replacement(language, replacement) else "FAILED"


def _attach_review_details(finding: Finding, details: Mapping[str, Any]) -> None:
    for key, value in details.items():
        setattr(finding, key, value)


def _normalized_text(value: str) -> set[str]:
    normalized = re.sub(r"\b(?:never|not)\s+used\b", "unused", value.casefold())
    return set(re.findall(r"[a-z0-9]+", normalized))


def _duplicates_static_finding(
    insight: _AIInsight,
    file_path: str,
    static_by_path: Mapping[str, list[dict[str, Any]]],
) -> bool:
    insight_tokens = _normalized_text(
        f"{insight.title} {insight.what_is_wrong} {insight.why_is_wrong}"
    )
    if not insight_tokens:
        return False
    for issue in static_by_path.get(file_path, []):
        static_line = issue.get("line", 1)
        if abs(insight.line_start - static_line) > 1:
            continue
        static_tokens = _normalized_text(
            f"{issue.get('code', '')} {issue.get('message', '')}"
        )
        if not static_tokens:
            continue
        overlap = len(insight_tokens & static_tokens) / max(
            1, len(insight_tokens | static_tokens)
        )
        containment = len(insight_tokens & static_tokens) / max(
            1, min(len(insight_tokens), len(static_tokens))
        )
        if len(insight_tokens & static_tokens) >= 2 and (
            overlap >= 0.3 or containment >= 0.5
        ):
            return True
    return False


class CodeReviewAgent:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.agent_name = "CodeReviewAgent"
        self.review_metadata: dict[str, Any] = {
            "analysis_source": "static",
            "ai_status": "NOT_STARTED",
            "model": settings.OLLAMA_MODEL,
            "files_reviewed": 0,
            "invocations": 0,
            "limitations": [],
        }

    def _chat_model_available(self) -> bool:
        logger.info("Checking local Ollama connectivity for CodeReviewAgent.")
        try:
            response = httpx.get(
                f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/tags",
                timeout=httpx.Timeout(OLLAMA_CONNECT_TIMEOUT_SECONDS),
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, Mapping):
                raise TypeError("Ollama returned an invalid model list.")
            models = {
                str(model.get("name", ""))
                for model in payload.get("models", [])
                if isinstance(model, Mapping)
            }
        except httpx.TimeoutException:
            logger.warning("Ollama connectivity check timed out for CodeReviewAgent.")
            self.review_metadata["ai_status"] = "UNAVAILABLE"
            self.review_metadata["limitations"].append(
                "Ollama connectivity check timed out; deterministic findings were retained."
            )
            return False
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            logger.warning(
                "Ollama connectivity check failed for CodeReviewAgent (%s).",
                type(exc).__name__,
            )
            self.review_metadata["ai_status"] = "UNAVAILABLE"
            self.review_metadata["limitations"].append(
                f"Ollama connectivity check failed ({type(exc).__name__}); deterministic findings were retained."
            )
            return False

        if not _matching_model(models, settings.OLLAMA_MODEL):
            logger.warning(
                "Configured Ollama chat model is unavailable for CodeReviewAgent."
            )
            self.review_metadata["ai_status"] = "MODEL_UNAVAILABLE"
            self.review_metadata["limitations"].append(
                f"Configured chat model {settings.OLLAMA_MODEL!r} is not available; deterministic findings were retained."
            )
            return False
        logger.info("Ollama connectivity and configured chat model are available.")
        return True

    def _invoke_ollama(self, prompt: str) -> str:
        url = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/chat"
        body = {
            "model": settings.OLLAMA_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "format": _ReviewResponse.model_json_schema(),
            "options": {"temperature": 0.1},
        }
        for attempt in range(2):
            try:
                logger.info(
                    "Invoking configured Ollama chat model for CodeReviewAgent (attempt %s).",
                    attempt + 1,
                )
                response = httpx.post(
                    url,
                    json=body,
                    timeout=httpx.Timeout(OLLAMA_INVOKE_TIMEOUT_SECONDS),
                )
                if response.status_code == 429 or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, Mapping):
                        raise TypeError("Ollama returned an invalid chat response.")
                message = payload.get("message")
                content = message.get("content") if isinstance(message, Mapping) else None
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("Ollama returned an empty chat response.")
                logger.info("Ollama chat response received for CodeReviewAgent.")
                return content
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
                logger.warning(
                    "Ollama invocation failed transiently (%s), attempt %s.",
                    type(exc).__name__,
                    attempt + 1,
                )
                if attempt:
                    raise
                time.sleep(0.2)
            except httpx.HTTPStatusError as exc:
                if attempt == 0 and (
                    exc.response.status_code == 429 or exc.response.status_code >= 500
                ):
                    logger.warning(
                        "Ollama returned transient HTTP %s; retrying once.",
                        exc.response.status_code,
                    )
                    time.sleep(0.2)
                    continue
                raise
            except (httpx.HTTPError, ValueError, TypeError):
                raise
        raise RuntimeError("Ollama invocation failed after one transient retry.")

    def _review_prompt(
        self,
        file_path: str,
        language: str,
        source: str,
        static_issues: list[dict[str, Any]],
        parser_capability: str,
    ) -> str:
        return (
            "You are a careful code reviewer. Analyze only the supplied source file and "
            "its deterministic findings. The source language is "
            f"{language}; use its actual syntax and conventions, never assume Python. "
            "Parser capability reported by the Language Intelligence Layer: "
            f"{parser_capability}. Respect partial or "
            "regex-only parsing and do not claim parser-backed certainty beyond that. "
            "Return JSON matching the provided schema. For every supplied static issue, "
            "return one static_recommendations entry with the same issue_index when "
            "possible. Do not copy a static issue into additional_findings. Additional "
            "findings must describe distinct issues, distinguish CONFIRMED from POTENTIAL, "
            "and be CONFIRMED only when the shown source proves the defect. Use POTENTIAL "
            "when the claim depends on assumptions or runtime context. Set exact 1-based "
            "line_start/line_end and copy original_code and evidence exactly from those "
            "source lines. If context is insufficient, list assumptions. Corrected_code "
            "must replace only original_code (not the whole file); omit it if uncertain. "
            "Inspect for logical errors, incomplete implementations, incorrect "
            "calculations, incorrect conditions or loops, unused or incorrectly updated "
            "variables, missing returns, exception-handling problems, performance "
            "inefficiencies, maintainability problems, potential runtime errors, missing "
            "input validation, and algorithmic improvements. Report only problems "
            "supported by the supplied code; use POTENTIAL when behavior depends on "
            "unseen callers, runtime inputs, or other assumptions. "
            "Do not invent declarations or APIs. Mark recommendations as requiring human "
            "review; never suggest automatic application.\n\n"
            f"File: {file_path}\nLanguage: {language}\n"
            f"Parser capability: {parser_capability}\n"
            f"Static findings (issue_index is stable):\n"
            f"{json.dumps(static_issues, ensure_ascii=False)}\n\n"
            f"Source code:\n{source}"
        )

    def _enrich_static_findings(
        self,
        findings_by_index: Mapping[int, Finding],
        static_issues: list[dict[str, Any]],
        recommendations: list[_StaticRecommendation],
        source_info: Mapping[str, Any],
    ) -> None:
        lines: list[str] = source_info["lines"]
        language = str(source_info["language"])
        for recommendation in recommendations:
            finding = findings_by_index.get(recommendation.issue_index)
            if finding is None:
                continue
            issue = static_issues[recommendation.issue_index]
            finding.description = (
                f"What is wrong? {recommendation.what_is_wrong}\n\n"
                f"Why is it wrong? {recommendation.why_is_wrong}"
            )
            finding.recommended_fix = recommendation.recommended_solution
            corrected = recommendation.corrected_code
            syntax_validation = _syntax_validation(language, corrected)
            if not _is_valid_python_replacement(language, corrected):
                corrected = None
                syntax_validation = "FAILED"
                self.review_metadata["limitations"].append(
                    f"Discarded a syntactically invalid Python replacement for {finding.file_path}:{finding.line_number}."
                )
            _attach_review_details(
                finding,
                {
                    "analysis_source": "static",
                    "classification": "CONFIRMED",
                    "language": language,
                    "line_end": issue.get("end_line", issue.get("line")),
                    "column_number": issue.get("column"),
                    "original_code": _line_excerpt(
                        lines, issue.get("line", 1), issue.get("end_line")
                    ),
                    "what_is_wrong": recommendation.what_is_wrong,
                    "why_is_wrong": recommendation.why_is_wrong,
                    "corrected_code": corrected,
                    "syntax_validation": syntax_validation,
                    "correction_explanation": recommendation.correction_explanation,
                    "assumptions": recommendation.assumptions,
                    "safe_to_apply": False,
                    "source_sha256": source_info["sha256"],
                    "parser_capability": source_info["parser_capability"],
                },
            )
        recommended_indices = {
            recommendation.issue_index for recommendation in recommendations
        }
        for issue_index in findings_by_index:
            if issue_index not in recommended_indices:
                self.review_metadata["limitations"].append(
                    f"Ollama did not return a structured recommendation for Ruff finding {issue_index + 1} in {findings_by_index[issue_index].file_path}."
                )

    def analyze(
        self, target_path: str, language_context: Mapping[str, Any] | None = None
    ) -> list[Finding]:
        root = Path(target_path).resolve()
        logger.info("Running deterministic code review for repository %s.", root.name)
        if language_context is None:
            profile = detect_repository(target_path)
            detections = [
                {
                    "language": item.language,
                    "file_count": item.file_count,
                    "confidence": item.confidence,
                }
                for item in profile.languages
            ]
            tool_status = detect_tools([item["language"] for item in detections])
            from src.devopsmind.ingestion.file_parser import scan_repository

            inventory = scan_repository(target_path, max_files=20_000)
        else:
            detections = language_context.get("detected_languages", [])
            tool_status = language_context.get("tool_availability", {})
            inventory = language_context.get("file_inventory", [])

        context = dict(language_context or {})
        context["file_inventory"] = inventory
        sources, source_limitations = _read_sources(root, context)
        self.review_metadata["limitations"].extend(source_limitations)
        has_python = any(
            item.get("language") == "Python" and item.get("file_count", 0) > 0
            for item in detections
            if isinstance(item, Mapping)
        )
        raw_issues = (
            run_ruff_linter(target_path)
            if has_python and tool_status.get("Python", {}).get("ruff", False)
            else []
        )
        logger.info(
            "Deterministic code review collected %s Ruff finding(s).",
            len(raw_issues),
        )

        findings: list[Finding] = []
        static_by_path: dict[str, list[dict[str, Any]]] = {}
        findings_by_file_and_index: dict[str, dict[int, Finding]] = {}
        for issue in raw_issues:
            filename = str(issue.get("filename", ""))
            source_path = _source_path(root, filename)
            relative_path = (
                source_path.relative_to(root).as_posix()
                if source_path is not None
                else filename.replace("\\", "/")
            )
            location = issue.get("location") or {}
            end_location = issue.get("end_location") or {}
            line_number = int(location.get("row", 1))
            line_end = int(end_location.get("row", line_number))
            rule_id = str(issue.get("code") or "QUALITY_ISSUE")
            message = str(issue.get("message") or "Potential code quality problem detected.")
            source_info = sources.get(relative_path)
            source_code = (
                _line_excerpt(source_info["lines"], line_number, line_end)
                if source_info
                else ""
            )
            issue_data = {
                "file_path": relative_path,
                "line": line_number,
                "end_line": line_end,
                "column": location.get("column"),
                "code": rule_id,
                "severity": _ruff_severity(rule_id),
                "message": message,
                "original_code": source_code,
            }
            static_by_path.setdefault(relative_path, []).append(issue_data)
            finding = Finding(
                id=str(uuid.uuid4()),
                run_id=self.run_id,
                agent_name=self.agent_name,
                severity=_ruff_severity(rule_id),
                file_path=relative_path,
                line_number=line_number,
                title=f"[{rule_id}] {message}",
                description=f"Ruff reported {rule_id}: {message}",
                category=_category_for_rule(rule_id),
                rule_id=rule_id,
                evidence={
                    "original_code": source_code,
                    "column_number": location.get("column"),
                    "line_end": line_end,
                    "analysis_source": "static",
                },
                recommended_fix=f"Review line {line_number} for Ruff rule {rule_id}.",
            )
            _attach_review_details(
                finding,
                {
                    "analysis_source": "static",
                    "classification": "CONFIRMED",
                    "language": "Python",
                    "line_end": line_end,
                    "column_number": location.get("column"),
                    "original_code": source_code,
                    "what_is_wrong": message,
                    "why_is_wrong": f"The source violates Ruff rule {rule_id}.",
                    "corrected_code": None,
                    "syntax_validation": "NOT_PROVIDED",
                    "correction_explanation": "",
                    "assumptions": [],
                    "safe_to_apply": False,
                    "source_sha256": source_info["sha256"] if source_info else None,
                    "parser_capability": source_info["parser_capability"] if source_info else "not recorded",
                },
            )
            issue_index = len(findings_by_file_and_index.setdefault(relative_path, {}))
            findings_by_file_and_index[relative_path][issue_index] = finding
            findings.append(finding)

        if has_python:
            for language, required_tools in CODE_REVIEW_STATIC_TOOLS.items():
                missing = sorted(
                    tool
                    for tool in required_tools
                    if not tool_status.get(language, {}).get(tool, False)
                )
                if not missing:
                    continue
                findings.append(Finding(
                    id=str(uuid.uuid4()), run_id=self.run_id, agent_name=self.agent_name,
                    severity="LOW", file_path="repository", line_number=None,
                    title=f"[TOOLING] Missing {language} analysis tools",
                    description="Unavailable tools: " + ", ".join(missing) + ". Structural fallback analysis may still run.",
                    category="analysis coverage",
                    recommended_fix="Install the language-specific open-source toolchain to enable its dedicated code review checks.",
                ))
                _attach_review_details(findings[-1], {"analysis_source": "diagnostic"})

        for detection in detections:
            if isinstance(detection, Mapping) and detection.get("language") != "Python":
                language = str(detection["language"])
                ai_supported = language in SUPPORTED_SOURCE_LANGUAGE_NAMES
                findings.append(Finding(
                    id=str(uuid.uuid4()),
                    run_id=self.run_id,
                    agent_name=self.agent_name,
                    severity="LOW",
                    file_path="repository",
                    line_number=None,
                    title=(
                        f"[PARTIAL_ANALYSIS] {language} structural analysis"
                        if ai_supported
                        else f"[UNSUPPORTED_LANGUAGE] {language} code review unavailable"
                    ),
                    description=(
                        f"Detected {detection.get('file_count', 0)} {language} file(s). "
                        + (
                            "AI review uses the Language Intelligence Layer's reported parser "
                            "capability; no dedicated language linter is currently wired into "
                            "CodeReviewAgent for this language."
                            if ai_supported
                            else "This language is not supported by CodeReviewAgent; no source "
                            "was sent for AI review and no code-level conclusions were made."
                        )
                    ),
                    category=(
                        "analysis coverage"
                        if ai_supported
                        else "unsupported language"
                    ),
                    recommended_fix=(
                        "Install and integrate a language-specific static analyzer for stronger deterministic diagnostics."
                        if ai_supported
                        else "Use a supported language analyzer or integrate a parser and static analyzer for this language."
                    ),
                ))
                _attach_review_details(findings[-1], {"analysis_source": "diagnostic"})

        if not sources:
            self.review_metadata["ai_status"] = "NOT_APPLICABLE"
            self.review_metadata["limitations"].append(
                "No supported source files were available for AI code review."
            )
            return findings

        if not self._chat_model_available():
            return findings

        ordered_paths = sorted(sources)
        if len(ordered_paths) > AI_MAX_FILES:
            self.review_metadata["limitations"].append(
                f"AI review was limited to {AI_MAX_FILES} source files; {len(ordered_paths) - AI_MAX_FILES} supported file(s) were not sent to Ollama."
            )
            ordered_paths = ordered_paths[:AI_MAX_FILES]

        self.review_metadata["ai_status"] = "AVAILABLE"
        for relative_path in ordered_paths:
            source_info = sources[relative_path]
            source = str(source_info["content"])
            if len(source) > AI_MAX_FILE_CHARS:
                self.review_metadata["limitations"].append(
                    f"AI review skipped {relative_path} because it exceeds the per-file context limit."
                )
                continue
            static_issues = static_by_path.get(relative_path, [])
            by_index = findings_by_file_and_index.get(relative_path, {})
            prompt = self._review_prompt(
                relative_path,
                str(source_info["language"]),
                source,
                static_issues,
                str(source_info["parser_capability"]),
            )
            try:
                self.review_metadata["invocations"] += 1
                response_text = self._invoke_ollama(prompt)
                response = _parse_ollama_response(response_text)
            except (httpx.HTTPError, OSError, RuntimeError, TypeError, ValueError) as exc:
                logger.warning(
                    "Ollama code review failed for a source file (%s); deterministic findings were retained.",
                    type(exc).__name__,
                )
                self.review_metadata["ai_status"] = "PARTIAL"
                self.review_metadata["limitations"].append(
                    f"AI analysis failed for {relative_path} ({type(exc).__name__}); deterministic findings were retained."
                )
                continue

            self.review_metadata["files_reviewed"] += 1
            self.review_metadata["limitations"].extend(response.limitations)
            self._enrich_static_findings(
                by_index,
                static_issues,
                response.static_recommendations,
                source_info,
            )
            for insight in response.additional_findings:
                line_end = insight.line_end or insight.line_start
                actual_code = _line_excerpt(
                    source_info["lines"], insight.line_start, line_end
                )
                if (
                    not actual_code
                    or line_end < insight.line_start
                    or insight.line_end is not None
                    and insight.line_end > len(source_info["lines"])
                    or insight.original_code != actual_code
                    or insight.evidence != actual_code
                ):
                    self.review_metadata["limitations"].append(
                        f"Discarded an AI finding for {relative_path} because its source evidence did not match the cited lines."
                    )
                    continue
                if _duplicates_static_finding(
                    insight, relative_path, static_by_path
                ):
                    continue
                corrected = insight.corrected_code
                syntax_validation = _syntax_validation(
                    str(source_info["language"]), corrected
                )
                if not _is_valid_python_replacement(
                    str(source_info["language"]), corrected
                ):
                    corrected = None
                    syntax_validation = "FAILED"
                    self.review_metadata["limitations"].append(
                        f"Discarded a syntactically invalid Python replacement for {relative_path}:{insight.line_start}."
                    )
                classification = insight.classification
                if classification == "CONFIRMED" and not insight.evidence:
                    classification = "POTENTIAL"
                finding = Finding(
                    id=str(uuid.uuid4()),
                    run_id=self.run_id,
                    agent_name=self.agent_name,
                    severity=insight.severity,
                    file_path=relative_path,
                    line_number=insight.line_start,
                    title=insight.title,
                    description=(
                        f"What is wrong? {insight.what_is_wrong}\n\n"
                        f"Why is it wrong? {insight.why_is_wrong}"
                    ),
                    category=insight.category,
                    rule_id=None,
                    evidence={
                        "original_code": actual_code,
                        "evidence": insight.evidence,
                        "analysis_source": "ai",
                    },
                    recommended_fix=insight.recommended_solution,
                )
                _attach_review_details(
                    finding,
                    {
                        "analysis_source": "ai",
                        "classification": classification,
                        "language": source_info["language"],
                        "line_end": line_end,
                        "column_number": None,
                        "original_code": actual_code,
                        "what_is_wrong": insight.what_is_wrong,
                        "why_is_wrong": insight.why_is_wrong,
                        "corrected_code": corrected,
                        "syntax_validation": syntax_validation,
                        "correction_explanation": insight.correction_explanation,
                        "assumptions": insight.assumptions,
                        "safe_to_apply": False,
                        "source_sha256": source_info["sha256"],
                        "parser_capability": source_info["parser_capability"],
                    },
                )
                findings.append(finding)

        if self.review_metadata["files_reviewed"] == 0:
            self.review_metadata["ai_status"] = "PARTIAL"
        logger.info(
            "CodeReviewAgent completed with %s static and %s AI finding(s); Ollama status=%s.",
            sum(getattr(item, "analysis_source", "") == "static" for item in findings),
            sum(getattr(item, "analysis_source", "") == "ai" for item in findings),
            self.review_metadata["ai_status"],
        )
        return findings


def make_unified_patch(
    file_path: str,
    original_code: str,
    replacement_code: str,
    line_number: int = 1,
) -> str:
    """Build a reviewable patch without writing to repository files."""
    if line_number < 1:
        raise ValueError("Patch line number must be positive.")
    before = original_code.splitlines(keepends=True)
    after = replacement_code.splitlines(keepends=True)
    if before and not before[-1].endswith(("\n", "\r")):
        before[-1] += "\n"
    if after and not after[-1].endswith(("\n", "\r")):
        after[-1] += "\n"
    diff = list(
        difflib.unified_diff(
            before,
            after,
            fromfile=f"a/{file_path}",
            tofile=f"b/{file_path}",
            n=0,
        )
    )
    if len(diff) > 2:
        match = re.match(
            r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@",
            diff[2],
        )
        if match:
            offset = line_number - 1
            old_start = int(match.group(1)) + offset
            new_start = int(match.group(3)) + offset
            old_count = match.group(2) or "1"
            new_count = match.group(4) or "1"
            diff[2] = (
                f"@@ -{old_start},{old_count} +{new_start},{new_count} @@\n"
            )
    return "".join(diff)
