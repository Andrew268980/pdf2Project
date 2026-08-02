from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pymupdf

from ..config import settings
from ..models import PageBlock, PageContent
from .ocr_service import OCRUnavailableError, recognize


BAD_CHARS_RE = re.compile(r"[\ufffd□■�]")


class PDFValidationError(ValueError):
    pass


def validate_pdf(path: Path) -> int:
    if path.stat().st_size > settings.max_pdf_bytes:
        raise PDFValidationError("PDF 文件超过 50MB 限制。")
    try:
        with pymupdf.open(path) as doc:
            if doc.page_count > settings.max_pdf_pages:
                raise PDFValidationError("PDF 页数超过 1000 页限制。")
            if doc.page_count < 1:
                raise PDFValidationError("PDF 没有有效页面。")
            return doc.page_count
    except PDFValidationError:
        raise
    except Exception as exc:
        raise PDFValidationError(f"无法打开 PDF：{exc}") from exc


def _bad_text(text: str, image_count: int) -> bool:
    compact = re.sub(r"\s+", "", text)
    if len(compact) < settings.text_min_chars:
        return image_count > 0 or len(compact) < 10
    bad_ratio = len(BAD_CHARS_RE.findall(compact)) / max(len(compact), 1)
    return bad_ratio > settings.text_bad_char_ratio


def _text_page(page: pymupdf.Page) -> PageContent:
    blocks: list[PageBlock] = []
    raw_blocks = page.get_text("blocks", sort=True)
    for item in raw_blocks:
        x0, y0, x1, y1, text = item[:5]
        text = str(text).strip()
        if not text:
            continue
        blocks.append(PageBlock(text=text, bbox=[x0, y0, x1, y1], method="text"))
    text = "\n".join(block.text for block in blocks)
    return PageContent(page=page.number + 1, text=text, blocks=blocks, extraction_method="text")


def _ocr_page(page: pymupdf.Page) -> PageContent:
    scale = settings.ocr_render_scale
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    image_bytes = pix.tobytes("png")
    lines = recognize(image_bytes)
    blocks: list[PageBlock] = []
    for line in lines:
        xs = [point[0] for point in line.box]
        ys = [point[1] for point in line.box]
        bbox = [min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale]
        blocks.append(PageBlock(text=line.text, bbox=bbox, method="ocr"))
    blocks.sort(key=lambda b: (round(b.bbox[1] / 8), b.bbox[0]))
    text = "\n".join(block.text for block in blocks)
    return PageContent(page=page.number + 1, text=text, blocks=blocks, extraction_method="ocr")


def parse_pdf(
    path: Path,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[PageContent], int]:
    pages: list[PageContent] = []
    ocr_count = 0
    with pymupdf.open(path) as doc:
        total = doc.page_count
        for index, page in enumerate(doc):
            parsed = _text_page(page)
            image_count = len(page.get_images(full=True))
            if settings.ocr_enabled and _bad_text(parsed.text, image_count):
                try:
                    ocr_result = _ocr_page(page)
                    if len(re.sub(r"\s+", "", ocr_result.text)) > len(re.sub(r"\s+", "", parsed.text)):
                        parsed = ocr_result
                        ocr_count += 1
                except OCRUnavailableError:
                    raise
                except Exception:
                    pass
            pages.append(parsed)
            if progress:
                progress(index + 1, total, f"正在解析 PDF：{index + 1}/{total} 页")
    return pages, ocr_count


def resolve_evidence_bbox(page: PageContent, quote: str) -> list[float] | None:
    needle = re.sub(r"\s+", "", quote)
    if not needle:
        return None
    matching: list[PageBlock] = []
    for block in page.blocks:
        compact = re.sub(r"\s+", "", block.text)
        if needle in compact or compact in needle or (len(needle) >= 8 and needle[:8] in compact):
            matching.append(block)
    if not matching:
        tokens = [token for token in re.split(r"[，。；：、\s]+", quote) if len(token) >= 3]
        matching = [b for b in page.blocks if any(token in b.text for token in tokens)]
    if not matching:
        return None
    return [
        min(block.bbox[0] for block in matching),
        min(block.bbox[1] for block in matching),
        max(block.bbox[2] for block in matching),
        max(block.bbox[3] for block in matching),
    ]
