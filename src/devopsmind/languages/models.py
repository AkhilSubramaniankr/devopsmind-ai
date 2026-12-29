from dataclasses import dataclass, field
from typing import Any


@dataclass
class ParseError:
    file_path: str
    error: str


@dataclass
class LanguageFileResult:
    language: str
    file_path: str
    functions: list[dict[str, Any]] = field(default_factory=list)
    classes: list[dict[str, Any]] = field(default_factory=list)
    interfaces: list[dict[str, Any]] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    symbols: list[dict[str, Any]] = field(default_factory=list)
    relationships: list[dict[str, Any]] = field(default_factory=list)
    parse_errors: list[ParseError] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class LanguageDetection:
    language: str
    file_count: int
    confidence: float
    evidence: list[str]


@dataclass
class RepositoryLanguageProfile:
    languages: list[LanguageDetection]
    frameworks: list[str]
    build_systems: list[str]
    test_frameworks: list[str]
    package_managers: list[str]
    generated_or_vendored: list[str]
    excluded_files: list[str]
    no_recognized_source: bool
