"""专业加权引擎、粘连标题清洗与原文折叠 API 离线单元测试。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from app.api.main import PreferencesUpdateRequest, create_app
from app.collectors.base import FetchedNotice, split_glued_title
from app.collectors.cpipc import CpipcCollector
from app.collectors.szu_ce import SzuCeCollector
from app.config_loader import load_config
from app.db.cleanup_titles import clean_glued_titles_in_db
from app.db.models import CuratedNotice, EventGroup, RawNotice, utcnow
from app.db.session import DatabaseManager, compute_url_hash
from app.pipeline.grade_profile import (
    MAJOR_L2_BONUS,
    VALID_MAJORS,
    UserPreferences,
    build_major_prompt_context,
    evaluate_major_relevance,
    load_preferences,
    save_preferences,
)
from app.pipeline.l2_rule_scorer import L2RuleScorer


def _find_route_endpoint(app, path: str, method: str = "GET"):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def test_split_glued_title_cpipc_and_szu_ce_patterns() -> None:
    cases = [
        (
            "02 2026-09 关于举办第十二届中国研究生智慧城市技术与创意设计大赛宣讲活动的通知 各研究生培养单位、参赛队伍：为进一步促进各单位积极参与大赛...",
            "关于举办第十二届中国研究生智慧城市技术与创意设计大赛宣讲活动的通知",
        ),
        (
            "第十二届中国研究生智慧城市技术与创意设计大赛企业赛题项目要求 第十二届中国研究生智慧城市技术与创意设计大赛最新企业赛题项目要求：新建及改扩建高速公路...",
            "第十二届中国研究生智慧城市技术与创意设计大赛企业赛题项目要求",
        ),
        (
            "2026.11.20 杜彦良院士为2026级本科生讲授《土木工程概论》（第三讲）专题讲座 2026年11月19日19:00，我院杜彦良院士在致工楼开讲。",
            "杜彦良院士为2026级本科生讲授《土木工程概论》（第三讲）专题讲座",
        ),
        (
            "2026.05.20 5月23日15:30 | 我院2027年研究生招生线上宣讲会 直播时间：5月23日（周六）15:30-16:30招生专业：土木工程",
            "5月23日15:30 | 我院2027年研究生招生线上宣讲会",
        ),
        (
            "2026.09.11 数智赋能轨道交通基建—深大研究生金课《交通基础设施智能建造与运维》课程上线 课程简介《交通基础设施智能建造与运维》是一门面向交通运输工程...",
            "数智赋能轨道交通基建—深大研究生金课《交通基础设施智能建造与运维》课程上线",
        ),
    ]

    for raw, expected in cases:
        clean, excerpt = split_glued_title(raw)
        assert clean == expected
        assert len(excerpt) >= 8
        # 幂等性校验
        clean2, excerpt2 = split_glued_title(clean)
        assert clean2 == expected
        assert excerpt2 == ""


def test_collectors_extract_clean_title_and_snippet() -> None:
    cpipc_html = """
    <html><body>
      <div class="list">
        <a href="cw/contestNews/detail/4/999">
          <div class="title">关于举办第十二届中国研究生智慧城市技术与创意设计大赛的通知</div>
          <p class="desc">各研究生培养单位：请于2026年10月23日前完成报名与作品提交。</p>
        </a>
      </div>
    </body></html>
    """
    ce_html = """
    <html><body>
      <ul class="news-list">
        <li>
          <a href="/info/1055/8888.htm">
            <span>2026.11.20</span>
            <h3>2026年土木与交通工程学院结构设计竞赛校内选拔通知</h3>
            <p>为选拔优秀队伍参加全国大学生结构设计竞赛，现启动学院报名工作。</p>
          </a>
        </li>
      </ul>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "cpipc" in str(request.url):
            return httpx.Response(200, text=cpipc_html)
        return httpx.Response(200, text=ce_html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cpipc = CpipcCollector(
        {
            "name": "研创网",
            "base_url": "https://cpipc.acge.org.cn/",
            "channels": [{"name": "智慧城市", "url_template": "https://cpipc.acge.org.cn/cw/contestNews/list/4/{page}"}],
        },
        http_client=client,
    )
    cpipc_page = cpipc.fetch_list_page(1, cpipc.get_channels()[0])
    assert len(cpipc_page.items) == 1
    assert cpipc_page.items[0].title == "关于举办第十二届中国研究生智慧城市技术与创意设计大赛的通知"
    assert "各研究生培养单位" in cpipc_page.items[0].summary_snippet

    ce = SzuCeCollector(
        {
            "name": "土木学院",
            "base_url": "https://ce.szu.edu.cn/",
            "channels": [{"name": "通知公告", "url": "https://ce.szu.edu.cn/index/tzgg.htm"}],
        },
        http_client=client,
    )
    ce_page = ce.fetch_list_page(1, ce.get_channels()[0])
    assert len(ce_page.items) == 1
    assert ce_page.items[0].title == "2026年土木与交通工程学院结构设计竞赛校内选拔通知"
    assert "全国大学生结构设计竞赛" in ce_page.items[0].summary_snippet
    client.close()


def test_clean_glued_titles_in_db_idempotent(tmp_path: Path) -> None:
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'clean.db').as_posix()}")
    db.init_db()

    glued = "关于举办2026年中国研究生创新实践系列大赛的函 有关研究生培养单位：为深入贯彻全国教育大会精神，现启动2026年系列大赛。"
    url = "https://cpipc.acge.org.cn/pw/notice/detail/101"

    with db.session() as s:
        raw = RawNotice(
            url_hash=compute_url_hash(url),
            source_id="cpipc",
            title=glued,
            url=url,
            content_text="完整详情正文：各培养单位请于10月前组织参赛。",
            status="processed_l3",
        )
        s.add(raw)
        s.flush()
        grp = EventGroup(
            canonical_title=glued[:120],
            priority="P1",
            category="学科竞赛",
            summary="测试摘要",
        )
        s.add(grp)
        s.flush()
        cur = CuratedNotice(
            raw_notice_id=raw.id,
            event_group_id=grp.id,
            is_important=True,
            priority="P1",
            category="学科竞赛",
            title=glued[:120],
            summary="测试摘要",
        )
        s.add(cur)

    first = clean_glued_titles_in_db(db)
    assert first == {"raw_updated": 1, "curated_updated": 1, "groups_updated": 1}

    second = clean_glued_titles_in_db(db)
    assert second == {"raw_updated": 0, "curated_updated": 0, "groups_updated": 0}

    with db.session() as s:
        raw_after = s.query(RawNotice).first()
        cur_after = s.query(CuratedNotice).first()
        grp_after = s.query(EventGroup).first()
        assert raw_after is not None and raw_after.title == "关于举办2026年中国研究生创新实践系列大赛的函"
        assert "有关研究生培养单位" in (raw_after.summary_snippet or "")
        assert "完整详情正文" in (raw_after.content_text or "")
        assert cur_after is not None and cur_after.title == raw_after.title
        assert grp_after is not None and grp_after.canonical_title == raw_after.title


def test_major_boost_only_strengthens_matching_major(tmp_path: Path) -> None:
    cfg = load_config()
    scorer = L2RuleScorer(cfg.keywords)

    bim_notice = FetchedNotice(
        source_id="szu_ce",
        title="关于开展2026年智能建造与BIM数字化创新竞赛报名的通知",
        url="https://ce.szu.edu.cn/info/1055/bim1.htm",
        summary_snippet="面向全院征集BIM/CIM与智慧城市方向作品。",
    )
    general_notice = FetchedNotice(
        source_id="szu_board",
        title="关于评选2026年深圳大学正中关爱助学金的通知",
        url="https://www1.szu.edu.cn/board/view.asp?id=999001",
        summary_snippet="面向全校家庭经济困难本科生及研究生开放申请。",
    )

    # 1. 专业匹配：智能建造通知在 smart_build 下显著加分 (+16)
    base_bim = scorer.score(bim_notice, major="all")
    boosted_bim = scorer.score(bim_notice, major="smart_build")
    assert boosted_bim.score == pytest.approx(base_bim.score + MAJOR_L2_BONUS)
    assert any("专业加权:智能建造" in h for h in boosted_bim.hits)

    # 2. 严格契约：通用助学金通知在 smart_build 下分数完全不变（绝不降权）
    base_gen = scorer.score(general_notice, major="all")
    same_gen = scorer.score(general_notice, major="smart_build")
    assert same_gen.score == base_gen.score
    assert same_gen.passed == base_gen.passed

    # 3. 覆盖五大专业词库 + 学院全称防误触发校验
    assert evaluate_major_relevance(title="全国大学生结构设计竞赛与岩土工程学术研讨", major="civil").matched
    assert evaluate_major_relevance(title="深圳地铁与轨道交通智慧交通科技大赛通知", major="traffic").matched
    assert evaluate_major_relevance(title="2026年中国研究生工程管理案例大赛（MEM）通知", major="eng_mgmt").matched
    assert evaluate_major_relevance(title="滨海土木与水利与海洋工程深圳水务专场招聘会", major="hydraulic").matched
    # “土木与交通工程学院”作为发文单位名称不应误触发“交通工程”专业加权
    assert not evaluate_major_relevance(
        title="土木与交通工程学院2026届优秀本科毕业生名单公示",
        content="深圳大学土木与交通工程学院现公示获奖名单。",
        major="traffic",
    ).matched

    # 4. 偏好持久化与旧 JSON 兼容
    prefs_file = tmp_path / "preferences.json"
    prefs_file.write_text(json.dumps({"grade": "ug3", "only_suitable": True}), encoding="utf-8")
    loaded_legacy = load_preferences(prefs_file)
    assert loaded_legacy.grade == "ug3"
    assert loaded_legacy.major == "all"
    assert loaded_legacy.only_suitable is True

    save_preferences(prefs_file, UserPreferences(grade="pg2", major="traffic", only_suitable=False))
    loaded_new = load_preferences(prefs_file)
    assert loaded_new.grade == "pg2"
    assert loaded_new.major == "traffic"

    # 5. L3 提示词注入 {{major_context}}
    prompt = cfg.load_prompt("l3_extract", major_context=build_major_prompt_context("smart_build"))
    assert "{{major_context}}" not in prompt
    assert "智能建造" in prompt
    assert "绝对不要因此剔除或降权" in prompt


def test_api_events_content_text_and_major_boost_direct(tmp_path: Path) -> None:
    cfg = load_config()
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'api.db').as_posix()}")
    db.init_db()
    prefs_file = tmp_path / "preferences.json"
    now = utcnow()

    with db.session() as s:
        r1 = RawNotice(
            url_hash=compute_url_hash("https://ce.szu.edu.cn/info/1055/smart1.htm"),
            source_id="szu_ce",
            channel="学科竞赛",
            department="土木与交通工程学院",
            title="2026年全国高校智能建造BIM数字化建模邀请赛通知",
            url="https://ce.szu.edu.cn/info/1055/smart1.htm",
            published_at="2026-11-24",
            content_text="完整原文：请参赛队伍提交BIM三维模型与施工进度模拟方案，截止日期为下月底。",
            status="processed_l3",
        )
        r2 = RawNotice(
            url_hash=compute_url_hash("https://ce.szu.edu.cn/info/1055/gen2.htm"),
            source_id="szu_ce",
            channel="通知公告",
            department="土木与交通工程学院",
            title="关于2026年秋季研究生学业奖学金评审工作的通知",
            url="https://ce.szu.edu.cn/info/1055/gen2.htm",
            published_at="2026-11-24",
            content_text="完整原文：请各年级研究生按时在系统提交奖学金申请材料。",
            status="processed_l3",
        )
        s.add_all([r1, r2])
        s.flush()

        c1 = CuratedNotice(
            raw_notice_id=r1.id,
            is_important=True,
            priority="P2",
            category="学科竞赛",
            title=r1.title,
            summary="智能建造BIM邀请赛报名通知。",
            target_audience="土木与交通工程学院学生",
            evidence_quote="请参赛队伍提交BIM三维模型与施工进度模拟方案。",
            earliest_deadline=None,
            created_at=now - timedelta(hours=2),
        )
        c2 = CuratedNotice(
            raw_notice_id=r2.id,
            is_important=True,
            priority="P1",
            category="奖助评优",
            title=r2.title,
            summary="秋季学业奖学金评审通知。",
            target_audience="土木与交通工程学院研究生",
            evidence_quote="请各年级研究生按时在系统提交奖学金申请材料。",
            earliest_deadline=None,
            created_at=now - timedelta(hours=1),
        )
        s.add_all([c1, c2])

    app = create_app(config=cfg, db=db, preferences_path=prefs_file, ics_path=tmp_path / "d.ics")
    get_events = _find_route_endpoint(app, "/api/events", "GET")
    get_stats = _find_route_endpoint(app, "/api/stats", "GET")
    put_prefs = _find_route_endpoint(app, "/api/preferences", "PUT")

    # 非法专业码返回 400
    with pytest.raises(HTTPException) as exc_info:
        put_prefs(PreferencesUpdateRequest(grade="all", major="invalid_major", only_suitable=False))
    assert exc_info.value.status_code == 400

    # 默认 all：r1 为 P2，r2 为 P1，共 2 条
    res_all = get_events(
        priority=None,
        category=None,
        source_id=None,
        q=None,
        unread_only=False,
        starred_only=False,
        include_read=True,
        include_dismissed=False,
        grade="all",
        major="all",
        only_suitable=False,
        sort="deadline",
    )
    assert res_all["total"] == 2
    by_title_all = {item["canonical_title"]: item for item in res_all["items"]}
    assert by_title_all["2026年全国高校智能建造BIM数字化建模邀请赛通知"]["effective_priority"] == "P2"
    assert by_title_all["关于2026年秋季研究生学业奖学金评审工作的通知"]["effective_priority"] == "P1"
    # sources[] 必须携带完整原文 content_text
    assert "BIM三维模型" in by_title_all["2026年全国高校智能建造BIM数字化建模邀请赛通知"]["sources"][0]["content_text"]
    assert by_title_all["2026年全国高校智能建造BIM数字化建模邀请赛通知"]["has_full_text"] is True

    # 切换专业为 smart_build：BIM 通知由 P2 升至 P1 且带强相关徽章并前置；通用奖学金通知保持 P1 且不被隐藏
    saved = put_prefs(PreferencesUpdateRequest(grade="all", major="smart_build", only_suitable=False))
    assert saved["major"] == "smart_build"
    assert len(saved["available_majors"]) == len(VALID_MAJORS)

    res_smart = get_events(
        priority=None,
        category=None,
        source_id=None,
        q=None,
        unread_only=False,
        starred_only=False,
        include_read=True,
        include_dismissed=False,
        grade="all",
        major="smart_build",
        only_suitable=False,
        sort="deadline",
    )
    assert res_smart["total"] == 2  # 绝不删减通知总数
    assert res_smart["major"] == "smart_build"
    # 智能建造通知获得加权并排到同级 P1 第一位
    first_item = res_smart["items"][0]
    assert first_item["canonical_title"] == "2026年全国高校智能建造BIM数字化建模邀请赛通知"
    assert first_item["effective_priority"] == "P1"
    assert first_item["major_matched"] is True
    assert first_item["major_upgraded"] is True
    assert first_item["major_badge_tag"] == "🎯 智能建造强相关"
    assert first_item["major_boost_score"] > 0

    second_item = res_smart["items"][1]
    assert second_item["canonical_title"] == "关于2026年秋季研究生学业奖学金评审工作的通知"
    assert second_item["effective_priority"] == "P1"  # 通用通知优先级完全不变
    assert second_item["major_matched"] is False

    stats = get_stats()
    assert stats["major_matched_count"] == 1
    assert stats["priority_counts"]["P1"] == 2


def test_cyber_frontend_has_major_selector_and_collapsible_drawer() -> None:
    root = Path(__file__).resolve().parent.parent
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    css = (root / "web" / "styles.css").read_text(encoding="utf-8")

    # 保留赛博遥测风格核心标识且无外链 CDN
    assert "ACTIVE_FILTER // NOISECUT" in html
    assert "cyberBgCanvas" in html
    assert "headerMatrixCanvas" in html
    assert "https://cdn." not in html
    assert "unpkg.com" not in html

    # 专业设置下拉框及全部 6 个专业选项
    assert 'id="majorSelect"' in html
    for code in VALID_MAJORS:
        assert f'value="{code}"' in html

    # 默认折叠原文抽屉交互标识
    assert "▸ 展开通知原文" in js
    assert "▾ 收起通知原文" in js
    assert "original-content-drawer hidden" in js
    assert ".original-content-drawer" in css
    assert ".pill-major-match" in css
