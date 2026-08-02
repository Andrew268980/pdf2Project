from app.models import PageContent
from app.services.relevance import local_candidate_pages, score_page


def test_schedule_page_scores_higher_than_material_plan():
    schedule = PageContent(page=1, text="施工进度计划 土方开挖20天 主体封顶关键节点")
    material = PageContent(page=2, text="材料进场计划 钢筋供应数量")
    assert score_page(schedule) > score_page(material)


def test_candidate_expands_neighbor_pages():
    pages = [
        PageContent(page=1, text="普通说明"),
        PageContent(page=2, text="施工进度计划 土方开挖20天"),
        PageContent(page=3, text="续表 基坑支护15天"),
    ]
    selected = local_candidate_pages(pages)
    assert {1, 2, 3}.issubset(selected)
