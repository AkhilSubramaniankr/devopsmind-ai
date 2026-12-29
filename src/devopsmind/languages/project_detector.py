from pathlib import Path

from src.devopsmind.languages.detector import detect_repository


def summarize_project(repository_path: str | Path) -> dict:
    profile = detect_repository(repository_path)
    return {
        "languages": [
            {"language": item.language, "file_count": item.file_count, "confidence": item.confidence, "evidence": item.evidence}
            for item in profile.languages
        ],
        "frameworks": profile.frameworks,
        "build_systems": profile.build_systems,
        "test_frameworks": profile.test_frameworks,
        "package_managers": profile.package_managers,
        "excluded_file_count": len(profile.excluded_files),
        "no_recognized_source": profile.no_recognized_source,
    }
