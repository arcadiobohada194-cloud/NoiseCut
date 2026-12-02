"""SMTP 邮件推送通道（重点适配 QQ 邮箱 465 SSL + 个人微信「QQ邮箱提醒」）。

配合个人微信自带的官方「QQ邮箱提醒」功能，发送通知邮件至自己的 QQ 邮箱即可实现
100% 腾讯官方、免企业微信管理员权限、零第三方依赖的个人微信实时弹窗卡片。
"""

from __future__ import annotations

import html
import logging
import smtplib
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Any, Callable

from app.notifier.wechat_push import build_standard_markdown
from app.notifier.wecom_bot import NotifyResult, PushItem

logger = logging.getLogger(__name__)


def _priority_style(priority: str) -> tuple[str, str, str]:
    p = (priority or "P2").upper()
    if p == "P0":
        return "#dc2626", "#fef2f2", "P0 紧急必看"
    if p == "P1":
        return "#d97706", "#fffbeb", "P1 重要关注"
    return "#475569", "#f1f5f9", "P2 一般参考"


def build_email_content(
    items: list[PushItem],
    auth_alerts: list[str] | None = None,
    *,
    max_cards: int = 15,
) -> tuple[str, str, str]:
    """生成 (邮件主题, 纯文本正文, 排版美观的 HTML 邮件卡片)。"""
    total_count = len(items)
    shown_items = items[:max_cards]
    subject, plain_text = build_standard_markdown(shown_items, auth_alerts=auth_alerts)
    if total_count > max_cards:
        p0_cnt = sum(1 for i in items if i.priority == "P0")
        subject = f"NoiseCut 重要通知速递（新增{total_count}条，含P0×{p0_cnt}，精选前{max_cards}条）"
        plain_text += f"\n\n> 本次共同步 {total_count} 条重要通知，邮件精选展示前 {max_cards} 条，完整清单请访问本地看板 http://127.0.0.1:8000"

    card_blocks: list[str] = []
    for idx, item in enumerate(shown_items, start=1):
        fg, bg, badge_text = _priority_style(item.priority)
        safe_title = html.escape(item.title)
        safe_cat = html.escape(item.category)
        safe_summary = html.escape(item.summary or "")
        safe_url = html.escape(item.url or "")
        safe_src = html.escape(item.source_label or "")
        agg_str = (
            f" · 已聚合 {item.group_source_count} 个信源"
            if item.group_source_count > 1
            else ""
        )

        deadline_html = ""
        if item.earliest_deadline:
            deadline_html = (
                f'<div style="margin:8px 0;font-size:13px;color:#b91c1c;font-weight:700;">'
                f"⏰ 最早截止：{html.escape(item.earliest_deadline)}</div>"
            )

        evidence_html = ""
        if item.evidence_quote:
            evidence_html = (
                '<div style="margin:10px 0;padding:8px 12px;border-left:3px solid #2563eb;'
                'background:#f8fafc;color:#334155;font-size:13px;border-radius:0 6px 6px 0;">'
                f'<strong>📌 原文证据：</strong>{html.escape(item.evidence_quote)}</div>'
            )

        link_html = ""
        if safe_url:
            link_html = (
                f'<div style="margin-top:10px;">'
                f'<a href="{safe_url}" style="display:inline-block;padding:6px 14px;'
                f'background:#2563eb;color:#ffffff;text-decoration:none;border-radius:6px;'
                f'font-size:13px;font-weight:600;">👉 点击查看原文</a></div>'
            )

        card_blocks.append(
            f'<div style="border:1px solid #e2e8f0;border-left:4px solid {fg};'
            f'border-radius:10px;padding:14px 16px;margin-bottom:14px;background:#ffffff;">'
            f'<div style="margin-bottom:6px;">'
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            f'background:{bg};color:{fg};font-size:12px;font-weight:700;margin-right:6px;">{badge_text}</span>'
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
            f'background:#eff6ff;color:#2563eb;font-size:12px;font-weight:600;">{safe_cat}</span>'
            f'<span style="color:#64748b;font-size:12px;margin-left:8px;">{safe_src}{agg_str}</span>'
            f"</div>"
            f'<div style="font-size:16px;font-weight:700;color:#0f172a;line-height:1.4;">'
            f"{idx}. {safe_title}</div>"
            f"{deadline_html}"
            f'<div style="margin-top:6px;font-size:14px;color:#334155;line-height:1.55;">{safe_summary}</div>'
            f"{evidence_html}"
            f"{link_html}"
            f"</div>"
        )

    alert_html = ""
    if auth_alerts:
        alert_items = "".join(
            f'<li style="margin-bottom:4px;color:#b91c1c;">{html.escape(a)}</li>'
            for a in auth_alerts
        )
        alert_html = (
            '<div style="border:1px solid #fecaca;background:#fef2f2;border-radius:10px;'
            'padding:12px 16px;margin-top:12px;">'
            '<div style="font-weight:700;color:#dc2626;margin-bottom:6px;">⚠️ 订阅源授权续期提醒</div>'
            f'<ul style="margin:0;padding-left:18px;font-size:13px;">{alert_items}</ul></div>'
        )

    html_body = (
        "<!DOCTYPE html><html><body style=\"margin:0;padding:16px;background:#f4f6fb;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;\">"
        '<div style="max-width:640px;margin:0 auto;">'
        '<div style="background:linear-gradient(135deg,#2563eb,#4f46e5);color:#ffffff;'
        'padding:16px 20px;border-radius:12px;margin-bottom:16px;">'
        f'<div style="font-size:18px;font-weight:700;">📢 {html.escape(subject)}</div>'
        '<div style="font-size:12px;opacity:0.9;margin-top:4px;">'
        "NoiseCut（降噪台）· 自动化多源信息抓取与三级漏斗筛选工作台</div>"
        "</div>"
        f"{''.join(card_blocks)}"
        f"{alert_html}"
        '<div style="text-align:center;color:#94a3b8;font-size:12px;margin-top:16px;">'
        "本邮件由 NoiseCut 降噪台自动发送 · 配合微信「QQ邮箱提醒」即可实时弹窗阅读</div>"
        "</div></body></html>"
    )
    return subject, plain_text, html_body


class EmailSmtpNotifier:
    """SMTP 邮件推送器（默认适配 QQ 邮箱 smtp.qq.com:465 SSL）。"""

    channel_name = "email_smtp"

    def __init__(
        self,
        host: str = "smtp.qq.com",
        port: int = 465,
        user: str = "",
        password: str = "",
        to_addr: str = "",
        *,
        timeout: float = 15.0,
        smtp_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.host = (host or "smtp.qq.com").strip()
        self.port = int(port or 465)
        self.user = (user or "").strip()
        self.password = (password or "").strip()
        self.to_addr = (to_addr or self.user or "").strip()
        self.timeout = timeout
        self._smtp_factory = smtp_factory

    @property
    def is_configured(self) -> bool:
        return bool(self.host and self.user and self.password and self.to_addr)

    def _build_mime_message(
        self, subject: str, plain_text: str, html_body: str
    ) -> MIMEMultipart:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = formataddr((str(Header("NoiseCut 降噪台", "utf-8")), self.user))
        msg["To"] = self.to_addr
        msg.attach(MIMEText(plain_text, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        return msg

    def send(self, subject: str, plain_text: str, html_body: str) -> NotifyResult:
        if not self.is_configured:
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                skipped=True,
                message="未配置 SMTP_USER / SMTP_PASSWORD，跳过邮件推送",
            )

        msg = self._build_mime_message(subject, plain_text, html_body)
        recipients = [addr.strip() for addr in self.to_addr.split(",") if addr.strip()]

        try:
            if self._smtp_factory is not None:
                conn_ctx = self._smtp_factory(self.host, self.port, timeout=self.timeout)
            elif self.port == 465:
                conn_ctx = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout)
            else:
                conn_ctx = smtplib.SMTP(self.host, self.port, timeout=self.timeout)

            with conn_ctx as server:
                if self.port != 465 and hasattr(server, "starttls"):
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                server.login(self.user, self.password)
                server.sendmail(self.user, recipients, msg.as_string())

            return NotifyResult(
                channel=self.channel_name,
                success=True,
                message=f"已发送至 {', '.join(recipients)}",
            )
        except Exception as exc:
            logger.warning("SMTP 邮件推送异常 (%s:%s): %s", self.host, self.port, exc)
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                message=str(exc),
            )

    def send_digest(
        self, items: list[PushItem], auth_alerts: list[str] | None = None
    ) -> NotifyResult:
        if not items and not auth_alerts:
            return NotifyResult(
                channel=self.channel_name,
                success=True,
                skipped=True,
                message="无待推送条目",
            )
        subject, plain_text, html_body = build_email_content(items, auth_alerts=auth_alerts)
        return self.send(subject=subject, plain_text=plain_text, html_body=html_body)
