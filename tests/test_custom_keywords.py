"""自定义重点关注词：L1豁免/L2加权/L3注入、高度匹配判定、独立强提醒推送及网页开屏弹窗 API 离线单测。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.api.main import KeywordAlertAckRequest, PreferencesUpdateRequest, create_app
from app.collectors.base import FetchedNotice
from app.config_loader import load_config
from app.db.models import CuratedNotice, RawNotice
from app.db.session import DatabaseManager, compute_url_hash
from app.notifier.dispatcher import NotificationDispatcher
from app.notifier.email_smtp import build_email_content
from app.notifier.wecom_bot import PushItem, WeComBotNotifier
from app.pipeline.grade_profile import (
    CUSTOM_KEYWORD_L1_EXEMPT_BONUS,
    CUSTOM_KEYWORD_L2_BODY_BONUS,
    CUSTOM_KEYWORD_L2_TITLE_BONUS,
    UserPreferences,
    build_custom_keywords_prompt_context,
    evaluate_custom_keywords,
    load_preferences,
    save_preferences,
)
from app.pipeline.l1_meta_filter import L1MetaFilter
from app.pipeline.l2_rule_scorer import L2RuleScorer


def _find_route_endpoint(app, path: str, method: str = "GET"):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def test_evaluate_custom_keywords_high_match_and_combos() -> None:
    # 1. 标题直接命中 -> 高度匹配
    e1 = evaluate_custom_keywords(
        "“华为杯”第二十三届中国研究生数学建模竞赛通知",
        custom_keywords=["华为杯", "正中关爱"],
    )
    assert e1.is_match is True
    assert e1.is_high_match is True
    assert e1.matched_keywords == ["华为杯"]
    assert e1.title_hits == ["华为杯"]

    # 2. 空格组合词：需同时包含所有子词
    e_partial = evaluate_custom_keywords(
        "深铁集团校园宣讲预告",
        text_body="深铁集团将于本周五在致工楼举办宣讲。",
        custom_keywords=["深铁 实习"],
    )
    assert e_partial.is_match is False

    e_combo_once = evaluate_custom_keywords(
        "轨道交通企业招募通知",
        text_body="深铁集团2026暑期实习开放网申。",
        custom_keywords=["深铁 实习"],
    )
    assert e_combo_once.is_match is True
    assert e_combo_once.is_high_match is False

    # 3. 正文中出现 >= 2 次 -> 高度匹配
    e_body_twice = evaluate_custom_keywords(
        "2026年暑期项目招募",
        text_body="本项目由中建科工联合培养，入选者将前往中建科工总部参与研发。",
        custom_keywords=["中建科工"],
    )
    assert e_body_twice.is_match is True
    assert e_body_twice.is_high_match is True

    # 4. 正文中命中 >= 2 个不同自定义词 -> 高度匹配，且哈希随命中词集合变化
    e_multi = evaluate_custom_keywords(
        "2026年春季土木学院综合通知",
        text_body="本次同步开放正中关爱资助及直博资格说明。",
        custom_keywords=["正中关爱", "直博"],
    )
    assert e_multi.is_high_match is True
    assert set(e_multi.matched_keywords) == {"正中关爱", "直博"}
    assert e_multi.alert_hash != e1.alert_hash


def test_l1_exemption_l2_weighting_and_l3_prompt_injection(tmp_path: Path) -> None:
    cfg = load_config()
    l1 = L1MetaFilter(cfg.keywords)
    l2 = L2RuleScorer(cfg.keywords)

    # 后勤保障部原本会被 L1 硬拦截，但标题命中自定义关注词时必须豁免并 +15
    blocked_notice = FetchedNotice(
        source_id="szu_board",
        department="后勤保障部",
        title="后勤保障部关于华为杯竞赛场地停水检修专项保障通知",
        url="https://www1.szu.edu.cn/board/view.asp?id=777001",
    )
    assert l1.evaluate(blocked_notice).passed is False
    exempt_res = l1.evaluate(blocked_notice, custom_keywords=["华为杯"])
    assert exempt_res.passed is True
    assert exempt_res.score_bonus == pytest.approx(CUSTOM_KEYWORD_L1_EXEMPT_BONUS)
    assert any("自定义关注词豁免:华为杯" in r for r in exempt_res.matched_rules)

    # L2 加权：标题命中 +30，正文命中 +20
    sample = FetchedNotice(
        source_id="szu_ce",
        title="关于举办华为杯专项说明会的通知",
        url="https://ce.szu.edu.cn/info/1055/kw2.htm",
        summary_snippet="同时介绍中建三局实习机会。",
    )
    base_l2 = l2.score(sample)
    boosted_l2 = l2.score(sample, custom_keywords=["华为杯", "中建三局"])
    assert boosted_l2.score == pytest.approx(
        base_l2.score + CUSTOM_KEYWORD_L2_TITLE_BONUS + CUSTOM_KEYWORD_L2_BODY_BONUS
    )
    assert any("+30 自定义关注词:华为杯" in h for h in boosted_l2.hits)
    assert any("+20 自定义关注词:中建三局" in h for h in boosted_l2.hits)

    # L3 Prompt 注入
    prompt = cfg.load_prompt(
        "l3_extract",
        custom_keywords_context=build_custom_keywords_prompt_context(["华为杯", "正中关爱"]),
    )
    assert "{{custom_keywords_context}}" not in prompt
    assert "华为杯" in prompt and "正中关爱" in prompt

    # 持久化与旧 JSON 向后兼容
    prefs_file = tmp_path / "prefs.json"
    prefs_file.write_text(json.dumps({"grade": "pg1", "major": "civil"}), encoding="utf-8")
    assert load_preferences(prefs_file).custom_keywords == []
    save_preferences(
        prefs_file,
        UserPreferences(grade="pg1", major="civil", custom_keywords=[" 华为杯 ", "华为杯", "", "直博"]),
    )
    assert load_preferences(prefs_file).custom_keywords == ["华为杯", "直博"]


def test_dedicated_keyword_push_separate_from_normal_digest(tmp_path: Path) -> None:
    cfg = load_config()
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'kw_push.db').as_posix()}")
    db.init_db()
    prefs_file = tmp_path / "prefs.json"
    save_preferences(prefs_file, UserPreferences(grade="all", major="all", custom_keywords=["华为杯"]))

    now = datetime(2026, 11, 24, 15, 0, 0)
    fresh = now - timedelta(days=2)

    with db.session() as s:
        r_kw = RawNotice(
            url_hash=compute_url_hash("https://cpipc.acge.org.cn/detail/hw1"),
            source_id="cpipc",
            title="“华为杯”第二十三届中国研究生数学建模竞赛报名启动",
            url="https://cpipc.acge.org.cn/detail/hw1",
            published_at=fresh.strftime("%Y-%m-%d"),
            published_dt=fresh,
            fetched_at=now,
            status="processed_l3",
        )
        r_norm = RawNotice(
            url_hash=compute_url_hash("https://www1.szu.edu.cn/board/view.asp?id=99001"),
            source_id="szu_board",
            title="关于2026年国家奖学金评审工作的紧急通知",
            url="https://www1.szu.edu.cn/board/view.asp?id=99001",
            published_at=fresh.strftime("%Y-%m-%d"),
            published_dt=fresh,
            fetched_at=now,
            status="processed_l3",
        )
        s.add_all([r_kw, r_norm])
        s.flush()
        c_kw = CuratedNotice(
            raw_notice_id=r_kw.id,
            is_important=True,
            priority="P1",  # 即便原为 P1，命中自定义关注词也会独立强推！
            category="学科竞赛",
            title=r_kw.title,
            summary="华为杯数模竞赛正式开启报名。",
            push_status="pending",
        )
        c_norm = CuratedNotice(
            raw_notice_id=r_norm.id,
            is_important=True,
            priority="P0",
            category="奖助评优",
            title=r_norm.title,
            summary="国家奖学金开始申请。",
            push_status="pending",
        )
        s.add_all([c_kw, c_norm])

    sent_payloads: list[dict[str, Any]] = []
    wecom = WeComBotNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=kw-dedicated",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: (
                    sent_payloads.append(json.loads(req.content.decode("utf-8"))),
                    httpx.Response(200, json={"errcode": 0, "errmsg": "ok"}),
                )[1]
            )
        ),
    )

    dispatcher = NotificationDispatcher(
        config=cfg, db=db, wecom=wecom, min_priority="P0", preferences_path=prefs_file
    )
    s1 = dispatcher.dispatch(ics_path=tmp_path / "k.ics", now_override=now)

    # 必须分 2 次独立发送：第 1 封为自定义关注词专属强提醒，第 2 封为普通 P0 汇总，互不重复！
    assert len(sent_payloads) == 2
    assert s1.keyword_pushed_count == 1
    assert s1.pushed_count == 1
    first_md = sent_payloads[0]["markdown"]["content"]
    second_md = sent_payloads[1]["markdown"]["content"]
    assert "🚨【重点关注词命中：华为杯】" in first_md
    assert "国家奖学金" not in first_md
    assert "国家奖学金" in second_md
    assert "华为杯" not in second_md

    # 校验邮件主题同样保留专属强提醒前缀
    subj, _, _ = build_email_content(
        [
            PushItem(
                curated_id=1,
                priority="P0",
                category="重点关注词:华为杯",
                title="🚨【重点关注词命中：华为杯】数学建模竞赛报名启动",
                summary="摘要",
                url="https://example.com",
            )
        ]
    )
    assert subj.startswith("🚨【重点关注词命中：华为杯】")

    # 第二次 dispatch 严格幂等：0 重复推送
    s2 = dispatcher.dispatch(ics_path=tmp_path / "k.ics", now_override=now + timedelta(hours=1))
    assert len(sent_payloads) == 2
    assert s2.keyword_pushed_count == 0
    assert s2.pushed_count == 0


def test_keyword_alerts_api_ack_idempotency_and_retrigger(tmp_path: Path) -> None:
    cfg = load_config()
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'kw_api.db').as_posix()}")
    db.init_db()
    prefs_file = tmp_path / "prefs.json"
    now = datetime(2026, 11, 24, 15, 0, 0)

    with db.session() as s:
        r1 = RawNotice(
            url_hash=compute_url_hash("https://ce.szu.edu.cn/info/1055/hw_api.htm"),
            source_id="szu_ce",
            title="关于组织2026年“华为杯”研究生创新大赛及直博生推荐的通知",
            url="https://ce.szu.edu.cn/info/1055/hw_api.htm",
            published_at="2026-11-24",
            content_text="完整正文：欢迎参加华为杯竞赛并了解直博推免政策。",
            status="processed_l3",
        )
        r2 = RawNotice(
            url_hash=compute_url_hash("https://ce.szu.edu.cn/info/1055/other_api.htm"),
            source_id="szu_ce",
            title="2026年秋季学期常规讲座预告",
            url="https://ce.szu.edu.cn/info/1055/other_api.htm",
            published_at="2026-11-24",
            content_text="普通讲座正文。",
            status="processed_l3",
        )
        s.add_all([r1, r2])
        s.flush()
        s.add_all(
            [
                CuratedNotice(
                    raw_notice_id=r1.id,
                    is_important=True,
                    priority="P2",
                    category="学科竞赛",
                    title=r1.title,
                    summary="华为杯及直博推荐通知。",
                    created_at=now - timedelta(hours=2),
                ),
                CuratedNotice(
                    raw_notice_id=r2.id,
                    is_important=True,
                    priority="P1",
                    category="其他重要",
                    title=r2.title,
                    summary="普通讲座。",
                    created_at=now - timedelta(hours=1),
                ),
            ]
        )

    app = create_app(config=cfg, db=db, preferences_path=prefs_file, ics_path=tmp_path / "a.ics")
    put_prefs = _find_route_endpoint(app, "/api/preferences", "PUT")
    get_events = _find_route_endpoint(app, "/api/events", "GET")
    get_alerts = _find_route_endpoint(app, "/api/keyword-alerts", "GET")
    ack_alerts = _find_route_endpoint(app, "/api/keyword-alerts/ack", "POST")

    # 1. 设置自定义关键词 ["华为杯"]
    saved = put_prefs(PreferencesUpdateRequest(custom_keywords=["华为杯"]))
    assert saved["custom_keywords"] == ["华为杯"]

    # /api/events 自动将高匹配通知提权至 P0 并置顶
    evs = get_events(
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
        keyword_only=False,
        sort="deadline",
    )
    assert evs["items"][0]["is_keyword_high_match"] is True
    assert evs["items"][0]["effective_priority"] == "P0"
    assert evs["items"][0]["matched_keywords"] == ["华为杯"]

    # 2. 开屏弹窗查询命中 1 条
    a1 = get_alerts()
    assert a1["total"] == 1
    assert a1["items"][0]["matched_keywords"] == ["华为杯"]

    # 3. 确认弹窗后不再重复弹出
    ack_res = ack_alerts(KeywordAlertAckRequest(ack_all=True))
    assert ack_res["ok"] is True and ack_res["acked_count"] == 1
    assert get_alerts()["total"] == 0

    # 4. 用户后续新增“直博”也命中同一通知 -> alert_hash 变化，重新弹出提醒！
    put_prefs(PreferencesUpdateRequest(custom_keywords=["华为杯", "直博"]))
    a2 = get_alerts()
    assert a2["total"] == 1
    assert set(a2["items"][0]["matched_keywords"]) == {"华为杯", "直博"}


def test_sqlite_migration_and_cyber_watchlist_ui(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_kw.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE event_groups (id INTEGER PRIMARY KEY, canonical_title TEXT)")
    conn.execute("CREATE TABLE curated_notices (id INTEGER PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()

    mgr = DatabaseManager(f"sqlite:///{db_file.as_posix()}")
    mgr.init_db()
    conn = sqlite3.connect(str(db_file))
    cols = {row[1] for row in conn.execute("PRAGMA table_info(curated_notices)").fetchall()}
    conn.close()
    assert "keyword_push_sent_at" in cols
    assert "web_alert_acked_hash" in cols

    root = Path(__file__).resolve().parent.parent
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    css = (root / "web" / "styles.css").read_text(encoding="utf-8")
    assert "[05]" in html and 'id="view-keywords"' in html
    assert 'id="keywordAlertModal"' in html and "WATCHLIST ALERT" in html
    assert "✓ 已知悉，不再重复弹出" in html
    assert 'id="keywordAgeSelect"' in html
    assert "?v=c" in html
    assert "/api/keyword-alerts" in js
    assert "频控冷却中" in js
    assert "连接超时" in js
    assert ".pill-keyword-match" in css
    assert "ACTIVE_FILTER // NOISECUT" in html


def test_keyword_time_window_excludes_2024_and_expired_notices(tmp_path: Path) -> None:
    cfg = load_config()
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'kw_window.db').as_posix()}")
    db.init_db()
    prefs_file = tmp_path / "prefs.json"

    now = datetime.now()
    fresh_pub = (now - timedelta(days=5)).strftime("%Y-%m-%d")
    fresh_dl = now + timedelta(days=10)
    expired_dl = now - timedelta(days=2)

    with db.session() as s:
        # 1. 2024-09-24 久远历史“华为杯”旧闻（无未来截止）-> 必须被 30 天时效门禁排除！
        r_old_2024 = RawNotice(
            url_hash=compute_url_hash("https://cpipc.acge.org.cn/detail/hw_2024"),
            source_id="cpipc",
            title="“华为杯”第六届中国研究生人工智能创新大赛决赛通知",
            url="https://cpipc.acge.org.cn/detail/hw_2024",
            published_at="2024-09-24",
            published_dt=datetime(2024, 9, 24),
            content_text="2024年9月举办的第六届华为杯历史通知。",
            status="processed_l3",
        )
        # 2. 近 5 天发布但明确已截止（2 天前截止）的“华为杯”通知 -> 必须排除！
        r_expired = RawNotice(
            url_hash=compute_url_hash("https://cpipc.acge.org.cn/detail/hw_exp"),
            source_id="cpipc",
            title="“华为杯”数学建模竞赛补交材料通知",
            url="https://cpipc.acge.org.cn/detail/hw_exp",
            published_at=fresh_pub,
            published_dt=now - timedelta(days=5),
            content_text="华为杯补交材料已于两日前截止。",
            status="processed_l3",
        )
        # 3. 近 5 天发布且未截止的“华为杯”新通知 -> 正常命中、提权 P0 并触发开屏弹窗！
        r_fresh = RawNotice(
            url_hash=compute_url_hash("https://cpipc.acge.org.cn/detail/hw_fresh"),
            source_id="cpipc",
            title="“华为杯”第二十三届中国研究生数学建模竞赛报名通知",
            url="https://cpipc.acge.org.cn/detail/hw_fresh",
            published_at=fresh_pub,
            published_dt=now - timedelta(days=5),
            content_text="请于10日内完成华为杯竞赛网报。",
            status="processed_l3",
        )
        s.add_all([r_old_2024, r_expired, r_fresh])
        s.flush()
        s.add_all(
            [
                CuratedNotice(
                    raw_notice_id=r_old_2024.id,
                    is_important=True,
                    priority="P1",
                    category="学科竞赛",
                    title=r_old_2024.title,
                    summary="2024年历史赛事。",
                    earliest_deadline=None,
                ),
                CuratedNotice(
                    raw_notice_id=r_expired.id,
                    is_important=True,
                    priority="P1",
                    category="学科竞赛",
                    title=r_expired.title,
                    summary="已截止的补交通知。",
                    earliest_deadline=expired_dl,
                ),
                CuratedNotice(
                    raw_notice_id=r_fresh.id,
                    is_important=True,
                    priority="P2",
                    category="学科竞赛",
                    title=r_fresh.title,
                    summary="当季正在报名的华为杯竞赛。",
                    earliest_deadline=fresh_dl,
                ),
            ]
        )

    app = create_app(config=cfg, db=db, preferences_path=prefs_file, ics_path=tmp_path / "w.ics")
    put_prefs = _find_route_endpoint(app, "/api/preferences", "PUT")
    get_events = _find_route_endpoint(app, "/api/events", "GET")
    get_alerts = _find_route_endpoint(app, "/api/keyword-alerts", "GET")

    saved = put_prefs(PreferencesUpdateRequest(custom_keywords=["华为杯"], keyword_max_age_days=30))
    assert saved["keyword_max_age_days"] == 30

    # [05] keyword_only=True 列表仅应包含当季未截止的新“华为杯”通知
    kw_only = get_events(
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
        keyword_only=True,
        sort="deadline",
    )
    assert kw_only["total"] == 1
    assert kw_only["items"][0]["canonical_title"] == r_fresh.title
    assert kw_only["items"][0]["effective_priority"] == "P0"

    # 全量列表里 2024 旧闻和已过期项 matched_keywords 均为空且不被提权至 P0，且排在当季新通知之后
    all_evs = get_events(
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
        keyword_only=False,
        sort="deadline",
    )
    by_t = {x["canonical_title"]: x for x in all_evs["items"]}
    assert by_t[r_old_2024.title]["matched_keywords"] == []
    assert by_t[r_old_2024.title]["is_keyword_match"] is False
    assert by_t[r_old_2024.title]["effective_priority"] == "P1"
    assert by_t[r_expired.title]["matched_keywords"] == []
    assert by_t[r_expired.title]["is_keyword_match"] is False
    assert all_evs["items"][0]["canonical_title"] == r_fresh.title

    # 开屏弹窗也只弹出 1 条未截止新通知
    alerts = get_alerts()
    assert alerts["total"] == 1
    assert alerts["items"][0]["title"] == r_fresh.title

