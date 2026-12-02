"""阶段三集成测试：FastAPI 全接口、前端零 CDN 托管、互斥同步锁、回收站捞回与演示数据幂等性。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.collectors.base import BaseCollector, FetchedNotice, ListPageResult
from app.config_loader import AppConfig, LLMConfig, SMTPConfig
from app.db.session import DatabaseManager
from app.notifier.dispatcher import NotificationDispatcher
from app.notifier.email_smtp import EmailSmtpNotifier
from app.notifier.wechat_push import PushPlusNotifier
from app.pipeline.llm_client import LLMClient
from app.pipeline.sync_service import SyncService
from scripts.seed_demo import clear_demo_data, seed_demo_data


class _MockApiCollector(BaseCollector):
    def __init__(self, source_id: str, notices: list[FetchedNotice]) -> None:
        self.source_id = source_id
        super().__init__({"name": source_id, "max_pages": 1})
        self._notices = notices

    def fetch_list_page(
        self, page: int, channel_cfg: dict[str, Any], next_url: str | None = None
    ) -> ListPageResult:
        return ListPageResult(items=self._notices if page == 1 else [], has_next=False)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        return notice


def test_index_and_static_assets_offline_zero_cdn(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    app = create_app(config=app_config, db=temp_db, ics_path=tmp_path / "idx.ics")
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert "NoiseCut" in html
    # 确认零外部 CDN 字体/脚本强依赖
    assert not re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE)
    assert not re.search(r'<link[^>]+href=["\']https?://', html, re.IGNORECASE)

    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_demo_seed_idempotency_stats_events_and_patch(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    ics_file = tmp_path / "demo.ics"
    prefs_file = tmp_path / "prefs.json"
    first = seed_demo_data(temp_db, app_config, ics_path=ics_file)
    assert first["inserted_curated"] == 11
    assert first["inserted_recycle"] == 6
    assert first["merged_groups"] == 2  # 三源智慧城市大赛合并（1新建+2归并）
    assert ics_file.exists()

    # 幂等复跑：不应重复插入
    second = seed_demo_data(temp_db, app_config, ics_path=ics_file)
    assert second["inserted_curated"] == 0
    assert second["inserted_recycle"] == 0

    app = create_app(
        config=app_config, db=temp_db, ics_path=ics_file, preferences_path=prefs_file
    )
    client = TestClient(app)

    # 1. /api/stats
    stats = client.get("/api/stats").json()
    assert stats["important_events"] == 9
    assert stats["important_notices"] == 11
    assert stats["starred_count"] == 3
    assert stats["filtered_total"] == 6
    assert stats["filtered_breakdown"] == {
        "filtered_l1": 2,
        "filtered_l2": 3,
        "filtered_l3": 1,
    }
    assert stats["upcoming_7d_count"] >= 3
    assert len(stats["sources"]) == 3
    assert {s["source_id"] for s in stats["sources"]} == {"szu_board", "szu_ce", "cpipc"}

    # 2. /api/events 默认按最早截止排序 + 跨源聚合详情
    ev_resp = client.get("/api/events?sort=deadline").json()
    assert ev_resp["total"] == 9
    items = ev_resp["items"]
    assert "正中关爱助学金" in items[0]["canonical_title"]
    assert items[0]["priority"] == "P0"

    smart_city = next(i for i in items if "智慧城市" in i["canonical_title"])
    assert smart_city["source_count"] == 3
    assert {s["source_id"] for s in smart_city["sources"]} == {"cpipc", "szu_board", "szu_ce"}
    assert len(smart_city["deadlines"]) == 3
    assert "[土木学院]" in smart_city["deadlines"][0]["label"]
    assert len(smart_city["attachments"]) == 3

    # 3. 筛选参数测试
    assert client.get("/api/events?category=奖助评优").json()["total"] == 1
    assert client.get("/api/events?category=招聘就业").json()["total"] == 3
    assert client.get("/api/events?source_id=cpipc").json()["total"] == 1
    assert client.get("/api/events?q=金种子").json()["total"] == 1
    assert client.get("/api/events?priority=P1").json()["total"] >= 3

    # 4. PATCH 标记已办结与星标（含聚合组联动）
    target_id = smart_city["primary_curated_id"]
    patch_res = client.patch(
        f"/api/notices/{target_id}",
        json={"is_read": True, "is_starred": True, "apply_to_group": True},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["updated_count"] == 3

    starred = client.get("/api/events?starred_only=true").json()
    assert starred["total"] == 3
    sc_starred = next(i for i in starred["items"] if "智慧城市" in i["canonical_title"])
    assert sc_starred["is_read"] is True

    unread = client.get("/api/events?unread_only=true").json()
    assert unread["total"] == 8

    # 5. /api/calendar.ics
    ics_resp = client.get("/api/calendar.ics")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert "BEGIN:VCALENDAR" in ics_resp.text
    assert "TRIGGER:-P1D" in ics_resp.text
    assert "正中关爱助学金" in ics_resp.text


def test_recycle_bin_filter_restore_and_clear(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    ics_file = tmp_path / "demo.ics"
    seed_demo_data(temp_db, app_config, ics_path=ics_file)

    app = create_app(config=app_config, db=temp_db, ics_path=ics_file)
    client = TestClient(app)

    rb_all = client.get("/api/recycle-bin").json()
    assert rb_all["total"] == 6

    rb_l2 = client.get("/api/recycle-bin?stage=filtered_l2").json()
    assert rb_l2["total"] == 3

    rb_hiking = client.get("/api/recycle-bin?q=徒步").json()
    assert rb_hiking["total"] == 1
    raw_id = rb_hiking["items"][0]["id"]
    assert any("-45 徒步" in h for h in rb_hiking["items"][0]["l2_hits"])

    # 一键误拦捞回
    restore_resp = client.post(f"/api/recycle-bin/{raw_id}/restore")
    assert restore_resp.status_code == 200
    restored = restore_resp.json()
    assert restored["restored"] is True
    assert restored["curated_id"] > 0

    # 捞回后回收站少 1 条，精选流多 1 条
    assert client.get("/api/recycle-bin").json()["total"] == 5
    assert client.get("/api/events?q=徒步").json()["total"] == 1

    # 清空演示数据验证
    clear_demo_data(temp_db, ics_path=ics_file)
    stats_after = client.get("/api/stats").json()
    assert stats_after["important_events"] == 0
    assert stats_after["filtered_total"] == 0


def test_api_sources_and_sync_mutex_guard(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    ce_col = _MockApiCollector(
        "szu_ce",
        [
            FetchedNotice(
                source_id="szu_ce",
                department="土木与交通工程学院",
                title="土木与交通工程学院2026年结构设计竞赛校内选拔赛报名指南",
                url="https://ce.szu.edu.cn/info/1025/sync_api_1.htm",
                published_at="2026-03-15",
                content_text="请于2026年4月10日17:00前提交报名表。",
            )
        ],
    )
    service = SyncService(
        config=app_config,
        db=temp_db,
        collectors={"szu_ce": ce_col},
        llm_client=LLMClient(LLMConfig(provider="deepseek", api_key="")),
    )
    app = create_app(config=app_config, db=temp_db, sync_service=service, ics_path=tmp_path / "sync.ics")
    client = TestClient(app)

    # 1. /api/sources
    src_resp = client.get("/api/sources")
    assert src_resp.status_code == 200
    assert len(src_resp.json()["items"]) == 3
    assert {s["source_id"] for s in src_resp.json()["items"]} == {"szu_board", "szu_ce", "cpipc"}

    # 2. 正常触发同步
    sync_resp = client.post(
        "/api/sync",
        json={"sources": ["szu_ce"], "no_push": True},
    )
    assert sync_resp.status_code == 200
    body = sync_resp.json()
    assert body["ok"] is True
    assert body["l3"]["curated_count"] == 1

    # 3. 进程内互斥锁防并发重复触发 -> 409
    assert app.state.sync_lock.acquire(blocking=False) is True
    try:
        conflict_resp = client.post("/api/sync", json={"sources": ["szu_ce"], "no_push": True})
        assert conflict_resp.status_code == 409
    finally:
        app.state.sync_lock.release()


def test_api_push_test_unconfigured_and_multi_channel(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    import httpx

    # 1. 未配置任何推送通道时返回友好的免企微配置指引
    clean_cfg = AppConfig(
        project_root=app_config.project_root,
        config_dir=app_config.config_dir,
        database_url=temp_db.database_url,
        llm=LLMConfig(provider="deepseek", api_key=""),
        profile=app_config.profile,
        sources=app_config.sources,
        keywords=app_config.keywords,
        wecom_webhook_url="",
        pushplus_token="",
        serverchan_sendkey="",
        smtp=SMTPConfig(),
    )
    app_unconf = create_app(config=clean_cfg, db=temp_db, ics_path=tmp_path / "u.ics")
    client_unconf = TestClient(app_unconf)
    r_unconf = client_unconf.post("/api/push/test")
    assert r_unconf.status_code == 200
    body_u = r_unconf.json()
    assert body_u["ok"] is False
    assert body_u["configured"] is False
    assert len(body_u["setup_guide"]) >= 2
    assert any("PushPlus" in g["name"] for g in body_u["setup_guide"])
    assert any("QQ邮箱" in g["name"] for g in body_u["setup_guide"])

    # 2. 已配置 PushPlus + QQ邮箱 SMTP 时向双通道发送测试卡片
    class _FakeSmtp:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_FakeSmtp":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def login(self, user: str, pwd: str) -> None:
            return None

        def sendmail(self, f: str, t: list[str], m: str) -> None:
            return None

    mock_pp_http = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"code": 200, "msg": "ok"})
        )
    )
    dispatcher = NotificationDispatcher(
        config=clean_cfg,
        db=temp_db,
        pushplus=PushPlusNotifier("pp-demo-token", http_client=mock_pp_http),
        email_smtp=EmailSmtpNotifier(
            host="smtp.qq.com",
            port=465,
            user="demo@qq.com",
            password="demo-auth-code",
            smtp_factory=_FakeSmtp,
        ),
    )
    service = SyncService(
        config=clean_cfg,
        db=temp_db,
        llm_client=LLMClient(LLMConfig(provider="deepseek", api_key="")),
        dispatcher=dispatcher,
    )
    app_conf = create_app(
        config=clean_cfg, db=temp_db, sync_service=service, ics_path=tmp_path / "c.ics"
    )
    client_conf = TestClient(app_conf)
    r_conf = client_conf.post("/api/push/test")
    assert r_conf.status_code == 200
    body_c = r_conf.json()
    assert body_c["ok"] is True
    assert body_c["configured"] is True
    ch_names = {c["channel"] for c in body_c["channels"] if c["success"]}
    assert ch_names == {"pushplus", "email_smtp"}

