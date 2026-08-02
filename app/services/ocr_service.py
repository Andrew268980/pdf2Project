from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache


@dataclass
class OCRLine:
    text: str
    score: float
    box: list[list[float]]


class OCRUnavailableError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _engine():
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        raise OCRUnavailableError(
            "RapidOCR 未安装。请执行 pip install -r requirements.txt，或在 .env 中设置 OCR_ENABLED=false。"
        ) from exc
    return RapidOCR()


def recognize(image_bytes: bytes) -> list[OCRLine]:
    engine = _engine()
    result = engine(image_bytes)

    if hasattr(result, "boxes") and hasattr(result, "txts"):
        boxes = getattr(result, "boxes") or []
        texts = getattr(result, "txts") or []
        scores = getattr(result, "scores", None) or [1.0] * len(texts)
        return [
            OCRLine(text=str(text), score=float(score), box=[[float(v) for v in p] for p in box])
            for box, text, score in zip(boxes, texts, scores)
            if str(text).strip()
        ]

    payload = result[0] if isinstance(result, tuple) and len(result) == 2 else result
    lines: list[OCRLine] = []
    for item in payload or []:
        if len(item) < 3:
            continue
        box, text, score = item[0], item[1], item[2]
        if not str(text).strip():
            continue
        lines.append(
            OCRLine(
                text=str(text),
                score=float(score),
                box=[[float(v) for v in point] for point in box],
            )
        )
    return lines
