"""四重严选自动推送门禁（7天锁 + 年级/专业 P0 严选 + EventGroup 去重 + 星标 48h 预警幂等）离线单测。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.config_loader import load_config
from app.db.models import CuratedNotice, EventGroup, RawNotice
from app.db.session import DatabaseManager, compute_url_hash
from app.notifier.dispatcher import NotificationDispatcher
from app.notifier.wecom_bot import WeComBotNotifier
from app.pipeline.grade_profile import UserPreferences, save_preferences


def _make_mock_wecom(captured: list[dict[str, Any]]) -> WeComBotNotifier:
    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    return WeComBotNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=gatekeeper",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_four_gate_push_gatekeeper_and_starred_48h_alert(tmp_path: Path) -> None:
    cfg = load_config()
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'gate.db').as_posix()}")
    db.init_db()
    prefs_file = tmp_path / "prefs.json"
    # 用户为 大二 + 智能建造专业
    save_preferences(prefs_file, UserPreferences(grade="ug2", major="smart_build", only_suitable=False))

    now = datetime(2026, 11, 24, 12, 0, 0)
    fresh_dt = now - timedelta(days=2)
    old_dt = now - timedelta(days=20)

    with db.session() as s:
        grp_dup = EventGroup(
            canonical_title="2026年全国高校智能建造BIM创新大赛报名通知",
            priority="P1",
            category="学科竞赛",
            summary="智能建造BIM大赛校内选拔报名开启。",
            earliest_deadline=now + timedelta(days=10),
        )
        s.add(grp_dup)
        s.flush()

        def _add_notice(
            key: str,
            *,
            source_id: str = "szu_ce",
            title: str,
            pub_dt: datetime,
            priority: str,
            category: str = "其他重要",
            summary: str = "测试摘要",
            content: str = "",
            group_id: int | None = None,
            push_status: str = "pending",
            is_starred: bool = False,
            is_read: bool = False,
            is_dismissed: bool = False,
            earliest_dl: datetime | None = None,
            custom_dl: datetime | None = None,
        ) -> int:
            url = f"https://ce.szu.edu.cn/info/1055/{key}.htm"
            raw = RawNotice(
                url_hash=compute_url_hash(url),
                source_id=source_id,
                title=title,
                url=url,
                published_at=pub_dt.strftime("%Y-%m-%d"),
                published_dt=pub_dt,
                content_text=content,
                fetched_at=now,
                status="processed_l3",
            )
            s.add(raw)
            s.flush()
            cur = CuratedNotice(
                raw_notice_id=raw.id,
                event_group_id=group_id,
                is_important=True,
                priority=priority,
                category=category,
                title=title,
                summary=summary,
                earliest_deadline=earliest_dl,
                custom_deadline_at=custom_dl,
                push_status=push_status,
                is_starred=is_starred,
                is_read=is_read,
                is_dismissed=is_dismissed,
            )
            s.add(cur)
            s.flush()
            return cur.id

        # 1. 超过 7 天的 P0 旧通知 -> 应标记 skipped_old
        id_old = _add_notice(
            "old1",
            title="20天前的正中关爱助学金评选通知",
            pub_dt=old_dt,
            priority="P0",
            category="奖助评优",
        )
        # 2. 最近 7 天但不适合大二（研究生专属）-> 应标记 skipped_unsuitable
        id_pg_only = _add_notice(
            "pg1",
            source_id="cpipc",
            title="第十二届中国研究生智慧城市技术与创意设计大赛通知",
            pub_dt=fresh_dt,
            priority="P0",
            category="学科竞赛",
        )
        # 3. 最近 7 天但已被用户设为不感兴趣 -> 应标记 skipped_unsuitable
        id_dismissed = _add_notice(
            "dis1",
            title="2026年正中关爱助学金申请通知",
            pub_dt=fresh_dt,
            priority="P0",
            category="奖助评优",
            is_dismissed=True,
        )
        # 4. 最近 7 天普通 P1（无专业提权且未达 P0）-> 应标记 skipped_low_prio
        id_low = _add_notice(
            "low1",
            title="关于2026年秋季学期实验室安全规范学习预告",
            pub_dt=fresh_dt,
            priority="P1",
            category="其他重要",
        )
        # 5 & 6. 同属 grp_dup 的两条智能建造 BIM 竞赛（原 P1 -> 大二竞赛+智能建造强相关升 P0，且同组去重合并为 1 条卡片）
        id_bim_1 = _add_notice(
            "bim1",
            title="2026年全国高校智能建造BIM创新大赛报名通知",
            pub_dt=fresh_dt,
            priority="P1",
            category="学科竞赛",
            group_id=grp_dup.id,
        )
        id_bim_2 = _add_notice(
            "bim2",
            source_id="szu_board",
            title="转发：2026年全国高校智能建造BIM创新大赛报名通知",
            pub_dt=fresh_dt,
            priority="P1",
            category="学科竞赛",
            group_id=grp_dup.id,
        )
        # 7. ★ 已星标且 24h 后截止（已推送过普通通知，首次触发 48h 预警！）
        id_star_24h = _add_notice(
            "star24",
            title="2026年正中关爱助学金材料终审提交",
            pub_dt=old_dt,
            priority="P0",
            category="奖助评优",
            push_status="pushed",
            is_starred=True,
            custom_dl=now + timedelta(hours=24),
        )
        # 8. ★ 已星标但 72h 后截止（超出 48h 窗口，不应触发预警）
        id_star_72h = _add_notice(
            "star72",
            title="海外交换生项目申请截止",
            pub_dt=old_dt,
            priority="P1",
            category="国际交流",
            push_status="pushed",
            is_starred=True,
            earliest_dl=now + timedelta(hours=72),
        )

    captured: list[dict[str, Any]] = []
    dispatcher = NotificationDispatcher(
        config=cfg,
        db=db,
        wecom=_make_mock_wecom(captured),
        min_priority="P0",
        freshness_days=7,
        preferences_path=prefs_file,
    )

    s1 = dispatcher.dispatch(ics_path=tmp_path / "g.ics", now_override=now)
    assert len(captured) == 1  # 全部预警 + 新通知合并为 1 封卡片发送！
    assert s1.skipped_old == 1
    assert s1.skipped_unsuitable == 2
    assert s1.skipped_below_priority == 1
    assert s1.pending_eligible == 1  # 同 EventGroup 2 条合并为 1 条卡片
    assert s1.deduped_groups == 1
    assert s1.pushed_count == 2  # grp_dup 内 2 条均标记为 pushed
    assert s1.starred_reminded_count == 1  # 仅 24h 星标项触发 48h 预警

    md = captured[0]["markdown"]["content"]
    assert "⏰【星标截止预警】距离截止不足 48 小时" in md
    assert "正中关爱助学金材料终审提交" in md
    assert "智能建造BIM创新大赛" in md
    assert "海外交换生项目申请截止" not in md
    assert "20天前的正中关爱" not in md
    # 星标预警应位于卡片顶部高亮区（出现在新通知之前）
    assert md.index("星标截止预警") < md.index("智能建造BIM创新大赛")

    with db.session() as s:
        statuses = {
            c.id: (c.push_status, c.deadline_reminded_at)
            for c in s.scalars(select(CuratedNotice)).all()
        }
        assert statuses[id_old][0] == "skipped_old"
        assert statuses[id_pg_only][0] == "skipped_unsuitable"
        assert statuses[id_dismissed][0] == "skipped_unsuitable"
        assert statuses[id_low][0] == "skipped_low_prio"
        assert statuses[id_bim_1][0] == "pushed"
        assert statuses[id_bim_2][0] == "pushed"
        assert statuses[id_star_24h][1] is not None
        assert statuses[id_star_72h][1] is None

    # 第二次 dispatch 幂等验证：不重复推送、不重复发 48h 预警
    s2 = dispatcher.dispatch(ics_path=tmp_path / "g.ics", now_override=now + timedelta(hours=1))
    assert len(captured) == 1
    assert s2.pushed_count == 0
    assert s2.starred_reminded_count == 0


def test_sqlite_auto_migration_adds_deadline_reminded_at(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_gate.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE event_groups (id INTEGER PRIMARY KEY, canonical_title TEXT)")
    conn.execute("CREATE TABLE curated_notices (id INTEGER PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()

    mgr = DatabaseManager(f"sqlite:///{db_file.as_posix()}")
    mgr.init_db()

    conn = sqlite3.connect(str(db_file))
    cols = {row[1] for row in conn.execute("PRAGMA table_info(curated_notices)").fetchall()}
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()

    assert "deadline_reminded_at" in cols
    assert "is_dismissed" in cols
    assert str(journal_mode).lower() == "wal"
