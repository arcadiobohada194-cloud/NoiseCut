"""阶段二单元测试：L3 DeepSeek 语义精筛、防幻觉证据修复、无 Key 规则回退与升级重跑。"""

from __future__ import annotations

import json

import httpx
from sqlalchemy import select

from app.config_loader import AppConfig, LLMConfig
from app.db.models import CuratedNotice, RawNotice
from app.db.session import DatabaseManager, compute_url_hash, parse_datetime_soft
from app.pipeline.l3_llm_extractor import FALLBACK_MODEL_NAME, L3Extractor
from app.pipeline.llm_client import LLMClient


def _seed_raw(
    db: DatabaseManager,
    *,
    source_id: str,
    department: str,
    title: str,
    url: str,
    published_at: str,
    content_text: str,
    l2_score: float = 55.0,
) -> int:
    with db.session() as session:
        raw = RawNotice(
            url_hash=compute_url_hash(url),
            source_id=source_id,
            department=department,
            title=title,
            url=url,
            published_at=published_at,
            published_dt=parse_datetime_soft(published_at),
            content_text=content_text,
            l1_passed=True,
            l2_score=l2_score,
            l2_threshold=15.0,
            l2_passed=True,
            status="pending_l3",
        )
        session.add(raw)
        session.flush()
        return raw.id


def test_l3_deepseek_curate_anti_hallucination_and_foreign_college_reject(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    id_good = _seed_raw(
        temp_db,
        source_id="wechat_rss",
        department="深大土木与交通工程学院校友会",
        title="基金会 | 2026年正中关爱助学金评选通知",
        url="https://mp.weixin.qq.com/s/zz2026",
        published_at="2026-03-18",
        content_text=(
            "本助学金面向深大土木与交通工程学院全日制本科生及研究生，资助标准为5000元/人。"
            "请符合条件的同学于2026年4月15日17:00前将纸质申请表交至致工楼A座学工办。"
        ),
        l2_score=118.0,
    )
    id_med = _seed_raw(
        temp_db,
        source_id="szu_board",
        department="教务部",
        title="关于2026年临床医学卓越拔尖班奖学金申报的通知",
        url="https://www1.szu.edu.cn/board/view.asp?id=9001",
        published_at="2026-03-19",
        content_text="本项目仅限医学部临床医学专业本科生申报，其他学院学生不得报名。",
        l2_score=46.0,
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        user_msg = body["messages"][1]["content"]
        if "正中关爱助学金" in user_msg:
            # 故意让模型返回捏造的 evidence_quote，验证本地防幻觉兜底修复
            content = json.dumps(
                {
                    "is_important": True,
                    "reject_reason": "",
                    "priority": "P0",
                    "category": "奖助评优",
                    "title": "2026年正中关爱助学金评选通知",
                    "summary": "面向土木学院本科生及研究生，资助5000元/人，4月15日17:00前交表。",
                    "target_audience": "土木与交通工程学院全日制本科生、研究生",
                    "deadlines": [{"label": "学院材料提交截止", "datetime": "2026-04-15 17:00"}],
                    "evidence_quote": "这是一段原文中完全不存在的幻觉句子",
                },
                ensure_ascii=False,
            )
        else:
            content = json.dumps(
                {
                    "is_important": False,
                    "reject_reason": "仅限医学部临床医学专业申报，非土木与交通工程学院受众",
                    "priority": "P2",
                    "category": "奖助评优",
                    "title": "",
                    "summary": "",
                    "target_audience": "医学部临床医学专业",
                    "deadlines": [],
                    "evidence_quote": "",
                },
                ensure_ascii=False,
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 100, "completion_tokens": 60}},
        )

    llm_client = LLMClient(
        LLMConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            api_key="sk-test-key",
        ),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        use_httpx=True,
    )

    extractor = L3Extractor(config=app_config, db=temp_db, llm_client=llm_client)
    res = extractor.process_pending()

    assert res.mode == "deepseek"
    assert res.total_candidates == 2
    assert res.curated_count == 1
    assert res.filtered_l3_count == 1

    with temp_db.session() as db:
        raw_good = db.get(RawNotice, id_good)
        raw_med = db.get(RawNotice, id_med)
        assert raw_good is not None and raw_good.status == "processed_l3"
        assert raw_med is not None and raw_med.status == "filtered_l3"
        assert "医学部" in (raw_med.filter_reason or "")

        curated_list = list(db.scalars(select(CuratedNotice)).all())
        assert len(curated_list) == 1
        curated = curated_list[0]
        assert curated.priority == "P0"
        assert curated.category == "奖助评优"
        assert curated.llm_model == "deepseek-chat"
        assert curated.earliest_deadline is not None
        assert curated.earliest_deadline.strftime("%Y-%m-%d %H:%M") == "2026-04-15 17:00"
        # 验证幻觉证据句已被替换为原文真实句子
        assert "幻觉句子" not in (curated.evidence_quote or "")
        assert "2026年4月15日17:00" in (curated.evidence_quote or "")


def test_l3_rule_fallback_and_reprocess_upgrade_to_deepseek(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    id_notice = _seed_raw(
        temp_db,
        source_id="szu_ce",
        department="土木与交通工程学院",
        title="关于申报2026年“金种子”创新创业项目选拔的通知",
        url="https://ce.szu.edu.cn/info/1025/9991.htm",
        published_at="2026-03-10",
        content_text=(
            "面向土木与交通工程学院本科生和研究生开放申报。"
            "院内初审截止时间为4月8日17:00，校级系统提交截止4月15日。"
        ),
        l2_score=88.0,
    )
    id_med = _seed_raw(
        temp_db,
        source_id="szu_board",
        department="教务部",
        title="关于2026年口腔医学技能大赛报名的通知",
        url="https://www1.szu.edu.cn/board/view.asp?id=9992",
        published_at="2026-03-11",
        content_text="本次赛事仅限医学部口腔医学专业学生参加。",
        l2_score=38.0,
    )

    # 1. 无 Key 时自动走 rule-fallback
    no_key_client = LLMClient(LLMConfig(provider="deepseek", api_key=""))
    fb_extractor = L3Extractor(config=app_config, db=temp_db, llm_client=no_key_client)
    fb_res = fb_extractor.process_pending(skip_llm=False)

    assert fb_res.mode == FALLBACK_MODEL_NAME
    assert fb_res.curated_count == 1
    assert fb_res.filtered_l3_count == 1

    with temp_db.session() as db:
        raw_med = db.get(RawNotice, id_med)
        assert raw_med is not None and raw_med.status == "filtered_l3"

        curated = db.scalar(select(CuratedNotice).where(CuratedNotice.raw_notice_id == id_notice))
        assert curated is not None
        assert curated.llm_model == FALLBACK_MODEL_NAME
        assert curated.category == "学科竞赛"
        assert curated.priority == "P0"
        assert len(curated.deadlines) == 2
        # 验证相对发布年份推断（4月8日 -> 2026-04-08 17:00）
        assert curated.earliest_deadline is not None
        assert curated.earliest_deadline.strftime("%Y-%m-%d %H:%M") == "2026-04-08 17:00"
        assert "4月8日17:00" in (curated.evidence_quote or "")
        orig_curated_id = curated.id

    # 2. 后续补配 DeepSeek Key，运行 --reprocess-fallback 原地升级
    def upgrade_handler(req: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {
                "is_important": True,
                "priority": "P0",
                "category": "学科竞赛",
                "title": "2026年金种子创新创业项目选拔申报",
                "summary": "DeepSeek 精炼摘要：土木学院本科生与研究生均可申报，4月8日院内初审截止。",
                "target_audience": "土木与交通工程学院本科生、研究生",
                "deadlines": [
                    {"label": "院内初审截止", "datetime": "2026-04-08 17:00"},
                    {"label": "校级系统提交截止", "datetime": "2026-04-15 23:59"},
                ],
                "evidence_quote": "院内初审截止时间为4月8日17:00，校级系统提交截止4月15日。",
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    ds_client = LLMClient(
        LLMConfig(provider="deepseek", model="deepseek-chat", api_key="sk-real-key"),
        http_client=httpx.Client(transport=httpx.MockTransport(upgrade_handler)),
        use_httpx=True,
    )
    ds_extractor = L3Extractor(config=app_config, db=temp_db, llm_client=ds_client)
    up_res = ds_extractor.process_pending(reprocess_fallback=True)

    assert up_res.mode == "deepseek"
    assert up_res.upgraded_fallback_count == 1
    assert up_res.curated_count == 1

    with temp_db.session() as db:
        all_curated = list(db.scalars(select(CuratedNotice)).all())
        assert len(all_curated) == 1
        assert all_curated[0].id == orig_curated_id
        assert all_curated[0].llm_model == "deepseek-chat"
        assert "DeepSeek 精炼摘要" in all_curated[0].summary
