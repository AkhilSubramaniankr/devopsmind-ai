from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import datetime
import sqlite3
from contextlib import closing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
from langchain_ollama import OllamaEmbeddings, OllamaLLM
from ollama import ResponseError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from src.devopsmind.config import settings
from src.devopsmind.database.sqlite import init_db
from src.devopsmind.ingestion.file_parser import scan_repository
from src.devopsmind.rag.ollama_health import OllamaHealthService

_DOCUMENT_SUFFIXES = {
    ".md",
    ".markdown",
    ".rst",
    ".txt",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".pdf",
    ".py", ".pyi", ".java", ".js", ".jsx", ".mjs", ".ts", ".tsx",
    ".cs", ".go", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".php",
}
_CHUNKING_VERSION = "logical-lines-v1"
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


def _chunks(text: str, size: int = 1200, overlap: int = 150) -> list[dict[str, Any]]:
    normalized_lines = [line.rstrip() for line in text.splitlines()]
    normalized = "\n".join(normalized_lines).strip()
    if not normalized:
        return []
    chunks: list[dict[str, Any]] = []
    cursor = 0
    for start_char in range(0, len(normalized), size - overlap):
        chunk = normalized[start_char : start_char + size]
        if not chunk.strip():
            continue
        prefix = normalized[:start_char]
        end_char = start_char + len(chunk)
        start_line = prefix.count("\n") + 1
        end_line = normalized[:end_char].count("\n") + 1
        chunks.append({"content": chunk, "start_line": start_line, "end_line": end_line, "chunk_index": cursor})
        cursor += 1
    return chunks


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
        self.embedder = embedder
        self.embedder_injected = embedder is not None
        self.rag_stages: list[dict[str, Any]] = []
        if embedder is None:
            self.embedder = OllamaEmbeddings(
                model=settings.OLLAMA_EMBEDDING_MODEL,
                base_url=settings.OLLAMA_BASE_URL,
            )

    def _record_rag_stage(
        self,
        stage: str,
        status: str,
        started_at: float,
        repository_id: str,
        details: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "stage": stage,
            "status": status,
            "timestamp": datetime.now().astimezone().isoformat(),
            "duration_ms": round((time.monotonic() - started_at) * 1000, 2),
            "repository_id": repository_id,
        }
        if details:
            entry["details"] = details
        if error:
            entry["error"] = error
        self.rag_stages.append(entry)

    def index_and_retrieve(
        self,
        repository_path: str | Path,
        query: str,
        limit: int = 5,
        analysis_run_id: str | None = None,
        user_id: str | None = None,
        repository_id: str | None = None,
        language_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        root = Path(repository_path).resolve(strict=True)
        repository_id = repository_id or str(root)
        initialized_at = time.monotonic()
        self.rag_stages = []
        self._record_rag_stage("RAG initialization", "SUCCESS", initialized_at, repository_id, {"analysis_run_id": analysis_run_id})
        if not root.is_dir():
            raise ValueError("Documentation root must be a directory")
        if not query.strip():
            return {"status": "SKIPPED", "chunks_indexed": 0, "matches": []}
        init_db(self.db_path)

        if not self.embedder_injected:
            health_started = time.monotonic()
            health = OllamaHealthService(
                settings.OLLAMA_BASE_URL,
                settings.OLLAMA_MODEL,
                settings.OLLAMA_EMBEDDING_MODEL,
            ).check()
            self._record_rag_stage(
                "Ollama connectivity", "SUCCESS" if health.available else "FAILED", health_started, repository_id,
                {"base_url": settings.OLLAMA_BASE_URL, "chat_model_available": health.chat_model_available, "embedding_model_available": health.embedding_model_available},
                None if health.available else "; ".join(health.details),
            )
            if not health.available:
                detail = " ".join(health.details) or "Ollama embedding health check failed."
                raise RuntimeError(
                    f"Ollama RAG health check failed at {settings.OLLAMA_BASE_URL}. {detail}"
                )

        language_by_extension = {
            ".py": "Python", ".java": "Java", ".js": "JavaScript", ".jsx": "JavaScript",
            ".mjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".cs": "C#",
            ".go": "Go", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++",
            ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".hxx": "C++", ".php": "PHP",
        }
        language_by_path = {
            entry["file_path"]: language
            for language, entries in (language_context or {}).get(
                "parser_selection", {}
            ).items()
            for entry in entries
        }
        framework_by_language: dict[str, set[str]] = {}
        for item in (language_context or {}).get("detected_frameworks", []):
            for language in item.get("languages", []):
                framework_by_language.setdefault(language, set()).add(str(item["name"]))
        documents: list[dict[str, Any]] = []
        discovery_started = time.monotonic()
        inventory = scan_repository(str(root), max_files=20_000)
        eligible = [entry for entry in inventory if Path(entry["full_path"]).suffix.casefold() in _DOCUMENT_SUFFIXES]
        self._record_rag_stage("Java/document discovery", "SUCCESS", discovery_started, repository_id, {"documents_discovered": len(eligible), "java_files_discovered": sum(Path(entry["full_path"]).suffix.casefold() == ".java" for entry in eligible)})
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
                content = (
                    "\n".join(
                        page.extract_text() or "" for page in PdfReader(path).pages
                    )
                    if path.suffix.casefold() == ".pdf"
                    else path.read_text(encoding="utf-8", errors="replace")
                )
            except (OSError, PdfReadError, ValueError) as exc:
                raise RuntimeError(
                    f"Could not read documentation file {path.relative_to(root)}: {exc}"
                ) from exc
            content = _redact_secrets(content)
            suffix = path.suffix.casefold()
            source_path = path.relative_to(root).as_posix()
            language = language_by_path.get(source_path) or language_by_extension.get(suffix)
            document_type = "source" if language else "documentation"
            framework = (
                ", ".join(sorted(framework_by_language[language]))
                if language in framework_by_language else None
            )
            for chunk in _chunks(content):
                text = chunk["content"]
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                documents.append({
                    "source_path": source_path,
                    "file_name": path.name,
                    "chunk_index": chunk["chunk_index"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "digest": digest,
                    "text": text,
                    "language": language,
                    "framework": framework,
                    "document_type": document_type,
                    "analysis_run_id": analysis_run_id,
                })

        chunk_started = time.monotonic()
        self._record_rag_stage("Chunk creation and metadata", "SUCCESS" if documents else "SKIPPED", chunk_started, repository_id, {"chunks_created": len(documents), "java_chunks": sum(item["language"] == "Java" for item in documents)})

        if not documents:
            with closing(sqlite3.connect(self.db_path, timeout=10)) as connection, connection:
                connection.execute(
                    """UPDATE knowledge_chunks SET is_active=0
                        WHERE repository_path=? AND (? IS NULL OR user_id=? )
                          AND (? IS NULL OR repository_id=? )""",
                    (str(root), user_id, user_id, repository_id, repository_id),
                )
            return {"status": "NO DATA", "chunks_indexed": 0, "matches": []}
        if len(documents) > _MAX_CHUNKS:
            raise ValueError(f"Documentation exceeds the {_MAX_CHUNKS}-chunk RAG limit")

        root_key = str(root)
        vectors: dict[tuple[str, int], list[float]] = {}
        missing: list[dict[str, Any]] = []
        with closing(sqlite3.connect(self.db_path, timeout=10)) as connection:
            for document in documents:
                row = connection.execute(
                    """SELECT embedding_json FROM knowledge_chunks
                       WHERE repository_path=? AND source_path=? AND chunk_index=?
                         AND content_hash=? AND embedding_model=? AND chunking_version=? AND is_active=1
                         AND (? IS NULL OR user_id=? ) AND (? IS NULL OR repository_id=? )""",
                    (root_key, document["source_path"], document["chunk_index"], document["digest"],
                     settings.OLLAMA_EMBEDDING_MODEL, _CHUNKING_VERSION,
                     user_id, user_id, repository_id, repository_id),
                ).fetchone()
                if row:
                    try:
                        vector = json.loads(row[0])
                        if isinstance(vector, list) and vector and all(isinstance(value, (int, float)) and math.isfinite(float(value)) for value in vector):
                            vectors[(document["source_path"], document["chunk_index"])] = [float(value) for value in vector]
                            continue
                    except (TypeError, json.JSONDecodeError):
                        pass
                missing.append(document)

        embedding_errors: list[str] = []
        embedding_started = time.monotonic()
        new_vectors_count = 0
        for start in range(0, len(missing), _EMBEDDING_BATCH_SIZE):
            batch = missing[start : start + _EMBEDDING_BATCH_SIZE]
            for attempt in range(2):
                try:
                    batch_vectors = self.embedder.embed_documents([item["text"] for item in batch])
                    if len(batch_vectors) != len(batch):
                        raise RuntimeError("Embedding provider returned an unexpected vector count")
                    dimension = None
                    for document, vector in zip(batch, batch_vectors):
                        if not isinstance(vector, list) or not vector:
                            raise RuntimeError("Embedding provider returned an empty vector")
                        if not all(isinstance(value, (int, float)) and math.isfinite(float(value)) for value in vector):
                            raise RuntimeError("Embedding provider returned an invalid vector")
                        if dimension is None:
                            dimension = len(vector)
                        elif len(vector) != dimension:
                            raise RuntimeError("Embedding provider returned inconsistent vector dimensions")
                        vectors[(document["source_path"], document["chunk_index"])] = [float(value) for value in vector]
                        new_vectors_count += 1
                    break
                except (httpx.HTTPError, ResponseError, OSError, RuntimeError) as exc:
                    if attempt == 0:
                        continue
                    source_paths = sorted({item["source_path"] for item in batch})
                    embedding_errors.append(f"Failed to embed batch for {', '.join(source_paths)}: {exc}")

        self._record_rag_stage(
            "Embedding generation and vector validation",
            "PARTIAL" if embedding_errors else "SUCCESS",
            embedding_started,
            repository_id,
            {"batches": max(1, (len(missing) + _EMBEDDING_BATCH_SIZE - 1) // _EMBEDDING_BATCH_SIZE), "vectors_generated": len(vectors), "failed_batches": len(embedding_errors)},
            "; ".join(embedding_errors) if embedding_errors else None,
        )
        if embedding_errors and new_vectors_count == 0:
            raise RuntimeError(
                f"Could not create document embeddings with local Ollama model "
                f"'{settings.OLLAMA_EMBEDDING_MODEL}' at {settings.OLLAMA_BASE_URL}. "
                f"Confirm Ollama is running and the model is available "
                f"(ollama pull {settings.OLLAMA_EMBEDDING_MODEL}). "
                f"Cause: {'; '.join(embedding_errors)}"
            )

        try:
            query_vector = self.embedder.embed_query(query)
            if not isinstance(query_vector, list) or not query_vector:
                raise RuntimeError("Embedding provider returned an empty query vector")
            if not all(isinstance(value, (int, float)) and math.isfinite(float(value)) for value in query_vector):
                raise RuntimeError("Embedding provider returned an invalid query vector")
            query_vector = [float(value) for value in query_vector]
            for vector in vectors.values():
                if len(vector) != len(query_vector):
                    raise RuntimeError("Embedding dimensions do not match the query vector")
        except (httpx.HTTPError, ResponseError, OSError, RuntimeError) as exc:
            raise RuntimeError(
                f"Could not create embeddings or query vector with local Ollama model "
                f"'{settings.OLLAMA_EMBEDDING_MODEL}' at {settings.OLLAMA_BASE_URL}. "
                f"Confirm Ollama is running and the model is available. Cause: {exc}"
            ) from exc

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        root_key = str(root)
        failed_sources = sorted({item["source_path"] for item in missing if not vectors.get((item["source_path"], item["chunk_index"]))})
        with closing(sqlite3.connect(self.db_path, timeout=10)) as connection, connection:
            connection.execute(
                """UPDATE knowledge_chunks SET is_active=0
                    WHERE repository_path=? AND (? IS NULL OR user_id=? )
                      AND (? IS NULL OR repository_id=? )""",
                (root_key, user_id, user_id, repository_id, repository_id),
            )
            for document in documents:
                key = (document["source_path"], document["chunk_index"])
                vector = vectors.get(key)
                if vector is None:
                    continue
                connection.execute(
                    """INSERT INTO knowledge_chunks
                       (repository_path, source_path, chunk_index, content_hash, content,
                        embedding_json, indexed_at, is_active, document_id, repository_id, analysis_run_id,
                        file_name, language, framework, start_line, end_line, document_type,
                        embedding_model, chunking_version, created_at, user_id)
                       VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
                       ON CONFLICT(repository_path, source_path, chunk_index)
                       DO UPDATE SET content = excluded.content,
                                     content_hash = excluded.content_hash,
                                     embedding_json = excluded.embedding_json,
                                     indexed_at = excluded.indexed_at,
                                     is_active = 1,
                                     repository_id = excluded.repository_id,
                                     analysis_run_id = excluded.analysis_run_id,
                                     file_name = excluded.file_name,
                                     language = excluded.language,
                                     framework = excluded.framework,
                                     start_line = excluded.start_line,
                                     end_line = excluded.end_line,
                                     document_type = excluded.document_type,
                                     embedding_model = excluded.embedding_model,
                                     chunking_version = excluded.chunking_version""",
                    (
                        root_key, document["source_path"], int(document["chunk_index"]),
                        document["digest"], document["text"], json.dumps(vector),
                        hashlib.sha256(document["source_path"].encode("utf-8")).hexdigest(),
                        repository_id, document.get("analysis_run_id"), document["file_name"], document["language"], document["framework"],
                        document["start_line"], document["end_line"], document["document_type"],
                        settings.OLLAMA_EMBEDDING_MODEL, _CHUNKING_VERSION, user_id,
                    ),
                )
            for source_path in failed_sources:
                connection.execute(
                    """UPDATE knowledge_chunks SET is_active=1
                        WHERE repository_path=? AND source_path=?
                          AND (? IS NULL OR user_id=? )
                          AND (? IS NULL OR repository_id=? )""",
                    (root_key, source_path, user_id, user_id, repository_id, repository_id),
                )
            connection.execute(
                """DELETE FROM knowledge_chunks
                    WHERE repository_path=? AND is_active=0
                      AND (? IS NULL OR user_id=? )
                      AND (? IS NULL OR repository_id=? )""",
                (root_key, user_id, user_id, repository_id, repository_id),
            )
            rows = connection.execute(
                """SELECT source_path, content, embedding_json
                   FROM knowledge_chunks
                   WHERE repository_path = ? AND is_active = 1
                     AND (? IS NULL OR user_id=? )
                     AND (? IS NULL OR repository_id=? )""",
                (root_key, user_id, user_id, repository_id, repository_id),
            ).fetchall()

        persistence_started = time.monotonic()
        self._record_rag_stage("SQLite persistence", "SUCCESS", persistence_started, repository_id, {"active_chunks": len(rows), "analysis_run_id": analysis_run_id})

        retrieval_started = time.monotonic()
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
            if score > 0.0
        ]
        status = "PARTIAL" if embedding_errors else "COMPLETED"
        self._record_rag_stage("Retrieval", "SUCCESS" if matches else "PARTIAL", retrieval_started, repository_id, {"matches": len(matches), "limit": limit, "java_matches": sum(match["source_path"].lower().endswith(".java") for match in matches)})
        return {
            "status": status,
            "chunks_indexed": len(vectors),
            "chunks_discovered": len(documents),
            "failed_documents": sorted(set(failed_sources)),
            "embedding_errors": embedding_errors,
            "embedding_model": settings.OLLAMA_EMBEDDING_MODEL,
            "retrieval_status": "EMPTY" if not matches else "COMPLETED",
            "stages": self.rag_stages,
            "matches": matches,
        }

    def generate_grounded_answer(self, query: str, matches: list[dict[str, Any]]) -> dict[str, Any]:
        if not matches:
            return {
                "status": "NO DATA",
                "answer": "No relevant repository context was retrieved, so I cannot make a source-backed claim.",
                "sources": [],
            }
        context_started = time.monotonic()
        context = "\n\n".join(
            f"Source: {match['source_path']}\n{match['content']}"
            for match in matches
        )[:20_000]
        context = context[:20_000]
        self._record_rag_stage("Context construction", "SUCCESS", context_started, "repository-scoped", {"matches": len(matches), "context_chars": len(context)})
        llm_started = time.monotonic()
        prompt = (
            "Answer only from the retrieved repository evidence below. "
            "Distinguish repository facts from general knowledge and inference. "
            "If evidence is insufficient, say so. Include source file references.\n\n"
            f"Repository evidence:\n{context}\n\nQuestion: {query}"
        )
        try:
            llm = OllamaLLM(base_url=settings.OLLAMA_BASE_URL, model=settings.OLLAMA_MODEL)
            answer = llm.invoke(prompt).strip()
        except (httpx.HTTPError, ResponseError, OSError, RuntimeError) as exc:
            self._record_rag_stage("LLM response generation", "FAILED", llm_started, "repository-scoped", {"model": settings.OLLAMA_MODEL}, f"{type(exc).__name__}: {exc}")
            return {
                "status": "FAILED",
                "answer": f"Retrieved evidence, but chat generation failed: {type(exc).__name__}: {exc}",
                "sources": [match["source_path"] for match in matches],
            }
        self._record_rag_stage("LLM response generation", "SUCCESS", llm_started, "repository-scoped", {"model": settings.OLLAMA_MODEL, "answer_chars": len(answer)})
        return {
            "status": "COMPLETED",
            "answer": answer,
            "sources": [match["source_path"] for match in matches],
            "stages": self.rag_stages,
        }
