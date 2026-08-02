from __future__ import annotations

import re

from ..config import settings
from ..models import PageContent


POSITIVE = {
    "施工进度": 6, "进度计划": 6, "工期计划": 5, "总进度": 5,
    "关键节点": 5, "里程碑": 5, "横道图": 5, "网络计划": 5,
    "施工部署": 3, "施工阶段": 4, "开工": 2, "完工": 2,
    "竣工": 2, "封顶": 2, "验收": 2, "日历天": 3,
    "持续时间": 3, "前置": 4,
}
NEGATIVE = {
    "材料进场计划": -5, "劳动力计划": -5, "机械设备计划": -5,
    "资金计划": -5, "安全检查计划": -4, "培训计划": -4,
}
DATE_RE = re.compile(r"(?:20\d{2}[年./-]\d{1,2}[月./-]\d{1,2}|\d{1,3}\s*(?:天|日历天))")
ACTION_RE = re.compile(r"(?:开挖|支护|浇筑|绑扎|安装|调试|验收|拆除|回填|施工|搭设|封闭|移交|测量|放线)")


def score_page(page: PageContent) -> float:
    text = page.text
    score = 0.0
    for keyword, weight in POSITIVE.items():
        if keyword in text:
            score += weight
    for keyword, weight in NEGATIVE.items():
        if keyword in text:
            score += weight
    score += min(len(DATE_RE.findall(text)), 12) * 0.45
    score += min(len(ACTION_RE.findall(text)), 20) * 0.22
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if 3 <= len(lines) <= 80 and sum("天" in line or "日" in line for line in lines) >= 3:
        score += 2
    page.relevance_score = score
    return score


def local_candidate_pages(pages: list[PageContent]) -> set[int]:
    for page in pages:
        score_page(page)
    selected = {page.page for page in pages if page.relevance_score >= 4.0}
    if not selected:
        top = sorted(pages, key=lambda item: item.relevance_score, reverse=True)[: min(20, len(pages))]
        selected = {page.page for page in top if page.text.strip()}
    expanded = set(selected)
    for page_number in list(selected):
        for offset in range(-settings.relevance_neighbor_pages, settings.relevance_neighbor_pages + 1):
            candidate = page_number + offset
            if 1 <= candidate <= len(pages):
                expanded.add(candidate)
    return expanded


def page_manifest_batches(pages: list[PageContent], batch_size: int = 50) -> list[list[dict[str, object]]]:
    manifest = []
    for page in pages:
        text = page.text.strip()
        if len(text) <= 750:
            preview = text
        else:
            middle = max(0, len(text) // 2 - 125)
            preview = (
                text[:250] + "\n...页面中部...\n" + text[middle:middle + 250]
                + "\n...页面末尾...\n" + text[-250:]
            )
        preview = re.sub(r"\s+", " ", preview)
        manifest.append({"page": page.page, "preview": preview, "local_score": page.relevance_score})
    return [manifest[i:i + batch_size] for i in range(0, len(manifest), batch_size)]
