from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Finding(BaseModel):
    id: str
    run_id: str
    agent_name: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
    file_path: str
    line_number: int | None = None
    title: str
    description: str
    recommended_fix: str | None = None
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())