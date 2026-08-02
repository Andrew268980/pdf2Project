from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock

from .config import settings
from .models import JobRecord


class JobStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or settings.data_dir
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def record_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "job.json"

    def save(self, record: JobRecord) -> None:
        with self._lock:
            record.updated_at = datetime.now(UTC)
            job_dir = self.job_dir(record.job_id)
            job_dir.mkdir(parents=True, exist_ok=True)
            tmp = job_dir / "job.json.tmp"
            tmp.write_text(record.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(self.record_path(record.job_id))

    def load(self, job_id: str) -> JobRecord:
        path = self.record_path(job_id)
        if not path.exists():
            raise FileNotFoundError(job_id)
        return JobRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def exists(self, job_id: str) -> bool:
        return self.record_path(job_id).exists()

    def cleanup_expired(self) -> int:
        cutoff = datetime.now(UTC) - timedelta(hours=settings.retention_hours)
        removed = 0
        for path in self.root.iterdir():
            if not path.is_dir():
                continue
            record_path = path / "job.json"
            try:
                if record_path.exists():
                    record = JobRecord.model_validate_json(record_path.read_text(encoding="utf-8"))
                    expired = record.updated_at < cutoff
                else:
                    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
                    expired = modified < cutoff
                if expired:
                    import shutil
                    shutil.rmtree(path, ignore_errors=True)
                    removed += 1
            except Exception:
                continue
        return removed

    def save_json(self, job_id: str, name: str, payload: object) -> Path:
        path = self.job_dir(job_id) / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path


store = JobStore()
