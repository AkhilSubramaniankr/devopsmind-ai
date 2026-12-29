from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.devopsmind.agents.code_review_agent import CodeReviewAgent
from src.devopsmind.config import settings


@pytest.mark.skipif(
    os.environ.get("DEVOPSMIND_OLLAMA_INTEGRATION") != "1",
    reason="Set DEVOPSMIND_OLLAMA_INTEGRATION=1 to use the configured local Ollama model.",
)
def test_code_review_invokes_configured_local_ollama_model(tmp_path: Path) -> None:
    source = tmp_path / "sample.py"
    source.write_text("def add(left, right):\n    return left + right\n", encoding="utf-8")
    agent = CodeReviewAgent("ollama-integration-run")

    agent.analyze(
        str(tmp_path),
        {
            "detected_languages": [
                {"language": "Python", "file_count": 1, "confidence": 1.0}
            ],
            "tool_availability": {"Python": {"ruff": False}},
            "file_inventory": [
                {
                    "relative_path": source.name,
                    "full_path": str(source),
                    "extension": ".py",
                    "size_bytes": source.stat().st_size,
                }
            ],
            "language_analysis_results": [],
        },
    )

    assert agent.review_metadata["model"] == settings.OLLAMA_MODEL
    assert agent.review_metadata["ai_status"] == "AVAILABLE"
    assert agent.review_metadata["invocations"] >= 1
