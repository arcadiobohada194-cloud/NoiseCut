"""综合测试：起止日期抽取、7 个年级紧急性重算与过滤、星标个人日历与 SQLite 无损补列迁移。"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config_loader import AppConfig
from app.db.session import DatabaseManager
from app.pipeline.grade_profile import evaluate_for_grade
from app.pipeline.l3_llm_extractor import extract_start_and_end_heuristic, infer_category_heuristic
from scripts.seed_demo import seed_demo_data


def test_extract_start_and_end_ranges_and_recruitment_category() -> None:
    ref = datetime(2026, 11, 20, 10, 0)

    # 1. 同日精确时间段（招聘会 14:00-17:30）
    s1, dt1, dls1 = extract_start_and_end_heuristic(
        "定于2026年11月28日14:00-17:30在粤海校区元平体育馆举办秋季大型双选招聘会。",
        ref_dt=ref,
    )
    assert s1 == "2026-11-28 14:00"
    assert dt1 == datetime(2026, 11, 28, 14, 0)
    assert dls1[0]["datetime"] == "2026-11-28 17:30"
    assert infer_category_heuristic("秋季大型双选招聘会") == "招聘就业"

    # 2. 跨日区间（11月25日至12月5日）
    s2, dt2, dls2 = extract_start_and_end_heuristic(
        "奖学金开放申报时间为11月25日至12月5日，请按时提交材料。",
        ref_dt=ref,
    )
    assert s2 == "2026-11-25 09:00"
    assert dt2 == datetime(2026, 11, 25, 9, 0)
    assert dls2[0]["datetime"] == "2026-12-05 23:59"

    # 3. 即日起至某日
    s3, dt3, dls3 = extract_start_and_end_heuristic(
        "即日起至12月10日17:00接受报名材料。",
        ref_dt=ref,
    )
    assert s3 == "2026-11-20 09:00"
    assert dt3 == datetime(2026, 11, 20, 9, 0)
    assert dls3[0]["datetime"] == "2026-12-10 17:00"


def test_all_seven_grades_priority_recomputation_and_suitability() -> None:
    # 关键样本定义
    job_fair = dict(
        base_priority="P1",
        category="招聘就业",
        title="深圳大学土木建工秋季大型双选招聘会通知",
        summary="65家单位现场直招应届毕业生",
        target_audience="本科生、研究生",
        source_ids={"szu_board"},
    )
    tuimian = dict(
        base_priority="P1",
        category="教务科研",
        title="关于做好本科生推荐免试攻读研究生（推免）资格认定工作的通知",
        summary="本科生推免申请",
        target_audience="全日制本科生",
        source_ids={"szu_board"},
    )
    pg_thesis = dict(
        base_priority="P1",
        category="教务科研",
        title="关于硕士学位论文盲审送审及毕业答辩工作安排的通知",
        summary="拟毕业硕士盲审送审",
        target_audience="硕士研究生",
        source_ids={"szu_board"},
    )
    cpipc_comp = dict(
        base_priority="P1",
        category="学科竞赛",
        title="第十二届中国研究生智慧城市技术与创意设计大赛参赛通知",
        summary="研创网研究生竞赛",
        target_audience="研究生（含已保研大四生）",
        source_ids={"cpipc"},
    )
    pg_proposal = dict(
        base_priority="P1",
        category="教务科研",
        title="关于开展硕士研究生开题报告及中期考核工作的通知",
        summary="硕士开题与中期考核",
        target_audience="硕士研究生",
        source_ids={"szu_ce"},
    )

    # 大一 ug1：招聘会降为 P2，研创网与硕士盲审标为不适用
    assert evaluate_for_grade(**job_fair, grade="ug1").effective_priority == "P2"
    assert evaluate_for_grade(**pg_thesis, grade="ug1").suitable is False
    assert evaluate_for_grade(**cpipc_comp, grade="ug1").suitable is False

    # 大二 ug2：学科竞赛提为 P0，硕士盲审不适用
    ug2_comp = evaluate_for_grade(
        base_priority="P1",
        category="学科竞赛",
        title="全国大学生结构设计竞赛校内选拔赛通知",
        target_audience="本科生",
        grade="ug2",
    )
    assert ug2_comp.effective_priority == "P0"
    assert evaluate_for_grade(**pg_thesis, grade="ug2").suitable is False

    # 大三 ug3：推免提至 P0 极紧急，硕士盲审不适用
    ug3_tm = evaluate_for_grade(**tuimian, grade="ug3")
    assert ug3_tm.effective_priority == "P0"
    assert "保研" in ug3_tm.reason_tag

    # 大四 ug4：招聘会提至 P0 极紧急，研创网对保研生兼容（suitable=True）
    ug4_job = evaluate_for_grade(**job_fair, grade="ug4")
    assert ug4_job.effective_priority == "P0"
    assert "求职" in ug4_job.reason_tag
    assert evaluate_for_grade(**cpipc_comp, grade="ug4").suitable is True
    assert evaluate_for_grade(**pg_thesis, grade="ug4").suitable is False

    # 研一 pg1：研创网提至 P0，本科推免标不适用（本科生专属）
    assert evaluate_for_grade(**cpipc_comp, grade="pg1").effective_priority == "P0"
    pg1_tm = evaluate_for_grade(**tuimian, grade="pg1")
    assert pg1_tm.suitable is False
    assert "本科生专属" in pg1_tm.reason_tag

    # 研二 pg2：开题/中期提至 P0，本科推免不适用
    assert evaluate_for_grade(**pg_proposal, grade="pg2").effective_priority == "P0"
    assert evaluate_for_grade(**tuimian, grade="pg2").suitable is False

    # 研三 pg3：招聘会 & 硕士盲审答辩均提至 P0 死线，本科推免不适用
    assert evaluate_for_grade(**job_fair, grade="pg3").effective_priority == "P0"
    assert evaluate_for_grade(**pg_thesis, grade="pg3").effective_priority == "P0"
    assert evaluate_for_grade(**tuimian, grade="pg3").suitable is False


def test_sqlite_nondestructive_column_auto_migration(tmp_path: Path) -> None:
    """模拟旧版数据库（缺少 start_at / custom_* / user_note 列），验证 init_db 自动无损补列。"""
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE event_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_title VARCHAR(512) NOT NULL,
            category VARCHAR(64) NOT NULL,
            priority VARCHAR(8) NOT NULL,
            earliest_deadline DATETIME,
            deadlines_json TEXT NOT NULL,
            summary TEXT,
            status VARCHAR(32) NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE curated_notices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_notice_id INTEGER NOT NULL UNIQUE,
            event_group_id INTEGER,
            is_important BOOLEAN NOT NULL,
            priority VARCHAR(8) NOT NULL,
            category VARCHAR(64) NOT NULL,
            title VARCHAR(512) NOT NULL,
            summary TEXT NOT NULL,
            target_audience VARCHAR(256),
            deadlines_json TEXT NOT NULL,
            earliest_deadline DATETIME,
            evidence_quote TEXT,
            llm_model VARCHAR(64),
            llm_raw_json TEXT,
            push_status VARCHAR(32) NOT NULL,
            pushed_at DATETIME,
            is_read BOOLEAN NOT NULL,
            is_starred BOOLEAN NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        """
    )
    conn.close()

    dm = DatabaseManager(f"sqlite:///{legacy_db.as_posix()}")
    dm.init_db()

    conn2 = sqlite3.connect(legacy_db)
    eg_cols = {row[1] for row in conn2.execute("PRAGMA table_info(event_groups)").fetchall()}
    cn_cols = {row[1] for row in conn2.execute("PRAGMA table_info(curated_notices)").fetchall()}
    conn2.close()

    assert {"start_at", "start_at_text"}.issubset(eg_cols)
    assert {
        "start_at",
        "start_at_text",
        "custom_start_at",
        "custom_deadline_at",
        "user_note",
        "is_dismissed",
    }.issubset(cn_cols)


def test_preferences_api_starred_calendar_and_custom_dates(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    ics_file = tmp_path / "cal.ics"
    prefs_file = tmp_path / "preferences.json"
    seed_demo_data(temp_db, app_config, ics_path=ics_file)

    app = create_app(
        config=app_config,
        db=temp_db,
        ics_path=ics_file,
        preferences_path=prefs_file,
    )
    client = TestClient(app)

    # 1. 切换年级为研三 + 开启仅看本年级适用
    put_res = client.put("/api/preferences", json={"grade": "pg3", "only_suitable": True})
    assert put_res.status_code == 200
    assert put_res.json()["grade"] == "pg3"
    assert client.get("/api/preferences").json()["only_suitable"] is True

    # 2. 研三视角下：本科推免自动被过滤，招聘会与硕士盲审均升为 P0
    events_pg3 = client.get("/api/events").json()["items"]
    titles_pg3 = [e["canonical_title"] for e in events_pg3]
    assert not any("推免" in t for t in titles_pg3)
    fair = next(e for e in events_pg3 if "双选招聘会" in e["canonical_title"])
    assert fair["effective_priority"] == "P0"
    assert "求职" in fair["grade_reason_tag"]
    assert fair["start_at"] is not None

    # 3. 星标个人日程微调起止日期与备忘 + 个人星标 ICS 导出校验
    starred_list = client.get("/api/events?starred_only=true").json()["items"]
    assert len(starred_list) == 3

    target_id = fair["primary_curated_id"]
    patch_res = client.patch(
        f"/api/notices/{target_id}",
        json={
            "apply_to_group": True,
            "custom_start_at": "2026-12-01 14:00",
            "custom_deadline_at": "2026-12-01 17:30",
            "user_note": "携带成绩单与简历",
        },
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["custom_start_at"] == "2026-12-01 14:00"
    assert patch_res.json()["user_note"] == "携带成绩单与简历"

    ics_starred = client.get("/api/calendar.ics?starred_only=true")
    assert ics_starred.status_code == 200
    assert "my_starred_calendar.ics" in ics_starred.headers["content-disposition"]
    assert "DTSTART;TZID=Asia/Shanghai:20261201T140000" in ics_starred.text
    assert "DTEND;TZID=Asia/Shanghai:20261201T173000" in ics_starred.text
    assert "携带成绩单与简历" in ics_starred.text


def test_dismiss_soft_hide_restore_and_demo_clear_endpoints(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    """验证「不感兴趣」软隐藏（不物理删除）、勾选重新显示、恢复感兴趣及 /api/demo/clear。"""
    from sqlalchemy import func, select

    from app.api.main import NoticePatchRequest
    from app.db.models import CuratedNotice

    ics_file = tmp_path / "dismiss.ics"
    prefs_file = tmp_path / "prefs.json"
    seed_demo_data(temp_db, app_config, ics_path=ics_file)

    app = create_app(
        config=app_config,
        db=temp_db,
        ics_path=ics_file,
        preferences_path=prefs_file,
    )
    routes = {
        r.path + ":" + ",".join(sorted(r.methods)): r.endpoint
        for r in app.routes
        if hasattr(r, "methods")
    }

    get_stats = routes["/api/stats:GET"]
    get_events = routes["/api/events:GET"]
    patch_notice = routes["/api/notices/{curated_id}:PATCH"]
    clear_demo = routes["/api/demo/clear:POST"]

    # 1. 初始状态含模拟数据且 0 条不感兴趣
    s0 = get_stats()
    assert s0["has_demo_data"] is True
    assert s0["demo_count"] > 0
    assert s0["dismissed_events"] == 0

    def _query_events(include_dismissed: bool = False) -> list[dict]:
        return get_events(
            priority=None,
            category=None,
            source_id=None,
            q=None,
            unread_only=False,
            starred_only=False,
            include_read=True,
            include_dismissed=include_dismissed,
            grade=None,
            only_suitable=None,
            sort="deadline",
        )["items"]

    ev_before = _query_events(include_dismissed=False)
    total_before = len(ev_before)
    target = ev_before[0]
    target_id = target["primary_curated_id"]

    with temp_db.session() as db:
        db_count_before = int(db.scalar(select(func.count(CuratedNotice.id))) or 0)

    # 2. 点击「不感兴趣」-> 软隐藏，数据库记录不删除，默认列表消失，勾选后重新出现
    patch_res = patch_notice(
        target_id, NoticePatchRequest(is_dismissed=True, apply_to_group=True)
    )
    assert patch_res["is_dismissed"] is True

    with temp_db.session() as db:
        db_count_after = int(db.scalar(select(func.count(CuratedNotice.id))) or 0)
    assert db_count_after == db_count_before  # 绝不物理删除

    s1 = get_stats()
    assert s1["dismissed_events"] == 1
    assert s1["important_events"] == total_before - 1

    ev_hidden = _query_events(include_dismissed=False)
    assert len(ev_hidden) == total_before - 1
    assert all(e["primary_curated_id"] != target_id for e in ev_hidden)

    ev_shown = _query_events(include_dismissed=True)
    assert len(ev_shown) == total_before
    reappeared = next(e for e in ev_shown if e["primary_curated_id"] == target_id)
    assert reappeared["is_dismissed"] is True

    # 3. 点击「恢复感兴趣」-> 回到默认列表
    restore_res = patch_notice(
        target_id, NoticePatchRequest(is_dismissed=False, apply_to_group=True)
    )
    assert restore_res["is_dismissed"] is False
    assert get_stats()["dismissed_events"] == 0
    assert len(_query_events(include_dismissed=False)) == total_before

    # 4. 一键清空模拟数据 /api/demo/clear
    clr = clear_demo()
    assert clr["ok"] is True
    assert clr["deleted_curated"] > 0
    s_cleared = get_stats()
    assert s_cleared["has_demo_data"] is False
    assert s_cleared["demo_count"] == 0
    assert s_cleared["important_events"] == 0

