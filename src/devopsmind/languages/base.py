from abc import ABC, abstractmethod
from pathlib import Path

from src.devopsmind.languages.models import LanguageFileResult


class BaseLanguageAnalyzer(ABC):
    language: str

    @abstractmethod
    def detect_source_files(self, repository_path: str | Path) -> list[Path]:
        raise NotImplementedError

    @abstractmethod
    def analyze_file(self, file_path: str | Path) -> LanguageFileResult:
        raise NotImplementedError
