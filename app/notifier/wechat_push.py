"""个人微信直推通道：同时兼容 PushPlus 与 Server酱（SCT）。"""

from __future__ import annotations

import logging

import httpx

from app.notifier.wecom_bot import NotifyResult, PushItem

logger = logging.getLogger(__name__)


def build_standard_markdown(
    items: list[PushItem], auth_alerts: list[str] | None = None
) -> tuple[str, str]:
    """生成适用于 PushPlus / Server酱 的标准 Markdown 标题与正文。"""
    if items:
        if all(i.title.startswith("🚨【重点关注词命中") for i in items):
            title = (
                items[0].title
                if len(items) == 1
                else f"🚨【重点关注词命中】共 {len(items)} 条高匹配重要通知"
            )
        else:
            p0_cnt = sum(1 for i in items if i.priority == "P0")
            title = f"NoiseCut 重要通知速递（新增{len(items)}条，含P0×{p0_cnt}）"
    else:
        title = "NoiseCut 降噪台：订阅源授权失效提醒"

    lines: list[str] = []
    for idx, item in enumerate(items, start=1):
        lines.append(f"### {idx}. [{item.priority}][{item.category}] {item.title}")
        if item.earliest_deadline:
            lines.append(f"- **最早截止**：{item.earliest_deadline}")
        if item.source_label:
            agg = f"（已聚合 {item.group_source_count} 条关联通知）" if item.group_source_count > 1 else ""
            lines.append(f"- **来源**：{item.source_label}{agg}")
        if item.summary:
            lines.append(f"- **摘要**：{item.summary}")
        if item.evidence_quote:
            lines.append(f"> 原文证据：{item.evidence_quote}")
        if item.url:
            lines.append(f"- **原文链接**：[点击查看原文]({item.url})")
        lines.append("")

    if auth_alerts:
        lines.append("### ⚠️ 订阅源授权续期提醒")
        for alert in auth_alerts:
            lines.append(f"- {alert}")

    return title, "\n".join(lines).strip()


class PushPlusNotifier:
    """PushPlus 个人微信推送器（https://www.pushplus.plus/send）。"""

    channel_name = "pushplus"
    endpoint = "https://www.pushplus.plus/send"

    def __init__(
        self,
        token: str,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.token = (token or "").strip()
        self._client = http_client
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.token)

    def send(self, title: str, content: str, template: str = "markdown") -> NotifyResult:
        if not self.is_configured:
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                skipped=True,
                message="未配置 PUSHPLUS_TOKEN，跳过 PushPlus 推送",
            )

        payload = {
            "token": self.token,
            "title": title[:100],
            "content": content,
            "template": template,
        }
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout)
        try:
            resp = client.post(self.endpoint, json=payload)
            if resp.status_code != 200:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=resp.status_code,
                    message=f"HTTP {resp.status_code}: {resp.text[:200]}",
                )
            body = resp.json()
            if int(body.get("code", -1)) != 200:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=resp.status_code,
                    message=f"PushPlus code={body.get('code')}: {body.get('msg', '')}",
                )
            return NotifyResult(
                channel=self.channel_name,
                success=True,
                status_code=resp.status_code,
                message="ok",
            )
        except Exception as exc:
            logger.warning("PushPlus 推送异常: %s", exc)
            return NotifyResult(channel=self.channel_name, success=False, message=str(exc))
        finally:
            if owns_client:
                client.close()

    def send_digest(
        self, items: list[PushItem], auth_alerts: list[str] | None = None
    ) -> NotifyResult:
        if not items and not auth_alerts:
            return NotifyResult(
                channel=self.channel_name, success=True, skipped=True, message="无待推送条目"
            )
        title, content = build_standard_markdown(items, auth_alerts=auth_alerts)
        return self.send(title=title, content=content)


class ServerChanNotifier:
    """Server酱（SCT）个人微信推送器（https://sctapi.ftqq.com/<sendkey>.send）。"""

    channel_name = "serverchan"

    def __init__(
        self,
        sendkey: str,
        *,
        http_client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.sendkey = (sendkey or "").strip()
        self._client = http_client
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.sendkey)

    @property
    def endpoint(self) -> str:
        return f"https://sctapi.ftqq.com/{self.sendkey}.send"

    def send(self, title: str, desp: str) -> NotifyResult:
        if not self.is_configured:
            return NotifyResult(
                channel=self.channel_name,
                success=False,
                skipped=True,
                message="未配置 SERVERCHAN_SENDKEY，跳过 Server酱 推送",
            )

        payload = {"title": title[:100], "desp": desp}
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout)
        try:
            resp = client.post(self.endpoint, json=payload)
            if resp.status_code != 200:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=resp.status_code,
                    message=f"HTTP {resp.status_code}: {resp.text[:200]}",
                )
            body = resp.json()
            if int(body.get("code", -1)) != 0:
                return NotifyResult(
                    channel=self.channel_name,
                    success=False,
                    status_code=resp.status_code,
                    message=f"ServerChan code={body.get('code')}: {body.get('message', '')}",
                )
            return NotifyResult(
                channel=self.channel_name,
                success=True,
                status_code=resp.status_code,
                message="ok",
            )
        except Exception as exc:
            logger.warning("Server酱 推送异常: %s", exc)
            return NotifyResult(channel=self.channel_name, success=False, message=str(exc))
        finally:
            if owns_client:
                client.close()

    def send_digest(
        self, items: list[PushItem], auth_alerts: list[str] | None = None
    ) -> NotifyResult:
        if not items and not auth_alerts:
            return NotifyResult(
                channel=self.channel_name, success=True, skipped=True, message="无待推送条目"
            )
        title, content = build_standard_markdown(items, auth_alerts=auth_alerts)
        return self.send(title=title, desp=content)
