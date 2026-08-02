from __future__ import annotations

from collections import defaultdict, deque
from datetime import timedelta

from ..config import settings
from ..models import DependencyRepair, JobRecord, Predecessor, RelationType, Task, TaskType


class ScheduleError(ValueError):
    pass


def _active_tasks(tasks: list[Task]) -> list[Task]:
    return [task for task in tasks if task.task_type != TaskType.PHASE]


def _sanitize_dependencies(tasks: list[Task]) -> None:
    task_map = {task.id: task for task in tasks}
    for task in tasks:
        if task.task_type == TaskType.PHASE:
            task.predecessors = []
            continue
        clean: list[Predecessor] = []
        seen: set[tuple[str, str, int]] = set()
        for pred in task.predecessors:
            target = task_map.get(pred.task_id)
            if target is None:
                task.warnings.append(f"已忽略不存在的前置任务：{pred.task_id}")
                continue
            if target.task_type == TaskType.PHASE:
                task.warnings.append(f"已忽略父阶段作为前置任务：{target.task_name}")
                continue
            if pred.task_id == task.id:
                task.warnings.append("已忽略任务对自身的前置引用")
                continue
            key = (pred.task_id, pred.relation.value, pred.lag_days)
            if key in seen:
                continue
            seen.add(key)
            clean.append(pred)
        task.predecessors = clean


def _kahn(tasks: list[Task]) -> tuple[list[str], set[str]]:
    active = _active_tasks(tasks)
    ids = {task.id for task in active}
    indegree = {task.id: 0 for task in active}
    outgoing: dict[str, list[str]] = defaultdict(list)
    for task in active:
        for pred in task.predecessors:
            if pred.task_id not in ids:
                continue
            outgoing[pred.task_id].append(task.id)
            indegree[task.id] += 1
    queue = deque(sorted((tid for tid, value in indegree.items() if value == 0)))
    order: list[str] = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for nxt in outgoing[current]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    leftovers = {tid for tid, value in indegree.items() if value > 0}
    return order, leftovers


def repair_cycles(tasks: list[Task]) -> list[DependencyRepair]:
    repairs: list[DependencyRepair] = []
    task_map = {task.id: task for task in tasks}
    while True:
        _, leftovers = _kahn(tasks)
        if not leftovers:
            return repairs
        removable: list[tuple[float, int, str, Predecessor]] = []
        for task_id in leftovers:
            task = task_map[task_id]
            for index, pred in enumerate(task.predecessors):
                if pred.task_id in leftovers and pred.source == "llm_inferred":
                    removable.append((pred.confidence, index, task_id, pred))
        if not removable:
            names = "、".join(task_map[tid].task_name for tid in sorted(leftovers))
            raise ScheduleError(f"依赖关系存在无法自动修复的循环：{names}")
        _, index, task_id, pred = min(removable, key=lambda item: item[0])
        task = task_map[task_id]
        task.predecessors.pop(index)
        repairs.append(
            DependencyRepair(
                task_id=task_id,
                removed_predecessor_id=pred.task_id,
                relation=pred.relation,
                reason="为解除循环依赖，移除了置信度最低的大模型推断关系",
            )
        )
        task.warnings.append(
            f"为解除循环依赖，已移除大模型推断关系：{pred.task_id}{pred.relation.value}"
        )


def _candidate_start(task: Task, pred_task: Task, pred: Predecessor):
    if pred_task.start_date is None or pred_task.end_date is None:
        raise ScheduleError(f"前置任务 {pred_task.task_name} 尚未完成日期计算")
    duration = task.duration_days
    if duration is None:
        raise ScheduleError(f"任务 {task.task_name} 缺少工期")
    lag = timedelta(days=pred.lag_days)
    if pred.relation == RelationType.FS:
        return pred_task.end_date + timedelta(days=1) + lag
    if pred.relation == RelationType.SS:
        return pred_task.start_date + lag
    required_finish = (
        pred_task.end_date + lag
        if pred.relation == RelationType.FF
        else pred_task.start_date + lag
    )
    if duration == 0:
        return required_finish
    return required_finish - timedelta(days=duration - 1)


def _validate_parent_tree(tasks: list[Task]) -> None:
    task_map = {task.id: task for task in tasks}
    for task in tasks:
        depth = 1
        seen = {task.id}
        parent_id = task.parent_id
        while parent_id:
            if parent_id not in task_map:
                raise ScheduleError(f"任务 {task.task_name} 的父任务不存在：{parent_id}")
            if parent_id in seen:
                raise ScheduleError(f"父子层级存在循环：{task.task_name}")
            seen.add(parent_id)
            depth += 1
            if depth > settings.max_wbs_depth:
                raise ScheduleError(f"WBS 层级超过 {settings.max_wbs_depth} 层：{task.task_name}")
            parent_id = task_map[parent_id].parent_id


def _summarize_phases(tasks: list[Task]) -> None:
    children: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        if task.parent_id:
            children[task.parent_id].append(task)

    visited: set[str] = set()

    def visit(task: Task) -> tuple[object | None, object | None]:
        if task.id in visited and task.task_type == TaskType.PHASE:
            return task.start_date, task.end_date
        if task.task_type != TaskType.PHASE:
            return task.start_date, task.end_date
        ranges = [visit(child) for child in children.get(task.id, [])]
        starts = [start for start, _ in ranges if start is not None]
        ends = [end for _, end in ranges if end is not None]
        task.start_date = min(starts) if starts else None
        task.end_date = max(ends) if ends else None
        if task.start_date and task.end_date:
            task.calculated_duration_days = (task.end_date - task.start_date).days + 1
            task.duration_source = "phase_summary"
            source_values = sorted({item.value for item in task.duration_candidates})
            if source_values and task.calculated_duration_days not in source_values:
                task.warnings.append(
                    f"原文阶段工期为 {source_values} 天，按子任务汇总为 "
                    f"{task.calculated_duration_days} 天，存在冲突"
                )
        visited.add(task.id)
        return task.start_date, task.end_date

    for phase in [task for task in tasks if task.task_type == TaskType.PHASE]:
        visit(phase)


def _assign_wbs(tasks: list[Task], topological_order: list[str]) -> None:
    task_map = {task.id: task for task in tasks}
    rank = {task_id: index for index, task_id in enumerate(topological_order)}
    children: dict[str | None, list[Task]] = defaultdict(list)
    for task in tasks:
        children[task.parent_id].append(task)

    def sort_key(task: Task):
        if task.task_type != TaskType.PHASE:
            return (rank.get(task.id, 10**9), task.source_order, task.task_name)
        descendant_ranks: list[int] = []
        stack = list(children.get(task.id, []))
        while stack:
            child = stack.pop()
            if child.task_type == TaskType.PHASE:
                stack.extend(children.get(child.id, []))
            else:
                descendant_ranks.append(rank.get(child.id, 10**9))
        return (min(descendant_ranks, default=10**9), task.source_order, task.task_name)

    def visit(parent_id: str | None, prefix: str, level: int) -> None:
        ordered = sorted(children.get(parent_id, []), key=sort_key)
        for index, task in enumerate(ordered, start=1):
            task.level = level
            task.wbs = f"{prefix}.{index}" if prefix else str(index)
            visit(task.id, task.wbs, level + 1)

    visit(None, "", 0)

    # 保护性处理：父节点异常时仍分配 WBS。
    for task in tasks:
        if not task.wbs:
            task.level = 0
            task.wbs = str(len([x for x in tasks if x.level == 0 and x.wbs]) + 1)


def schedule_job(record: JobRecord) -> JobRecord:
    tasks = record.tasks
    if not tasks:
        record.project.calculated_duration_days = 0
        record.project.calculated_finish_date = None
        return record

    _validate_parent_tree(tasks)
    _sanitize_dependencies(tasks)

    missing = [
        task.task_name
        for task in tasks
        if task.task_type == TaskType.TASK and task.duration_days is None
    ]
    conflicts = [
        task.task_name
        for task in tasks
        if task.task_type == TaskType.TASK and len({c.value for c in task.duration_candidates}) > 1
        and task.duration_days is None
    ]
    if missing or conflicts:
        raise ScheduleError("仍有普通任务缺少确定工期，不能生成完整进度。")

    record.dependency_repairs = repair_cycles(tasks)
    order, leftovers = _kahn(tasks)
    if leftovers:
        raise ScheduleError("循环依赖自动修复失败。")

    task_map = {task.id: task for task in tasks}
    project_start = record.project.project_start_date

    for task_id in order:
        task = task_map[task_id]
        duration = task.duration_days
        if duration is None:
            raise ScheduleError(f"任务 {task.task_name} 缺少工期")
        candidates = [project_start]
        for pred in task.predecessors:
            candidates.append(_candidate_start(task, task_map[pred.task_id], pred))
        task.start_date = max(candidates)
        task.end_date = task.start_date if duration == 0 else task.start_date + timedelta(days=duration - 1)
        task.calculated_duration_days = duration

    _summarize_phases(tasks)
    _assign_wbs(tasks, order)

    ends = [task.end_date for task in _active_tasks(tasks) if task.end_date]
    if ends:
        finish = max(ends)
        calculated = (finish - project_start).days + 1
        record.project.calculated_finish_date = finish
        record.project.calculated_duration_days = calculated
        record.project.overrun_days = max(0, calculated - record.project.total_duration_days)
        if record.project.overrun_days:
            record.warnings.append(
                f"计算工期超过合同总工期 {record.project.overrun_days} 天，系统未自动压缩任务。"
            )
    return record
