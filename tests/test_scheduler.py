from datetime import UTC, date, datetime

import pytest

from app.models import (
    JobRecord, JobStatus, Predecessor, ProjectInfo, RelationType, Task, TaskType
)
from app.services.scheduler import ScheduleError, _candidate_start, schedule_job


def record(tasks):
    now = datetime.now(UTC)
    return JobRecord(
        job_id="test",
        status=JobStatus.SCHEDULING,
        created_at=now,
        updated_at=now,
        project=ProjectInfo(
            filename="test.pdf",
            project_start_date=date(2026, 9, 1),
            total_duration_days=365,
        ),
        tasks=tasks,
        pdf_path="test.pdf",
    )


def test_fs_uses_next_natural_day():
    tasks = [
        Task(id="T1", task_name="准备", duration_days=5, duration_source="explicit"),
        Task(
            id="T2", task_name="开挖", duration_days=3, duration_source="explicit",
            predecessors=[Predecessor(task_id="T1", relation=RelationType.FS)]
        ),
    ]
    result = schedule_job(record(tasks))
    assert result.tasks[0].start_date == date(2026, 9, 1)
    assert result.tasks[0].end_date == date(2026, 9, 5)
    assert result.tasks[1].start_date == date(2026, 9, 6)
    assert result.tasks[1].end_date == date(2026, 9, 8)


def test_sf_inclusive_formula():
    predecessor = Task(
        id="P", task_name="前置", duration_days=5, duration_source="explicit",
        start_date=date(2026, 9, 10), end_date=date(2026, 9, 14),
    )
    successor = Task(id="S", task_name="后续", duration_days=3, duration_source="explicit")
    relation = Predecessor(task_id="P", relation=RelationType.SF)
    assert _candidate_start(successor, predecessor, relation) == date(2026, 9, 8)


def test_multiple_predecessors_take_latest_constraint():
    tasks = [
        Task(id="A", task_name="A", duration_days=4, duration_source="explicit"),
        Task(id="B", task_name="B", duration_days=8, duration_source="explicit"),
        Task(
            id="C", task_name="C", duration_days=2, duration_source="explicit",
            predecessors=[
                Predecessor(task_id="A", relation=RelationType.FS),
                Predecessor(task_id="B", relation=RelationType.FS),
            ],
        ),
    ]
    result = schedule_job(record(tasks))
    c = next(t for t in result.tasks if t.id == "C")
    assert c.start_date == date(2026, 9, 9)


def test_cycle_removes_lowest_confidence_llm_relation():
    tasks = [
        Task(
            id="A", task_name="A", duration_days=1, duration_source="explicit",
            predecessors=[Predecessor(
                task_id="B", source="llm_inferred", confidence=0.2
            )],
        ),
        Task(
            id="B", task_name="B", duration_days=1, duration_source="explicit",
            predecessors=[Predecessor(
                task_id="A", source="llm_inferred", confidence=0.8
            )],
        ),
    ]
    result = schedule_job(record(tasks))
    assert len(result.dependency_repairs) == 1
    assert result.dependency_repairs[0].task_id == "A"


def test_explicit_cycle_fails():
    tasks = [
        Task(
            id="A", task_name="A", duration_days=1, duration_source="explicit",
            predecessors=[Predecessor(task_id="B", source="explicit")],
        ),
        Task(
            id="B", task_name="B", duration_days=1, duration_source="explicit",
            predecessors=[Predecessor(task_id="A", source="explicit")],
        ),
    ]
    with pytest.raises(ScheduleError):
        schedule_job(record(tasks))


def test_phase_summarizes_children():
    tasks = [
        Task(id="P", task_name="阶段", task_type=TaskType.PHASE),
        Task(id="A", task_name="A", parent_id="P", duration_days=3, duration_source="explicit"),
        Task(
            id="B", task_name="B", parent_id="P", duration_days=2, duration_source="explicit",
            predecessors=[Predecessor(task_id="A")],
        ),
    ]
    result = schedule_job(record(tasks))
    phase = next(t for t in result.tasks if t.id == "P")
    assert phase.start_date == date(2026, 9, 1)
    assert phase.end_date == date(2026, 9, 5)
    assert phase.calculated_duration_days == 5
