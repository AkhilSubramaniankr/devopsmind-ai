# DevOpsMind AI Architecture

## Runtime

DevOpsMind AI remains a local-first Python and Streamlit application. A
LangGraph workflow coordinates analysis agents; Ollama is used for local
language-model and embedding operations; SQLite stores run artifacts, findings,
architecture snapshots, and RAG chunks. Language detection and parser selection
are deterministic and do not require an LLM or a paid service.

## Repository analysis flow

```text
Repository ingestion
  -> repository preprocessing and registered parsers
  -> Language Intelligence planning layer
  -> code review
  -> security
  -> architecture
  -> optional Python test generation
  -> CI/CD monitoring
  -> log analysis
  -> documentation RAG
  -> issue diagnosis
  -> report generation
  -> SQLite persistence
```

Preprocessing builds the bounded file inventory and invokes the existing
`ANALYZERS` registry once for normalized per-file structures. The Language
Intelligence Agent consumes that inventory and output; it plans parser use but
does not parse source files itself. Python architecture retains its existing
AST dependency-graph path. Architecture uses the normalized preprocessing
results for Java and the other supported non-Python languages.

## Language Intelligence layer

This deterministic preprocessing stage runs immediately after repository
preprocessing and before the nine engineering agents. It combines the existing
language detector, parser registry, tool registry, source inventory, and bounded
manifest inspection. It has no separate agent lifecycle or LLM call. Framework
and project classifications include evidence and are marked `CONFIRMED` when a
dependency or explicit manifest/configuration proves them, otherwise
`PROBABLE`.

The result includes:

- Confirmed and probable languages with file counts, confidence, and evidence.
- Frameworks, build systems, package managers, test frameworks, and project
  types.
- Per-source-file parser name, version, availability, capability, fallback
  status, and limitations.
- Detected and missing external tools.
- A per-language capability matrix and mixed-language execution plan.
- Manifest and analysis diagnostics.

The layer does not claim that detected tools were executed successfully.
Capability statuses distinguish full/structural parsing from regex fallback,
and report RAG as dependent on a running, configured local Ollama service.
Malformed manifests produce diagnostics while the remaining analysis workflow
continues. A planning exception is stored in language diagnostics without
adding a tenth engineering-agent status; downstream agents still run using
their existing fallback behavior.

## Shared state and integrations

The LangGraph `DevOpsState` carries the original preprocessing and parser
outputs plus these language-intelligence values:

- `detected_languages`
- `detected_frameworks`
- `detected_build_systems`
- `project_types`
- `language_analysis_plan`
- `parser_selection`
- `tool_availability`
- `capability_matrix`
- `language_diagnostics`
- `language_intelligence`

Code review and security consume the shared language/tool context instead of
re-detecting the repository. Python test generation uses detected pytest
evidence when available and reports unsupported Python test frameworks rather
than generating tests in the wrong format. Architecture consumes normalized
parser results. Log analysis, RAG, CI/CD, diagnosis, and reports receive or
retain language/framework/build-system context.

## Persistence and repository isolation

Language-intelligence results are stored in the
`language_intelligence_results` table, keyed by `analysis_run_id` and associated
with `repository_id`. Language, framework, build-system, project, parser, tool,
capability, plan, diagnostic, and timestamp values are stored as JSON/text
columns. This table is the canonical persisted result; readers hydrate it into
the integrations view for compatibility with the Agent Center. New analysis
artifact rows do not duplicate the full result. Schema changes are additive;
existing analysis history and RAG tables remain compatible.

## Current parser and analysis limits

- Python uses the standard-library AST analyzer.
- Java uses `javalang` where installed, with the existing regex fallback.
- JavaScript, TypeScript, C#, Go, C, C++, and PHP use partial regex structural
  extraction; this is not compiler-grade parsing or type resolution.
- Dedicated code-review and security tools are only reported as available when
  detected. Existing execution coverage is language-specific and remains
  limited where no scanner is integrated.
- Test generation targets Python and requires its configured sandbox for
  execution.
- RAG embeddings and grounded generation require local Ollama and its
  configured models.

## Architecture Explorer behavior

- The repository dependency graph is language-neutral and uses Modules, dependency edges,
  highly-connected modules, isolated modules, cycles, and parser diagnostics.
- Python dependencies use `ast`; Java uses `javalang` or the existing structural fallback.
  Internal package/class matches are evidence-based; external imports are shown separately.
- Zero resolved edges is not interpreted as proof that a repository has no dependencies.
  The UI distinguishes parsed-with-no-internal-dependencies, partial parsing, unavailable
  parsing, parse errors, and unresolved external imports.
- Component and class diagrams support Plotly zoom/pan and source-evidence labels.
- Activity, sequence, deployment, database ER, and API diagrams remain conditional and
  never invent relationships from imports alone.

## Overview database refresh

The New Analysis page's `Refresh database results` button re-reads SQLite for the
authenticated user's internal ID, excludes failed and incomplete runs, and selects
the newest completed analysis using persisted timestamp with `run_id` as the
deterministic tie-breaker. There is no separate Overview refresh button. The existing
`dm_selected_run` session value is the authoritative selection and is preserved while
navigating. Manual selection of an older run remains supported until the next explicit
refresh or a newly completed successful analysis.
