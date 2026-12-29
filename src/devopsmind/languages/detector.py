from collections import Counter
from pathlib import Path

from src.devopsmind.ingestion.file_parser import scan_repository
from src.devopsmind.languages.models import LanguageDetection, RepositoryLanguageProfile
from src.devopsmind.languages.registry import LANGUAGE_REGISTRY, MANIFEST_MARKERS, PROJECT_MARKERS, TEST_MARKERS

GENERATED_NAMES = {"dist", "build", "target", "bin", "obj", "vendor", "vendors", "node_modules", ".venv", "venv", "__pycache__", ".git"}


def _evidence_for_manifest(name: str) -> list[str]:
    marker = MANIFEST_MARKERS.get(name)
    return [f"manifest:{name}"] if marker else []


def detect_repository(repository_path: str | Path, *, max_files: int = 20_000) -> RepositoryLanguageProfile:
    root = Path(repository_path).resolve(strict=True)
    inventory = scan_repository(str(root), max_files=max_files)
    counts: Counter[str] = Counter()
    evidence: dict[str, list[str]] = {}
    generated: list[str] = []
    excluded: list[str] = []

    for item in inventory:
        rel = item["relative_path"]
        parts = Path(rel).parts
        if any(part in GENERATED_NAMES for part in parts):
            excluded.append(rel)
            continue
        suffix = item["extension"].lower()
        registration = LANGUAGE_REGISTRY.get(suffix)
        if registration:
            language = registration[0]
            counts[language] += 1
            evidence.setdefault(language, []).append(f"extension:{suffix}")

    root_names = {path.name for path in root.iterdir() if path.exists()} if root.exists() else set()
    frameworks: list[str] = []
    build_systems: list[str] = []
    test_frameworks: list[str] = []
    package_managers: list[str] = []

    for name in sorted(root_names):
        marker = MANIFEST_MARKERS.get(name)
        if marker:
            language, package_manager, build_system = marker
            if package_manager:
                package_managers.append(package_manager)
            if build_system:
                build_systems.append(build_system)
            if language and language != "JavaScript/TypeScript":
                evidence.setdefault(language, []).extend(_evidence_for_manifest(name))
            elif language == "JavaScript/TypeScript":
                evidence.setdefault("JavaScript", []).extend(_evidence_for_manifest(name))
                evidence.setdefault("TypeScript", []).extend(_evidence_for_manifest(name))
        for framework in PROJECT_MARKERS.get(name, []):
            if framework not in frameworks:
                frameworks.append(framework)
        test_framework = TEST_MARKERS.get(name)
        if test_framework and test_framework not in test_frameworks:
            test_frameworks.append(test_framework)

    if any(root.rglob("*.csproj")):
        package_managers.append("NuGet")
        build_systems.append(".NET")
        test_frameworks.append("dotnet test")
    for package in root.rglob("*.csproj"):
        evidence.setdefault("C#", []).append("manifest:" + package.name)
    for solution in root.rglob("*.sln"):
        evidence.setdefault("C#", []).append("manifest:" + solution.name)

    if counts:
        total = sum(counts.values())
        detections = []
        for language, count in counts.items():
            manifest_bonus = 0.25 if any("manifest:" in item for item in evidence.get(language, [])) else 0.0
            confidence = min(1.0, 0.55 + (count / max(total, 1)) * 0.35 + manifest_bonus)
            detections.append(LanguageDetection(language, count, round(confidence, 3), sorted(set(evidence.get(language, [])))))
        detections.sort(key=lambda item: (-item.confidence, item.language))
    else:
        detections = []

    if "Maven" in frameworks:
        build_systems.append("Maven")
    if "Gradle" in frameworks:
        build_systems.append("Gradle")

    for value in [package_managers, build_systems, frameworks, test_frameworks]:
        value[:] = sorted(set(value))

    return RepositoryLanguageProfile(
        languages=detections,
        frameworks=frameworks,
        build_systems=build_systems,
        test_frameworks=test_frameworks,
        package_managers=package_managers,
        generated_or_vendored=generated,
        excluded_files=excluded,
        no_recognized_source=not bool(detections),
    )
