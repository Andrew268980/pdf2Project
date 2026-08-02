from __future__ import annotations

import csv
import io
import json

from ..models import JobRecord


def predecessor_text(task) -> str:
    parts = []
    for pred in task.predecessors:
        lag = ""
        if pred.lag_days > 0:
            lag = f"+{pred.lag_days}"
        elif pred.lag_days < 0:
            lag = str(pred.lag_days)
        parts.append(f"{pred.task_id}{pred.relation.value}{lag}")
    return "; ".join(parts)


def csv_bytes(record: JobRecord) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["ID", "WBS", "任务名称", "类型", "父任务", "工期", "前置关系", "开始日期", "结束日期"])
    for task in sorted(record.tasks, key=lambda item: [int(x) for x in item.wbs.split(".") if x.isdigit()]):
        writer.writerow([
            task.id,
            task.wbs,
            task.task_name,
            task.task_type.value,
            task.parent_id or "",
            "" if task.duration_days is None else task.duration_days,
            predecessor_text(task),
            task.start_date.isoformat() if task.start_date else "",
            task.end_date.isoformat() if task.end_date else "",
        ])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def json_bytes(record: JobRecord) -> bytes:
    payload = {
        "project": record.project.model_dump(mode="json"),
        "tasks": [task.model_dump(mode="json") for task in record.tasks],
        "dependency_repairs": [item.model_dump(mode="json") for item in record.dependency_repairs],
        "warnings": record.warnings,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
