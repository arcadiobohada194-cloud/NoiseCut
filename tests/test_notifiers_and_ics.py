"""阶段二单元测试：企微/PushPlus/Server酱报文与幂等防重推、RFC 5545 ICS 生成及全链路编排。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.collectors.base import BaseCollector, FetchedNotice, ListPageResult, SourceAuthExpiredError
from app.config_loader import AppConfig, LLMConfig
from app.db.models import CuratedNotice, RawNotice
from app.db.session import DatabaseManager, compute_url_hash, parse_datetime_soft
from app.notifier.dispatcher import NotificationDispatcher
from app.notifier.email_smtp import EmailSmtpNotifier, build_email_content
from app.notifier.ics_feed import CalendarEventItem, export_ics_file, generate_ics_content
from app.notifier.wechat_push import PushPlusNotifier, ServerChanNotifier
from app.notifier.wecom_bot import PushItem, WeComBotNotifier
from app.pipeline.llm_client import LLMClient
from app.pipeline.sync_service import SyncService


def test_wecom_pushplus_serverchan_payloads() -> None:
    captured: list[tuple[str, dict[str, Any]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        captured.append((str(req.url), body))
        if "qyapi.weixin.qq.com" in str(req.url):
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})
        if "pushplus.plus" in str(req.url):
            return httpx.Response(200, json={"code": 200, "msg": "请求成功"})
        if "sctapi.ftqq.com" in str(req.url):
            return httpx.Response(200, json={"code": 0, "message": "ok"})
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    item = PushItem(
        curated_id=1,
        priority="P0",
        category="奖助评优",
        title="2026年正中关爱助学金评选通知",
        summary="面向土木学院学生，资助5000元/人。",
        url="https://mp.weixin.qq.com/s/zz2026",
        source_label="公众号",
        earliest_deadline="2026-04-15 17:00",
        evidence_quote="请于2026年4月15日17:00前提交申请表。",
    )

    wecom = WeComBotNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo",
        http_client=mock_http,
    )
    r_wecom = wecom.send_digest([item], auth_alerts=["[公众号] 登录态失效，请重新扫码"])
    assert r_wecom.success is True

    pushplus = PushPlusNotifier("pp-token-demo", http_client=mock_http)
    r_pp = pushplus.send_digest([item])
    assert r_pp.success is True

    sct = ServerChanNotifier("SCT12345demo", http_client=mock_http)
    r_sct = sct.send_digest([item])
    assert r_sct.success is True

    assert len(captured) == 3
    # 校验企微 Markdown 卡片内容
    wecom_md = captured[0][1]["markdown"]["content"]
    assert captured[0][1]["msgtype"] == "markdown"
    assert "[P0 紧急必看]" in wecom_md
    assert "2026-04-15 17:00" in wecom_md
    assert "原文证据：请于2026年4月15日17:00前提交申请表。" in wecom_md
    assert "授权续期提醒" in wecom_md
    assert "https://mp.weixin.qq.com/s/zz2026" in wecom_md

    # 校验 PushPlus 与 Server酱报文
    assert captured[1][1]["token"] == "pp-token-demo"
    assert captured[1][1]["template"] == "markdown"
    assert "SCT12345demo.send" in captured[2][0]
    assert "正中关爱助学金" in captured[2][1]["desp"]


def test_rfc5545_ics_generation_and_folding() -> None:
    events = [
        CalendarEventItem(
            uid="notice-1-0@szu-notice-platform",
            summary="[P0][奖助评优] 2026年正中关爱助学金评选通知 - 学院材料提交截止",
            dtstart=datetime(2026, 4, 15, 17, 0),
            dtend=datetime(2026, 4, 15, 17, 30),
            description="资助标准：5000元/人；面向土木与交通工程学院全日制本科生、研究生\n原文证据：4月15日17:00前交表",
            url="https://mp.weixin.qq.com/s/zz2026",
            category="奖助评优",
            priority="P0",
        )
    ]
    ics = generate_ics_content(events, dtstamp=datetime(2026, 3, 18, 8, 0, 0))

    assert "\r\n" in ics
    assert ics.startswith("BEGIN:VCALENDAR\r\n")
    assert "VERSION:2.0\r\n" in ics
    assert "BEGIN:VTIMEZONE\r\n" in ics
    assert "TZID:Asia/Shanghai\r\n" in ics
    assert "DTSTART;TZID=Asia/Shanghai:20260415T170000\r\n" in ics
    assert "BEGIN:VALARM\r\n" in ics
    assert "TRIGGER:-P1D\r\n" in ics
    assert "URL:https://mp.weixin.qq.com/s/zz2026\r\n" in ics
    assert ics.endswith("END:VCALENDAR\r\n")

    # 校验每一行均遵守 RFC 5545 75 字节折行规范
    for raw_line in ics.split("\r\n"):
        assert len(raw_line.encode("utf-8")) <= 75


def test_dispatcher_idempotency_priority_filter_and_ics_export(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    with temp_db.session() as db:
        for idx, (prio, title, dl) in enumerate(
            [
                ("P0", "正中关爱助学金评选通知", "2026-04-15 17:00"),
                ("P1", "海外高校访学项目申报通知", "2026-04-20 23:59"),
                ("P2", "某长期学术讲座预告", "2026-05-01 14:00"),
            ],
            start=1,
        ):
            url = f"https://ce.szu.edu.cn/info/1025/{idx}.htm"
            raw = RawNotice(
                url_hash=compute_url_hash(url),
                source_id="szu_ce",
                title=title,
                url=url,
                status="processed_l3",
            )
            db.add(raw)
            db.flush()
            db.add(
                CuratedNotice(
                    raw_notice_id=raw.id,
                    is_important=True,
                    priority=prio,
                    category="奖助评优",
                    title=title,
                    summary=f"{title}摘要",
                    deadlines_json=json.dumps([{"label": "截止时间", "datetime": dl}], ensure_ascii=False),
                    earliest_deadline=parse_datetime_soft(dl),
                    evidence_quote=f"{title}原文证据句",
                    push_status="pending",
                )
            )

    push_calls = 0

    def wecom_handler(req: httpx.Request) -> httpx.Response:
        nonlocal push_calls
        push_calls += 1
        return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    wecom = WeComBotNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=idempotent",
        http_client=httpx.Client(transport=httpx.MockTransport(wecom_handler)),
    )
    ics_out = tmp_path / "deadlines.ics"
    dispatcher = NotificationDispatcher(
        config=app_config,
        db=temp_db,
        wecom=wecom,
        min_priority="P1",
        preferences_path=tmp_path / "prefs.json",
    )

    # 第一次推送：P0 & P1 推送，P2 跳过
    s1 = dispatcher.dispatch(ics_path=ics_out)
    assert push_calls == 1
    assert s1.pending_eligible == 2
    assert s1.pushed_count == 2
    assert s1.skipped_below_priority == 1
    assert s1.ics_event_count == 3
    assert ics_out.exists()
    assert "正中关爱助学金评选通知" in ics_out.read_text(encoding="utf-8")

    # 第二次调度：幂等，0 重复推送！
    s2 = dispatcher.dispatch(ics_path=ics_out)
    assert push_calls == 1
    assert s2.pending_eligible == 0
    assert s2.pushed_count == 0


class _StaticCollector(BaseCollector):
    def __init__(self, source_id: str, notices: list[FetchedNotice], auth_expired: bool = False) -> None:
        self.source_id = source_id
        super().__init__({"name": source_id, "max_pages": 1})
        self._notices = notices
        self._auth_expired = auth_expired

    def fetch_list_page(self, page: int, channel_cfg: dict[str, Any], next_url: str | None = None) -> ListPageResult:
        if self._auth_expired:
            raise SourceAuthExpiredError("微信登录态失效，请重新扫码")
        return ListPageResult(items=self._notices if page == 1 else [], has_next=False)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        return notice


def test_full_pipeline_end_to_end_stage2(
    app_config: AppConfig, temp_db: DatabaseManager, tmp_path: Path
) -> None:
    today_dt = datetime.now()
    pub_day_1 = (today_dt - timedelta(days=2)).strftime("%Y-%m-%d")
    pub_day_2 = (today_dt - timedelta(days=1)).strftime("%Y-%m-%d")
    dl_day_1 = (today_dt + timedelta(days=10)).strftime("%Y年%m月%d日17:00")
    dl_day_1_norm = (today_dt + timedelta(days=10)).strftime("%Y-%m-%d 17:00")
    dl_day_2 = (today_dt + timedelta(days=20)).strftime("%Y年%m月%d日23:59")

    ce_col = _StaticCollector(
        "szu_ce",
        [
            FetchedNotice(
                source_id="szu_ce",
                department="土木与交通工程学院",
                title="土木与交通工程学院2026年全国大学生结构设计竞赛校内选拔赛报名指南",
                url="https://ce.szu.edu.cn/info/1025/8801.htm",
                published_at=pub_day_1,
                content_text=f"请各参赛队于{dl_day_1}前提交结构设计竞赛报名表至致工楼。",
            )
        ],
    )
    board_col = _StaticCollector(
        "szu_board",
        [
            FetchedNotice(
                source_id="szu_board",
                department="教务部",
                title="关于转发2026年全国大学生结构设计竞赛报名通知",
                url="https://www1.szu.edu.cn/board/view.asp?id=8802",
                published_at=pub_day_2,
                content_text=f"全国总决赛网报截止{dl_day_2}，请按学院要求先参加校内选拔。",
            )
        ],
    )
    wechat_col = _StaticCollector("wechat_rss", [], auth_expired=True)

    pushed_payloads: list[dict[str, Any]] = []
    wecom = WeComBotNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=e2e",
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: (
                    pushed_payloads.append(json.loads(req.content.decode("utf-8"))),
                    httpx.Response(200, json={"errcode": 0, "errmsg": "ok"}),
                )[1]
            )
        ),
    )

    prefs_file = tmp_path / "e2e_prefs.json"
    service = SyncService(
        config=app_config,
        db=temp_db,
        collectors={"szu_ce": ce_col, "szu_board": board_col, "wechat_rss": wechat_col},
        llm_client=LLMClient(LLMConfig(provider="deepseek", api_key="")),  # 测试无 Key 开箱即用回退
        dispatcher=NotificationDispatcher(
            config=app_config, db=temp_db, wecom=wecom, preferences_path=prefs_file
        ),
    )

    ics_file = tmp_path / "e2e_deadlines.ics"
    report = service.run_full_pipeline(
        source_ids=["szu_ce", "szu_board", "wechat_rss"],
        ics_path=ics_file,
    )

    assert report.l3_result.mode == "rule-fallback"
    assert report.l3_result.curated_count == 2
    assert report.cluster_result.created_groups == 1
    assert report.cluster_result.merged_into_existing == 1
    assert report.dispatch_summary.pending_eligible == 1  # 同 EventGroup 去重合并为 1 条卡片
    assert report.dispatch_summary.deduped_groups == 1
    assert report.dispatch_summary.pushed_count == 2
    assert report.dispatch_summary.auth_alerts_count == 1
    assert report.dispatch_summary.ics_event_count == 2
    assert ics_file.exists()
    assert len(pushed_payloads) == 1
    md_text = pushed_payloads[0]["markdown"]["content"]
    assert "结构设计竞赛" in md_text
    assert dl_day_1_norm in md_text
    assert "授权续期提醒" in md_text


def test_email_smtp_qq_ssl_and_starttls_and_html_mime() -> None:
    sent_records: list[dict[str, Any]] = []

    class _FakeSmtpServer:
        def __init__(self, host: str, port: int, timeout: float = 15.0) -> None:
            self.host = host
            self.port = port
            self.starttls_called = False
            self.logged_in: tuple[str, str] | None = None

        def __enter__(self) -> "_FakeSmtpServer":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def ehlo(self) -> None:
            return None

        def starttls(self) -> None:
            self.starttls_called = True

        def login(self, user: str, password: str) -> None:
            self.logged_in = (user, password)

        def sendmail(self, from_addr: str, to_addrs: list[str], raw_msg: str) -> None:
            sent_records.append(
                {
                    "host": self.host,
                    "port": self.port,
                    "starttls": self.starttls_called,
                    "login": self.logged_in,
                    "from": from_addr,
                    "to": to_addrs,
                    "raw": raw_msg,
                }
            )

    item = PushItem(
        curated_id=10,
        priority="P0",
        category="奖助评优",
        title="基金会 | 2026年正中关爱助学金评选通知",
        summary="面向土木学院学生，资助5000元/人。",
        url="https://mp.weixin.qq.com/s/zz2026",
        source_label="公众号",
        earliest_deadline="2026-04-15 17:00",
        evidence_quote="请于2026年4月15日17:00前提交申请表。",
    )

    subject, plain, html_body = build_email_content([item], auth_alerts=["[公众号] 登录失效"])
    assert "NoiseCut 重要通知速递" in subject
    assert "正中关爱助学金" in plain
    assert "P0 紧急必看" in html_body
    assert "2026-04-15 17:00" in html_body
    assert "授权续期提醒" in html_body

    # 1. QQ 邮箱 465 SSL（不调用 starttls，默认收件人等于发件人）
    qq_notifier = EmailSmtpNotifier(
        host="smtp.qq.com",
        port=465,
        user="123456@qq.com",
        password="fake-auth-code",
        smtp_factory=_FakeSmtpServer,
    )
    assert qq_notifier.is_configured is True
    res_ssl = qq_notifier.send_digest([item])
    assert res_ssl.success is True
    assert sent_records[0]["host"] == "smtp.qq.com"
    assert sent_records[0]["port"] == 465
    assert sent_records[0]["starttls"] is False
    assert sent_records[0]["to"] == ["123456@qq.com"]
    assert "multipart/alternative" in sent_records[0]["raw"]

    # 2. 587 STARTTLS 端口校验
    tls_notifier = EmailSmtpNotifier(
        host="smtp.example.com",
        port=587,
        user="sender@example.com",
        password="pwd",
        to_addr="recv@example.com",
        smtp_factory=_FakeSmtpServer,
    )
    res_tls = tls_notifier.send_digest([item])
    assert res_tls.success is True
    assert sent_records[1]["starttls"] is True
    assert sent_records[1]["to"] == ["recv@example.com"]

    # 3. 未配置时安全跳过
    unconfigured = EmailSmtpNotifier(user="", password="")
    assert unconfigured.is_configured is False
    assert unconfigured.send_digest([item]).skipped is True

