# DevOpsMind AI — Week 14

Week 14 adds architecture visualization, report export, and historical comparison to
the existing Streamlit dashboard. Existing dashboard tabs remain available.

## Architecture visualization

The Architecture tab shows Python source modules as nodes and resolved in-project
imports as directed edges. Select an analysis run to inspect its saved graph. Runs
created before graph snapshots were introduced do not have historical graph data;
for those runs, the tab labels and displays a fresh scan of the current `src`
directory instead. AST failures are listed without removing the affected module
from the graph.

## Analysis reports and comparison

The Reports & Comparison tab exports a selected run as Markdown or JSON using the
run and finding records stored in SQLite. Architecture metrics are included only
when the run has a saved architecture snapshot. Comparisons use normalized
agent/severity/path/title fingerprints rather than database finding IDs, and
account for duplicate findings.

## Database behavior

The existing analysis and finding tables are unchanged. The next normal analysis
initializes an additive `architecture_snapshots` table and stores its module graph
and derived metrics. Existing rows are not rewritten. New runs leave the legacy
health score unset until a real scoring method is implemented; previously stored
scores remain untouched.

## Run and verify (PowerShell)

From the project directory:

```powershell
Set-Location 'C:\Users\test\Desktop\devopsmind-ai'
& .\.venv\Scripts\python.exe -m pytest tests\unit\test_week14_architecture.py tests\unit\test_week14_reporting.py -q
& .\.venv\Scripts\python.exe -m pytest tests\unit\test_week14_dashboard.py -q
& .\.venv\Scripts\python.exe -m streamlit run src\devopsmind\ui\app.py
```

The focused unit tests use temporary directories and SQLite databases. They do
not call Ollama or execute generated code.
