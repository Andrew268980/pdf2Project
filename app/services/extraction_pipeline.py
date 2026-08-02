from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Callable

from ..config import settings
from ..models import (
    AppliedTaskPatch,
    DurationCandidate,
    DurationInference,
    Evidence,
    PageContent,
    Predecessor,
    RelationType,
    Task,
    TaskType,
)
from ..storage import store
from .deepseek_client import DeepSeekClient, DeepSeekError, DeepSeekTruncatedError
from .pdf_parser import parse_pdf, resolve_evidence_bbox
from .relevance import local_candidate_pages, page_manifest_batches


SELECTION_SYSTEM = """
你是施工招标文件的高召回页面筛选器。目标是找出可能包含工程施工任务、阶段、进度节点、
工期、开始结束日期、前置关系、横道图或网络计划的页面。
宁可多选，不要漏选。人员、材料、机械、资金等计划若不包含工程施工任务则不要选。
必须保留补遗、答疑、澄清、修订、作废和文件优先级说明页，即使这些页不直接列出完整任务；
它们用于判定哪些字段应被修订或忽略。
只输出 JSON：{"relevant_pages":[整数页码...]}。
"""

EXTRACTION_SYSTEM = """
你是工程施工进度任务抽取器。只能提取用户给出的原文中明确出现的工程施工任务或明确阶段，
禁止依据施工常识补出原文没有的工序。可以根据标题和上下文推断父子层级，最多五层。
可以识别 FS、SS、FF、SF、正负时距和多个前置任务。没有明确关系时可暂时留空，稍后另行匹配。
工期单位统一为自然日。里程碑持续时间为0。
若名称具有明确完成节点含义但原文又给出大于0的持续工期，将 node_semantics 设为 true，
仍保留原工期，后续程序会拆成普通任务和0天完成里程碑。
明确作废、不得采用、仅供内部讨论或已被替代的页面不得输出 tasks。补遗、澄清或修订页中
只改变既有任务字段的内容必须输出到 patches，绝不能复制成新任务。patches 只能引用已有
任务的 source_task_ref（原表 ID）或 target_task_name，并在 changes 中给出变化字段。
只输出合法 JSON，不要解释。
"""

RELATION_SYSTEM = """
你是施工任务前置关系匹配器。只能从候选任务列表中选择前置任务，不能新增任务。
优先依据原文顺序、父子阶段、任务语义和已有证据，为没有关系的任务匹配最合理的一个或多个前置。
可使用 FS、SS、FF、SF 和正负时距。确实无法可靠匹配时标记 independent=true。
只输出合法 JSON。
"""


DURATION_INFERENCE_SYSTEM = """
你是施工进度工期估算复核器。仅针对没有识别到任何工期候选值的普通施工任务，在合同总工期、
任务层级、已知工期、前置关系和原文顺序的共同约束下给出保守的自然日估算。
合同总工期是控制边界，不要把串行工期简单相加，也不要改动已有工期或冲突工期。
只能输出 patches，且每项必须引用给定 task_id，并且 changes 里只能有 duration_days（正整数）。
不得新增、删除、重命名或重排任务；不确定时省略该任务。只输出合法 JSON。
"""


_OBSOLETE_PAGE_MARKERS = (
    "本页全部数据不得", "已作废", "作废", "不再作为任何排程", "不得用于投标计划",
)
_PATCH_MARKERS = ("补遗", "澄清", "修订", "调整", "变更", "旧值", "旧关系")


def _normalize_name(value: str) -> str:
    value = re.sub(r"[\s（）()【】\[\]：:、，,。.;；\-—_]+", "", value or "")
    for suffix in ("施工任务", "工作任务", "施工工作"):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
    return value.lower()


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip().replace("年", "-").replace("月", "-").replace("日", "")
    text = text.replace("/", "-").replace(".", "-")
    try:
        parts = [int(x) for x in text.split("-") if x]
        if len(parts) == 3:
            return date(parts[0], parts[1], parts[2])
    except Exception:
        return None
    return None


def _valid_relation(value: Any) -> RelationType:
    try:
        return RelationType(str(value or "FS").upper())
    except ValueError:
        return RelationType.FS


def _completion_name(name: str) -> str:
    if name.endswith(("完成", "封顶", "投产", "启用", "移交")):
        return f"{name}节点"
    return f"{name}完成"


async def _select_pages(client: DeepSeekClient, pages: list[PageContent]) -> list[int]:
    local = local_candidate_pages(pages)
    batches = page_manifest_batches(pages)

    async def classify(batch: list[dict[str, object]]) -> set[int]:
        if not any(str(item["preview"]).strip() for item in batch):
            return set()
        try:
            payload = await client.json_call(
                system_prompt=SELECTION_SYSTEM,
                user_prompt="页面清单：\n" + json.dumps(batch, ensure_ascii=False),
                fallback=True,
                max_tokens=2048,
                stage="page_selection",
            )
        except DeepSeekTruncatedError:
            if len(batch) == 1:
                first_page = int(batch[0]["page"])
                return {first_page} if 1 <= first_page <= len(pages) else set()
            middle = len(batch) // 2
            left, right = await asyncio.gather(
                classify(batch[:middle]),
                classify(batch[middle:]),
            )
            return left | right
        result = set()
        for value in payload.get("relevant_pages", []):
            try:
                page_number = int(value)
                if 1 <= page_number <= len(pages):
                    result.add(page_number)
            except Exception:
                continue
        return result

    llm_sets = await asyncio.gather(*(classify(batch) for batch in batches))
    selected = set(local)
    for result in llm_sets:
        selected.update(result)

    expanded = set(selected)
    for page_number in list(selected):
        for offset in range(-settings.relevance_neighbor_pages, settings.relevance_neighbor_pages + 1):
            candidate = page_number + offset
            if 1 <= candidate <= len(pages):
                expanded.add(candidate)
    return sorted(expanded)


def _chunks(pages: list[PageContent], selected: list[int]) -> list[list[PageContent]]:
    by_number = {page.page: page for page in pages}
    chunks: list[list[PageContent]] = []
    current: list[PageContent] = []
    chars = 0
    for number in selected:
        page = by_number[number]
        page_chars = len(page.text)
        if current and (
            len(current) >= settings.extraction_chunk_pages
            or chars + page_chars > settings.extraction_chunk_chars
        ):
            chunks.append(current)
            current = []
            chars = 0
        current.append(page)
        chars += page_chars
    if current:
        chunks.append(current)
    return chunks


async def _extract_chunk_once(client: DeepSeekClient, chunk: list[PageContent]) -> list[dict[str, Any]]:
    text = "\n\n".join(f"--- 第{page.page}页 ---\n{page.text}" for page in chunk)
    schema = {
        "tasks": [{
            "task_name": "原文任务名",
            "task_type": "phase|task|milestone",
            "duration_days": "整数或null",
            "source_start_date": "YYYY-MM-DD或null",
            "source_end_date": "YYYY-MM-DD或null",
            "hierarchy_path": ["父阶段1", "父阶段2"],
            "node_semantics": False,
            "completion_milestone_name": "可选",
            "predecessors": [{
                "task_name": "前置任务名",
                "relation": "FS|SS|FF|SF",
                "lag_days": 0,
                "source": "explicit|llm_inferred",
                "reason": "简短理由",
                "confidence": 0.8,
            }],
            "evidence": [{"page": 1, "text": "原文短句"}],
        }]
    }
    prompt = (
        "请抽取以下页面中的工程施工进度任务。任务粒度遵循原文，不自行拆分不存在的工序。\n"
        "阶段可以来自明确标题，也可以为组织层级所必需；推断阶段稍后会被标记。\n"
        "JSON结构示例：\n" + json.dumps(schema, ensure_ascii=False) + "\n\n原文：\n" + text
    )
    result = await client.json_call(
        system_prompt=EXTRACTION_SYSTEM,
        user_prompt=prompt,
        fallback=True,
        max_tokens=settings.deepseek_max_tokens,
        stage="task_extraction",
    )
    tasks = result.get("tasks", [])
    return tasks if isinstance(tasks, list) else []


async def _extract_chunk(client: DeepSeekClient, chunk: list[PageContent]) -> list[dict[str, Any]]:
    try:
        return await _extract_chunk_once(client, chunk)
    except DeepSeekTruncatedError:
        if len(chunk) > 1:
            middle = len(chunk) // 2
            left, right = await asyncio.gather(
                _extract_chunk(client, chunk[:middle]),
                _extract_chunk(client, chunk[middle:]),
            )
            return left + right
        # 单页仍被截断：按段落切成约 4500 字符的小段，保留约 200 字符重叠
        page = chunk[0]
        paragraphs = [p.strip() for p in page.text.split("\n") if p.strip()]
        segments: list[str] = []
        current_seg = ""
        for para in paragraphs:
            if len(current_seg) + len(para) > 4500 and current_seg:
                segments.append(current_seg)
                # 保留末尾约 200 字符作为重叠
                overlap = current_seg[-200:] if len(current_seg) > 200 else current_seg
                current_seg = overlap + "\n" + para
            else:
                current_seg = (current_seg + "\n" + para).strip()
        if current_seg:
            segments.append(current_seg)
        if len(segments) <= 1:
            return []  # 单段仍截断，放弃该页
        pseudo_chunks = [
            PageContent(page=page.page, text=seg, extraction_method=page.extraction_method)
            for seg in segments
        ]
        results = await asyncio.gather(
            *(_extract_chunk(client, [pc]) for pc in pseudo_chunks)
        )
        merged = []
        for r in results:
            merged.extend(r)
        return merged


def _candidate_from_raw(raw: dict[str, Any], source_order: int) -> dict[str, Any] | None:
    name = str(raw.get("task_name") or "").strip()
    if not name:
        return None
    task_type = str(raw.get("task_type") or "task").lower()
    if task_type not in {"phase", "task", "milestone"}:
        task_type = "task"
    path = [str(x).strip() for x in raw.get("hierarchy_path", []) if str(x).strip()]
    path = path[: max(settings.max_wbs_depth - 1, 0)]

    start = _parse_date(raw.get("source_start_date"))
    end = _parse_date(raw.get("source_end_date"))
    durations: list[DurationCandidate] = []
    explicit_duration = raw.get("duration_days")
    try:
        if explicit_duration is not None and int(explicit_duration) >= 0:
            evidence = (raw.get("evidence") or [{}])[0]
            durations.append(
                DurationCandidate(
                    value=int(explicit_duration),
                    page=int(evidence.get("page")) if evidence.get("page") else None,
                    text=str(evidence.get("text") or "") or None,
                )
            )
    except Exception:
        pass
    if start and end and end >= start:
        derived = (end - start).days + 1
        evidence = (raw.get("evidence") or [{}])[0]
        durations.append(
            DurationCandidate(
                value=derived,
                page=int(evidence.get("page")) if evidence.get("page") else None,
                text="由原文开始、结束日期按自然日反算",
            )
        )

    evidence_list = []
    for item in raw.get("evidence", []) or []:
        try:
            page = int(item.get("page"))
        except Exception:
            continue
        text = str(item.get("text") or "").strip()
        if page > 0 and text:
            evidence_list.append({"page": page, "text": text})

    return {
        "name": name,
        "type": task_type,
        "path": path,
        "duration_candidates": durations,
        "source_start": start,
        "source_end": end,
        "node_semantics": bool(raw.get("node_semantics")),
        "completion_name": str(raw.get("completion_milestone_name") or "").strip() or None,
        "predecessor_hints": list(raw.get("predecessors") or []),
        "evidence": evidence_list,
        "source_order": source_order,
    }


def _merge_candidates(raw_tasks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    merged: dict[tuple[tuple[str, ...], str, str], dict[str, Any]] = {}
    warnings: list[str] = []
    for order, raw in enumerate(raw_tasks, start=1):
        candidate = _candidate_from_raw(raw, order * 10)
        if not candidate:
            continue
        key = (
            tuple(_normalize_name(x) for x in candidate["path"]),
            _normalize_name(candidate["name"]),
            candidate["type"],
        )
        existing = merged.get(key)
        if not existing:
            merged[key] = candidate
            continue
        known = {(x.value, x.page) for x in existing["duration_candidates"]}
        for item in candidate["duration_candidates"]:
            if (item.value, item.page) not in known:
                existing["duration_candidates"].append(item)
        existing["evidence"].extend(
            x for x in candidate["evidence"] if x not in existing["evidence"]
        )
        existing["predecessor_hints"].extend(candidate["predecessor_hints"])
        existing["node_semantics"] = existing["node_semantics"] or candidate["node_semantics"]
        existing["source_order"] = min(existing["source_order"], candidate["source_order"])

    values = list(merged.values())
    for i, left in enumerate(values):
        for right in values[i + 1:]:
            if left["path"] != right["path"]:
                continue
            ratio = SequenceMatcher(None, _normalize_name(left["name"]), _normalize_name(right["name"])).ratio()
            if 0.9 <= ratio < 1:
                warnings.append(f"疑似重复任务未自动合并：{left['name']} / {right['name']}")
    return values, warnings


def _duration_resolution(candidate: dict[str, Any], task_type: TaskType) -> tuple[int | None, str]:
    if task_type == TaskType.PHASE:
        return None, "missing"
    values = sorted({item.value for item in candidate["duration_candidates"]})
    if len(values) == 1:
        value = values[0]
        only_derived = all(
            (item.text or "").startswith("由原文开始、结束日期")
            for item in candidate["duration_candidates"]
        )
        return value, "derived_from_dates" if only_derived else "explicit"
    return None, "missing"


def _build_tasks(candidates: list[dict[str, Any]], pages: list[PageContent]) -> tuple[list[Task], dict[str, str]]:
    page_map = {page.page: page for page in pages}
    explicit_phase_paths: set[tuple[str, ...]] = set()
    for item in candidates:
        if item["type"] == "phase":
            explicit_phase_paths.add(tuple(item["path"] + [item["name"]]))

    tasks: list[Task] = []
    phase_map: dict[tuple[str, ...], str] = {}
    phase_counter = 0
    task_counter = 0
    milestone_counter = 0
    completion_map: dict[str, str] = {}
    metadata: dict[str, dict[str, Any]] = {}

    def ensure_phase(path: list[str], source_order: int) -> str | None:
        nonlocal phase_counter
        parent_id = None
        current: list[str] = []
        for depth, name in enumerate(path[: settings.max_wbs_depth], start=1):
            current.append(name)
            key = tuple(current)
            if key not in phase_map:
                phase_counter += 1
                phase_id = f"P{phase_counter:04d}"
                phase_map[key] = phase_id
                phase = Task(
                    id=phase_id,
                    task_name=name,
                    task_type=TaskType.PHASE,
                    parent_id=parent_id,
                    source_order=source_order - (len(path) - depth),
                    is_inferred_phase=key not in explicit_phase_paths,
                )
                if phase.is_inferred_phase:
                    phase.warnings.append("该父阶段由大模型根据原文层级归纳生成")
                tasks.append(phase)
            parent_id = phase_map[key]
        return parent_id

    for candidate in sorted(candidates, key=lambda item: item["source_order"]):
        if candidate["type"] == "phase":
            path = candidate["path"] + [candidate["name"]]
            phase_id = ensure_phase(path, candidate["source_order"])
            if phase_id:
                phase = next(x for x in tasks if x.id == phase_id)
                phase.is_inferred_phase = False
                phase.duration_candidates.extend(candidate["duration_candidates"])
            continue

        parent_id = ensure_phase(candidate["path"], candidate["source_order"])
        raw_type = TaskType(candidate["type"])
        duration, duration_source = _duration_resolution(candidate, raw_type)
        positive_candidates = any(item.value > 0 for item in candidate["duration_candidates"])
        split_node = bool(
            (candidate["node_semantics"] and positive_candidates)
            or (raw_type == TaskType.MILESTONE and positive_candidates)
        )
        if raw_type == TaskType.MILESTONE and not positive_candidates and duration is None:
            duration = 0
            duration_source = "explicit"
        if split_node:
            raw_type = TaskType.TASK
        elif duration == 0:
            raw_type = TaskType.MILESTONE

        task_counter += 1
        task_id = f"T{task_counter:04d}"
        evidence: list[Evidence] = []
        for item in candidate["evidence"]:
            page = page_map.get(item["page"])
            bbox = resolve_evidence_bbox(page, item["text"]) if page else None
            method = page.extraction_method if page else "text"
            evidence.append(Evidence(page=item["page"], text=item["text"], bbox=bbox, method=method))
        task = Task(
            id=task_id,
            task_name=candidate["name"],
            task_type=raw_type,
            parent_id=parent_id,
            source_order=candidate["source_order"],
            duration_days=duration,
            duration_source=duration_source,
            duration_candidates=candidate["duration_candidates"],
            source_start_date=candidate["source_start"],
            source_end_date=candidate["source_end"],
            source_pages=sorted({item.page for item in evidence}),
            evidence=evidence,
            node_semantics=candidate["node_semantics"],
        )
        if task.task_type == TaskType.TASK and task.duration_days is None:
            values = {x.value for x in task.duration_candidates}
            if len(values) > 1:
                task.warnings.append("原文存在多个冲突工期，需要用户选择")
            else:
                task.warnings.append("原文未识别到确定工期，需要用户填写")
        tasks.append(task)
        metadata[task_id] = {
            "path": candidate["path"],
            "predecessor_hints": candidate["predecessor_hints"],
            "source_order": candidate["source_order"],
        }

        if split_node:
            milestone_counter += 1
            milestone_id = f"M{milestone_counter:04d}"
            milestone = Task(
                id=milestone_id,
                task_name=candidate["completion_name"] or _completion_name(candidate["name"]),
                task_type=TaskType.MILESTONE,
                parent_id=parent_id,
                source_order=candidate["source_order"] + 1,
                duration_days=0,
                duration_source="system_generated",
                source_pages=task.source_pages,
                evidence=task.evidence,
                predecessors=[
                    Predecessor(
                        task_id=task_id,
                        relation=RelationType.FS,
                        lag_days=0,
                        source="system_generated",
                        reason="将具有持续工期的节点性任务拆分为过程任务和0天完成里程碑",
                        confidence=1.0,
                    )
                ],
                warnings=["该0天完成里程碑由系统根据节点语义自动生成"],
            )
            tasks.append(milestone)
            completion_map[task_id] = milestone_id
            metadata[milestone_id] = {
                "path": candidate["path"],
                "predecessor_hints": [],
                "source_order": candidate["source_order"] + 1,
            }

    # 用名称和同父阶段优先解析原文/局部模型给出的关系。
    name_index: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        if task.task_type != TaskType.PHASE:
            name_index[_normalize_name(task.task_name)].append(task)

    for task in tasks:
        if task.task_type == TaskType.PHASE or task.id.startswith("M"):
            continue
        hints = metadata.get(task.id, {}).get("predecessor_hints", [])
        for hint in hints:
            pred_name = str(hint.get("task_name") or "").strip()
            if not pred_name:
                continue
            matches = name_index.get(_normalize_name(pred_name), [])
            matches = [m for m in matches if m.id != task.id]
            if not matches:
                task.warnings.append(f"未能匹配原文中的前置任务名称：{pred_name}")
                continue
            matches.sort(
                key=lambda m: (
                    m.parent_id != task.parent_id,
                    m.source_order > task.source_order,
                    abs(m.source_order - task.source_order),
                )
            )
            chosen = matches[0]
            source = str(hint.get("source") or "llm_inferred")
            if source not in {"explicit", "llm_inferred"}:
                source = "llm_inferred"
            try:
                confidence = float(hint.get("confidence", 0.75 if source == "explicit" else 0.6))
            except Exception:
                confidence = 0.6
            task.predecessors.append(
                Predecessor(
                    task_id=chosen.id,
                    relation=_valid_relation(hint.get("relation")),
                    lag_days=int(hint.get("lag_days") or 0),
                    source=source,
                    reason=str(hint.get("reason") or "") or None,
                    confidence=max(0, min(1, confidence)),
                )
            )

    return tasks, completion_map


async def _fill_missing_relations(client: DeepSeekClient, tasks: list[Task]) -> None:
    targets = [
        task for task in tasks
        if task.task_type != TaskType.PHASE and not task.predecessors
    ]
    active = [task for task in tasks if task.task_type != TaskType.PHASE]

    async def one_batch(
        batch: list[Task],
        candidate_limit: int | None = None,
    ) -> list[dict[str, Any]]:
        limit = candidate_limit if candidate_limit is not None else settings.relation_candidate_limit
        max_order = max(task.source_order for task in batch)
        same_parents = {task.parent_id for task in batch}
        candidates = [
            task for task in active
            if task.id not in {x.id for x in batch}
            and (
                task.parent_id in same_parents
                or task.source_order <= max_order
            )
        ]
        candidates.sort(key=lambda x: (abs(max_order - x.source_order), x.source_order))
        candidates = candidates[:limit]
        prompt = {
            "targets": [
                {"id": t.id, "name": t.task_name, "parent_id": t.parent_id, "source_order": t.source_order}
                for t in batch
            ],
            "candidates": [
                {
                    "id": c.id, "name": c.task_name, "type": c.task_type.value,
                    "parent_id": c.parent_id, "source_order": c.source_order,
                }
                for c in candidates
            ],
            "output_schema": {
                "decisions": [{
                    "task_id": "T0001",
                    "independent": False,
                    "relations": [{
                        "task_id": "T0000", "relation": "FS", "lag_days": 0,
                        "reason": "理由", "confidence": 0.6,
                    }],
                }]
            },
        }
        try:
            result = await client.json_call(
                system_prompt=RELATION_SYSTEM,
                user_prompt=json.dumps(prompt, ensure_ascii=False),
                fallback=True,
                max_tokens=settings.relation_max_tokens,
                stage="relation_inference",
            )
        except DeepSeekTruncatedError:
            if len(batch) > 1:
                middle = len(batch) // 2
                left, right = await asyncio.gather(
                    one_batch(batch[:middle], limit),
                    one_batch(batch[middle:], limit),
                )
                return left + right
            # 只有一个目标任务：缩小候选集
            reduced = max(limit // 2, 10)
            if reduced < limit:
                return await one_batch(batch, reduced)
            # 候选已缩到最小仍截断：标记为可独立开工
            return [
                {"task_id": t.id, "independent": True, "relations": []}
                for t in batch
            ]
        decisions = result.get("decisions", [])
        return decisions if isinstance(decisions, list) else []

    decisions_nested = await asyncio.gather(
        *(one_batch(targets[i:i + settings.relation_target_batch_size])
          for i in range(0, len(targets), settings.relation_target_batch_size))
    )
    task_map = {task.id: task for task in tasks}
    for decisions in decisions_nested:
        for decision in decisions:
            task = task_map.get(str(decision.get("task_id") or ""))
            if not task or task.predecessors:
                continue
            relations = decision.get("relations", []) or []
            for item in relations:
                pred_id = str(item.get("task_id") or "")
                if pred_id not in task_map or pred_id == task.id or task_map[pred_id].task_type == TaskType.PHASE:
                    continue
                try:
                    confidence = float(item.get("confidence", 0.55))
                except Exception:
                    confidence = 0.55
                task.predecessors.append(
                    Predecessor(
                        task_id=pred_id,
                        relation=_valid_relation(item.get("relation")),
                        lag_days=int(item.get("lag_days") or 0),
                        source="llm_inferred",
                        reason=str(item.get("reason") or "大模型根据任务语义和原文顺序自动匹配") or None,
                        confidence=max(0, min(1, confidence)),
                    )
                )
            if not task.predecessors:
                task.warnings.append("大模型未能可靠匹配前置任务，按可独立开工处理")
            else:
                task.warnings.append("前置关系由大模型自动理解并匹配")


def _migrate_completion_dependencies(tasks: list[Task], completion_map: dict[str, str]) -> None:
    for task in tasks:
        for pred in task.predecessors:
            milestone_id = completion_map.get(pred.task_id)
            if not milestone_id or task.id == milestone_id:
                continue
            if pred.relation in {RelationType.FS, RelationType.FF}:
                pred.task_id = milestone_id
                if pred.source == "llm_inferred":
                    pred.reason = (pred.reason or "") + "；完成型依赖已迁移到系统生成的完成里程碑"


async def extract_from_pdf(
    *,
    pdf_path,
    job_id: str,
    progress: Callable[[str, int, int, str], None],
) -> tuple[list[Task], list[PageContent], int, list[str]]:
    pages, ocr_count = await asyncio.to_thread(
        parse_pdf,
        pdf_path,
        lambda current, total, message: progress("parsing", current, total, message),
    )
    store.save_json(job_id, "pages.json", [page.model_dump(mode="json") for page in pages])

    client = DeepSeekClient()
    try:
        progress("selecting", 0, len(pages), "正在进行高召回页面筛选和补漏")
        selected = await _select_pages(client, pages)
        store.save_json(job_id, "selected_pages.json", selected)
        if not selected:
            return [], pages, ocr_count, ["未识别到有效施工进度内容"]

        chunks = _chunks(pages, selected)
        progress("extracting", 0, len(chunks), "正在抽取施工任务")
        completed = 0

        async def extract_and_count(chunk):
            nonlocal completed
            result = await _extract_chunk(client, chunk)
            completed += 1
            progress("extracting", completed, len(chunks), f"正在抽取施工任务：{completed}/{len(chunks)}")
            return result

        raw_nested = await asyncio.gather(*(extract_and_count(chunk) for chunk in chunks))
        raw_tasks = [item for batch in raw_nested for item in batch]
        progress("consolidating", 1, 4, "正在保守合并重复任务")
        candidates, warnings = _merge_candidates(raw_tasks)
        if len(candidates) > settings.max_tasks:
            raise ValueError(f"识别任务超过 {settings.max_tasks} 条上限")

        progress("consolidating", 2, 4, "正在建立父子层级和里程碑")
        tasks, completion_map = _build_tasks(candidates, pages)
        if len(tasks) > settings.max_tasks:
            raise ValueError(f"生成的阶段、任务和里程碑总数超过 {settings.max_tasks} 条上限")
        progress("consolidating", 3, 4, "正在补全缺失的前置关系")
        await _fill_missing_relations(client, tasks)
        _migrate_completion_dependencies(tasks, completion_map)
        progress("consolidating", 4, 4, "结构化任务表已生成")
        return tasks, pages, ocr_count, warnings
    finally:
        await client.close()
