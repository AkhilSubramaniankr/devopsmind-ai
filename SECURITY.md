# Security Notes

## Local-only trust boundary

- Ollama and SQLite remain local.
- The application does not use public registration or external authentication services.
- Streamlit sessions contain only a random server-side session token; user ownership is resolved from SQLite.

## Authentication

- Argon2id is used for password hashing.
- Session tokens use 256-bit cryptographic randomness.
- Sessions expire and can be revoked.
- Login failures use a generic message and failed attempts are rate-limited.

## Authorization and storage

- Internal UUID user IDs are used for ownership.
- Resource IDs are checked together with the authenticated internal user ID.
- File access is constrained to `data/users/<internal-user-id>/`.
- ZIP member traversal and absolute paths are rejected.
- Temporary directories are cleaned up after import.

## RAG

- Retrieval, indexing, cache lookup, and deletion are scoped to the authenticated user and repository.
- Legacy RAG chunks without an assigned `user_id` are not exposed.

## Operational limitations

- This is a self-hosted single-computer design, not a public multi-host service.
- Protect the host operating system and the SQLite/database/workspace directories from local file-system access by other OS users.
- Back up the database and `data/users/` together.
