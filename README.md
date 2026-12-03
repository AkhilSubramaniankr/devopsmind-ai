# DevOpsMind AI

DevOpsMind AI is a local-first software project analysis dashboard built with
Python, Streamlit, LangGraph, SQLite, NetworkX, and Ollama. It combines
deterministic static-analysis tools with optional local-LLM assistance and
persists analysis history for review and comparison.

> **Scope note:** This repository implements a useful integrated analysis
> workflow, but it does not implement every capability in the original proposal.
> In particular, root-cause results are correlations rather than proven causes,
> Python is the only language receiving AST/import-graph analysis, and test
> execution requires a configured Docker sandbox. See
> [Current capabilities and limits](#current-capabilities-and-limits).

## Contents

- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Using the dashboard](#using-the-dashboard)
- [Analysis workflow](#analysis-workflow)
- [Agents and capabilities](#agents-and-capabilities)
- [Data storage and privacy](#data-storage-and-privacy)
- [Generated-test safety](#generated-test-safety)
- [Development and verification](#development-and-verification)
- [Troubleshooting](#troubleshooting)
- [Current capabilities and limits](#current-capabilities-and-limits)

## Quick start

### Prerequisites

- Windows PowerShell examples below; the application itself is Python-based.
- Python 3.11 or later.
- Ollama running locally for LLM explanations and documentation embeddings.
- Optional: GitHub CLI (`gh`) authenticated for repository cloning and Actions
  read access.
- Optional: Docker Engine using Linux containers for isolated generated-test
  execution.

### Install Python dependencies

Run these commands from the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

### Set up Ollama

Install Ollama from <https://ollama.com/download>, start its local service, and
download the defaults used in [.env.example](.env.example):

```powershell
ollama pull llama3.2:latest
ollama pull nomic-embed-text
```

The chat model is used for optional findings explanations and generated-test
content. The embedding model is used by local documentation retrieval. Model
names can be changed in `.env` if the corresponding models are available to
Ollama.

### Start the dashboard

```powershell
.\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py
```

Open the local URL printed by Streamlit (normally
<http://localhost:8501>). The dashboard reads the database in read-only mode;
it shows a warning if the configured database has not yet been created. Start
an analysis to initialize the database and store its results.

## Configuration

Settings are defined in [`src/devopsmind/config.py`](src/devopsmind/config.py)
and can be supplied through `.env` in the repository root or process
environment variables.

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama endpoint. Only loopback hosts are accepted. |
| `OLLAMA_MODEL` | `llama3.2:latest` | Local chat model for optional agent assistance. |
| `OLLAMA_EMBEDDING_MODEL` | `nomic-embed-text` | Local embedding model for documentation retrieval. |
| `TEST_SANDBOX_IMAGE` | Empty | Trusted, already-built Docker image required before the UI can enable generated-test execution. |

Application data defaults to `data/`, with SQLite at
`data/devopsmind.db`. The data and database paths are derived from the project
location in configuration; they are not currently exposed as `.env` settings.

The application rejects non-loopback Ollama URLs so source code and logs are
not inadvertently sent to a remote LLM service. This does not replace normal
host security: protect the local machine, database, imported repositories, and
Ollama service according to your environment's requirements.

### Optional GitHub integration

Install the GitHub CLI and authenticate it interactively:

```powershell
gh auth login
gh auth status
```

Grant only the repository and Actions read permissions needed for your use.
Enter a repository in `owner/repository` form in the dashboard. The application
uses `gh` argument arrays rather than a shell command string; credentials are
managed by `gh` and are not written to the DevOpsMind SQLite database. GitHub
Actions monitoring is read-only: it does not start, cancel, or modify workflows.

### Optional Docker sandbox

The test generation and execution agent is disabled in the default analysis
workflow. To enable the dashboard control, build a trusted local image using
the provided [Dockerfile](docker/test-sandbox.Dockerfile):

```powershell
docker build -t devopsmind-test:local -f docker/test-sandbox.Dockerfile docker
```

Set this value in `.env`, restart Streamlit, and explicitly select the generated
test execution option for an analysis:

```dotenv
TEST_SANDBOX_IMAGE=devopsmind-test:local
```

The runner does not pull images automatically. Keep the image and Docker engine
patched, and only use an image you trust. See [Generated-test safety](#generated-test-safety).

## Using the dashboard

The application has seven tabs:

1. **Overview** — latest run status, stored findings, severity counts, and any
   valid legacy health score recorded in SQLite. New analysis runs do not
   fabricate a health score.
2. **Findings Explorer** — filter stored findings by run, severity, and agent;
   expand an item to read its details and recommended fix.
3. **Analysis History** — browse prior runs and download run/finding CSV files.
4. **New Analysis** — choose a local directory, GitHub repository, or ZIP file;
   optionally provide a log file, GitHub repository for Actions monitoring, and
   whether sandboxed generated tests should be enabled.
5. **Architecture** — inspect the directed Python import graph, dependency
   counts, highly connected modules, cycles, and AST parsing issues. Select a
   module to view its source, imports, dependencies, and dependents.
6. **Reports & Comparison** — download stored run data as Markdown or JSON and
   compare two runs, including severity counts and new, resolved, or unchanged
   findings.
7. **Integrations & Diagnosis** — inspect stored preprocessing, GitHub Actions,
   failed workflow log excerpt counts, generated-test outcomes, agent status,
   documentation matches, and same-file finding correlations. It also provides
   a local documentation retrieval input.

### Input and import behavior

- **Local folder:** enter a path to an existing directory. Scanning respects
  `.gitignore` and built-in exclusions such as `.git`, virtual environments,
  caches, and `node_modules`. Symlinked files and directories are not followed.
- **GitHub repository:** enter `owner/repository`. The repository is cloned
  through the authenticated GitHub CLI into `data/imported_projects`; existing
  destinations are not overwritten.
- **ZIP archive:** upload a project ZIP. It is extracted under
  `data/imported_projects` using a content-addressed directory after validating
  paths, symlink entries, entry count, and expanded size.
- **Log file:** optionally provide a path to a local log file. It must identify
  an existing file.

Analysis errors are reported in the run's per-agent status and can result in a
`PARTIAL` run. A skipped optional agent is not represented as a successful
analysis.

## Analysis workflow

The integrated LangGraph workflow uses a shared state and follows this
high-level sequence:

```text
Local folder / GitHub clone / ZIP import
                  |
      Repository inventory + Python AST
                  |
 Code review | Security | Architecture | CI/CD
                  |
     Local logs + failed Actions log excerpts
                  |
      Documentation retrieval (local Ollama)
                  |
        Evidence-based issue correlation
                  |
        Consolidated Markdown/JSON report
                  |
       SQLite findings, history, artifacts
                  |
             Streamlit dashboard
```

Generated tests are an optional branch and are excluded from the default
workflow. Each agent records status and errors in the shared run state. The
report and dashboard use collected findings/artifacts; results are not
represented as verified when the relevant agent was skipped or failed.

## Agents and capabilities

| Agent or component | What it does | Important boundary |
|---|---|---|
| Code review | Runs Ruff against the selected project and converts actual tool output into structured findings. | Local-model explanations, when available, are additional context; Ruff output is the evidence. |
| Security analysis | Runs Bandit and local secret-pattern checks. | Not a dependency vulnerability database, malware scanner, or complete security audit. |
| Architecture analysis | Parses Python modules, resolves in-project imports, builds a NetworkX directed graph, and reports cycles and dependency metrics. | Other supported file types are inventoried, not AST-analyzed; unresolved/dynamic imports may not appear in the graph. |
| Test generation | Optionally asks the local model to generate tests using extracted source context. | Disabled by default; generation does not establish that tests are valid or comprehensive. |
| Test execution | Runs generated test artifacts in the configured Docker image when explicitly enabled. | No host execution fallback is permitted. Docker must be configured and available. |
| CI/CD monitoring | Reads recent GitHub Actions runs, jobs, and steps with `gh`; may collect bounded failed-run log excerpts. | Read-only and optional; no run data is fabricated when none are available. |
| Log analysis | Analyzes an optional local log and available failed workflow excerpts. | Model interpretation is analysis output, not proof of root cause. |
| Documentation RAG | Chunks local documentation/configuration text, redacts common secret patterns, embeds with local Ollama, stores vectors in SQLite, and returns ranked passages. | Retrieval similarity is not a calibrated relevance score or a generated answer. |
| Issue diagnosis | Correlates findings from a shared file and labels a highest-severity item as a candidate cause. | Same-file correlation is not causal proof. |
| Report generation | Builds reports from persisted run/finding/architecture/integration data. | Missing historical artifacts remain missing; the report does not reconstruct unrecorded past data. |

The inventory supports Python, JavaScript/TypeScript, Java, SQL, Markdown,
YAML, TOML, INI, reStructuredText, and plain text. Python is the only language
currently receiving AST and import-graph analysis.

## Data storage and privacy

SQLite stores:

- `analysis_runs` — run ID, project, timestamp, status, and legacy health-score
  field.
- `agent_findings` — structured findings and recommendations.
- `architecture_snapshots` — graph and metric JSON for runs with architecture
  output.
- `knowledge_chunks` — local documentation chunks and Ollama embedding vectors.
- `analysis_artifacts` — integration data and generated report content by run.

Schema additions use additive `CREATE TABLE IF NOT EXISTS` statements. Existing
analysis and finding rows are not intentionally rewritten or deleted. Reports
and dashboard history read stored run results; dashboard database access is
read-only. RAG indexing and analysis persistence write new records or update
their own feature-specific tables.

Imported GitHub repositories, ZIP extracts, the SQLite database, and embeddings
are kept under the local project data directory by default. Review `.gitignore`
before adding local data to version control. Secret redaction covers common
credential formats but cannot guarantee detection of every secret; do not treat
redaction as a substitute for restricting access to local data.

## Generated-test safety

Generated tests are untrusted content. DevOpsMind does not execute them through
the host Python interpreter. Execution is disabled unless both of these are
true:

1. A sandbox image is configured with `TEST_SANDBOX_IMAGE`.
2. A user explicitly enables generated-test execution in the analysis UI.

The Docker invocation is configured with no network, read-only mounts and root
filesystem, dropped capabilities, no-new-privileges, an unprivileged user,
resource limits, and a timeout. Container security depends on the Docker
daemon, host configuration, and image; this is defense-in-depth, not a guarantee
that untrusted code is harmless. Do not mount credentials or sensitive host
directories into the sandbox.

## Development and verification

### Run tests and static checks

From the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\ -v
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m bandit -r src\devopsmind -ll
```

Tests use temporary source trees and SQLite databases, and mock Ollama,
GitHub CLI, and Docker interactions. They do not call Ollama, GitHub, or Docker
and do not execute generated test code. A platform-dependent symlink test can
skip where the operating system does not allow symlink creation.

### Useful manual checks

```powershell
ollama list
gh auth status
docker info
```

These check service/tool availability only; they do not prove that the
corresponding integration is working for a particular project or permission
set.

### Project map

```text
src/devopsmind/
  agents/          Specialized analysis and reporting agents
  database/        SQLite initialization and additive schema
  ingestion/       Local, ZIP, and GitHub repository inputs
  orchestration/   Shared LangGraph workflow
  preprocessing/   File inventory and Python AST extraction
  schemas/         Structured finding types
  ui/              Streamlit dashboard
  utils/           Shared utilities such as sensitive-text redaction
tests/
  unit/            Unit and integration-focused tests
  fixtures/        Explicit security demonstration fixture
docker/            Optional generated-test sandbox image
```

## Troubleshooting

### Streamlit reports that the database is missing

The dashboard does not create or mutate the database on read. Run an analysis
from **New Analysis** to initialize the schema and persist a run. Confirm the
configured project data directory is writable.

### Ollama connection or model errors

Start the Ollama service and verify the configured model names with
`ollama list`. Pull missing models using the commands in [Quick start](#quick-start).
Only loopback Ollama URLs are accepted by configuration.

### GitHub clone or Actions access fails

Check `gh auth status`, confirm the repository uses `owner/repository` format,
and verify that the authenticated account can access the repository and its
Actions data. An empty run list is reported as no runs, not as a successful
pipeline.

### Generated-test control is disabled

Set `TEST_SANDBOX_IMAGE` to a trusted image that is already built locally,
restart Streamlit, and verify that the Docker daemon is running. The app does
not automatically download images or fall back to host execution.

### Architecture snapshot is unavailable for an old run

Historical graph data is only available for runs that stored an architecture
snapshot. The Architecture tab labels a current-source scan as a fresh scan;
it is not presented as a reconstruction of a historical graph.

## Current capabilities and limits

- Live LLM explanations and embeddings require a reachable local Ollama service.
  Their end-to-end behavior depends on installed model versions and output.
- Real generated-test execution requires Docker in Linux-container mode and a
  trusted local image. If Docker is unavailable, the runner reports the
  infrastructure limitation; tests do not execute generated code.
- GitHub Actions monitoring requires authenticated `gh` access. Availability
  and visible workflow data depend on repository permissions and run history.
- Root-cause candidates are based on shared-file correlation, not causal
  analysis.
- AST and dependency-graph analysis currently covers Python only.
- No dependency CVE database, automatic repository patch application,
  deployment automation, or generalized issue-tracker integration is provided.
- Reports can only include data stored for the selected run. Older runs do not
  gain architecture or integration artifacts retroactively.
- Embedding similarity is a ranking signal, not a calibrated confidence value.

## License and contribution

No license or contribution policy is declared in this repository. Confirm the
project owner's terms before redistributing or contributing.
