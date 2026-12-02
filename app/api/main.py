"""FastAPI 本地后端服务与 REST API。

提供：
- 静态看板托管 (`GET /`, `/static/*`，零外部 CDN 依赖)
- 年级偏好持久化 (`GET / PUT /api/preferences`，大一～大四 / 研一～研三)
- 总览统计 (`GET /api/stats`，支持热读取最新 .env 状态)
- 聚合事件与精选待办流 (`GET /api/events`，含起止日期、年级紧急性重算与适用度过滤)
- 已办结/星标与个人日程时间微调 (`PATCH /api/notices/{curated_id}`)
- 已过滤日常回收站与一键捞回 (`GET /api/recycle-bin`, `POST /api/recycle-bin/{raw_id}/restore`)
- 四大信源水位线状态 (`GET /api/sources`)
- 带进程内互斥锁的手动同步 (`POST /api/sync`) 与一键推送测试 (`POST /api/push/test`)
- RFC 5545 实时日历订阅流 (`GET /api/calendar.ics`，支持 `?starred_only=true`)
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.collectors.base import split_glued_title
from app.collectors.szu_auth import interactive_login_szu_board, terminate_active_login_proc
from app.config_loader import AppConfig, load_config
from app.db.models import (
    PRIORITY_RANK,
    SOURCE_PREFIX_MAP,
    CuratedNotice,
    EventGroup,
    RawNotice,
    SourceState,
    utcnow,
)
from app.db.session import DatabaseManager, parse_datetime_soft
from app.notifier.dispatcher import NotificationDispatcher
from app.notifier.ics_feed import build_ics_from_db, export_ics_file
from app.pipeline.cluster import EventClusterer
from app.pipeline.grade_profile import (
    VALID_GRADES,
    VALID_MAJORS,
    CustomKeywordEvaluation,
    UserPreferences,
    evaluate_custom_keywords,
    evaluate_for_grade,
    evaluate_major_relevance,
    get_preferences_path,
    is_notice_within_keyword_window,
    load_preferences,
    normalize_custom_keywords,
    normalize_keyword_max_age_days,
    save_preferences,
    upgrade_priority_one_tier,
)
from app.pipeline.l3_llm_extractor import (
    FALLBACK_MODEL_NAME,
    compute_earliest_deadline,
    extract_deadlines_heuristic,
    extract_evidence_quote,
    extract_start_and_end_heuristic,
    infer_category_heuristic,
    infer_priority_heuristic,
    normalize_deadline_datetime,
)
from app.pipeline.sync_service import SyncService
from scripts.seed_demo import clear_demo_data

logger = logging.getLogger(__name__)

FILTERED_STATUSES = ("filtered_l1", "filtered_l2", "filtered_l3")


class NoticePatchRequest(BaseModel):
    is_read: bool | None = None
    is_starred: bool | None = None
    is_dismissed: bool | None = None
    apply_to_group: bool = False
    custom_start_at: str | None = None
    custom_deadline_at: str | None = None
    user_note: str | None = None


class PreferencesUpdateRequest(BaseModel):
    grade: str | None = None
    major: str | None = None
    only_suitable: bool | None = None
    custom_keywords: list[str] | None = None
    keyword_max_age_days: int | None = None


class KeywordAlertAckRequest(BaseModel):
    curated_ids: list[int] = Field(default_factory=list)
    ack_all: bool = False


class SyncTriggerRequest(BaseModel):
    sources: list[str] = Field(default_factory=lambda: ["all"])
    skip_llm: bool = False
    no_push: bool = False
    reprocess_fallback: bool = False
    min_priority: str = "P0"
    max_pages: int | None = None


def _iso_or_none(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d %H:%M")


def _compute_days_left(dt: datetime | None, now: datetime) -> tuple[int | None, bool]:
    if dt is None:
        return None, False
    delta_seconds = (dt - now).total_seconds()
    if delta_seconds < 0:
        return int(delta_seconds // 86400), True
    return int(delta_seconds // 86400), False


def _serialize_sources(config: AppConfig, db: DatabaseManager) -> list[dict[str, Any]]:
    with db.session() as session:
        states = {
            st.source_id: st for st in session.scalars(select(SourceState)).all()
        }

    items: list[dict[str, Any]] = []
    for sid, scfg in config.sources.items():
        if not bool(scfg.get("enabled", True)):
            continue
        st = states.get(sid)
        items.append(
            {
                "source_id": sid,
                "source_name": str(scfg.get("name", sid)),
                "short_label": SOURCE_PREFIX_MAP.get(sid, sid),
                "enabled": True,
                "requires_campus_network": bool(scfg.get("requires_campus_network", False)),
                "last_status": st.last_status if st else "never",
                "last_sync_at": _iso_or_none(st.last_sync_at) if st else None,
                "last_success_at": _iso_or_none(st.last_success_at) if st else None,
                "watermark_url": st.watermark_url if st else None,
                "watermark_published_at": st.watermark_published_at if st else None,
                "last_error": st.last_error if st else None,
                "total_fetched": int(st.total_fetched or 0) if st else 0,
            }
        )
    return items


def create_app(
    *,
    config: AppConfig | None = None,
    db: DatabaseManager | None = None,
    sync_service: SyncService | None = None,
    ics_path: Path | str | None = None,
    preferences_path: Path | str | None = None,
) -> FastAPI:
    """创建并配置 FastAPI 应用实例（支持测试依赖注入与生产热读取 .env）。"""
    config_injected = config is not None
    service_injected = sync_service is not None
    app_config = config or load_config()
    db_manager = db or DatabaseManager(app_config.database_url)
    if db is not None:
        db_manager.init_db()
    service = sync_service or SyncService(config=app_config, db=db_manager)

    default_ics_path = (
        Path(ics_path)
        if ics_path is not None
        else (app_config.project_root / "data" / "deadlines.ics")
    )
    prefs_file = (
        Path(preferences_path)
        if preferences_path is not None
        else get_preferences_path(app_config.project_root)
    )
    web_dir = app_config.project_root / "web"
    sync_lock = threading.Lock()
    szu_login_lock = threading.Lock()

    def _live_config() -> AppConfig:
        if config_injected:
            return app_config
        return load_config(project_root=app_config.project_root, reload_env=True)

    def _live_service(live_cfg: AppConfig) -> SyncService:
        if service_injected:
            return service
        return SyncService(config=live_cfg, db=db_manager)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
        db_manager.init_db()
        yield

    application = FastAPI(
        title="NoiseCut · 主动降噪信息监控台",
        version="2.0.0",
        docs_url="/api/docs",
        lifespan=lifespan,
    )

    if web_dir.exists():
        application.mount(
            "/static", StaticFiles(directory=str(web_dir)), name="static"
        )

    application.state.config = app_config
    application.state.db = db_manager
    application.state.sync_service = service
    application.state.sync_lock = sync_lock
    application.state.preferences_path = prefs_file

    @application.get("/", include_in_schema=False)
    def serve_index() -> Response:
        index_file = web_dir / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="前端页面 web/index.html 未找到")
        return FileResponse(str(index_file), media_type="text/html; charset=utf-8")

    @application.get("/api/preferences")
    def get_preferences() -> dict[str, Any]:
        return load_preferences(prefs_file).to_dict()

    @application.put("/api/preferences")
    def update_preferences(body: PreferencesUpdateRequest) -> dict[str, Any]:
        current = load_preferences(prefs_file)
        if body.grade is None:
            grade_code = current.grade
        else:
            grade_code = (body.grade or "all").strip().lower()
            if grade_code not in VALID_GRADES:
                raise HTTPException(
                    status_code=400,
                    detail=f"不支持的年级代码 '{body.grade}'，可选: {', '.join(VALID_GRADES)}",
                )
        if body.major is None:
            major_code = current.major
        else:
            major_code = (body.major or "all").strip().lower()
            if major_code not in VALID_MAJORS:
                raise HTTPException(
                    status_code=400,
                    detail=f"不支持的专业代码 '{body.major}'，可选: {', '.join(VALID_MAJORS)}",
                )
        only_suitable_val = (
            current.only_suitable if body.only_suitable is None else bool(body.only_suitable)
        )
        custom_kws = (
            current.custom_keywords
            if body.custom_keywords is None
            else normalize_custom_keywords(body.custom_keywords)
        )
        kw_age_days = (
            current.keyword_max_age_days
            if body.keyword_max_age_days is None
            else normalize_keyword_max_age_days(body.keyword_max_age_days)
        )
        saved = save_preferences(
            prefs_file,
            UserPreferences(
                grade=grade_code,
                major=major_code,
                only_suitable=only_suitable_val,
                custom_keywords=custom_kws,
                keyword_max_age_days=kw_age_days,
            ),
        )
        return saved.to_dict()

    @application.get("/api/sources")
    def get_sources() -> dict[str, Any]:
        live_cfg = _live_config()
        return {"items": _serialize_sources(live_cfg, db_manager)}

    @application.post("/api/sources/szu_board/login")
    def login_szu_board_interactive(
        force: bool = Query(default=False),
    ) -> dict[str, Any]:
        """唤起本机 Edge/Chrome 可视深大统一认证窗口，用户扫码登录后自动持久化 7 天 CASTGC 并同步公文通。"""
        force_restart = bool(force) if isinstance(force, bool) else False
        acquired = szu_login_lock.acquire(blocking=False)
        if not acquired and force_restart:
            terminate_active_login_proc()
            acquired = szu_login_lock.acquire(timeout=3.0)
        if not acquired:
            raise HTTPException(
                status_code=409,
                detail="深大公文通扫码登录窗口已打开；如屏幕未看到弹窗，可强制重开或直接双击项目目录下的 login_szu_board.bat",
            )
        try:
            live_cfg = _live_config()
            login_res = interactive_login_szu_board(
                live_cfg.project_root, timeout_seconds=180, force=force_restart
            )
            if not login_res.ok:
                return {
                    "ok": False,
                    "message": login_res.message,
                    "cookie_count": login_res.cookie_count,
                    "has_castgc": login_res.has_castgc,
                    "sync": None,
                }

            sync_info: dict[str, Any] | None = None
            if sync_lock.acquire(blocking=False):
                try:
                    live_svc = _live_service(live_cfg)
                    report = live_svc.run_full_pipeline(
                        source_ids=["szu_board"],
                        max_pages=2,
                        no_push=True,
                        ics_path=default_ics_path,
                    )
                    board_summary = report.source_summaries[0] if report.source_summaries else None
                    sync_info = {
                        "status": board_summary.status if board_summary else "ok",
                        "new_total": board_summary.new_total if board_summary else 0,
                        "passed_l2": board_summary.passed_l2 if board_summary else 0,
                        "curated_count": report.l3_result.curated_count,
                        "error_message": board_summary.error_message if board_summary else "",
                    }
                except Exception as sync_exc:
                    logger.exception("深大公文通登录成功但立即同步失败")
                    sync_info = {
                        "status": "error",
                        "new_total": 0,
                        "passed_l2": 0,
                        "curated_count": 0,
                        "error_message": f"凭证已保存，但自动同步遇到异常：{sync_exc}",
                    }
                finally:
                    sync_lock.release()

            return {
                "ok": True,
                "message": login_res.message,
                "cookie_count": login_res.cookie_count,
                "has_castgc": login_res.has_castgc,
                "sync": sync_info,
            }
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("深大公文通一键扫码登录接口异常")
            return {
                "ok": False,
                "message": f"深大公文通扫码登录失败：{exc}",
                "cookie_count": 0,
                "has_castgc": False,
                "sync": None,
            }
        finally:
            szu_login_lock.release()

    @application.get("/api/stats")
    def get_stats() -> dict[str, Any]:
        live_cfg = _live_config()
        prefs = load_preferences(prefs_file)
        now = utcnow()
        soon_cutoff = now + timedelta(days=7)

        with db_manager.session() as session:
            rows = session.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
            ).all()
            groups = {g.id: g for g in session.scalars(select(EventGroup)).all()}

            grouped_members: dict[str, list[tuple[CuratedNotice, RawNotice]]] = {}
            for c, r in rows:
                key = f"g:{c.event_group_id}" if c.event_group_id is not None else f"n:{c.id}"
                grouped_members.setdefault(key, []).append((c, r))

            priority_counts = {"P0": 0, "P1": 0, "P2": 0}
            unread_count = 0
            starred_count = 0
            upcoming_7d = 0
            visible_events = 0
            dismissed_events = 0
            major_matched_count = 0
            keyword_matched_events = 0
            keyword_alerts_count = 0

            for members in grouped_members.values():
                lead_c, lead_r = members[0]
                grp = groups.get(lead_c.event_group_id) if lead_c.event_group_id is not None else None
                base_prio = grp.priority if grp else lead_c.priority
                eff_cat = grp.category if grp else lead_c.category
                canonical_title = grp.canonical_title if grp else lead_c.title
                eff_summary = (grp.summary if grp and grp.summary else lead_c.summary)
                src_ids = {r.source_id for _, r in members}
                member_body_text = "\n".join(
                    (r.content_text or r.summary_snippet or "")[:1500] for _, r in members
                )

                all_dismissed = all(c.is_dismissed for c, _ in members)
                if all_dismissed:
                    dismissed_events += 1
                    continue

                grade_eval = evaluate_for_grade(
                    base_priority=base_prio,
                    category=eff_cat,
                    title=canonical_title,
                    summary=eff_summary or "",
                    target_audience=lead_c.target_audience or "",
                    source_ids=src_ids,
                    grade=prefs.grade,
                )
                major_eval = evaluate_major_relevance(
                    title=canonical_title,
                    summary=eff_summary or "",
                    content=member_body_text,
                    category=eff_cat,
                    major=prefs.major,
                )
                custom_dls = [c.custom_deadline_at for c, _ in members if c.custom_deadline_at is not None]
                eff_dl = (
                    min(custom_dls)
                    if custom_dls
                    else (grp.earliest_deadline if grp and grp.earliest_deadline else lead_c.earliest_deadline)
                )
                _, is_exp = _compute_days_left(eff_dl, now)
                pub_dts = [r.published_dt or parse_datetime_soft(r.published_at) for _, r in members]
                latest_pub_dt = max((d for d in pub_dts if d is not None), default=None)
                latest_pub_str = max((r.published_at or "" for _, r in members), default="")

                kw_window_ok = is_notice_within_keyword_window(
                    is_expired=is_exp,
                    earliest_deadline=eff_dl,
                    published_dt=latest_pub_dt,
                    published_at=latest_pub_str,
                    title=canonical_title,
                    now=now,
                    max_age_days=prefs.keyword_max_age_days,
                )
                kw_eval = (
                    evaluate_custom_keywords(
                        canonical_title,
                        eff_summary or "",
                        member_body_text,
                        custom_keywords=prefs.custom_keywords,
                    )
                    if kw_window_ok
                    else CustomKeywordEvaluation()
                )
                all_read = all(c.is_read for c, _ in members)
                any_starred = any(c.is_starred for c, _ in members)
                if any_starred:
                    starred_count += 1
                if kw_eval.is_match:
                    keyword_matched_events += 1
                if (
                    kw_eval.is_high_match
                    and not all_read
                    and not all(c.web_alert_acked_hash == kw_eval.alert_hash for c, _ in members)
                ):
                    keyword_alerts_count += 1

                if prefs.only_suitable and prefs.grade != "all" and not grade_eval.suitable and not kw_eval.is_high_match:
                    continue

                visible_events += 1
                p = grade_eval.effective_priority
                if major_eval.matched:
                    major_matched_count += 1
                    if major_eval.should_upgrade_priority and grade_eval.suitable:
                        p = upgrade_priority_one_tier(p)
                if kw_eval.is_high_match:
                    p = "P0"
                priority_counts[p] = priority_counts.get(p, 0) + 1
                if not all_read:
                    unread_count += 1

                if eff_dl is not None and now <= eff_dl <= soon_cutoff and not all_read:
                    upcoming_7d += 1

            raw_rows = list(session.scalars(select(RawNotice)).all())
            raw_total = len(raw_rows)
            demo_count = sum(1 for r in raw_rows if bool(r.extra_meta.get("demo")))
            filtered_breakdown: dict[str, int] = {status_key: 0 for status_key in FILTERED_STATUSES}
            for r in raw_rows:
                if r.status in filtered_breakdown:
                    filtered_breakdown[r.status] += 1
            filtered_total = sum(filtered_breakdown.values())
            filter_rate = round((filtered_total / raw_total) * 100, 1) if raw_total else 0.0

        llm_mode = "deepseek" if live_cfg.llm.is_configured else FALLBACK_MODEL_NAME
        push_channels = {
            "pushplus": bool(live_cfg.pushplus_token),
            "email_smtp": live_cfg.smtp.is_configured,
            "wecom_bot": bool(live_cfg.wecom_webhook_url),
            "serverchan": bool(live_cfg.serverchan_sendkey),
        }

        return {
            "important_events": visible_events,
            "important_notices": len(rows),
            "unread_count": unread_count,
            "starred_count": starred_count,
            "dismissed_events": dismissed_events,
            "major_matched_count": major_matched_count,
            "custom_keywords_count": len(prefs.custom_keywords),
            "keyword_matched_events": keyword_matched_events,
            "keyword_alerts_count": keyword_alerts_count,
            "has_demo_data": demo_count > 0,
            "demo_count": demo_count,
            "priority_counts": priority_counts,
            "upcoming_7d_count": upcoming_7d,
            "raw_total": raw_total,
            "filtered_total": filtered_total,
            "filtered_breakdown": filtered_breakdown,
            "filter_rate": filter_rate,
            "llm_mode": llm_mode,
            "llm_model": live_cfg.llm.model if llm_mode == "deepseek" else FALLBACK_MODEL_NAME,
            "push_channels": push_channels,
            "preferences": prefs.to_dict(),
            "site": live_cfg.site,
            "sources": _serialize_sources(live_cfg, db_manager),
        }

    @application.get("/api/events")
    def get_events(
        priority: str | None = Query(default=None),
        category: str | None = Query(default=None),
        source_id: str | None = Query(default=None),
        q: str | None = Query(default=None),
        unread_only: bool = Query(default=False),
        starred_only: bool = Query(default=False),
        include_read: bool = Query(default=True),
        include_dismissed: bool = Query(default=False),
        grade: str | None = Query(default=None),
        major: str | None = Query(default=None),
        only_suitable: bool | None = Query(default=None),
        keyword_only: bool = Query(default=False),
        sort: str = Query(default="deadline"),
    ) -> dict[str, Any]:
        now = utcnow()
        prefs = load_preferences(prefs_file)
        grade_val = grade if isinstance(grade, str) else None
        major_val = major if isinstance(major, str) else None
        keyword_only_val = bool(keyword_only) if isinstance(keyword_only, bool) else False
        active_grade = (grade_val or prefs.grade or "all").strip().lower()
        if active_grade not in VALID_GRADES:
            active_grade = "all"
        active_major = (major_val or prefs.major or "all").strip().lower()
        if active_major not in VALID_MAJORS:
            active_major = "all"
        active_only_suitable = (
            prefs.only_suitable if only_suitable is None else bool(only_suitable)
        )

        with db_manager.session() as session:
            rows = session.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
                .order_by(CuratedNotice.created_at.desc(), CuratedNotice.id.desc())
            ).all()

            groups_map = {g.id: g for g in session.scalars(select(EventGroup)).all()}

        grouped: dict[str, list[tuple[CuratedNotice, RawNotice]]] = {}
        for curated, raw in rows:
            key = (
                f"group-{curated.event_group_id}"
                if curated.event_group_id is not None
                else f"notice-{curated.id}"
            )
            grouped.setdefault(key, []).append((curated, raw))

        events_out: list[dict[str, Any]] = []
        keyword = (q or "").strip().lower()
        prio_filter = (priority or "").strip().upper()
        cat_filter = (category or "").strip()
        src_filter = (source_id or "").strip()

        for key, members in grouped.items():
            lead_curated, lead_raw = members[0]
            group_obj = (
                groups_map.get(lead_curated.event_group_id)
                if lead_curated.event_group_id is not None
                else None
            )

            base_priority = group_obj.priority if group_obj else lead_curated.priority
            eff_category = group_obj.category if group_obj else lead_curated.category
            raw_canonical = group_obj.canonical_title if group_obj else lead_curated.title
            canonical_title = split_glued_title(raw_canonical)[0] or raw_canonical
            eff_summary = (
                group_obj.summary if group_obj and group_obj.summary else lead_curated.summary
            )
            member_source_ids = {r.source_id for _, r in members}
            combined_content_text = "\n".join(
                (r.content_text or r.summary_snippet or "")[:1500] for _, r in members
            )

            grade_eval = evaluate_for_grade(
                base_priority=base_priority,
                category=eff_category,
                title=canonical_title,
                summary=eff_summary or "",
                target_audience=lead_curated.target_audience or "",
                source_ids=member_source_ids,
                grade=active_grade,
            )
            major_eval = evaluate_major_relevance(
                title=canonical_title,
                summary=eff_summary or "",
                content=combined_content_text,
                category=eff_category,
                major=active_major,
            )
            # 合并起止时间（优先采用用户自定义微调日期）
            custom_starts = [c.custom_start_at for c, _ in members if c.custom_start_at is not None]
            raw_starts = [c.start_at for c, _ in members if c.start_at is not None]
            base_start = (
                group_obj.start_at
                if group_obj and group_obj.start_at
                else (min(raw_starts) if raw_starts else None)
            )
            eff_start = min(custom_starts) if custom_starts else base_start

            custom_dls = [c.custom_deadline_at for c, _ in members if c.custom_deadline_at is not None]
            base_earliest = (
                group_obj.earliest_deadline
                if group_obj and group_obj.earliest_deadline
                else lead_curated.earliest_deadline
            )
            eff_earliest = min(custom_dls) if custom_dls else base_earliest
            days_left, is_expired = _compute_days_left(eff_earliest, now)

            pub_dts = [r.published_dt or parse_datetime_soft(r.published_at) for _, r in members]
            latest_pub_dt = max((d for d in pub_dts if d is not None), default=None)
            latest_pub = max((r.published_at or "" for _, r in members), default="")

            kw_window_ok = is_notice_within_keyword_window(
                is_expired=is_expired,
                earliest_deadline=eff_earliest,
                published_dt=latest_pub_dt,
                published_at=latest_pub,
                title=canonical_title,
                now=now,
                max_age_days=prefs.keyword_max_age_days,
            )
            kw_eval = (
                evaluate_custom_keywords(
                    canonical_title,
                    eff_summary or "",
                    combined_content_text,
                    custom_keywords=prefs.custom_keywords,
                )
                if kw_window_ok
                else CustomKeywordEvaluation()
            )
            eff_priority = grade_eval.effective_priority
            major_upgraded = False
            if major_eval.matched and major_eval.should_upgrade_priority and grade_eval.suitable:
                boosted = upgrade_priority_one_tier(eff_priority)
                if PRIORITY_RANK.get(boosted, 9) < PRIORITY_RANK.get(eff_priority, 9):
                    eff_priority = boosted
                    major_upgraded = True
            if kw_eval.is_high_match:
                eff_priority = "P0"

            notes = [c.user_note.strip() for c, _ in members if c.user_note and c.user_note.strip()]
            user_note = notes[0] if notes else ""

            eff_deadlines = (
                group_obj.deadlines
                if group_obj and group_obj.deadlines
                else [
                    {
                        **dl,
                        "source_id": lead_raw.source_id,
                        "source_label": SOURCE_PREFIX_MAP.get(lead_raw.source_id, lead_raw.source_id),
                        "notice_id": lead_curated.id,
                    }
                    for dl in lead_curated.deadlines
                ]
            )

            all_read = all(c.is_read for c, _ in members)
            any_starred = any(c.is_starred for c, _ in members)
            all_dismissed = all(c.is_dismissed for c, _ in members)

            # 不感兴趣软隐藏控制：默认 include_dismissed=False 不展示；勾选后重新并入列表
            if all_dismissed and not include_dismissed:
                continue

            # 筛选条件判定（starred_only 视图下始终展示已星标项，不因年级开关隐藏用户手动收藏项）
            if keyword_only_val and not kw_eval.is_match:
                continue
            if starred_only:
                if not any_starred:
                    continue
            else:
                if active_only_suitable and active_grade != "all" and not grade_eval.suitable and not kw_eval.is_high_match:
                    continue
            if prio_filter and eff_priority != prio_filter:
                continue
            if cat_filter and eff_category != cat_filter:
                continue
            if src_filter and src_filter not in member_source_ids:
                continue
            if unread_only and all_read:
                continue
            if not include_read and all_read:
                continue

            if keyword:
                haystack = " ".join(
                    [
                        canonical_title,
                        eff_summary or "",
                        lead_curated.evidence_quote or "",
                        lead_curated.target_audience or "",
                        user_note,
                        grade_eval.reason_tag,
                        *[c.title for c, _ in members],
                        *[r.department or "" for _, r in members],
                    ]
                ).lower()
                if keyword not in haystack:
                    continue

            child_sources: list[dict[str, Any]] = []
            merged_attachments: list[dict[str, str]] = []
            seen_att_urls: set[str] = set()

            for c, r in members:
                atts = r.attachments
                for att in atts:
                    att_url = str(att.get("url", ""))
                    if att_url and att_url not in seen_att_urls:
                        seen_att_urls.add(att_url)
                        merged_attachments.append(att)
                clean_c_title = split_glued_title(c.title)[0] or c.title
                clean_r_title = split_glued_title(r.title)[0] or r.title
                full_text = (r.content_text or r.summary_snippet or "").strip()
                child_sources.append(
                    {
                        "curated_id": c.id,
                        "raw_notice_id": r.id,
                        "source_id": r.source_id,
                        "source_label": SOURCE_PREFIX_MAP.get(r.source_id, r.source_id),
                        "channel": r.channel or "",
                        "department": r.department or "",
                        "title": clean_c_title,
                        "raw_title": clean_r_title,
                        "url": r.url,
                        "published_at": r.published_at or "",
                        "summary_snippet": (r.summary_snippet or "").strip(),
                        "content_text": full_text,
                        "evidence_quote": c.evidence_quote or "",
                        "start_at": _iso_or_none(c.custom_start_at or c.start_at),
                        "deadlines": c.deadlines,
                        "attachments": atts,
                        "is_read": c.is_read,
                        "is_starred": c.is_starred,
                        "is_dismissed": c.is_dismissed,
                        "llm_model": c.llm_model or "",
                        "push_status": c.push_status,
                    }
                )

            latest_created = max(c.created_at for c, _ in members)
            has_full_text = any(bool(s["content_text"]) for s in child_sources)
            archive_cutoff = now - timedelta(days=120)
            is_stale_archive = bool(
                eff_earliest is None
                and latest_pub_dt is not None
                and latest_pub_dt < archive_cutoff
            )

            events_out.append(
                {
                    "event_key": key,
                    "event_group_id": lead_curated.event_group_id,
                    "primary_curated_id": lead_curated.id,
                    "canonical_title": canonical_title,
                    "priority": eff_priority,
                    "effective_priority": eff_priority,
                    "base_priority": base_priority,
                    "grade_suitable": grade_eval.suitable,
                    "grade_reason_tag": grade_eval.reason_tag,
                    "grade_upgraded": grade_eval.is_upgraded,
                    "grade_downgraded": grade_eval.is_downgraded,
                    "major_matched": major_eval.matched,
                    "major_boost_score": major_eval.boost_score,
                    "major_badge_tag": major_eval.badge_tag,
                    "major_matched_terms": major_eval.matched_terms,
                    "major_upgraded": major_upgraded,
                    "matched_keywords": kw_eval.matched_keywords,
                    "is_keyword_match": kw_eval.is_match,
                    "is_keyword_high_match": kw_eval.is_high_match,
                    "keyword_boost_score": kw_eval.boost_score,
                    "keyword_alert_hash": kw_eval.alert_hash,
                    "has_full_text": has_full_text,
                    "category": eff_category,
                    "summary": eff_summary,
                    "target_audience": lead_curated.target_audience or "",
                    "evidence_quote": lead_curated.evidence_quote or "",
                    "start_at": _iso_or_none(eff_start),
                    "custom_start_at": _iso_or_none(min(custom_starts) if custom_starts else None),
                    "earliest_deadline": _iso_or_none(eff_earliest),
                    "custom_deadline_at": _iso_or_none(min(custom_dls) if custom_dls else None),
                    "user_note": user_note,
                    "days_left": days_left,
                    "is_expired": is_expired,
                    "deadlines": eff_deadlines,
                    "is_read": all_read,
                    "is_starred": any_starred,
                    "is_dismissed": all_dismissed,
                    "source_count": len(child_sources),
                    "sources": child_sources,
                    "attachments": merged_attachments,
                    "published_at": latest_pub,
                    "created_at": _iso_or_none(latest_created),
                    "_sort_earliest": eff_earliest,
                    "_sort_created": latest_created,
                    "_sort_stale_archive": is_stale_archive,
                }
            )

        if sort == "latest":
            events_out.sort(
                key=lambda item: (
                    1 if item["is_dismissed"] else 0,
                    item["is_read"],
                    0 if item["is_keyword_high_match"] else 1,
                    -(item["_sort_created"].timestamp() if item["_sort_created"] else 0),
                    -int(item["major_boost_score"] or 0),
                )
            )
        else:
            def _deadline_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
                dl = item["_sort_earliest"]
                has_upcoming = dl is not None and not item["is_expired"]
                boost = int(item["major_boost_score"] or 0) + int(item["keyword_boost_score"] or 0)
                prio_rank = PRIORITY_RANK.get(item["effective_priority"], 9)
                kw_hi = 0 if item["is_keyword_high_match"] else 1
                created_ts = item["_sort_created"].timestamp() if item["_sort_created"] else 0.0
                if has_upcoming:
                    return (
                        1 if item["is_dismissed"] else 0,
                        1 if item["is_read"] else 0,
                        kw_hi,
                        0 if item["grade_suitable"] else 1,
                        0,
                        dl.timestamp(),
                        prio_rank,
                        -boost,
                        -created_ts,
                    )
                # 桶顺序：1=近期活跃无死线 -> 2=超120天历史归档 -> 3=已截止旧通知
                if item["is_expired"]:
                    bucket = 3
                elif item["_sort_stale_archive"]:
                    bucket = 2
                else:
                    bucket = 1
                return (
                    1 if item["is_dismissed"] else 0,
                    1 if item["is_read"] else 0,
                    kw_hi,
                    0 if item["grade_suitable"] else 1,
                    bucket,
                    prio_rank,
                    -boost,
                    dl.timestamp() if dl is not None else -created_ts,
                    0,
                )

            events_out.sort(key=_deadline_sort_key)

        for item in events_out:
            item.pop("_sort_earliest", None)
            item.pop("_sort_created", None)
            item.pop("_sort_stale_archive", None)

        return {
            "total": len(events_out),
            "grade": active_grade,
            "major": active_major,
            "custom_keywords": prefs.custom_keywords,
            "items": events_out,
        }

    @application.get("/api/keyword-alerts")
    def get_keyword_alerts() -> dict[str, Any]:
        """扫描未办结、未忽略、处于有效时效内且与自定义关注词高度匹配、尚未弹窗确认的通知列表。"""
        now = utcnow()
        prefs = load_preferences(prefs_file)
        if not prefs.custom_keywords:
            return {"total": 0, "keywords": [], "items": []}

        with db_manager.session() as session:
            rows = session.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
                .where(CuratedNotice.is_read.is_(False))
                .where(CuratedNotice.is_dismissed.is_(False))
                .order_by(CuratedNotice.created_at.desc(), CuratedNotice.id.desc())
            ).all()
            groups_map = {g.id: g for g in session.scalars(select(EventGroup)).all()}

        grouped: dict[str, list[tuple[CuratedNotice, RawNotice]]] = {}
        for curated, raw in rows:
            key = (
                f"group-{curated.event_group_id}"
                if curated.event_group_id is not None
                else f"notice-{curated.id}"
            )
            grouped.setdefault(key, []).append((curated, raw))

        alerts: list[dict[str, Any]] = []
        for key, members in grouped.items():
            lead_c, lead_r = members[0]
            grp = (
                groups_map.get(lead_c.event_group_id)
                if lead_c.event_group_id is not None
                else None
            )
            raw_canonical = grp.canonical_title if grp else lead_c.title
            canonical_title = split_glued_title(raw_canonical)[0] or raw_canonical
            eff_summary = (grp.summary if grp and grp.summary else lead_c.summary) or ""
            combined_body = "\n".join(
                (r.content_text or r.summary_snippet or "")[:1500] for _, r in members
            )

            custom_dls = [c.custom_deadline_at for c, _ in members if c.custom_deadline_at is not None]
            eff_dl = (
                min(custom_dls)
                if custom_dls
                else (grp.earliest_deadline if grp and grp.earliest_deadline else lead_c.earliest_deadline)
            )
            _, is_exp = _compute_days_left(eff_dl, now)
            pub_dts = [r.published_dt or parse_datetime_soft(r.published_at) for _, r in members]
            latest_pub_dt = max((d for d in pub_dts if d is not None), default=None)
            latest_pub_str = max((r.published_at or "" for _, r in members), default="")

            if not is_notice_within_keyword_window(
                is_expired=is_exp,
                earliest_deadline=eff_dl,
                published_dt=latest_pub_dt,
                published_at=latest_pub_str,
                title=canonical_title,
                now=now,
                max_age_days=prefs.keyword_max_age_days,
            ):
                continue

            kw_eval = evaluate_custom_keywords(
                canonical_title,
                eff_summary,
                combined_body,
                custom_keywords=prefs.custom_keywords,
            )
            if not kw_eval.is_high_match:
                continue

            # 若组内所有成员均已针对当前命中词哈希确认，则不再重复弹出
            if all(c.web_alert_acked_hash == kw_eval.alert_hash for c, _ in members):
                continue
            alerts.append(
                {
                    "event_key": key,
                    "primary_curated_id": lead_c.id,
                    "curated_ids": [c.id for c, _ in members],
                    "title": canonical_title,
                    "priority": "P0",
                    "category": grp.category if grp else lead_c.category,
                    "summary": eff_summary,
                    "earliest_deadline": _iso_or_none(eff_dl),
                    "url": lead_r.url,
                    "source_label": SOURCE_PREFIX_MAP.get(lead_r.source_id, lead_r.source_id),
                    "published_at": lead_r.published_at or "",
                    "matched_keywords": kw_eval.matched_keywords,
                    "alert_hash": kw_eval.alert_hash,
                    "is_starred": any(c.is_starred for c, _ in members),
                    "_sort_dl": eff_dl.timestamp() if eff_dl else float("inf"),
                }
            )

        alerts.sort(key=lambda item: (item["_sort_dl"], -item["primary_curated_id"]))
        for item in alerts:
            item.pop("_sort_dl", None)

        return {
            "total": len(alerts),
            "keywords": prefs.custom_keywords,
            "items": alerts,
        }

    @application.post("/api/keyword-alerts/ack")
    def ack_keyword_alerts(body: KeywordAlertAckRequest) -> dict[str, Any]:
        """确认网页开屏重点关注词弹窗，按当前命中词哈希防重复弹出。"""
        prefs = load_preferences(prefs_file)
        if not prefs.custom_keywords:
            return {"ok": True, "acked_count": 0}

        target_ids = set(int(cid) for cid in (body.curated_ids or []))
        acked = 0

        with db_manager.session() as session:
            rows = session.execute(
                select(CuratedNotice, RawNotice)
                .join(RawNotice, RawNotice.id == CuratedNotice.raw_notice_id)
                .where(CuratedNotice.is_important.is_(True))
                .where(CuratedNotice.is_read.is_(False))
                .where(CuratedNotice.is_dismissed.is_(False))
            ).all()
            groups_map = {g.id: g for g in session.scalars(select(EventGroup)).all()}

            grouped: dict[str, list[tuple[CuratedNotice, RawNotice]]] = {}
            for curated, raw in rows:
                key = (
                    f"group-{curated.event_group_id}"
                    if curated.event_group_id is not None
                    else f"notice-{curated.id}"
                )
                grouped.setdefault(key, []).append((curated, raw))

            now = utcnow()
            for members in grouped.values():
                member_ids = {c.id for c, _ in members}
                if not body.ack_all and member_ids.isdisjoint(target_ids):
                    continue
                lead_c, _ = members[0]
                grp = (
                    groups_map.get(lead_c.event_group_id)
                    if lead_c.event_group_id is not None
                    else None
                )
                raw_canonical = grp.canonical_title if grp else lead_c.title
                canonical_title = split_glued_title(raw_canonical)[0] or raw_canonical
                eff_summary = (grp.summary if grp and grp.summary else lead_c.summary) or ""
                combined_body = "\n".join(
                    (r.content_text or r.summary_snippet or "")[:1500] for _, r in members
                )
                kw_eval = evaluate_custom_keywords(
                    canonical_title,
                    eff_summary,
                    combined_body,
                    custom_keywords=prefs.custom_keywords,
                )
                if not kw_eval.is_high_match:
                    continue
                for c, _ in members:
                    if c.web_alert_acked_hash != kw_eval.alert_hash:
                        c.web_alert_acked_hash = kw_eval.alert_hash
                        c.updated_at = now
                        acked += 1

        return {"ok": True, "acked_count": acked}

    @application.patch("/api/notices/{curated_id}")
    def patch_notice(curated_id: int, body: NoticePatchRequest) -> dict[str, Any]:
        needs_ics_refresh = False
        with db_manager.session() as session:
            target = session.get(CuratedNotice, curated_id)
            if target is None:
                raise HTTPException(status_code=404, detail=f"未找到精选通知 id={curated_id}")

            targets = [target]
            if body.apply_to_group and target.event_group_id is not None:
                targets = list(
                    session.scalars(
                        select(CuratedNotice).where(
                            CuratedNotice.event_group_id == target.event_group_id
                        )
                    ).all()
                )

            parsed_custom_start: datetime | None = None
            has_custom_start_field = body.custom_start_at is not None
            if has_custom_start_field and body.custom_start_at.strip():
                _, parsed_custom_start = normalize_deadline_datetime(body.custom_start_at)
                if parsed_custom_start is None:
                    raise HTTPException(status_code=400, detail="开始日期格式无法解析，请使用 YYYY-MM-DD HH:MM")

            parsed_custom_dl: datetime | None = None
            has_custom_dl_field = body.custom_deadline_at is not None
            if has_custom_dl_field and body.custom_deadline_at.strip():
                _, parsed_custom_dl = normalize_deadline_datetime(body.custom_deadline_at)
                if parsed_custom_dl is None:
                    raise HTTPException(status_code=400, detail="截止日期格式无法解析，请使用 YYYY-MM-DD HH:MM")

            now = utcnow()
            for item in targets:
                if body.is_read is not None:
                    item.is_read = body.is_read
                if body.is_starred is not None:
                    item.is_starred = body.is_starred
                    if body.is_starred:
                        item.is_dismissed = False
                    needs_ics_refresh = True
                if body.is_dismissed is not None:
                    item.is_dismissed = body.is_dismissed
                    if body.is_dismissed and item.is_starred:
                        item.is_starred = False
                    needs_ics_refresh = True
                if has_custom_start_field:
                    item.custom_start_at = parsed_custom_start
                    needs_ics_refresh = True
                if has_custom_dl_field:
                    item.custom_deadline_at = parsed_custom_dl
                    needs_ics_refresh = True
                if body.user_note is not None:
                    item.user_note = body.user_note.strip() or None
                    needs_ics_refresh = True
                item.updated_at = now

            result = {
                "id": target.id,
                "event_group_id": target.event_group_id,
                "updated_count": len(targets),
                "is_read": target.is_read,
                "is_starred": target.is_starred,
                "is_dismissed": target.is_dismissed,
                "custom_start_at": _iso_or_none(target.custom_start_at),
                "custom_deadline_at": _iso_or_none(target.custom_deadline_at),
                "user_note": target.user_note or "",
            }

        if needs_ics_refresh:
            try:
                export_ics_file(db_manager, default_ics_path)
            except Exception as exc:
                logger.warning("刷新 ICS 文件失败: %s", exc)

        return result

    @application.get("/api/recycle-bin")
    def get_recycle_bin(
        stage: str = Query(default="all"),
        source_id: str | None = Query(default=None),
        q: str | None = Query(default=None),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, Any]:
        with db_manager.session() as session:
            stmt = select(RawNotice)
            if stage in FILTERED_STATUSES:
                stmt = stmt.where(RawNotice.status == stage)
            else:
                stmt = stmt.where(RawNotice.status.in_(FILTERED_STATUSES))

            if source_id:
                stmt = stmt.where(RawNotice.source_id == source_id)

            all_rows = list(
                session.scalars(
                    stmt.order_by(RawNotice.fetched_at.desc(), RawNotice.id.desc())
                ).all()
            )

        kw = (q or "").strip().lower()
        if kw:
            all_rows = [
                r
                for r in all_rows
                if kw in f"{r.title} {r.department or ''} {r.filter_reason or ''}".lower()
            ]

        total = len(all_rows)
        start = (page - 1) * page_size
        page_rows = all_rows[start : start + page_size]

        items = [
            {
                "id": r.id,
                "source_id": r.source_id,
                "source_label": SOURCE_PREFIX_MAP.get(r.source_id, r.source_id),
                "channel": r.channel or "",
                "department": r.department or "",
                "title": r.title,
                "url": r.url,
                "published_at": r.published_at or "",
                "status": r.status,
                "l1_passed": r.l1_passed,
                "l1_reason": r.l1_reason or "",
                "l2_score": r.l2_score,
                "l2_threshold": r.l2_threshold,
                "l2_hits": r.l2_hits,
                "filter_reason": r.filter_reason or r.l1_reason or "",
                "fetched_at": _iso_or_none(r.fetched_at),
            }
            for r in page_rows
        ]
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
        }

    @application.post("/api/recycle-bin/{raw_id}/restore")
    def restore_from_recycle_bin(raw_id: int) -> dict[str, Any]:
        """误拦一键捞回：将被拦截的 RawNotice 恢复为有效 CuratedNotice 并纳入事件流与日历。"""
        live_cfg = _live_config()
        with db_manager.session() as session:
            raw = session.get(RawNotice, raw_id)
            if raw is None:
                raise HTTPException(status_code=404, detail=f"未找到原始通知 id={raw_id}")

            existing = session.scalar(
                select(CuratedNotice).where(CuratedNotice.raw_notice_id == raw.id)
            )
            if existing is not None:
                existing.is_important = True
                existing.is_read = False
                raw.status = "processed_l3"
                raw.filter_reason = None
                curated_id = existing.id
            else:
                body = (raw.content_text or raw.summary_snippet or "").strip()
                ref_dt = raw.published_dt or parse_datetime_soft(raw.published_at) or utcnow()
                combined = f"{raw.title}\n{raw.channel or ''}\n{raw.department or ''}\n{body}"
                start_text, start_dt, range_dls = extract_start_and_end_heuristic(
                    f"{raw.title}\n{body}", ref_dt=ref_dt
                )
                dls = extract_deadlines_heuristic(f"{raw.title}\n{body}", ref_dt=ref_dt)
                dls, earliest = compute_earliest_deadline([*range_dls, *dls], ref_dt=ref_dt)
                category = infer_category_heuristic(combined)
                priority = infer_priority_heuristic(
                    combined,
                    l2_score=float(raw.l2_score or 25.0),
                    earliest_deadline=earliest,
                    ref_dt=ref_dt,
                )
                evidence = extract_evidence_quote(body, title=raw.title)
                summary = f"【回收站手动捞回】{raw.title}"
                if dls:
                    summary += f"（最早截止：{dls[0]['datetime']}）"

                curated = CuratedNotice(
                    raw_notice_id=raw.id,
                    is_important=True,
                    priority=priority,
                    category=category,
                    title=raw.title[:120],
                    summary=summary,
                    target_audience=str(
                        live_cfg.profile.get("name", "土木与交通工程学院本科生、研究生")
                    ),
                    start_at=start_dt,
                    start_at_text=start_text or None,
                    deadlines_json=json.dumps(dls, ensure_ascii=False),
                    earliest_deadline=earliest,
                    evidence_quote=evidence,
                    llm_model="manual-restore",
                    push_status="skipped",
                    is_read=False,
                )
                session.add(curated)
                session.flush()
                raw.status = "processed_l3"
                raw.filter_reason = None
                curated_id = curated.id

        clusterer = EventClusterer(config=live_cfg, db=db_manager, use_llm_check=False)
        clusterer.cluster_unassigned(curated_ids=[curated_id])
        export_ics_file(db_manager, default_ics_path)

        with db_manager.session() as session:
            restored = session.get(CuratedNotice, curated_id)
            assert restored is not None
            return {
                "restored": True,
                "raw_notice_id": raw_id,
                "curated_id": restored.id,
                "event_group_id": restored.event_group_id,
                "title": restored.title,
                "priority": restored.priority,
                "category": restored.category,
                "start_at": _iso_or_none(restored.start_at),
                "earliest_deadline": _iso_or_none(restored.earliest_deadline),
                "deadlines": restored.deadlines,
                "llm_model": restored.llm_model,
            }

    @application.post("/api/sync")
    def trigger_sync(req: SyncTriggerRequest | None = None) -> dict[str, Any]:
        payload = req or SyncTriggerRequest()
        if not sync_lock.acquire(blocking=False):
            raise HTTPException(
                status_code=409, detail="已有同步任务正在运行中，请稍候完成后再试"
            )
        try:
            live_cfg = _live_config()
            live_svc = _live_service(live_cfg)
            report = live_svc.run_full_pipeline(
                source_ids=payload.sources,
                max_pages=payload.max_pages,
                skip_llm=payload.skip_llm,
                reprocess_fallback=payload.reprocess_fallback,
                no_push=payload.no_push,
                min_priority=payload.min_priority,
                ics_path=default_ics_path,
            )
            return {
                "ok": True,
                "sources": [asdict(s) for s in report.source_summaries],
                "l3": asdict(report.l3_result),
                "cluster": asdict(report.cluster_result),
                "dispatch": asdict(report.dispatch_summary),
            }
        finally:
            sync_lock.release()

    @application.post("/api/demo/clear")
    def clear_demo_endpoint() -> dict[str, Any]:
        """一键清空演示数据，准备切换至真实抓取数据。"""
        res = clear_demo_data(db_manager, ics_path=default_ics_path)
        return {"ok": True, **res}

    @application.post("/api/push/test")
    def test_push_channels() -> dict[str, Any]:
        """实时读取最新 .env 推送通道配置并发送连通性测试卡片。"""
        if service_injected:
            return service.dispatcher.send_test_push()
        live_cfg = _live_config()
        dispatcher = NotificationDispatcher(config=live_cfg, db=db_manager)
        return dispatcher.send_test_push()

    @application.get("/api/calendar.ics")
    def get_calendar_ics(starred_only: bool = Query(default=False)) -> Response:
        live_cfg = _live_config()
        cal_name = str(
            live_cfg.site.get("starred_calendar_name" if starred_only else "calendar_name") or ""
        ).strip() or None
        ics_text, _count = build_ics_from_db(
            db_manager, starred_only=starred_only, cal_name=cal_name
        )
        filename = "my_starred_calendar.ics" if starred_only else "deadlines.ics"
        return Response(
            content=ics_text.encode("utf-8"),
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": f'inline; filename="{filename}"',
                "Cache-Control": "no-cache",
            },
        )

    return application


app = create_app()
