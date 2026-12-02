"""RFC 5545 标准 `.ics` 日历流生成与本地文件导出模块。

支持：
- 标准 VCALENDAR + Asia/Shanghai VTIMEZONE + VEVENT + 提前 24 小时 VALARM 提醒；
- 准确体现事件开始日期（`DTSTART`）与截止/结束日期（`DTEND`），并支持个人星标日历 (`starred_only=True`)；
- 符合 RFC 5545 字符转义与 75 字节折行规范；
- 既可写入 `data/deadlines.ics`，也可通过 `build_ics_from_db()` 直接服务 FastAPI `/api/calendar.ics`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from app.db.models import CuratedNotice, EventGroup, RawNotice, utcnow
from app.db.session import DatabaseManager, parse_datetime_soft

DEFAULT_CALENDAR_NAME = "NoiseCut 重要通知与截止日历"
STARRED_CALENDAR_NAME = "NoiseCut · 我的个人星标日历"


@dataclass
class CalendarEventItem:
    """单个日历事件条目。"""

    uid: str
    summary: str
    dtstart: datetime
    dtend: datetime
    description: str = ""
    url: str = ""
    category: str = ""
    priority: str = "P1"


def escape_ics_text(text: str) -> str:
    """按 RFC 5545 规则转义反斜杠、分号、逗号和换行符。"""
    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\\", "\\\\")
    cleaned = cleaned.replace(";", "\\;")
    cleaned = cleaned.replace(",", "\\,")
    cleaned = cleaned.replace("\n", "\\n")
    return cleaned


def fold_ics_line(line: str, max_octets: int = 75) -> str:
    """按 RFC 5545 Section 3.1 将超过 75 字节的行用 CRLF+空格 折行。"""
    raw = line.encode("utf-8")
    if len(raw) <= max_octets:
        return line

    chunks: list[str] = []
    current = ""
    current_bytes = 0

    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if current_bytes + ch_bytes > max_octets and current:
            chunks.append(current)
            current = " " + ch
            current_bytes = 1 + ch_bytes
        else:
            current += ch
            current_bytes += ch_bytes

    if current:
        chunks.append(current)
    return "\r\n".join(chunks)


def generate_ics_content(
    events: list[CalendarEventItem],
    *,
    cal_name: str = DEFAULT_CALENDAR_NAME,
    dtstamp: datetime | None = None,
) -> str:
    """生成严格符合 RFC 5545 规范的 iCalendar 文本内容（CRLF 换行）。"""
    stamp_str = (dtstamp or utcnow()).strftime("%Y%m%dT%H%M%SZ")

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SZU-CE Notice Platform//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_ics_text(cal_name)}",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Shanghai",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]

    for ev in events:
        dtstart_str = ev.dtstart.strftime("%Y%m%dT%H%M%S")
        dtend_str = ev.dtend.strftime("%Y%m%dT%H%M%S")
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{ev.uid}",
                f"DTSTAMP:{stamp_str}",
                f"DTSTART;TZID=Asia/Shanghai:{dtstart_str}",
                f"DTEND;TZID=Asia/Shanghai:{dtend_str}",
                f"SUMMARY:{escape_ics_text(ev.summary)}",
                f"DESCRIPTION:{escape_ics_text(ev.description)}",
            ]
        )
        if ev.url:
            lines.append(f"URL:{ev.url}")
        if ev.category:
            lines.append(f"CATEGORIES:{escape_ics_text(ev.category)}")
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:-P1D",
                f"DESCRIPTION:{escape_ics_text(f'提前24小时提醒：{ev.summary}')}",
                "END:VALARM",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    folded = [fold_ics_line(line) for line in lines]
    return "\r\n".join(folded) + "\r\n"


def _resolve_member_times(
    members: list[tuple[CuratedNotice, RawNotice]],
    group: EventGroup | None = None,
) -> tuple[datetime | None, datetime | None, str]:
    """提取事件组的有效开始时间、有效截止/结束时间与用户个人备忘。"""
    custom_starts = [c.custom_start_at for c, _ in members if c.custom_start_at is not None]
    raw_starts = [c.start_at for c, _ in members if c.start_at is not None]
    if custom_starts:
        eff_start: datetime | None = min(custom_starts)
    elif group is not None and group.start_at is not None:
        eff_start = group.start_at
    elif raw_starts:
        eff_start = min(raw_starts)
    else:
        eff_start = None

    custom_dls = [c.custom_deadline_at for c, _ in members if c.custom_deadline_at is not None]
    raw_dls = [c.earliest_deadline for c, _ in members if c.earliest_deadline is not None]
    if custom_dls:
        eff_end: datetime | None = min(custom_dls)
    elif group is not None and group.earliest_deadline is not None:
        eff_end = group.earliest_deadline
    elif raw_dls:
        eff_end = min(raw_dls)
    else:
        eff_end = None

    notes = [c.user_note.strip() for c, _ in members if c.user_note and c.user_note.strip()]
    return eff_start, eff_end, "；".join(dict.fromkeys(notes))


def collect_calendar_events_from_db(
    db: DatabaseManager,
    *,
    starred_only: bool = False,
) -> list[CalendarEventItem]:
    """从数据库读取重要通知或个人星标事件，展开为带准确 DTSTART/DTEND 的日历事件列表。"""
    events: list[CalendarEventItem] = []
    seen_uids: set[str] = set()

    with db.session() as session:
        stmt = (
            select(CuratedNotice, RawNotice)
            .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
            .where(CuratedNotice.is_important.is_(True))
            .where(CuratedNotice.is_dismissed.is_(False))
            .order_by(CuratedNotice.earliest_deadline.asc().nulls_last(), CuratedNotice.id.asc())
        )
        rows = session.execute(stmt).all()

        grouped_map: dict[int, list[tuple[CuratedNotice, RawNotice]]] = {}
        ungrouped: list[tuple[CuratedNotice, RawNotice]] = []
        for curated, raw in rows:
            if curated.event_group_id is not None:
                grouped_map.setdefault(curated.event_group_id, []).append((curated, raw))
            else:
                ungrouped.append((curated, raw))

        def _append_span_event(
            uid: str,
            priority: str,
            category: str,
            title: str,
            summary: str,
            evidence: str,
            user_note: str,
            url: str,
            eff_start: datetime | None,
            eff_end: datetime | None,
        ) -> None:
            if uid in seen_uids:
                return
            if eff_start is None and eff_end is None:
                return
            if eff_start is not None and eff_end is not None and eff_end > eff_start:
                dtstart, dtend = eff_start, eff_end
            elif eff_end is not None:
                dtstart, dtend = eff_end, eff_end + timedelta(minutes=30)
            else:
                assert eff_start is not None
                dtstart, dtend = eff_start, eff_start + timedelta(hours=1)

            seen_uids.add(uid)
            desc_parts = [f"优先级：{priority} | 分类：{category}", f"摘要：{summary}"]
            if eff_start:
                desc_parts.append(f"开始时间：{eff_start.strftime('%Y-%m-%d %H:%M')}")
            if eff_end:
                desc_parts.append(f"截止/结束时间：{eff_end.strftime('%Y-%m-%d %H:%M')}")
            if user_note:
                desc_parts.append(f"个人备忘：{user_note}")
            if evidence:
                desc_parts.append(f"原文证据：{evidence}")
            if url:
                desc_parts.append(f"原文链接：{url}")

            events.append(
                CalendarEventItem(
                    uid=uid,
                    summary=f"[{priority}][{category}] {title}",
                    dtstart=dtstart,
                    dtend=dtend,
                    description="\n".join(desc_parts),
                    url=url,
                    category=category,
                    priority=priority,
                )
            )

        # 1. 已聚合事件组
        for group_id, members in grouped_map.items():
            if starred_only and not any(c.is_starred for c, _ in members):
                continue
            group = session.get(EventGroup, group_id)
            if group is None:
                ungrouped.extend(members)
                continue

            lead_curated, lead_raw = members[0]
            eff_start, eff_end, user_note = _resolve_member_times(members, group=group)

            if starred_only:
                _append_span_event(
                    uid=f"starred-group-{group.id}@szu-notice-platform",
                    priority=group.priority,
                    category=group.category,
                    title=group.canonical_title,
                    summary=group.summary or lead_curated.summary,
                    evidence=lead_curated.evidence_quote or "",
                    user_note=user_note,
                    url=lead_raw.url,
                    eff_start=eff_start,
                    eff_end=eff_end,
                )
                continue

            notice_url_by_id = {c.id: r.url for c, r in members}
            notice_evidence_by_id = {c.id: c.evidence_quote or "" for c, _ in members}
            dls = group.deadlines
            if not dls and (eff_start or eff_end):
                _append_span_event(
                    uid=f"event-group-{group.id}-span@szu-notice-platform",
                    priority=group.priority,
                    category=group.category,
                    title=group.canonical_title,
                    summary=group.summary or lead_curated.summary,
                    evidence=lead_curated.evidence_quote or "",
                    user_note=user_note,
                    url=lead_raw.url,
                    eff_start=eff_start,
                    eff_end=eff_end,
                )
                continue

            for idx, dl in enumerate(dls):
                dt_str = str(dl.get("datetime") or "").strip()
                dt_obj = parse_datetime_soft(dt_str)
                if dt_obj is None:
                    continue
                label = str(dl.get("label") or "截止时间").strip()
                linked_notice_id = dl.get("notice_id")
                url = notice_url_by_id.get(linked_notice_id, lead_raw.url)
                evidence = notice_evidence_by_id.get(linked_notice_id, lead_curated.evidence_quote or "")
                uid = f"event-group-{group.id}-{idx}@szu-notice-platform"
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)

                # 若为同日活动（如招聘会 14:00-17:30），直接保留精确起止时间段
                if (
                    eff_start is not None
                    and eff_start < dt_obj
                    and (dt_obj - eff_start) <= timedelta(hours=12)
                ):
                    dtstart, dtend = eff_start, dt_obj
                else:
                    dtstart, dtend = dt_obj, dt_obj + timedelta(minutes=30)

                desc_parts = [
                    f"优先级：{group.priority} | 分类：{group.category}",
                    f"摘要：{group.summary or lead_curated.summary}",
                ]
                if eff_start:
                    desc_parts.append(f"开始时间：{eff_start.strftime('%Y-%m-%d %H:%M')}")
                if user_note:
                    desc_parts.append(f"个人备忘：{user_note}")
                if evidence:
                    desc_parts.append(f"原文证据：{evidence}")
                if url:
                    desc_parts.append(f"原文链接：{url}")

                events.append(
                    CalendarEventItem(
                        uid=uid,
                        summary=f"[{group.priority}][{group.category}] {group.canonical_title} - {label}",
                        dtstart=dtstart,
                        dtend=dtend,
                        description="\n".join(desc_parts),
                        url=url,
                        category=group.category,
                        priority=group.priority,
                    )
                )

        # 2. 未分组单条通知
        for curated, raw in ungrouped:
            if starred_only and not curated.is_starred:
                continue
            eff_start, eff_end, user_note = _resolve_member_times([(curated, raw)])
            if starred_only:
                _append_span_event(
                    uid=f"starred-notice-{curated.id}@szu-notice-platform",
                    priority=curated.priority,
                    category=curated.category,
                    title=curated.title,
                    summary=curated.summary,
                    evidence=curated.evidence_quote or "",
                    user_note=user_note,
                    url=raw.url,
                    eff_start=eff_start,
                    eff_end=eff_end,
                )
                continue

            for idx, dl in enumerate(curated.deadlines):
                dt_str = str(dl.get("datetime") or "").strip()
                dt_obj = parse_datetime_soft(dt_str)
                if dt_obj is None:
                    continue
                label = str(dl.get("label") or "截止时间").strip()
                uid = f"notice-{curated.id}-{idx}@szu-notice-platform"
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)

                if (
                    eff_start is not None
                    and eff_start < dt_obj
                    and (dt_obj - eff_start) <= timedelta(hours=12)
                ):
                    dtstart, dtend = eff_start, dt_obj
                else:
                    dtstart, dtend = dt_obj, dt_obj + timedelta(minutes=30)

                desc_parts = [
                    f"优先级：{curated.priority} | 分类：{curated.category}",
                    f"摘要：{curated.summary}",
                ]
                if eff_start:
                    desc_parts.append(f"开始时间：{eff_start.strftime('%Y-%m-%d %H:%M')}")
                if user_note:
                    desc_parts.append(f"个人备忘：{user_note}")
                if curated.evidence_quote:
                    desc_parts.append(f"原文证据：{curated.evidence_quote}")
                if raw.url:
                    desc_parts.append(f"原文链接：{raw.url}")

                events.append(
                    CalendarEventItem(
                        uid=uid,
                        summary=f"[{curated.priority}][{curated.category}] {curated.title} - {label}",
                        dtstart=dtstart,
                        dtend=dtend,
                        description="\n".join(desc_parts),
                        url=raw.url,
                        category=curated.category,
                        priority=curated.priority,
                    )
                )

    events.sort(key=lambda ev: ev.dtstart)
    return events


def build_ics_from_db(
    db: DatabaseManager,
    *,
    starred_only: bool = False,
    cal_name: str | None = None,
) -> tuple[str, int]:
    """从数据库动态生成 ICS 字符串并返回 (ics_text, event_count)，支持全量或仅星标个人日历。"""
    events = collect_calendar_events_from_db(db, starred_only=starred_only)
    resolved_name = cal_name or (STARRED_CALENDAR_NAME if starred_only else DEFAULT_CALENDAR_NAME)
    content = generate_ics_content(events, cal_name=resolved_name)
    return content, len(events)


def export_ics_file(
    db: DatabaseManager,
    output_path: Path | str,
    *,
    starred_only: bool = False,
    cal_name: str | None = None,
) -> int:
    """生成并写出本地 `.ics` 文件，返回导出的事件条数。"""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content, count = build_ics_from_db(db, starred_only=starred_only, cal_name=cal_name)
    with target.open("w", encoding="utf-8", newline="") as fh:
        fh.write(content)
    return count
