"""水位线增量回溯翻页与 SQLite 幂等去重、表结构完整性单元测试。"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from app.collectors.base import BaseCollector, FetchedNotice, ListPageResult
from app.db.models import CuratedNotice, EventGroup, RawNotice, SourceState
from app.db.session import DatabaseManager, compute_url_hash


class DummyPagedCollector(BaseCollector):
    source_id = "dummy"

    def __init__(self, pages: dict[int, list[FetchedNotice]]) -> None:
        super().__init__({"name": "模拟分页信源", "max_pages": 5})
        self._pages = pages
        self.requested_pages: list[int] = []

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        self.requested_pages.append(page)
        items = self._pages.get(page, [])
        has_next = (page + 1) in self._pages
        return ListPageResult(items=items, has_next=has_next)


def test_watermark_catchup_stops_on_known_url_and_skips_pinned() -> None:
    pinned_old = FetchedNotice(
        source_id="dummy",
        title="[置顶] 长期置顶办事指南",
        url="https://example.edu/notice/pinned",
        published_at="2025-09-01",
        extra_meta={"is_pinned": True},
    )
    n1 = FetchedNotice(
        source_id="dummy",
        title="最新通知1",
        url="https://example.edu/notice/105",
        published_at="2026-03-20",
    )
    n2 = FetchedNotice(
        source_id="dummy",
        title="次新通知2",
        url="https://example.edu/notice/104",
        published_at="2026-03-19",
    )
    n3_known = FetchedNotice(
        source_id="dummy",
        title="上次已抓过的水位线通知",
        url="https://example.edu/notice/103",
        published_at="2026-03-18",
    )
    n4_older = FetchedNotice(
        source_id="dummy",
        title="更旧的历史通知",
        url="https://example.edu/notice/102",
        published_at="2026-03-17",
    )
    n5_page3 = FetchedNotice(
        source_id="dummy",
        title="第3页历史通知（不应被请求）",
        url="https://example.edu/notice/101",
        published_at="2026-03-16",
    )

    collector = DummyPagedCollector(
        {
            1: [pinned_old, n1],
            2: [n2, n3_known, n4_older],
            3: [n5_page3],
        }
    )

    # 数据库已有置顶帖 + n3_known 水位线
    existing = {pinned_old.url_hash, n3_known.url_hash}
    result = collector.fetch_incremental(existing_url_hashes=existing, max_pages=5)

    assert result.status == "ok"
    assert result.stopped_by_watermark is True
    # 置顶帖不应打断翻页，第2页命中 n3_known 后立即停止，第3页绝不请求
    assert collector.requested_pages == [1, 2]
    assert [item.url for item in result.notices] == [n1.url, n2.url]
    assert result.watermark_url == n1.url
    assert result.skipped_existing == 2


def test_sqlite_schema_stage2_readiness_and_source_state(temp_db: DatabaseManager) -> None:
    # 1. 验证 SourceState 更新
    state = temp_db.update_source_state(
        source_id="szu_ce",
        source_name="深大土木学院官网",
        status="ok",
        watermark_url="https://ce.szu.edu.cn/info/1025/9001.htm",
        watermark_published_at="2026-03-15",
        fetched_delta=3,
    )
    assert state.total_fetched == 3
    assert state.watermark_url == "https://ce.szu.edu.cn/info/1025/9001.htm"

    # 2. 验证 RawNotice / EventGroup / CuratedNotice 关联表可直接无损读写（供阶段二使用）
    url = "https://ce.szu.edu.cn/info/1025/9001.htm"
    with temp_db.session() as db:
        raw = RawNotice(
            url_hash=compute_url_hash(url),
            source_id="szu_ce",
            channel="参赛信息",
            department="土木与交通工程学院",
            title="2026年结构设计竞赛校内选拔赛报名通知",
            url=url,
            published_at="2026-03-15",
            l1_passed=True,
            l1_score_bonus=12.0,
            l2_score=50.0,
            l2_threshold=15.0,
            l2_passed=True,
            l2_hits_json=json.dumps(["+12 重点单位:土木与交通工程学院", "+22 结构设计竞赛"], ensure_ascii=False),
            status="pending_l3",
        )
        db.add(raw)
        db.flush()

        group = EventGroup(
            canonical_title="2026年全国大学生结构设计竞赛",
            category="学科竞赛",
            priority="P0",
            deadlines_json=json.dumps([{"label": "校内选拔截止", "datetime": "2026-04-10 17:00"}], ensure_ascii=False),
        )
        db.add(group)
        db.flush()

        curated = CuratedNotice(
            raw_notice_id=raw.id,
            event_group_id=group.id,
            is_important=True,
            priority="P0",
            category="学科竞赛",
            title=raw.title,
            summary="土木学院结构设计竞赛校内选拔开启报名。",
            target_audience="土木与交通工程学院本科生、研究生",
            deadlines_json=group.deadlines_json,
            evidence_quote="请于2026年4月10日17:00前提交报名表。",
            push_status="pending",
        )
        db.add(curated)

    with temp_db.session() as db:
        loaded_state = db.get(SourceState, "szu_ce")
        assert loaded_state is not None and loaded_state.last_status == "ok"
        loaded_curated = db.scalar(select(CuratedNotice))
        assert loaded_curated is not None
        assert loaded_curated.priority == "P0"
        assert loaded_curated.evidence_quote == "请于2026年4月10日17:00前提交报名表。"
        assert loaded_curated.deadlines[0]["label"] == "校内选拔截止"
        assert loaded_curated.event_group is not None
        assert loaded_curated.event_group.canonical_title == "2026年全国大学生结构设计竞赛"
