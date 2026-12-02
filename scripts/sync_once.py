"""单次开机/手动增量追平全链路同步入口脚本。

用法示例：
    python scripts/sync_once.py
    python scripts/sync_once.py --source szu_ce,cpipc --max-pages 2 --no-push
    python scripts/sync_once.py --reprocess-fallback
    python scripts/sync_once.py --source szu_board --skip-llm --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.collectors.wewe_manager import ensure_wewe_rss_running, is_wewe_rss_built
from app.config_loader import load_config
from app.db.session import DatabaseManager
from app.pipeline.sync_service import PipelineRunReport, SourceSyncSummary, SyncService


def _configure_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="校园与竞赛通知自动抓取及筛选平台 - 全链路增量追平同步工具"
    )
    parser.add_argument(
        "--source",
        action="append",
        help="指定同步的信源（支持逗号分隔或重复传入，如 szu_board,szu_ce,cpipc,wechat_rss 或 all，默认 all）",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="完全跳过 L3 阶段（不运行 DeepSeek 也不运行本地规则回退，仅完成抓取与 L1+L2）",
    )
    parser.add_argument(
        "--reprocess-fallback",
        action="store_true",
        help="在已配置 DeepSeek API Key 时，重跑此前使用 rule-fallback 生成的精筛记录并升级为 DeepSeek 精筛",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="本次同步不向企业微信 / PushPlus / Server酱发送推送（仍刷新本地 ICS 日历）",
    )
    parser.add_argument(
        "--min-priority",
        choices=["P0", "P1", "P2"],
        default="P0",
        help="最低推送优先级（默认 P0，结合年级与专业严选紧急必看；可设为 P1 放宽）",
    )
    parser.add_argument(
        "--ics-path",
        type=str,
        default=None,
        help="自定义导出的 .ics 日历文件路径（默认 data/deadlines.ics）",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="覆盖各信源的最大回溯翻页数（Watermark Catch-up 上限）",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="覆盖数据库 URL（默认读取 .env 中的 DATABASE_URL）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅演练抓取与 L1/L2 筛选统计，不写入数据库及外部推送",
    )
    parser.add_argument(
        "--log-file",
        type=str,
        default=None,
        help="将运行日志同时写入指定 UTF-8 文件（供 Windows 后台静默任务使用）",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出调试级日志",
    )
    return parser


def print_summary_table(summaries: list[SourceSyncSummary]) -> None:
    print("\n" + "=" * 96)
    print("增量追平同步结果汇总（采集 + L1/L2 本地漏斗）")
    print("=" * 96)
    header = (
        f"{'信源':<12} {'状态':<12} {'页数':>4} {'水位线':>6} "
        f"{'新增入库':>8} {'已存在':>6} {'L1拦截':>6} {'L2拦截':>6} {'待L3放行':>8} {'抓详情':>6}"
    )
    print(header)
    print("-" * 96)

    totals = {
        "new_total": 0,
        "skipped_existing": 0,
        "filtered_l1": 0,
        "filtered_l2": 0,
        "passed_l2": 0,
        "detail_fetched": 0,
    }
    for s in summaries:
        wm = "命中" if s.stopped_by_watermark else "-"
        print(
            f"{s.source_id:<12} {s.status:<12} {s.pages_fetched:>4} {wm:>6} "
            f"{s.new_total:>8} {s.skipped_existing:>6} {s.filtered_l1:>6} "
            f"{s.filtered_l2:>6} {s.passed_l2:>8} {s.detail_fetched:>6}"
        )
        if s.error_message:
            print(f"    └─ 提示/告警: {s.error_message}")
        totals["new_total"] += s.new_total
        totals["skipped_existing"] += s.skipped_existing
        totals["filtered_l1"] += s.filtered_l1
        totals["filtered_l2"] += s.filtered_l2
        totals["passed_l2"] += s.passed_l2
        totals["detail_fetched"] += s.detail_fetched

    print("-" * 96)
    print(
        f"{'合计':<12} {'-':<12} {'-':>4} {'-':>6} "
        f"{totals['new_total']:>8} {totals['skipped_existing']:>6} "
        f"{totals['filtered_l1']:>6} {totals['filtered_l2']:>6} "
        f"{totals['passed_l2']:>8} {totals['detail_fetched']:>6}"
    )
    print("=" * 96)


def print_stage2_report(report: PipelineRunReport) -> None:
    l3 = report.l3_result
    cl = report.cluster_result
    ds = report.dispatch_summary

    print("阶段二处理结果（L3 精筛 + 跨平台聚合 + 推送与 ICS 日历）")
    print("-" * 96)
    print(
        f"L3 精筛   | 模式: {l3.mode:<13} | 待处理: {l3.total_candidates} | "
        f"入选重要: {l3.curated_count} | L3剔除: {l3.filtered_l3_count} | "
        f"回退升级: {l3.upgraded_fallback_count} | 异常: {l3.error_count}"
    )
    print(
        f"事件聚合  | 处理条数: {cl.processed} | 新建事件组: {cl.created_groups} | "
        f"归并至已有事件: {cl.merged_into_existing} | LLM复核: {cl.llm_verified}"
    )
    if ds.channel_results:
        ch_desc = ", ".join(
            f"{r.channel}={'成功' if r.success else ('跳过' if r.skipped else '失败:' + r.message)}"
            for r in ds.channel_results
        )
    else:
        ch_desc = ds.push_skipped_reason or "无推送动作"
    print(
        f"消息推送  | 待推事件组: {ds.pending_eligible} | 本次已推: {ds.pushed_count} | "
        f"关注词独立强推: {ds.keyword_pushed_count} | 星标48h预警: {ds.starred_reminded_count} | "
        f"旧文跳过: {ds.skipped_old} | 非适用跳过: {ds.skipped_unsuitable} | "
        f"低优跳过: {ds.skipped_below_priority} | 授权告警: {ds.auth_alerts_count}"
    )
    print(f"          | 通道状态: {ch_desc}")
    if ds.ics_path:
        print(f"ICS 日历  | 导出事件数: {ds.ics_event_count} | 输出路径: {ds.ics_path}")
    print("=" * 96)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    config = load_config()
    log_level = (
        logging.DEBUG
        if args.verbose
        else getattr(logging, config.log_level, logging.INFO)
    )
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if args.log_file:
        log_path = Path(args.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )

    db_url = args.db_url or config.database_url
    if (
        args.dry_run
        and db_url.startswith("sqlite:///")
        and not db_url.startswith("sqlite:///:memory:")
    ):
        db_file = Path(db_url[len("sqlite:///") :])
        if not db_file.exists():
            db_url = "sqlite:///:memory:"
    db = DatabaseManager(db_url)
    if not args.dry_run:
        db.init_db()

    # 若配置了本地 wewe-rss 聚合源且已构建，自动在后台无窗口保活拉起后再同步
    if (
        not args.dry_run
        and is_wewe_rss_built(PROJECT_ROOT)
        and any("127.0.0.1:4000" in u or "localhost:4000" in u for u in config.wechat_rss_urls)
    ):
        ensure_wewe_rss_running(PROJECT_ROOT, wait_seconds=12.0)

    service = SyncService(config=config, db=db)
    report = service.run_full_pipeline(
        source_ids=args.source,
        max_pages=args.max_pages,
        skip_llm=args.skip_llm,
        reprocess_fallback=args.reprocess_fallback,
        no_push=args.no_push,
        min_priority=args.min_priority,
        ics_path=args.ics_path,
        dry_run=args.dry_run,
    )
    print_summary_table(report.source_summaries)
    print_stage2_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
