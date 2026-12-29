from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class OllamaHealth:
    available: bool
    chat_model_available: bool
    embedding_model_available: bool
    base_url: str
    details: list[str]


class OllamaHealthService:
    def __init__(self, base_url: str, chat_model: str, embedding_model: str, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.chat_model = chat_model
        self.embedding_model = embedding_model
        self.timeout = timeout

    def check(self) -> OllamaHealth:
        details: list[str] = []
        try:
            response = httpx.get(f"{self.base_url}/api/tags", timeout=self.timeout)
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
        except httpx.TimeoutException:
            return OllamaHealth(False, False, False, self.base_url, ["Ollama connection timed out."])
        except httpx.HTTPError as exc:
            return OllamaHealth(False, False, False, self.base_url, [f"Ollama is unreachable or the base URL is incorrect: {exc}"])
        except (ValueError, TypeError):
            return OllamaHealth(False, False, False, self.base_url, ["Ollama returned an invalid /api/tags response."])

        models = {str(model.get("name", "")) for model in payload.get("models", [])}
        chat = any(name == self.chat_model or name.startswith(self.chat_model.split(":", 1)[0] + ":") for name in models)
        embedding = any(name == self.embedding_model or name.startswith(self.embedding_model.split(":", 1)[0] + ":") for name in models)
        available = True
        if not chat:
            details.append(f"Chat model '{self.chat_model}' is not installed.")
        if not embedding:
            details.append(f"Embedding model '{self.embedding_model}' is not installed.")

        try:
            probe = httpx.post(
                f"{self.base_url}/api/embed",
                json={"model": self.embedding_model, "input": "health probe"},
                timeout=self.timeout,
            )
            probe.raise_for_status()
            probe_payload = probe.json()
            embeddings = probe_payload.get("embeddings")
            if not embeddings or not embeddings[0]:
                details.append("Embedding endpoint returned an empty vector.")
                available = False
        except httpx.TimeoutException:
            details.append("Embedding model loading or embedding generation timed out.")
            available = False
        except httpx.HTTPError as exc:
            details.append(f"Embedding endpoint check failed: {exc}")
            available = False
        except (ValueError, KeyError, TypeError):
            details.append("Embedding endpoint returned an invalid response.")
            available = False

        return OllamaHealth(available and embedding, chat, embedding, self.base_url, details)
