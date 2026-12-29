# Multi-language support matrix

Last validated: 2026-12-16 (language planning layer refactor)

Status values: `PASS`, `PARTIAL`, `FAIL`, `NOT TESTED`, `NOT APPLICABLE`.

| Language | Detection | Parsing | Code review | Security | Architecture | RAG | End-to-End |
|---|---|---|---|---|---|---|---|
| Python | PASS | PASS | PARTIAL | PARTIAL | PASS | PASS | PASS |
| Java | PASS | PASS | PARTIAL | PARTIAL | PASS | PASS | PARTIAL |
| JavaScript | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| TypeScript | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| C# | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| Go | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| C | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| C++ | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |
| PHP | PASS | PARTIAL | PARTIAL | PARTIAL | PARTIAL | PASS | PARTIAL |

## Evidence

The deterministic fixtures are in `tests/fixtures/multilang/`.

- LIA fixture coverage exercises Python, Java, JavaScript, TypeScript, C#, Go,
  C, C++, PHP, and the mixed JavaScript/TypeScript/Java fixture.
- LIA tests also cover manifest/framework/build/test evidence, unavailable
  parsers/tools, malformed manifests, empty repositories, parser errors,
  LangGraph ordering, failure diagnostics/state preservation, and SQLite
  run-scoped persistence.
- Pre-refactor full unit baseline: 133 passed, 1 skipped.
- Post-refactor focused language-planning, persistence, graph, and UI selection:
  50 passed.
- Live Ollama RAG indexing and retrieval passed for all 10 fixture repositories, including the mixed fixture:
  - 35 chunks persisted across 10 repository fixture runs.
  - Each repository returned completed indexing and non-empty retrieval.
- Live Ollama `/api/embed` generated `nomic-embed-text:latest` vectors of 768 dimensions.
- Live mixed-language grounded answer generation returned sources: `README.md`, `Frontend.ts`, `Backend.java`, and `api.js`.
- Post-refactor full unit suite: 139 passed, 1 skipped.

## Implementation details

- A deterministic Language Intelligence Layer executes after preprocessing and
  before the nine engineering agents. It records manifest evidence, confirmed
  versus probable classifications, parser/tool availability, capability
  limitations, and a mixed-language execution plan without an additional LLM
  call or separate agent lifecycle.
- Code review, security, architecture, test generation, CI/CD context,
  documentation RAG, diagnosis, and reports receive or retain language
  intelligence context through the shared LangGraph state.
- Language-planning outcomes are persisted per analysis run in
  `language_intelligence_results`; report artifacts retain a summary, and
  readers hydrate the full record for the Agent Center. The Agent Center
  exposes Repository Intelligence separately from the nine-agent catalog.
- Python uses the existing Python AST analyzer.
- Java uses `javalang` for structural parsing and architecture relationships.
- JavaScript, TypeScript, C#, Go, C, C++, and PHP use explicit regex fallback analyzers. This provides functions, classes/interfaces, imports, and package metadata, but is not full compiler/type analysis.
- Architecture now produces normalized nodes for the supported structural analyzers and preserves Python/JAVA graph behavior.
- RAG discovery includes source files and documentation, retains language/document metadata, embeds with the configured embedding model, persists vectors, and performs repository-scoped retrieval.
- Code review and security agents report available/missing tool diagnostics. Dedicated external scanners are not claimed where no executable is installed.

## Missing dependencies and limitations

- Java external Maven/Gradle/Checkstyle/PMD tools were not found on `PATH`.
- JavaScript/TypeScript ESLint and TypeScript compiler were not found as standalone executables.
- C#, Go, C/C++ and PHP external toolchains/scanners were not found on `PATH`.
- Python modules Ruff, Bandit and pytest are available inside the project interpreter, while standalone executables may not be on `PATH`.
- Regex parsers do not provide compiler-grade type resolution or complete call graphs.
- Fixture tests verify representative behavior; they do not prove real-world source compatibility for every project.
- The planning layer validates detection, selection, planning, and persistence; it does not
  establish that every external scanner or build tool executes successfully.
- The uploaded Java Health Checker repository was not available for repository-specific validation.

## Support policy

A language is `PASS` only for a capability with an executable deterministic test or verified live behavior. Parser fallback capabilities are `PARTIAL` until a full grammar/compiler/parser is integrated and tested with imports, inheritance, and call relationships.
