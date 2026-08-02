from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class JobStatus(str, Enum):
    QUEUED = "queued"
    PARSING = "parsing"
    SELECTING = "selecting"
    EXTRACTING = "extracting"
    CONSOLIDATING = "consolidating"
    NEEDS_DURATION_INPUT = "needs_duration_input"
    SCHEDULING = "scheduling"
    COMPLETED = "completed"
    FAILED = "failed"


class TaskType(str, Enum):
    PHASE = "phase"
    TASK = "task"
    MILESTONE = "milestone"


class RelationType(str, Enum):
    FS = "FS"
    SS = "SS"
    FF = "FF"
    SF = "SF"


class Evidence(BaseModel):
    page: int
    text: str
    bbox: list[float] | None = None
    method: Literal["text", "ocr"] = "text"


class DurationCandidate(BaseModel):
    value: int
    page: int | None = None
    text: str | None = None


class DurationInference(BaseModel):
    """An auditable duration estimated from the contract-level schedule context."""

    contract_total_duration_days: int = Field(ge=1)
    reason: str
    confidence: float = Field(default=0.5, ge=0, le=1)


class AppliedTaskPatch(BaseModel):
    """A document revision applied in place to an existing task."""

    source_page: int | None = None
    source_text: str | None = None
    reason: str
    fields: list[str] = Field(default_factory=list)


class Predecessor(BaseModel):
    task_id: str
    relation: RelationType = RelationType.FS
    lag_days: int = 0
    source: Literal["explicit", "llm_inferred", "system_generated"] = "llm_inferred"
    reason: str | None = None
    confidence: float = Field(default=0.6, ge=0, le=1)


class Task(BaseModel):
    id: str
    task_name: str
    task_type: TaskType = TaskType.TASK
    parent_id: str | None = None
    source_task_ref: str | None = None
    level: int = 0
    wbs: str = ""
    source_order: int = 0

    duration_days: int | None = Field(default=None, ge=0)
    duration_source: Literal[
        "explicit", "derived_from_dates", "document_patch", "contract_inferred", "user_input",
        "user_selected", "missing", "phase_summary", "system_generated"
    ] = "missing"
    duration_candidates: list[DurationCandidate] = Field(default_factory=list)
    duration_inference: DurationInference | None = None

    predecessors: list[Predecessor] = Field(default_factory=list)
    source_pages: list[int] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    is_inferred_phase: bool = False
    node_semantics: bool = False
    completion_milestone_name: str | None = None

    source_start_date: date | None = None
    source_end_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    calculated_duration_days: int | None = None

    warnings: list[str] = Field(default_factory=list)
    applied_patches: list[AppliedTaskPatch] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_type(self) -> "Task":
        if self.task_type == TaskType.MILESTONE:
            self.duration_days = 0
        if self.task_type == TaskType.PHASE:
            self.duration_days = None
        return self


class DependencyRepair(BaseModel):
    task_id: str
    removed_predecessor_id: str
    relation: RelationType
    reason: str


class ProjectInfo(BaseModel):
    filename: str
    project_start_date: date
    total_duration_days: int = Field(ge=1)
    calculated_finish_date: date | None = None
    calculated_duration_days: int | None = None
    overrun_days: int = 0


class JobProgress(BaseModel):
    stage: str = "等待处理"
    current: int = 0
    total: int = 0
    percent: float = 0
    message: str = ""


class JobRecord(BaseModel):
    job_id: str
    status: JobStatus = JobStatus.QUEUED
    created_at: datetime
    updated_at: datetime
    project: ProjectInfo
    progress: JobProgress = Field(default_factory=JobProgress)
    tasks: list[Task] = Field(default_factory=list)
    dependency_repairs: list[DependencyRepair] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    pdf_path: str
    page_count: int | None = None
    ocr_page_count: int = 0


class DurationResolutionRequest(BaseModel):
    durations: dict[str, int] = Field(default_factory=dict)
    conflict_choices: dict[str, int] = Field(default_factory=dict)


class PageBlock(BaseModel):
    text: str
    bbox: list[float]
    method: Literal["text", "ocr"]


class PageContent(BaseModel):
    page: int
    text: str
    blocks: list[PageBlock] = Field(default_factory=list)
    extraction_method: Literal["text", "ocr"] = "text"
    relevance_score: float = 0
