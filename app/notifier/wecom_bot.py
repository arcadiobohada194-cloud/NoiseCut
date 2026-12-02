"""企业微信群机器人 Webhook 推送器（支持 P0/P1 汇总卡片、紧急单条卡片及授权失效提醒）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

WECOM_MAX_BYTES = 4000


@dataclass
class PushItem:
    """推送渠道通用的精筛通知数据项。"""

    curated_id: int
    priority: str
    category: str
    title: str
    summary: str
    url: str
    source_label: str = ""
    earliest_deadline: str | None = None
    deadlines: list[dict[str, Any]] = field(default_factory=list)
    evidence_quote: str = ""
    event_group_id: int | None = None
    group_source_count: int = 1


@dataclass
class NotifyResult:
    """单个推送通道的发送结果。"""

    channel: str
    success: bool
    skipped: bool = False
    message: str = ""
    status_code: int | None = None


def _truncate_utf8(text: str, max_bytes: int = WECOM_MAX_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "\n\n> （内容较长已截断，完整清单请查看本地看板或日历）"
    budget = max(100, max_bytes - len(suffix.encode("utf-8")))
    cut = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    return cut + suffix


def _priority_badge_wecom(priority: str) -> str:
    p = (priority or "P2").upper()
    if p == "P0":
        return '<font color="warning">**[P0 紧急必看]**</font>'
    if p == "P1":
        return '<font color="info">**[P1 重要关注]**</font>'
    return "**[P2 一般参考]**"


class WeComBotNotifier:
    """企业微信群机器人 Webhook Markdown 推送器。"""

    channel_name = "wecom_bot"

    def __init__(
        self,
        webhook_url: str,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.webhook_url = (webhook_url or "").strip()
        self._client = http_client
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.webhook_url and self.webhook_url.startswith(("http://", "https://")))

    def format_urgent_card(self, item: PushItem) -> str:
        """构造单条 P0 紧急通知 Markdown 卡片。"""
        lines = [
            f"### 🚨 紧急校园/竞赛通知提醒",
            f"{_priority_badge_wecom(item.priority)} `[{item.category}]` **{item.title}**",
        ]
        if item.earliest_deadline:
            lines.append(f"- **最早截止**：<font color=\"warning\">{item.earliest_deadline}</font>")
        if item.source_label:
            agg_note = f"（已聚合 {item.group_source_count} 条关联通知）" if item.group_source_count > 1 else ""
            lines.append(f"- **来源**：{item.source_label}{agg_note}")
        if item.summary:
            lines.append(f"- **摘要**：{item.summary}")
        if item.evidence_quote:
            lines.append(f"> 原文证据：{item.evidence_quote}")
        if item.url:
            lines.append(f"[👉 点击直达原文]({item.url})")
        return _truncate_utf8("\n".join(lines))

    def format_auth_alert_markdown(self, source_name: str, error_message: str) -> str:
        """构造公众号 RSS 登录态/授权失效提醒卡片。"""
        return _truncate_utf8(
            "\n".join(
                [
                    "### ⚠️ 订阅源授权失效提醒",
                    f"- **受影响信源**：{source_name}",
                    f"- **告警详情**：<font color=\"warning\">{error_message}</font>",
                    "- **处理建议**：请重新扫码登录刷新对应信源凭证。",
                ]
            )
        )

    def format_digest_markdown(
        self,
        items: list[PushItem],
        auth_alerts: list[str] | None = None,
    ) -> str:
        """构造开机增量同步后的 P0/P1 汇总 Markdown 卡片。"""
        lines: list[str] = []
        if items:
            p0_count = sum(1 for i in items if i.priority == "P0")
            p1_count = sum(1 for i in items if i.priority == "P1")
            lines.append(
                f"### 📢 NoiseCut 重要通知速递（新增 {len(items)} 条：P0×{p0_count} / P1×{p1_count}）"
            )
            for idx, item in enumerate(items, start=1):
                lines.append("")
                lines.append(
                    f"**{idx}.** {_priority_badge_wecom(item.priority)} `[{item.category}]` [{item.title}]({item.url})"
                )
                meta_parts: list[str] = []
                if item.earliest_deadline:
                    meta_parts.append(f"⏰ 最早截止：**{item.earliest_deadline}**")
                if item.source_label:
                    agg = f"·聚合{item.group_source_count}源" if item.group_source_count > 1 else ""
                    meta_parts.append(f"来源：{item.source_label}{agg}")
                if meta_parts:
                    lines.append(" | ".join(meta_parts))
                if item.summary:
                    lines.append(f"摘要：{item.summary}")
                if item.evidence_quote:
                    lines.append(f"> 原文证据：{item.evidence_quote}")

        if auth_alerts:
            if lines:
                lines.append("\n---")
            lines.append("### ⚠️ 订阅源授权续期提醒")
            for alert in auth_alerts:
                lines.append(f"- <font color=\"warning\">{alert}</font>")

        return _truncate_utf8("\n".join(lines))

    def send_markdown(self, content: str) -> NotifyResult:
        """发送企业微信 Webhook Markdown 消息。"""
        if not self.is_configured:
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                skipped=True,
                message="未配置 WECOM_WEBHOOK_URL，跳过企业微信推送",
            )

        payload = {
            "msgtype": "markdown",
            "markdown": {"content": _truncate_utf8(content)},
        }
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout)
        try:
            resp = client.post(self.webhook_url, json=payload)
            status_code = resp.status_code
            if status_code != 200:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=status_code,
                    message=f"HTTP {status_code}: {resp.text[:200]}",
                )
            body = resp.json()
            errcode = body.get("errcode", -1)
            if errcode != 0:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=status_code,
                    message=f"WeCom errcode={errcode}: {body.get('errmsg', '')}",
                )
            return NotifyResult(
                channel=self.channel_name,
                success=True,
                status_code=status_code,
                message="ok",
            )
        except Exception as exc:
            logger.warning("企业微信 Webhook 推送异常: %s", exc)
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                message=str(exc),
            )
        finally:
            if owns_client:
                client.close()

    def send_digest(
        self,
        items: list[PushItem],
        auth_alerts: list[str] | None = None,
    ) -> NotifyResult:
        if not items and not auth_alerts:
            return NotifyResult(
                channel=self.channel_name,
                success=True,
                skipped=True,
                message="无待推送条目",
            )
        if len(items) == 1 and items[0].priority == "P0" and not auth_alerts:
            md = self.format_urgent_card(items[0])
        else:
            md = self.format_digest_markdown(items, auth_alerts=auth_alerts)
        return self.send_markdown(md)
