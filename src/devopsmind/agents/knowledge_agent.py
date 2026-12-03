from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from langchain_ollama import OllamaEmbeddings

from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.ingestion.file_parser import scan_repository

_DOCUMENT_SUFFIXES = {
    ".md",
    ".markdown",
    ".rst",
    ".txt",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
}
_MAX_INDEXED_FILES = 2_000
_MAX_DOCUMENTATION_BYTES = 20_000_000
_MAX_CHUNKS = 2_000
_EMBEDDING_BATCH_SIZE = 32
_SECRET_PATTERN = re.compile(
    r"(?i)(api[_-]?key|secret[_-]?key|password|token)\s*[:=]\s*(['\"]?)[^\s,'\"]{8,}\2"
)
_AWS_KEY_PATTERN = re.compile(r"\bAKIA[0-9A-Z]{16}\b")


def _redact_secrets(text: str) -> str:
    text = _SECRET_PATTERN.sub(r"\1=[REDACTED]", text)
    return _AWS_KEY_PATTERN.sub("[REDACTED_AWS_KEY]", text)


def _chunks(text: str, size: int = 1200, overlap: int = 150) -> list[str]:
    normalized = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    if not normalized:
        return []
    return [
        normalized[start : start + size]
        for start in range(0, len(normalized), size - overlap)
    ]


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    left_norm = sum(value * value for value in left) ** 0.5
    right_norm = sum(value * value for value in right) ** 0.5
    if not left_norm or not right_norm:
        return 0.0
    return sum(a * b for a, b in zip(left, right)) / (left_norm * right_norm)


class DocumentationRAGAgent:
    """Indexes local project documentation with Ollama embeddings and SQLite vectors."""

    def __init__(self, db_path: str | Path | None = None, embedder: Any = None) -> None:
        self.db_path = Path(db_path or settings.DB_PATH)
        self.embedder = embedder or OllamaEmbeddings(
            model=settings.OLLAMA_EMBEDDING_MODEL,
            base_url=settings.OLLAMA_BASE_URL,
        )

    def index_and_retrieve(
        self,
        repository_path: str | Path,
        query: str,
        limit: int = 5,
    ) -> dict[str, Any]:
        root = Path(repository_path).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Documentation root must be a directory")
        if not query.strip():
            return {"status": "no_query", "chunks_indexed": 0, "matches": []}
        init_db(self.db_path)

        documents: list[tuple[str, str, str]] = []
        inventory = scan_repository(str(root), max_files=20_000)
        if len(inventory) > _MAX_INDEXED_FILES:
            eligible_files = [
                entry
                for entry in inventory
                if Path(entry["full_path"]).suffix.casefold() in _DOCUMENT_SUFFIXES
            ]
            if len(eligible_files) > _MAX_INDEXED_FILES:
                raise ValueError(
                    f"Repository contains more than {_MAX_INDEXED_FILES} documentation files"
                )
        total_bytes = 0
        for entry in inventory:
            path = Path(entry["full_path"])
            if (
                path.suffix.casefold() not in _DOCUMENT_SUFFIXES
                or entry["size_bytes"] > 1_000_000
            ):
                continue
            total_bytes += entry["size_bytes"]
            if total_bytes > _MAX_DOCUMENTATION_BYTES:
                raise ValueError(
                    "Documentation exceeds the local RAG indexing size limit"
                )
            try:
                content = _redact_secrets(
                    path.read_text(encoding="utf-8", errors="replace")
                )
            except OSError:
                continue
            for index, chunk in enumerate(_chunks(content)):
                digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
                documents.append(
                    (str(path.relative_to(root)), str(index), digest, chunk)
                )

        if not documents:
            return {"status": "no_documents", "chunks_indexed": 0, "matches": []}
        if len(documents) > _MAX_CHUNKS:
            raise ValueError(f"Documentation exceeds the {_MAX_CHUNKS}-chunk RAG limit")

        vectors: list[list[float]] = []
        for start in range(0, len(documents), _EMBEDDING_BATCH_SIZE):
            batch = documents[start : start + _EMBEDDING_BATCH_SIZE]
            vectors.extend(self.embedder.embed_documents([item[3] for item in batch]))
        if len(vectors) != len(documents):
            raise RuntimeError("Embedding provider returned an unexpected vector count")

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        root_key = str(root)
        with sqlite3.connect(self.db_path, timeout=10) as connection:
            connection.execute(
                "UPDATE knowledge_chunks SET is_active = 0 WHERE repository_path = ?",
                (root_key,),
            )
            for (source_path, chunk_index, digest, text), vector in zip(
                documents, vectors
            ):
                connection.execute(
                    """INSERT INTO knowledge_chunks
                       (repository_path, source_path, chunk_index, content_hash, content,
                        embedding_json, indexed_at, is_active)
                       VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, 1)
                       ON CONFLICT(repository_path, source_path, chunk_index)
                       DO UPDATE SET content = excluded.content,
                                     content_hash = excluded.content_hash,
                                     embedding_json = excluded.embedding_json,
                                     indexed_at = excluded.indexed_at,
                                     is_active = 1""",
                    (
                        root_key,
                        source_path,
                        int(chunk_index),
                        digest,
                        text,
                        json.dumps(vector),
                    ),
                )
            connection.commit()

            query_vector = self.embedder.embed_query(query)
            rows = connection.execute(
                """SELECT source_path, content, embedding_json
                   FROM knowledge_chunks
                   WHERE repository_path = ? AND is_active = 1""",
                (root_key,),
            ).fetchall()

        scored: list[tuple[float, str, str]] = []
        for source_path, content, vector_json in rows:
            try:
                vector = json.loads(vector_json)
            except (TypeError, json.JSONDecodeError) as exc:
                raise RuntimeError(
                    f"Stored embedding for {source_path} is malformed"
                ) from exc
            scored.append(
                (_cosine_similarity(query_vector, vector), source_path, content)
            )
        scored.sort(key=lambda result: (-result[0], result[1]))
        matches = [
            {"similarity": score, "source_path": source, "content": content}
            for score, source, content in scored[: max(1, limit)]
        ]
        return {
            "status": "success",
            "chunks_indexed": len(documents),
            "matches": matches,
        }
