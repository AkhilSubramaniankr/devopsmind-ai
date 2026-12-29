from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Finding(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    run_id: str
    agent_name: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
    file_path: str
    line_number: int | None = None
    title: str
    description: str
    category: str | None = None
    rule_id: str | None = None
    evidence: Any | None = None
    references: Any | None = None
    recommended_fix: str | None = None
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())