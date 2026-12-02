"""SQLAlchemy ORM 数据表定义。

包含：
- SourceState: 四大信源水位线与同步状态表
- RawNotice: 原始抓取通知与 L1/L2 筛选明细表
- EventGroup: 跨平台同一通知/赛事聚合事件组（阶段二使用）
- CuratedNotice: L3 DeepSeek 精筛结构化结果与推送状态表（阶段二/三使用）
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """返回无时区标记的 UTC 时间（兼容 SQLite DateTime 存储）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


PRIORITY_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}

SOURCE_PREFIX_MAP: dict[str, str] = {
    "szu_ce": "土木学院",
    "szu_board": "校公文通",
    "cpipc": "研创网",
    "wechat_rss": "公众号",
}


class Base(DeclarativeBase):
    """ORM 基类。"""


class SourceState(Base):
    """信源增量同步水位线与运行状态表。"""

    __tablename__ = "source_states"

    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    watermark_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    watermark_published_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_status: Mapped[str] = mapped_column(String(32), nullable=False, default="never")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )


class EventGroup(Base):
    """跨平台同一通知/赛事聚合事件组（预建，供阶段二跨平台聚合使用）。"""

    __tablename__ = "event_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    canonical_title: Mapped[str] = mapped_column(String(512), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="其他重要", index=True)
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P2", index=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    start_at_text: Mapped[str | None] = mapped_column(String(64), nullable=True)
    earliest_deadline: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    deadlines_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    curated_notices: Mapped[list["CuratedNotice"]] = relationship(
        "CuratedNotice", back_populates="event_group"
    )

    @property
    def deadlines(self) -> list[dict[str, Any]]:
        return json.loads(self.deadlines_json or "[]")


class RawNotice(Base):
    """原始采集通知表，记录 URL 唯一去重与 L1/L2 本地规则得分详情。"""

    __tablename__ = "raw_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    channel: Mapped[str | None] = mapped_column(String(128), nullable=True)
    department: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    published_at: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    published_dt: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    summary_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    attachments_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    extra_meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    # L1 / L2 筛选指标与可解释明细
    l1_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    l1_score_bonus: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    l1_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)

    l2_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    l2_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    l2_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    l2_hits_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    # 状态机：filtered_l1 / filtered_l2 / pending_l3 / processed_l3 / filtered_l3 / error
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_l3", index=True)
    filter_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)

    fetched_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    curated_notice: Mapped["CuratedNotice | None"] = relationship(
        "CuratedNotice", back_populates="raw_notice", uselist=False
    )

    @property
    def attachments(self) -> list[dict[str, str]]:
        return json.loads(self.attachments_json or "[]")

    @property
    def l2_hits(self) -> list[str]:
        return json.loads(self.l2_hits_json or "[]")

    @property
    def extra_meta(self) -> dict[str, Any]:
        return json.loads(self.extra_meta_json or "{}")


class CuratedNotice(Base):
    """L3 语义精筛后的结构化重要通知表（预建，供阶段二/三直接使用）。"""

    __tablename__ = "curated_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    raw_notice_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("raw_notices.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    event_group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("event_groups.id", ondelete="SET NULL"), nullable=True, index=True
    )

    is_important: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="P2", index=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="其他重要", index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    target_audience: Mapped[str | None] = mapped_column(String(256), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    start_at_text: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deadlines_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    earliest_deadline: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    custom_start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    custom_deadline_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_quote: Mapped[str | None] = mapped_column(Text, nullable=True)

    llm_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_raw_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    # 推送与阅读状态
    push_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deadline_reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    keyword_push_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    web_alert_acked_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_starred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_dismissed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    raw_notice: Mapped[RawNotice] = relationship("RawNotice", back_populates="curated_notice")
    event_group: Mapped[EventGroup | None] = relationship(
        "EventGroup", back_populates="curated_notices"
    )

    @property
    def deadlines(self) -> list[dict[str, Any]]:
        return json.loads(self.deadlines_json or "[]")
