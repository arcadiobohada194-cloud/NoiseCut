"""全链路增量追平同步编排服务：
采集 -> L1 硬过滤 -> L2 规则打分 -> 按需详情抓取 -> L3 精筛 -> EventGroup 聚合 -> 推送 + ICS 导出。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.collectors import COLLECTOR_REGISTRY, BaseCollector, CollectorResult
from app.config_loader import AppConfig
from app.db.models import RawNotice
from app.db.session import DatabaseManager, parse_datetime_soft
from app.notifier.dispatcher import DispatchSummary, NotificationDispatcher
from app.pipeline.cluster import ClusterBatchResult, EventClusterer
from app.pipeline.grade_profile import get_preferences_path, load_preferences
from app.pipeline.l1_meta_filter import L1MetaFilter
from app.pipeline.l2_rule_scorer import L2RuleScorer
from app.pipeline.l3_llm_extractor import L3BatchResult, L3Extractor
from app.pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)


@dataclass
class SourceSyncSummary:
    """单个信源单次同步统计指标。"""

    source_id: str
    source_name: str
    status: str
    pages_fetched: int = 0
    stopped_by_watermark: bool = False
    new_total: int = 0
    skipped_existing: int = 0
    filtered_l1: int = 0
    filtered_l2: int = 0
    passed_l2: int = 0
    detail_fetched: int = 0
    error_message: str | None = None


@dataclass
class PipelineRunReport:
    """单次全链路同步运行汇总报告（采集 + L3 + 聚类 + 推送 + ICS）。"""

    source_summaries: list[SourceSyncSummary] = field(default_factory=list)
    l3_result: L3BatchResult = field(default_factory=L3BatchResult)
    cluster_result: ClusterBatchResult = field(default_factory=ClusterBatchResult)
    dispatch_summary: DispatchSummary = field(default_factory=DispatchSummary)


class SyncService:
    """统筹四大信源的增量回溯抓取、三级漏斗筛选、跨平台聚类与消息触达。"""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        *,
        collectors: dict[str, BaseCollector] | None = None,
        llm_client: LLMClient | None = None,
        l3_extractor: L3Extractor | None = None,
        clusterer: EventClusterer | None = None,
        dispatcher: NotificationDispatcher | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.l1_filter = L1MetaFilter(config.keywords)
        self.l2_scorer = L2RuleScorer(config.keywords)
        self.llm_client = llm_client or LLMClient(config.llm)
        self.l3_extractor = l3_extractor or L3Extractor(
            config=config, db=db, llm_client=self.llm_client
        )
        self.clusterer = clusterer or EventClusterer(
            config=config, db=db, llm_client=self.llm_client
        )
        self.dispatcher = dispatcher or NotificationDispatcher(config=config, db=db)
        self._custom_collectors = collectors or {}

    def _build_collector(self, source_id: str) -> BaseCollector:
        if source_id in self._custom_collectors:
            return self._custom_collectors[source_id]
        cls = COLLECTOR_REGISTRY.get(source_id)
        if cls is None:
            raise ValueError(f"Unsupported source_id: {source_id}")
        source_cfg = self.config.get_source_config(source_id)
        return cls(source_cfg)

    def resolve_source_ids(self, requested: list[str] | None = None) -> list[str]:
        if not requested or requested == ["all"]:
            return [
                sid
                for sid, cfg in self.config.sources.items()
                if cfg.get("enabled", True) and sid in COLLECTOR_REGISTRY
            ]
        resolved: list[str] = []
        for raw in requested:
            for part in raw.split(","):
                sid = part.strip()
                if not sid:
                    continue
                if sid == "all":
                    return self.resolve_source_ids(["all"])
                if sid not in COLLECTOR_REGISTRY:
                    raise ValueError(
                        f"未知信源 '{sid}'，可选信源: {', '.join(COLLECTOR_REGISTRY.keys())}"
                    )
                if sid not in resolved:
                    resolved.append(sid)
        return resolved

    def sync_source(
        self,
        source_id: str,
        *,
        max_pages: int | None = None,
        dry_run: bool = False,
    ) -> SourceSyncSummary:
        """执行单个信源的增量同步与 L1/L2 漏斗落库。"""
        collector = self._build_collector(source_id)
        owns_collector = source_id not in self._custom_collectors

        try:
            existing_hashes = self.db.get_existing_url_hashes(source_id=source_id)
            col_result: CollectorResult = collector.fetch_incremental(
                existing_url_hashes=existing_hashes,
                max_pages=max_pages,
            )

            summary = SourceSyncSummary(
                source_id=source_id,
                source_name=col_result.source_name,
                status=col_result.status,
                pages_fetched=col_result.pages_fetched,
                stopped_by_watermark=col_result.stopped_by_watermark,
                skipped_existing=col_result.skipped_existing,
                error_message=col_result.error_message,
            )

            if col_result.status != "ok" and not col_result.notices:
                if not dry_run:
                    self.db.update_source_state(
                        source_id=source_id,
                        source_name=col_result.source_name,
                        status=col_result.status,
                        error_message=col_result.error_message,
                        fetched_delta=0,
                    )
                return summary

            prefs = load_preferences(get_preferences_path(self.config.project_root))
            inserted_count = 0
            for notice in col_result.notices:
                l1_res = self.l1_filter.evaluate(
                    notice, custom_keywords=prefs.custom_keywords
                )
                if not l1_res.passed:
                    summary.filtered_l1 += 1
                    row = self._build_raw_notice(
                        notice=notice,
                        l1_passed=False,
                        l1_bonus=0.0,
                        l1_reason=l1_res.reason,
                        l2_score=None,
                        l2_threshold=None,
                        l2_passed=False,
                        l2_hits=l1_res.matched_rules,
                        status="filtered_l1",
                        filter_reason=l1_res.reason,
                    )
                else:
                    l2_res = self.l2_scorer.score(
                        notice,
                        l1_bonus=l1_res.score_bonus,
                        l1_rules=l1_res.matched_rules,
                        major=prefs.major,
                        custom_keywords=prefs.custom_keywords,
                    )
                    if not l2_res.passed:
                        summary.filtered_l2 += 1
                        reason = f"L2得分不足 ({l2_res.score:g} < {l2_res.threshold:g})"
                        row = self._build_raw_notice(
                            notice=notice,
                            l1_passed=True,
                            l1_bonus=l1_res.score_bonus,
                            l1_reason=l1_res.reason,
                            l2_score=l2_res.score,
                            l2_threshold=l2_res.threshold,
                            l2_passed=False,
                            l2_hits=l2_res.hits,
                            status="filtered_l2",
                            filter_reason=reason,
                        )
                    else:
                        if not notice.content_text:
                            collector.fetch_detail(notice)
                            summary.detail_fetched += 1
                        summary.passed_l2 += 1
                        row = self._build_raw_notice(
                            notice=notice,
                            l1_passed=True,
                            l1_bonus=l1_res.score_bonus,
                            l1_reason=l1_res.reason,
                            l2_score=l2_res.score,
                            l2_threshold=l2_res.threshold,
                            l2_passed=True,
                            l2_hits=l2_res.hits,
                            status="pending_l3",
                            filter_reason=None,
                        )

                if not dry_run:
                    if self._insert_raw_notice_idempotent(row):
                        inserted_count += 1
                else:
                    inserted_count += 1

            summary.new_total = inserted_count

            if not dry_run:
                self.db.update_source_state(
                    source_id=source_id,
                    source_name=col_result.source_name,
                    status=col_result.status,
                    watermark_url=col_result.watermark_url,
                    watermark_published_at=col_result.watermark_published_at,
                    error_message=col_result.error_message,
                    fetched_delta=inserted_count,
                )

            return summary
        finally:
            if owns_collector:
                collector.close()

    def sync_all(
        self,
        source_ids: list[str] | None = None,
        *,
        max_pages: int | None = None,
        skip_llm: bool = False,
        dry_run: bool = False,
    ) -> list[SourceSyncSummary]:
        """依次执行多个信源的采集与 L1/L2 同步，单个信源离线绝不阻断其余信源。"""
        targets = self.resolve_source_ids(source_ids)
        summaries: list[SourceSyncSummary] = []

        for sid in targets:
            try:
                summary = self.sync_source(sid, max_pages=max_pages, dry_run=dry_run)
            except Exception as exc:
                logger.exception("[%s] 同步过程中发生未捕获异常", sid)
                source_name = str(self.config.sources.get(sid, {}).get("name", sid))
                summary = SourceSyncSummary(
                    source_id=sid,
                    source_name=source_name,
                    status="error",
                    error_message=str(exc),
                )
            summaries.append(summary)

        if skip_llm:
            logger.info("已指定 --skip-llm，跳过 L3 语义精筛阶段。")
        return summaries

    def run_full_pipeline(
        self,
        source_ids: list[str] | None = None,
        *,
        max_pages: int | None = None,
        skip_llm: bool = False,
        reprocess_fallback: bool = False,
        no_push: bool = False,
        min_priority: str = "P0",
        ics_path: Path | str | None = None,
        dry_run: bool = False,
    ) -> PipelineRunReport:
        """执行完整流水线：采集 -> L1/L2 -> 详情 -> L3 精筛 -> EventGroup 聚合 -> 推送 + ICS。"""
        source_summaries = self.sync_all(
            source_ids=source_ids,
            max_pages=max_pages,
            skip_llm=skip_llm,
            dry_run=dry_run,
        )
        report = PipelineRunReport(source_summaries=source_summaries)

        if dry_run:
            report.l3_result = L3BatchResult(mode="skipped")
            report.dispatch_summary = DispatchSummary(
                push_skipped_reason="dry-run 模式跳过 L3 落库、推送与 ICS 写入"
            )
            return report

        # 1. L3 DeepSeek / 本地启发式回退精筛
        report.l3_result = self.l3_extractor.process_pending(
            skip_llm=skip_llm,
            reprocess_fallback=reprocess_fallback,
        )

        # 2. 跨平台同一通知/赛事聚合
        report.cluster_result = self.clusterer.cluster_unassigned()

        # 3. 收集授权失效告警（如 wechat_rss 扫码失效）并执行推送 + ICS 刷新
        auth_alerts = [
            f"[{s.source_name}] {s.error_message or '授权/登录态失效，请重新扫码登录'}"
            for s in source_summaries
            if s.status == "auth_expired"
        ]
        self.dispatcher.min_priority = min_priority.upper()
        report.dispatch_summary = self.dispatcher.dispatch(
            auth_alerts=auth_alerts,
            send_push=not no_push,
            export_ics=True,
            ics_path=ics_path,
        )
        return report

    def _build_raw_notice(
        self,
        *,
        notice: Any,
        l1_passed: bool,
        l1_bonus: float,
        l1_reason: str,
        l2_score: float | None,
        l2_threshold: float | None,
        l2_passed: bool | None,
        l2_hits: list[str],
        status: str,
        filter_reason: str | None,
    ) -> RawNotice:
        return RawNotice(
            url_hash=notice.url_hash,
            source_id=notice.source_id,
            channel=notice.channel or None,
            department=notice.department or None,
            title=notice.title,
            url=notice.url,
            published_at=notice.published_at or None,
            published_dt=parse_datetime_soft(notice.published_at),
            summary_snippet=notice.summary_snippet or None,
            content_text=notice.content_text or None,
            content_html=notice.content_html or None,
            attachments_json=json.dumps(
                notice.attachments_as_dicts(), ensure_ascii=False
            ),
            extra_meta_json=json.dumps(notice.extra_meta, ensure_ascii=False),
            l1_passed=l1_passed,
            l1_score_bonus=l1_bonus,
            l1_reason=l1_reason,
            l2_score=l2_score,
            l2_threshold=l2_threshold,
            l2_passed=l2_passed,
            l2_hits_json=json.dumps(l2_hits, ensure_ascii=False),
            status=status,
            filter_reason=filter_reason,
        )

    def _insert_raw_notice_idempotent(self, row: RawNotice) -> bool:
        """按 url_hash 幂等写入 raw_notices，若已存在则跳过返回 False。"""
        with self.db.session() as db:
            exists = db.scalar(
                select(RawNotice.id).where(RawNotice.url_hash == row.url_hash)
            )
            if exists is not None:
                return False
            db.add(row)
            return True
