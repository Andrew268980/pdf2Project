from __future__ import annotations

import asyncio
import io
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pymupdf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

from .config import settings
from .models import (
    DurationResolutionRequest,
    JobProgress,
    JobRecord,
    JobStatus,
    ProjectInfo,
    TaskType,
)
from .services.export_service import csv_bytes, json_bytes
from .services.extraction_pipeline import extract_from_pdf
from .services.pdf_parser import PDFValidationError, validate_pdf
from .services.scheduler import ScheduleError, schedule_job
from .storage import store


app = FastAPI(title=settings.app_name)
STATIC_DIR = Path(__file__).parent / "static"
_running_tasks: set[asyncio.Task] = set()


def _get_job(job_id: str) -> JobRecord:
    try:
        return store.load(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="任务不存在或已过期") from exc


def _set_progress(record: JobRecord, stage: str, current: int, total: int, message: str) -> None:
    percent = 0 if total <= 0 else round(current / total * 100, 1)
    record.progress = JobProgress(
        stage=stage,
        current=current,
        total=total,
        percent=percent,
        message=message,
    )
    stage_status = {
        "parsing": JobStatus.PARSING,
        "selecting": JobStatus.SELECTING,
        "extracting": JobStatus.EXTRACTING,
        "consolidating": JobStatus.CONSOLIDATING,
        "scheduling": JobStatus.SCHEDULING,
    }
    if stage in stage_status:
        record.status = stage_status[stage]
    store.save(record)


async def _process_job(job_id: str) -> None:
    record = store.load(job_id)
    try:
        tasks, _pages, ocr_count, warnings = await extract_from_pdf(
            pdf_path=Path(record.pdf_path),
            job_id=job_id,
            progress=lambda stage, current, total, message: _set_progress(
                record, stage, current, total, message
            ),
        )
        record.tasks = tasks
        record.ocr_page_count = ocr_count
        record.warnings.extend(warnings)

        if not tasks:
            record.status = JobStatus.COMPLETED
            record.progress = JobProgress(
                stage="completed", current=1, total=1, percent=100,
                message="未识别到有效施工任务，已返回空任务表",
            )
            store.save(record)
            return

        unresolved = [
            task for task in tasks
            if task.task_type == TaskType.TASK and task.duration_days is None
        ]
        if unresolved:
            record.status = JobStatus.NEEDS_DURATION_INPUT
            record.progress = JobProgress(
                stage="needs_duration_input",
                current=0,
                total=len(unresolved),
                percent=0,
                message=f"有 {len(unresolved)} 个任务需要确认工期",
            )
            store.save(record)
            return

        _set_progress(record, "scheduling", 0, 1, "正在校验依赖关系并生成进度")
        schedule_job(record)
        record.status = JobStatus.COMPLETED
        record.progress = JobProgress(
            stage="completed", current=1, total=1, percent=100, message="进度计划生成完成"
        )
        store.save(record)
    except Exception as exc:
        record.status = JobStatus.FAILED
        record.error = str(exc)
        record.progress = JobProgress(stage="failed", message=str(exc))
        store.save(record)


def _launch(coro) -> None:
    task = asyncio.create_task(coro)
    _running_tasks.add(task)
    task.add_done_callback(_running_tasks.discard)


async def _cleanup_loop() -> None:
    while True:
        await asyncio.sleep(3600)
        await asyncio.to_thread(store.cleanup_expired)


@app.on_event("startup")
async def startup() -> None:
    store.cleanup_expired()
    _launch(_cleanup_loop())


@app.on_event("shutdown")
async def shutdown() -> None:
    for task in list(_running_tasks):
        task.cancel()


@app.post("/api/jobs")
async def create_job(
    pdf: UploadFile = File(...),
    project_start_date: date = Form(...),
    total_duration_days: int = Form(..., ge=1),
):
    filename = pdf.filename or "document.pdf"
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="第一版只支持 PDF 文件")
    job_id = uuid.uuid4().hex
    job_dir = store.job_dir(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = job_dir / "source.pdf"

    size = 0
    with pdf_path.open("wb") as output:
        while chunk := await pdf.read(1024 * 1024):
            size += len(chunk)
            if size > settings.max_pdf_bytes:
                output.close()
                pdf_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="PDF 文件超过 50MB 限制")
            output.write(chunk)

    try:
        page_count = validate_pdf(pdf_path)
    except PDFValidationError as exc:
        pdf_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    now = datetime.now(UTC)
    record = JobRecord(
        job_id=job_id,
        status=JobStatus.QUEUED,
        created_at=now,
        updated_at=now,
        project=ProjectInfo(
            filename=filename,
            project_start_date=project_start_date,
            total_duration_days=total_duration_days,
        ),
        progress=JobProgress(stage="queued", message="文件已上传，等待处理"),
        pdf_path=str(pdf_path),
        page_count=page_count,
    )
    store.save(record)
    _launch(_process_job(job_id))
    return {"job_id": job_id, "status": record.status}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    return _get_job(job_id)


@app.post("/api/jobs/{job_id}/durations")
async def resolve_durations(job_id: str, payload: DurationResolutionRequest):
    record = _get_job(job_id)
    if record.status != JobStatus.NEEDS_DURATION_INPUT:
        raise HTTPException(status_code=409, detail="当前任务不处于工期确认阶段")

    errors: list[str] = []
    for task in record.tasks:
        if task.task_type != TaskType.TASK or task.duration_days is not None:
            continue
        values = sorted({item.value for item in task.duration_candidates})
        if len(values) > 1:
            selected = payload.conflict_choices.get(task.id)
            if selected not in values:
                errors.append(f"{task.task_name} 必须从冲突工期中选择一个值")
                continue
            task.duration_days = selected
            task.duration_source = "user_selected"
        else:
            duration = payload.durations.get(task.id)
            if duration is None or duration <= 0:
                errors.append(f"{task.task_name} 必须填写大于0的确定工期")
                continue
            task.duration_days = duration
            task.duration_source = "user_input"
    if errors:
        raise HTTPException(status_code=422, detail=errors)

    try:
        _set_progress(record, "scheduling", 0, 1, "正在校验依赖关系并生成进度")
        schedule_job(record)
        record.status = JobStatus.COMPLETED
        record.progress = JobProgress(
            stage="completed", current=1, total=1, percent=100, message="进度计划生成完成"
        )
        store.save(record)
        return record
    except ScheduleError as exc:
        record.status = JobStatus.FAILED
        record.error = str(exc)
        store.save(record)
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/jobs/{job_id}/export.csv")
async def export_csv(job_id: str):
    record = _get_job(job_id)
    if record.status != JobStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="进度计划尚未完成")
    return Response(
        content=csv_bytes(record),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="project_schedule.csv"'},
    )


@app.get("/api/jobs/{job_id}/export.json")
async def export_json(job_id: str):
    record = _get_job(job_id)
    if record.status not in {JobStatus.COMPLETED, JobStatus.NEEDS_DURATION_INPUT}:
        raise HTTPException(status_code=409, detail="结构化任务尚未生成")
    return Response(
        content=json_bytes(record),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="project_schedule.json"'},
    )


@app.get("/api/jobs/{job_id}/evidence/{task_id}.png")
async def evidence_image(job_id: str, task_id: str):
    record = _get_job(job_id)
    task = next((item for item in record.tasks if item.id == task_id), None)
    if not task or not task.evidence:
        raise HTTPException(status_code=404, detail="该任务没有可显示的原文证据")
    evidence = task.evidence[0]
    with pymupdf.open(record.pdf_path) as doc:
        if not 1 <= evidence.page <= doc.page_count:
            raise HTTPException(status_code=404, detail="证据页不存在")
        scale = 1.5
        page = doc[evidence.page - 1]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        if evidence.bbox:
            draw = ImageDraw.Draw(image, "RGBA")
            x0, y0, x1, y1 = [value * scale for value in evidence.bbox]
            draw.rectangle([x0, y0, x1, y1], fill=(255, 221, 0, 90), outline=(220, 80, 20, 255), width=3)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return Response(content=output.getvalue(), media_type="image/png")


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "ocr_enabled": settings.ocr_enabled,
        "deepseek_configured": bool(settings.deepseek_api_key) or settings.mock_llm,
    }


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
