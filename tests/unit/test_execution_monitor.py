from src.devopsmind.orchestration.graph import build_devops_graph
from src.devopsmind.ui.execution_monitor import (
    build_execution_stages,
    compiled_workflow_nodes,
    current_running_stage,
    mark_stage_completed,
    mark_stage_failed,
    mark_stage_started,
    progress_metrics,
)


def test_execution_monitor_uses_actual_compiled_workflow_stages_once() -> None:
    workflow_nodes = compiled_workflow_nodes(
        build_devops_graph(skip_test_execution=True)
    )
    stages = build_execution_stages(workflow_nodes)

    assert list(stages) == workflow_nodes
    assert len(stages) == len(set(stages))
    assert "test_gen" not in stages
    assert stages["preprocessing"]["name"] == "Repository Discovery"


def test_execution_monitor_updates_stable_stage_and_progress_counts() -> None:
    stages = build_execution_stages(
        compiled_workflow_nodes(build_devops_graph(skip_test_execution=True))
    )
    mark_stage_started(stages, "preprocessing")
    started_at = stages["preprocessing"]["started_at"]
    mark_stage_started(stages, "preprocessing")

    assert current_running_stage(stages)["name"] == "Repository Discovery"
    assert stages["preprocessing"]["started_at"] == started_at
    assert progress_metrics(stages)["running"] == 1
    assert progress_metrics(stages)["pending"] == len(stages) - 1

    mark_stage_completed(
        stages,
        "preprocessing",
        {"repository_preprocessing": {"status": "COMPLETED", "duration_ms": 125}},
    )
    mark_stage_completed(
        stages,
        "preprocessing",
        {"repository_preprocessing": {"status": "COMPLETED", "duration_ms": 500}},
    )
    metrics = progress_metrics(stages)

    assert len(stages) == len(compiled_workflow_nodes(build_devops_graph()))
    assert stages["preprocessing"]["status"] == "COMPLETED"
    assert stages["preprocessing"]["duration_ms"] == 125
    assert metrics["completed"] == 1
    assert metrics["running"] == 0
    assert metrics["pending"] == len(stages) - 1
    assert metrics["percent"] == int(100 / len(stages))


def test_execution_monitor_displays_failed_skipped_and_integration_outcomes() -> None:
    stages = build_execution_stages(
        [
            "security",
            "test_gen",
            "cicd",
        ]
    )
    mark_stage_started(stages, "security")
    mark_stage_failed(stages, "security", "Bandit could not start")
    mark_stage_completed(
        stages,
        "test_gen",
        {"test_generation": {"status": "SKIPPED", "duration_ms": 0}},
    )
    mark_stage_started(stages, "cicd")
    mark_stage_completed(
        stages,
        "cicd",
        {"cicd": {"status": "NOT CONFIGURED", "duration_ms": 5}},
    )

    metrics = progress_metrics(stages)
    assert stages["security"]["status"] == "FAILED"
    assert stages["security"]["error"] == "Bandit could not start"
    assert stages["test_gen"]["status"] == "SKIPPED"
    assert stages["cicd"]["status"] == "COMPLETED"
    assert stages["cicd"]["detail_status"] == "NOT CONFIGURED"
    assert metrics == {
        "total": 3,
        "terminal": 3,
        "completed": 1,
        "running": 0,
        "pending": 0,
        "failed": 1,
        "skipped": 1,
        "percent": 100,
    }


def test_conditional_test_generation_is_only_listed_when_compiled() -> None:
    without_tests = build_execution_stages(
        compiled_workflow_nodes(build_devops_graph(skip_test_execution=True))
    )
    with_tests = build_execution_stages(
        compiled_workflow_nodes(build_devops_graph(skip_test_execution=False))
    )

    assert "test_gen" not in without_tests
    assert with_tests["test_gen"]["status"] == "PENDING"

    class Finding:
        agent_name = "CodeReviewAgent"

    mark_stage_started(with_tests, "code_review")
    mark_stage_completed(
        with_tests,
        "code_review",
        {"code_review": {"status": "COMPLETED", "duration_ms": 80}},
        [Finding(), Finding(), Finding()],
    )
    assert with_tests["code_review"]["findings"] == 3
