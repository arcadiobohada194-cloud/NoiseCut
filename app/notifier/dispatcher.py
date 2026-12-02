"""统一消息推送调度器（四重严选推送门禁 + 星标 48h 临期预警 + 幂等防重推）。

四重严选规则：
1. 7 天新近性时效锁：仅推送最近 7 天内发布的新通知，过旧历史通知标记 `skipped_old` 不轰炸手机；
2. 年级 + 专业 + 不感兴趣精准严选：结合 `data/preferences.json` 的当前年级与专业重算有效优先级与适用度，
   默认仅推送 `effective_priority == "P0"`，不适合/已读/不感兴趣标为 `skipped_unsuitable`，未达标标为 `skipped_low_prio`；
3. 按 EventGroup 去重并合并为单封汇总卡片发送；
4. ★ 个人星标日历 48 小时死线倒计时预警：扫描所有未办结且距截止 `(0h, 48h]` 的星标事项，
   顶部高亮发出 `⏰【星标截止预警】` 并写入 `deadline_reminded_at` 确保每项仅提醒一次。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.config_loader import AppConfig
from app.db.models import (
    PRIORITY_RANK,
    SOURCE_PREFIX_MAP,
    CuratedNotice,
    EventGroup,
    RawNotice,
    utcnow,
)
from app.db.session import DatabaseManager, parse_datetime_soft
from app.notifier.email_smtp import EmailSmtpNotifier
from app.notifier.ics_feed import export_ics_file
from app.notifier.wechat_push import PushPlusNotifier, ServerChanNotifier
from app.notifier.wecom_bot import NotifyResult, PushItem, WeComBotNotifier

logger = logging.getLogger(__name__)

STALE_YEAR_RE = re.compile(r"\b(20[12]\d)\b")

PUSH_SETUP_GUIDE: list[dict[str, str]] = [
    {
        "name": "方案一：PushPlus 个人微信扫码直推（30秒搞定，免企微管理员权限）",
        "steps": "访问 https://www.pushplus.plus/ 微信扫码登录并关注公众号，复制 Token 填入根目录 .env 的 PUSHPLUS_TOKEN= 后重启看板即可。",
    },
    {
        "name": "方案二：QQ邮箱 + 微信自带「QQ邮箱提醒」（100% 腾讯官方永久免费）",
        "steps": "在网页版 QQ邮箱「设置 -> 账户 -> POP3/SMTP服务」开启并获取 16 位授权码，填入 .env 的 SMTP_USER=你的QQ号@qq.com 和 SMTP_PASSWORD=授权码；同时在手机微信搜索启用官方「QQ邮箱提醒」功能即可实时弹窗！",
    },
    {
        "name": "方案三：Server酱（SCT）或个人团队企业微信机器人",
        "steps": "若已有 Server酱 SendKey 或自建企业微信团队（非受限学校企微），可填入 SERVERCHAN_SENDKEY 或 WECOM_WEBHOOK_URL。",
    },
]


@dataclass
class DispatchSummary:
    """单次推送与日历导出统计摘要。"""

    pending_eligible: int = 0
    pushed_count: int = 0
    skipped_below_priority: int = 0
    skipped_old: int = 0
    skipped_unsuitable: int = 0
    deduped_groups: int = 0
    starred_reminded_count: int = 0
    keyword_pushed_count: int = 0
    auth_alerts_count: int = 0
    channel_results: list[NotifyResult] = field(default_factory=list)
    ics_event_count: int = 0
    ics_path: str | None = None
    push_skipped_reason: str | None = None


def _is_fresh_notice(raw: RawNotice, now: datetime, freshness_days: int = 7) -> bool:
    """规则一：判断通知是否属于最近 `freshness_days` 天内的新近通知。"""
    cutoff = now - timedelta(days=max(1, freshness_days))
    pub_dt = raw.published_dt or parse_datetime_soft(raw.published_at)
    if pub_dt is not None:
        return pub_dt.date() >= cutoff.date()

    # 无明确发布日期时：要求抓取时间在最近 N 天内，且标题不含明显陈旧历史年份
    if raw.fetched_at is not None and raw.fetched_at < cutoff:
        return False
    years = [int(y) for y in STALE_YEAR_RE.findall(raw.title or "")]
    if years and max(years) < now.year:
        return False
    return True


class NotificationDispatcher:
    """统一推送调度器：四重严选门禁 + 星标 48h 临期预警 + 幂等防重推。"""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        *,
        wecom: WeComBotNotifier | None = None,
        pushplus: PushPlusNotifier | None = None,
        serverchan: ServerChanNotifier | None = None,
        email_smtp: EmailSmtpNotifier | None = None,
        min_priority: str = "P0",
        freshness_days: int = 7,
        preferences_path: Path | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.pushplus = pushplus or PushPlusNotifier(config.pushplus_token)
        self.email_smtp = email_smtp or EmailSmtpNotifier(
            host=config.smtp.host,
            port=config.smtp.port,
            user=config.smtp.user,
            password=config.smtp.password,
            to_addr=config.smtp.to_addr,
        )
        self.wecom = wecom or WeComBotNotifier(config.wecom_webhook_url)
        self.serverchan = serverchan or ServerChanNotifier(config.serverchan_sendkey)
        self.min_priority = (
            min_priority.upper() if min_priority.upper() in PRIORITY_RANK else "P0"
        )
        self.freshness_days = max(1, int(freshness_days))
        self.preferences_path = preferences_path or (config.project_root / "data" / "preferences.json")

    def _active_channels(
        self,
    ) -> list[PushPlusNotifier | EmailSmtpNotifier | WeComBotNotifier | ServerChanNotifier]:
        channels: list[
            PushPlusNotifier | EmailSmtpNotifier | WeComBotNotifier | ServerChanNotifier
        ] = []
        for ch in (self.pushplus, self.email_smtp, self.wecom, self.serverchan):
            if ch.is_configured:
                channels.append(ch)
        return channels

    def send_test_push(self) -> dict[str, Any]:
        """向所有已激活的推送通道发送一条连通性测试卡片。"""
        active_channels = self._active_channels()
        if not active_channels:
            return {
                "ok": False,
                "configured": False,
                "channels": [],
                "message": "尚未配置任何推送通道（如学校企微受限，推荐 30 秒配置 PushPlus 或 QQ邮箱+微信提醒）",
                "setup_guide": PUSH_SETUP_GUIDE,
            }

        demo_deadline = (datetime.now() + timedelta(days=3)).replace(
            hour=17, minute=0, second=0, microsecond=0
        ).strftime("%Y-%m-%d %H:%M")

        test_item = PushItem(
            curated_id=0,
            priority="P0",
            category="奖助评优",
            title="【推送连通性测试】NoiseCut 降噪台消息通道已就绪",
            summary="恭喜！你的个人推送通道配置成功。今后开机自动增量抓取到重要竞赛、奖助学金或教务截止通知时，将第一时间推送至此。",
            url="http://127.0.0.1:8000",
            source_label="本地测试",
            earliest_deadline=demo_deadline,
            evidence_quote="这是一条由 NoiseCut 降噪台发出的测试通知卡片，看到此消息说明通道完全畅通。",
        )

        results: list[dict[str, Any]] = []
        any_success = False
        for channel in active_channels:
            res = channel.send_digest([test_item])
            if res.success:
                any_success = True
            results.append(
                {
                    "channel": res.channel,
                    "success": res.success,
                    "skipped": res.skipped,
                    "message": res.message,
                }
            )

        ok_names = [r["channel"] for r in results if r["success"]]
        fail_names = [r["channel"] for r in results if not r["success"]]
        if any_success and not fail_names:
            msg = f"测试推送成功！已送达通道：{', '.join(ok_names)}"
        elif any_success:
            msg = f"部分通道成功（成功：{', '.join(ok_names)}；失败：{', '.join(fail_names)}）"
        else:
            msg = f"所有已配置通道推送均失败，请检查密钥/授权码：{', '.join(fail_names)}"

        return {
            "ok": any_success,
            "configured": True,
            "channels": results,
            "message": msg,
            "setup_guide": [],
        }

    def dispatch(
        self,
        *,
        auth_alerts: list[str] | None = None,
        send_push: bool = True,
        export_ics: bool = True,
        ics_path: Path | str | None = None,
        now_override: datetime | None = None,
    ) -> DispatchSummary:
        """执行四重严选推送门禁、自定义关注词单独强提醒与星标 48h 临期预警，并刷新本地 `data/deadlines.ics`。"""
        from app.pipeline.grade_profile import (
            evaluate_custom_keywords,
            evaluate_for_grade,
            evaluate_major_relevance,
            is_notice_within_keyword_window,
            load_preferences,
            upgrade_priority_one_tier,
        )

        now = now_override or utcnow()
        summary = DispatchSummary(auth_alerts_count=len(auth_alerts or []))
        min_rank = PRIORITY_RANK.get(self.min_priority, 0)
        prefs = load_preferences(self.preferences_path)

        # 自定义重点关注词高匹配专属推送池（按 EventGroup 去重，独立于普通汇总单独发送）
        keyword_alert_groups: dict[str, tuple[PushItem, list[int]]] = {}
        keyword_handled_ids: set[int] = set()

        # 按 EventGroup 去重收集待推送的新通知
        grouped_candidates: dict[str, list[tuple[PushItem, int]]] = {}
        eligible_ids: list[int] = []

        # 星标 48h 临期预警项（按 EventGroup 去重）
        starred_alert_groups: dict[str, tuple[PushItem, list[int], datetime]] = {}

        with self.db.session() as db:
            groups_cache: dict[int, EventGroup] = {
                g.id: g for g in db.scalars(select(EventGroup)).all()
            }

            # ================================================================
            # 阶段 0：自定义关注词高度匹配单独强提醒（近 14 天、未读、未忽略、未发过关注词提醒）
            # ================================================================
            if prefs.custom_keywords:
                kw_rows = db.execute(
                    select(CuratedNotice, RawNotice)
                    .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                    .where(CuratedNotice.is_important.is_(True))
                    .where(CuratedNotice.is_read.is_(False))
                    .where(CuratedNotice.is_dismissed.is_(False))
                    .where(CuratedNotice.keyword_push_sent_at.is_(None))
                    .order_by(CuratedNotice.id.asc())
                ).all()

                for curated, raw in kw_rows:
                    grp = (
                        groups_cache.get(curated.event_group_id)
                        if curated.event_group_id is not None
                        else None
                    )
                    canonical_title = grp.canonical_title if grp is not None else curated.title
                    eff_summary = (grp.summary if grp and grp.summary else curated.summary) or ""
                    earliest_dt = (
                        curated.custom_deadline_at
                        or (grp.earliest_deadline if grp and grp.earliest_deadline else curated.earliest_deadline)
                    )
                    is_exp = bool(earliest_dt is not None and earliest_dt < now)
                    max_push_days = min(14, prefs.keyword_max_age_days)
                    if not is_notice_within_keyword_window(
                        is_expired=is_exp,
                        earliest_deadline=earliest_dt,
                        published_dt=raw.published_dt,
                        published_at=raw.published_at,
                        title=canonical_title,
                        now=now,
                        max_age_days=max_push_days,
                    ):
                        continue
                    if not _is_fresh_notice(raw, now, freshness_days=max_push_days):
                        continue
                    kw_eval = evaluate_custom_keywords(
                        canonical_title,
                        eff_summary,
                        raw.content_text or raw.summary_snippet or "",
                        custom_keywords=prefs.custom_keywords,
                    )
                    if not kw_eval.is_high_match:
                        continue

                    kw_label = "、".join(kw_eval.matched_keywords[:3])
                    earliest_str = earliest_dt.strftime("%Y-%m-%d %H:%M") if earliest_dt else None
                    kw_item = PushItem(
                        curated_id=curated.id,
                        priority="P0",
                        category=f"重点关注词:{kw_label}",
                        title=f"🚨【重点关注词命中：{kw_label}】{canonical_title}",
                        summary=f"🎯 命中你设置的重点监控词「{'、'.join(kw_eval.matched_keywords)}」｜{eff_summary}",
                        url=raw.url,
                        source_label=f"🎯重点监控 · {SOURCE_PREFIX_MAP.get(raw.source_id, raw.source_id)}",
                        earliest_deadline=earliest_str,
                        deadlines=grp.deadlines if grp and grp.deadlines else curated.deadlines,
                        evidence_quote=curated.evidence_quote or "",
                        event_group_id=curated.event_group_id,
                        group_source_count=1,
                    )
                    k_key = (
                        f"g:{curated.event_group_id}"
                        if curated.event_group_id is not None
                        else f"n:{curated.id}"
                    )
                    if k_key not in keyword_alert_groups:
                        keyword_alert_groups[k_key] = (kw_item, [curated.id])
                    else:
                        keyword_alert_groups[k_key][1].append(curated.id)
                    keyword_handled_ids.add(curated.id)

            # ================================================================
            # 阶段 A：扫描 pending 新通知，依次经过规则一 / 规则二 / 规则三
            # ================================================================
            rows = db.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
                .where(CuratedNotice.push_status == "pending")
                .order_by(CuratedNotice.id.asc())
            ).all()

            for curated, raw in rows:
                # 已被阶段 0 纳入自定义关注词独立推送的通知，避免在普通汇总重复发送
                if curated.id in keyword_handled_ids:
                    continue
                # 规则一：7 天新近性时效锁（陈旧历史通知不轰炸手机）
                if not _is_fresh_notice(raw, now, freshness_days=self.freshness_days):
                    curated.push_status = "skipped_old"
                    summary.skipped_old += 1
                    continue

                # 规则二（前置）：已办结 / 已设不感兴趣直接静默跳过
                if curated.is_dismissed or curated.is_read:
                    curated.push_status = "skipped_unsuitable"
                    summary.skipped_unsuitable += 1
                    continue

                grp = (
                    groups_cache.get(curated.event_group_id)
                    if curated.event_group_id is not None
                    else None
                )
                base_priority = grp.priority if grp is not None else curated.priority
                eff_cat = grp.category if grp is not None else curated.category
                canonical_title = grp.canonical_title if grp is not None else curated.title
                eff_summary = (grp.summary if grp and grp.summary else curated.summary) or ""

                # 结合当前年级与专业重算有效优先级与适用度
                grade_eval = evaluate_for_grade(
                    base_priority=base_priority,
                    category=eff_cat,
                    title=canonical_title,
                    summary=eff_summary,
                    target_audience=curated.target_audience or "",
                    source_ids={raw.source_id},
                    grade=prefs.grade,
                )
                if prefs.grade != "all" and not grade_eval.suitable:
                    curated.push_status = "skipped_unsuitable"
                    summary.skipped_unsuitable += 1
                    continue

                major_eval = evaluate_major_relevance(
                    title=canonical_title,
                    summary=eff_summary,
                    content=raw.content_text or raw.summary_snippet or "",
                    category=eff_cat,
                    major=prefs.major,
                )
                effective_priority = grade_eval.effective_priority
                if major_eval.matched and major_eval.should_upgrade_priority and grade_eval.suitable:
                    effective_priority = upgrade_priority_one_tier(effective_priority)

                rank = PRIORITY_RANK.get(effective_priority, 2)
                if rank > min_rank:
                    curated.push_status = "skipped_low_prio"
                    summary.skipped_below_priority += 1
                    continue

                earliest_dt = (
                    curated.custom_deadline_at
                    or (grp.earliest_deadline if grp and grp.earliest_deadline else curated.earliest_deadline)
                )
                earliest_str = earliest_dt.strftime("%Y-%m-%d %H:%M") if earliest_dt else None
                deadlines = (grp.deadlines if grp and grp.deadlines else curated.deadlines)

                group_count = 1
                if grp is not None:
                    group_count = int(
                        db.scalar(
                            select(func.count(CuratedNotice.id)).where(
                                CuratedNotice.event_group_id == grp.id
                            )
                        )
                        or 1
                    )

                rich_summary = eff_summary
                if major_eval.matched and major_eval.badge_tag:
                    rich_summary = f"【{major_eval.badge_tag}】{rich_summary}"

                push_item = PushItem(
                    curated_id=curated.id,
                    priority=effective_priority,
                    category=eff_cat,
                    title=canonical_title,
                    summary=rich_summary,
                    url=raw.url,
                    source_label=SOURCE_PREFIX_MAP.get(raw.source_id, raw.source_id),
                    earliest_deadline=earliest_str,
                    deadlines=deadlines,
                    evidence_quote=curated.evidence_quote or "",
                    event_group_id=curated.event_group_id,
                    group_source_count=group_count,
                )

                group_key = (
                    f"g:{curated.event_group_id}"
                    if curated.event_group_id is not None
                    else f"n:{curated.id}"
                )
                grouped_candidates.setdefault(group_key, []).append((push_item, curated.id))
                eligible_ids.append(curated.id)

            # ================================================================
            # 阶段 B：规则四 —— ★ 个人星标日历 48 小时死线倒计时预警
            # ================================================================
            starred_rows = db.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
                .where(CuratedNotice.is_starred.is_(True))
                .where(CuratedNotice.is_read.is_(False))
                .where(CuratedNotice.is_dismissed.is_(False))
                .where(CuratedNotice.deadline_reminded_at.is_(None))
                .order_by(CuratedNotice.id.asc())
            ).all()

            for curated, raw in starred_rows:
                grp = (
                    groups_cache.get(curated.event_group_id)
                    if curated.event_group_id is not None
                    else None
                )
                eff_dl = (
                    curated.custom_deadline_at
                    or (grp.earliest_deadline if grp and grp.earliest_deadline else curated.earliest_deadline)
                )
                if eff_dl is None:
                    continue
                remaining_seconds = (eff_dl - now).total_seconds()
                if not (0 < remaining_seconds <= 48 * 3600):
                    continue

                hours_left = max(1, int(round(remaining_seconds / 3600.0)))
                canonical_title = grp.canonical_title if grp is not None else curated.title
                dl_str = eff_dl.strftime("%Y-%m-%d %H:%M")
                note_part = f" | 备忘：{curated.user_note.strip()}" if curated.user_note else ""
                alert_item = PushItem(
                    curated_id=curated.id,
                    priority="P0",
                    category="星标截止预警",
                    title=f"⏰【星标截止预警】距离截止不足 48 小时：{canonical_title}",
                    summary=f"你星标收藏的事项距离截止仅剩约 {hours_left} 小时（截止时间：{dl_str}），请尽快核对材料并提交！{note_part}",
                    url=raw.url,
                    source_label=f"★个人日历 · {SOURCE_PREFIX_MAP.get(raw.source_id, raw.source_id)}",
                    earliest_deadline=dl_str,
                    deadlines=grp.deadlines if grp and grp.deadlines else curated.deadlines,
                    evidence_quote=curated.evidence_quote or "",
                    event_group_id=curated.event_group_id,
                    group_source_count=1,
                )

                s_key = (
                    f"g:{curated.event_group_id}"
                    if curated.event_group_id is not None
                    else f"n:{curated.id}"
                )
                if s_key not in starred_alert_groups:
                    starred_alert_groups[s_key] = (alert_item, [curated.id], eff_dl)
                else:
                    existing_item, id_list, existing_dl = starred_alert_groups[s_key]
                    id_list.append(curated.id)
                    if eff_dl < existing_dl:
                        starred_alert_groups[s_key] = (alert_item, id_list, eff_dl)

        # 规则三：对同 EventGroup 的多条待推通知去重合并为 1 条卡片
        deduped_new_items: list[PushItem] = []
        for members in grouped_candidates.values():
            if len(members) > 1:
                summary.deduped_groups += len(members) - 1
            members.sort(
                key=lambda pair: (
                    PRIORITY_RANK.get(pair[0].priority, 9),
                    pair[0].earliest_deadline or "9999-12-31 23:59",
                )
            )
            rep = members[0][0]
            if len(members) > rep.group_source_count:
                rep.group_source_count = len(members)
            deduped_new_items.append(rep)

        deduped_new_items.sort(
            key=lambda item: (
                PRIORITY_RANK.get(item.priority, 9),
                item.earliest_deadline or "9999-12-31 23:59",
            )
        )

        # 星标 48h 预警置于普通汇总卡片最顶部高亮区
        sorted_alert_entries = sorted(starred_alert_groups.values(), key=lambda x: x[2])
        starred_alert_items = [entry[0] for entry in sorted_alert_entries]
        reminded_ids = [cid for entry in sorted_alert_entries for cid in entry[1]]

        # 自定义关注词高度匹配项：独立专属发送，不混入普通汇总
        keyword_alert_items = [entry[0] for entry in keyword_alert_groups.values()]
        keyword_alert_ids = [cid for entry in keyword_alert_groups.values() for cid in entry[1]]

        final_digest_items = [*starred_alert_items, *deduped_new_items]
        summary.pending_eligible = len(deduped_new_items)

        if not send_push:
            summary.push_skipped_reason = "已指定 --no-push，跳过外部消息推送"
        elif not final_digest_items and not keyword_alert_items and not auth_alerts:
            summary.push_skipped_reason = (
                f"无待推送新通知（门禁：{self.freshness_days}天内 + {self.min_priority}级严选）、关注词命中及星标48h预警"
            )
        else:
            active_channels = self._active_channels()
            if not active_channels:
                summary.push_skipped_reason = (
                    "未配置 PUSHPLUS_TOKEN / SMTP邮件 / WECOM_WEBHOOK_URL / SERVERCHAN_SENDKEY，已保留 pending 状态"
                )
                logger.info(summary.push_skipped_reason)
            else:
                # 1) 独立发送：自定义关注词高度匹配专属强提醒卡片
                kw_any_success = False
                if keyword_alert_items:
                    for channel in active_channels:
                        res = channel.send_digest(keyword_alert_items)
                        summary.channel_results.append(res)
                        if res.success:
                            kw_any_success = True

                    if kw_any_success and keyword_alert_ids:
                        with self.db.session() as db:
                            kw_targets = db.scalars(
                                select(CuratedNotice).where(CuratedNotice.id.in_(keyword_alert_ids))
                            ).all()
                            for curated in kw_targets:
                                curated.keyword_push_sent_at = now
                                if curated.push_status == "pending":
                                    curated.push_status = "pushed"
                                    curated.pushed_at = now
                        summary.keyword_pushed_count = len(keyword_alert_items)

                # 2) 普通汇总 + 星标 48h 预警 + 授权告警（与自定义关注词独立推送彻底分离）
                if final_digest_items or auth_alerts:
                    any_success = False
                    for channel in active_channels:
                        res = channel.send_digest(final_digest_items, auth_alerts=auth_alerts)
                        summary.channel_results.append(res)
                        if res.success:
                            any_success = True

                    if eligible_ids or (reminded_ids and any_success):
                        with self.db.session() as db:
                            if eligible_ids:
                                targets = db.scalars(
                                    select(CuratedNotice).where(CuratedNotice.id.in_(eligible_ids))
                                ).all()
                                for curated in targets:
                                    if any_success:
                                        curated.push_status = "pushed"
                                        curated.pushed_at = now
                                    else:
                                        curated.push_status = "failed"
                            if reminded_ids and any_success:
                                reminded_targets = db.scalars(
                                    select(CuratedNotice).where(CuratedNotice.id.in_(reminded_ids))
                                ).all()
                                for curated in reminded_targets:
                                    curated.deadline_reminded_at = now

                        if any_success:
                            summary.pushed_count = len(eligible_ids)
                            summary.starred_reminded_count = len(starred_alert_items)

        if export_ics:
            target_ics = (
                Path(ics_path)
                if ics_path is not None
                else (self.config.project_root / "data" / "deadlines.ics")
            )
            summary.ics_event_count = export_ics_file(self.db, target_ics)
            summary.ics_path = str(target_ics)

        return summary
