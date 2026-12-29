# DevOpsMind AI

DevOpsMind AI is a local-first software project analysis dashboard built with
Python, Streamlit, LangGraph, SQLite, NetworkX, and Ollama. It combines
deterministic static-analysis tools with optional local-LLM assistance and
persists analysis history for review and comparison.

> **Scope note:** This repository implements a useful integrated analysis
> workflow, but it does not implement every capability in the original proposal.
> In particular, root-cause results are correlations rather than proven causes,
> Python receives full AST analysis, while Java, JavaScript, TypeScript, C#, Go,
> C, C++, and PHP receive centralized detection and partial structural extraction,
> and test execution requires a configured Docker sandbox. See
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
ollama pull qwen2.5-coder:14b
ollama pull nomic-embed-text
```

The chat model is used for optional findings explanations and generated-test
content. The embedding model is used by local documentation retrieval. Model
names can be changed in `.env` if the corresponding models are available to
Ollama.

### Initialize authentication

Initialize the database and create the first local Administrator. No default
password is hardcoded:

```powershell
.\.venv\Scripts\python.exe -c "from src.devopsmind.database.sqlite import init_db; init_db()"
.\.venv\Scripts\python.exe scripts\bootstrap_admin.py
```

The login page provides the same secure first-Administrator bootstrap when no
accounts exist. See [AUTHENTICATION.md](AUTHENTICATION.md),
[USER_ISOLATION.md](USER_ISOLATION.md), and
[DATABASE_MIGRATION.md](DATABASE_MIGRATION.md).

### Start the dashboard

Open PowerShell in the repository root (`C:\Users\test\Desktop\devopsmind-ai`
in the normal development environment), then run:

```powershell
# Start the local Ollama service, if it is not already running
ollama serve
```

Keep that terminal open. In a second PowerShell terminal at the repository root,
start the dashboard:

```powershell
cd C:\Users\test\Desktop\devopsmind-ai
.\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py --server.address 127.0.0.1 --server.port 8501
```

Open <http://127.0.0.1:8501> in a browser. If port `8501` is already in use,
choose another free port, such as `8503`:

```powershell
.\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py --server.address 127.0.0.1 --server.port 8503
```

Then open <http://127.0.0.1:8503>. Press `Ctrl+C` in the Streamlit terminal to
stop the dashboard. The application reads existing database records in read-only
mode and creates or updates SQLite records only when an analysis is run. Start
an analysis from **New Analysis** to initialize the database and persist results.

#### Run Ollama and Streamlit in separate terminals

The two application services are intentionally separate:

```text
Terminal 1: ollama serve
Terminal 2: .\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py --server.address 127.0.0.1 --server.port 8501
```

Verify both services before using the dashboard:

```powershell
ollama list
curl.exe --silent --show-error http://127.0.0.1:11434/api/tags
curl.exe --silent --show-error http://127.0.0.1:8501/_stcore/health
```

The Ollama and Streamlit health checks should return model JSON and `ok`,
respectively.

### Streamlit-only application

Streamlit is the only application interface. It invokes the Python core and LangGraph workflow directly; no separate backend server or frontend build is required.

Start the application with:

```powershell
.\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py --server.address 127.0.0.1 --server.port 8501
```

Open <http://127.0.0.1:8501>. React + FastAPI is not part of this architecture; React + FastAPI may be considered as a future migration, but it is not used or maintained for the current application.

## Configuration

Settings are defined in [`src/devopsmind/config.py`](src/devopsmind/config.py)
and can be supplied through `.env` in the repository root or process
environment variables.

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama endpoint. Only loopback hosts are accepted. |
| `OLLAMA_MODEL` | `qwen2.5-coder:14b` | Local chat model for optional agent assistance. |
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

Install the GitHub CLI and authenticate it interactively when private
repositories or authenticated GitHub API access are needed:

```powershell
gh auth login
gh auth status
```

Grant only the repository and Actions read permissions needed for your use.
Paste the repository URL in the dashboard and use **Load repository branches**
to fetch available branches. The application uses `gh` argument arrays rather
than a shell command string; credentials are managed by `gh` and are not
written to the DevOpsMind SQLite database. GitHub Actions monitoring is
read-only: it does not start, cancel, or modify workflows.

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

The sidebar provides eight pages:

1. **Overview** — latest run status, stored findings, severity counts, and any
   valid legacy health score recorded in SQLite. New analysis runs do not
   fabricate a health score.
2. **Findings Explorer** — search and filter the complete findings for a run by
   title, description, file path, source agent, severity, category, language,
   and analysis source. Code review findings include source excerpts,
   explanations, recommendations, corrected snippets, and patch previews.
   Proposed patches can be downloaded or explicitly applied after confirmation;
   they are never applied automatically. Export all or filtered findings as
   CSV, JSON, or Markdown.
3. **Analysis History** — browse prior runs and download run/finding CSV files.
4. **New Analysis** — choose a local directory, GitHub repository URL, or ZIP
   file; optionally load/select a GitHub branch, provide a log file, and choose
   whether sandboxed generated tests should be enabled.
5. **Architecture** — switch between the existing directed Python import graph
   and a UML component diagram of the DevOpsMind AI workflow. The UML view
   derives workflow nodes and control-flow edges from the compiled LangGraph
   and supports pan, zoom, fit/reset, component inspection, and SVG export.
6. **Reports & Comparison** — download stored run data as Markdown or JSON and
   compare two runs, including severity counts and new, resolved, or unchanged
   findings.
7. **Integrations & Diagnosis** — inspect stored preprocessing, GitHub Actions,
   failed workflow log excerpt counts, generated-test outcomes, agent status,
   documentation matches, and same-file finding correlations. It also provides
   a local documentation retrieval input.
8. **Agent center** — compare component execution states and durations, inspect
   the run timeline, errors, inputs, outputs, findings, and suggested recovery
   actions.

### Input and import behavior

- **Local folder:** enter a path to an existing directory. Scanning respects
  `.gitignore` and built-in exclusions such as `.git`, virtual environments,
  caches, and `node_modules`. Symlinked files and directories are not followed.
- **GitHub repository:** enter `https://github.com/owner/repository` (or the
  compatible `owner/repository` shorthand). The optional branch list is
  retrieved through `gh`; if branch listing is unavailable, enter a branch
  manually or use the repository default. The repository is cloned through the
  GitHub CLI into a unique directory under `data/imported_projects`; previous
  imported clones are not overwritten.
- **ZIP archive:** upload a project ZIP. It is extracted under
  `data/imported_projects` using a content-addressed directory after validating
  paths, symlink entries, entry count, and expanded size.
- **Log file:** optionally provide a path to a local log file. It must identify
  an existing file.

Every agent and supporting stage records a canonical execution status:
`COMPLETED`, `RUNNING`, `FAILED`, `NO DATA`, `NOT CONFIGURED`, or `SKIPPED`.
Failures are retained in the report and SQLite integration artifact. A run is
`FAILED` if a required analysis component fails; no-data and unconfigured
integrations do not count as successful findings or as failures.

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
| Code review | Retains Ruff diagnostics for Python and asks the configured local Ollama chat model for structured recommendations and distinct source-grounded insights. Findings include evidence, line references, explanations, assumptions, and corrected snippets when returned. | AI review checks model availability first and degrades to clearly labeled deterministic results. The Language Intelligence Layer reports parser coverage; Java has optional structural parsing and most other non-Python parsers are partial/regex-based. Patch application requires explicit confirmation, repository ownership and unchanged-source checks, and creates a backup. |
| Security analysis | Runs Bandit and local secret-pattern checks. | Not a dependency vulnerability database, malware scanner, or complete security audit. |
| Architecture analysis | Parses Python modules, resolves in-project imports, builds a NetworkX directed graph, and reports cycles and dependency metrics. | Other supported file types are inventoried, not AST-analyzed; unresolved/dynamic imports may not appear in the graph. |
| Test generation | Optionally asks the local model to generate tests using extracted source context. | Disabled by default; generation does not establish that tests are valid or comprehensive. |
| Test execution | Runs generated test artifacts in the configured Docker image when explicitly enabled. | No host execution fallback is permitted. Docker must be configured and available. |
| CI/CD monitoring | Discovers valid `.github/workflows/*.yml` and `.yaml` files, then reads branch-filtered GitHub Actions runs, jobs, and steps with `gh`; may collect bounded failed-run log excerpts. | Read-only. No workflows are `NOT CONFIGURED`; configured workflows with no returned runs are `NO DATA`; access and monitoring errors are retained. |
| Log analysis | Analyzes an optional local log and available failed workflow excerpts. | Model interpretation is analysis output, not proof of root cause. |
| Documentation RAG | Discovers Markdown, reStructuredText, text, YAML, TOML, INI, and PDF files; redacts common secret patterns, chunks and embeds with local Ollama, stores vectors in SQLite, and returns ranked passages. | Ollama must be running with the configured embedding model available. Embedding failures are reported; the previous active index is preserved. Retrieval similarity is not a calibrated relevance score or a generated answer. |
| Issue diagnosis | Correlates findings from a shared file and labels a highest-severity item as a candidate cause. | Same-file correlation is not causal proof. |
| Report generation | Builds reports from persisted run/finding/architecture/integration data. | Missing historical artifacts remain missing; the report does not reconstruct unrecorded past data. |

The inventory supports Python, JavaScript/TypeScript, Java, SQL, Markdown,
YAML, TOML, INI, reStructuredText, plain text, and PDF documentation. Python
is the only language currently receiving AST and import-graph analysis.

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
- UML diagram PNG export is shown only when Plotly's optional Kaleido image
  exporter is installed; SVG export does not require an additional package.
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
