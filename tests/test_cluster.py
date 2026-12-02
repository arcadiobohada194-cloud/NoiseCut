"""阶段二单元测试：跨平台同赛事/通知聚合（国赛+校级+院级三源合并与最早截止时间计算）。"""

from __future__ import annotations

import json

import httpx
from sqlalchemy import select

from app.config_loader import AppConfig, LLMConfig
from app.db.models import CuratedNotice, EventGroup, RawNotice
from app.db.session import DatabaseManager, compute_url_hash, parse_datetime_soft
from app.pipeline.cluster import EventClusterer
from app.pipeline.llm_client import LLMClient


def _insert_curated(
    db: DatabaseManager,
    *,
    source_id: str,
    url: str,
    title: str,
    priority: str,
    category: str,
    deadlines: list[dict[str, str]],
    summary: str = "",
) -> int:
    with db.session() as session:
        raw = RawNotice(
            url_hash=compute_url_hash(url),
            source_id=source_id,
            title=title,
            url=url,
            status="processed_l3",
        )
        session.add(raw)
        session.flush()

        earliest = (
            parse_datetime_soft(deadlines[0]["datetime"]) if deadlines else None
        )
        curated = CuratedNotice(
            raw_notice_id=raw.id,
            is_important=True,
            priority=priority,
            category=category,
            title=title,
            summary=summary or title,
            deadlines_json=json.dumps(deadlines, ensure_ascii=False),
            earliest_deadline=earliest,
            evidence_quote=title,
            llm_model="deepseek-chat",
        )
        session.add(curated)
        session.flush()
        return curated.id


def test_cluster_merges_national_university_college_and_picks_earliest_deadline(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    # 1. 研创网国赛总通知（网报截止较晚：2026-07-20）
    _insert_curated(
        temp_db,
        source_id="cpipc",
        url="https://cpipc.acge.org.cn/cw/detail/301",
        title="第十二届中国研究生智慧城市技术与创意设计大赛参赛报名通知",
        priority="P1",
        category="学科竞赛",
        deadlines=[{"label": "国赛网报截止", "datetime": "2026-07-20 23:59"}],
    )
    # 2. 公文通校级转发通知（校赛提交截止：2026-07-05）
    _insert_curated(
        temp_db,
        source_id="szu_board",
        url="https://www1.szu.edu.cn/board/view.asp?id=6001",
        title="研究生院关于转发2026年中国研究生智慧城市技术与创意设计大赛校内报名的通知",
        priority="P1",
        category="学科竞赛",
        deadlines=[{"label": "校级审核截止", "datetime": "2026-07-05 17:00"}],
    )
    # 3. 土木学院院内初审/盖章通知（最早截止：2026-06-25，且优先级为 P0）
    _insert_curated(
        temp_db,
        source_id="szu_ce",
        url="https://ce.szu.edu.cn/info/1025/7001.htm",
        title="土木与交通工程学院2026年研究生智慧城市大赛院内初审及盖章通知",
        priority="P0",
        category="学科竞赛",
        deadlines=[{"label": "院内初审截止", "datetime": "2026-06-25 17:00"}],
    )
    # 4. 不同年份（2025年）不应与 2026 年合并
    _insert_curated(
        temp_db,
        source_id="cpipc",
        url="https://cpipc.acge.org.cn/cw/detail/201",
        title="第十一届2025年中国研究生智慧城市技术与创意设计大赛参赛通知",
        priority="P2",
        category="学科竞赛",
        deadlines=[{"label": "网报截止", "datetime": "2025-07-20 23:59"}],
    )

    clusterer = EventClusterer(config=app_config, db=temp_db, use_llm_check=False)
    res = clusterer.cluster_unassigned()

    assert res.processed == 4
    assert res.created_groups == 2
    assert res.merged_into_existing == 2

    with temp_db.session() as db:
        groups = list(db.scalars(select(EventGroup).order_by(EventGroup.id.asc())).all())
        assert len(groups) == 2

        g2026 = groups[0]
        assert g2026.priority == "P0"
        assert g2026.earliest_deadline is not None
        assert g2026.earliest_deadline.strftime("%Y-%m-%d %H:%M") == "2026-06-25 17:00"

        labels = [d["label"] for d in g2026.deadlines]
        assert labels == [
            "[土木学院] 院内初审截止",
            "[校公文通] 校级审核截止",
            "[研创网] 国赛网报截止",
        ]
        assert "已聚合" in (g2026.summary or "")


def test_cluster_gray_zone_llm_verification(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    _insert_curated(
        temp_db,
        source_id="szu_board",
        url="https://www1.szu.edu.cn/board/view.asp?id=7001",
        title="关于2026年粤港澳大湾区城市基础设施数字建造创新赛报名通知",
        priority="P1",
        category="学科竞赛",
        deadlines=[{"label": "校级提交截止", "datetime": "2026-05-20 17:00"}],
    )
    _insert_curated(
        temp_db,
        source_id="szu_ce",
        url="https://ce.szu.edu.cn/info/1025/8001.htm",
        title="2026年大湾区数字建造创新专项赛土木院内推荐通知",
        priority="P0",
        category="学科竞赛",
        deadlines=[{"label": "院内推荐截止", "datetime": "2026-05-12 17:00"}],
    )

    def handler(req: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {
                "same_event": True,
                "canonical_title": "2026年粤港澳大湾区城市基础设施数字建造创新赛",
                "reason": "均为2026年大湾区数字建造创新赛的校级与院级通知",
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    llm = LLMClient(
        LLMConfig(provider="deepseek", model="deepseek-chat", api_key="sk-test"),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        use_httpx=True,
    )
    clusterer = EventClusterer(config=app_config, db=temp_db, llm_client=llm, use_llm_check=True)
    res = clusterer.cluster_unassigned()

    assert res.created_groups == 1
    assert res.merged_into_existing == 1
    assert res.llm_verified == 1

    with temp_db.session() as db:
        groups = list(db.scalars(select(EventGroup)).all())
        assert len(groups) == 1
        assert groups[0].earliest_deadline.strftime("%Y-%m-%d %H:%M") == "2026-05-12 17:00"
