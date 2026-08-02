from app.models import PageContent, TaskType
from app.services.extraction_pipeline import _build_tasks, _merge_candidates


def test_node_task_with_positive_duration_creates_completion_milestone():
    candidates = [{
        "name": "工程验收",
        "type": "milestone",
        "path": ["竣工阶段"],
        "duration_candidates": [],
        "source_start": None,
        "source_end": None,
        "node_semantics": True,
        "completion_name": None,
        "predecessor_hints": [],
        "evidence": [],
        "source_order": 10,
    }]
    # 模拟识别到3天工期
    from app.models import DurationCandidate
    candidates[0]["duration_candidates"] = [DurationCandidate(value=3)]
    tasks, completion_map = _build_tasks(candidates, [])
    ordinary = next(t for t in tasks if t.task_name == "工程验收")
    milestone = next(t for t in tasks if t.task_type == TaskType.MILESTONE)
    assert ordinary.task_type == TaskType.TASK
    assert ordinary.duration_days == 3
    assert milestone.duration_days == 0
    assert milestone.predecessors[0].task_id == ordinary.id
    assert completion_map[ordinary.id] == milestone.id


def test_exact_duplicate_merges_but_similar_names_are_kept():
    raw = [
        {
            "task_name": "一区土方开挖", "task_type": "task", "duration_days": 10,
            "hierarchy_path": ["土方阶段"], "evidence": [{"page": 1, "text": "一区土方开挖10天"}],
        },
        {
            "task_name": "一区土方开挖", "task_type": "task", "duration_days": 12,
            "hierarchy_path": ["土方阶段"], "evidence": [{"page": 2, "text": "一区土方开挖12天"}],
        },
        {
            "task_name": "二区土方开挖", "task_type": "task", "duration_days": 8,
            "hierarchy_path": ["土方阶段"], "evidence": [{"page": 3, "text": "二区土方开挖8天"}],
        },
    ]
    merged, _ = _merge_candidates(raw)
    assert len(merged) == 2
    first = next(x for x in merged if x["name"] == "一区土方开挖")
    assert {x.value for x in first["duration_candidates"]} == {10, 12}
