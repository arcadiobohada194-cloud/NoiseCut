"""L1/L2 流水线、DeepSeek 客户端底座与 SyncService 端到端离线单元测试。"""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select

from app.collectors.base import BaseCollector, FetchedNotice, ListPageResult
from app.config_loader import AppConfig, LLMConfig
from app.db.models import RawNotice
from app.db.session import DatabaseManager
from app.pipeline.llm_client import LLMClient, extract_json_object
from app.pipeline.sync_service import SyncService


class MockSourceCollector(BaseCollector):
    def __init__(
        self,
        source_id: str,
        notices: list[FetchedNotice],
        *,
        fail_offline: bool = False,
    ) -> None:
        self.source_id = source_id
        super().__init__({"name": f"Mock-{source_id}", "max_pages": 1})
        self._notices = notices
        self._fail_offline = fail_offline
        self.detail_called_urls: list[str] = []

    def fetch_list_page(
        self,
        page: int,
        channel_cfg: dict[str, Any],
        next_url: str | None = None,
    ) -> ListPageResult:
        if self._fail_offline:
            raise httpx.ConnectTimeout("simulated campus network timeout")
        return ListPageResult(items=self._notices if page == 1 else [], has_next=False)

    def fetch_detail(self, notice: FetchedNotice) -> FetchedNotice:
        self.detail_called_urls.append(notice.url)
        notice.content_text = f"【已拉取正文】{notice.title} 截止日期2026年4月20日。"
        return notice


def test_sync_pipeline_l1_l2_zero_detail_requests_and_idempotency(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    l1_blocked = FetchedNotice(
        source_id="szu_board",
        department="后勤保障部",
        title="关于粤海校区南区教学楼停水检修的通知",
        url="https://www1.szu.edu.cn/board/view.asp?id=1",
        published_at="2026-03-10",
    )
    l2_blocked = FetchedNotice(
        source_id="szu_ce",
        department="土木与交通工程学院",
        title="【喜报】我院学子在第十七届全国大学生结构设计竞赛中斩获一等奖！",
        url="https://ce.szu.edu.cn/info/1025/2.htm",
        published_at="2026-03-11",
    )
    l2_passed = FetchedNotice(
        source_id="szu_ce",
        department="土木与交通工程学院",
        title="关于开展2026年“金种子”创新创业项目选拔申报的通知",
        url="https://ce.szu.edu.cn/info/1025/3.htm",
        published_at="2026-03-12",
    )

    board_col = MockSourceCollector("szu_board", [l1_blocked])
    ce_col = MockSourceCollector("szu_ce", [l2_blocked, l2_passed])

    service = SyncService(
        config=app_config,
        db=temp_db,
        collectors={"szu_board": board_col, "szu_ce": ce_col},
    )

    summaries = service.sync_all(source_ids=["szu_board", "szu_ce"], skip_llm=True)
    by_id = {s.source_id: s for s in summaries}

    # L1 拦截：零详情页请求
    assert by_id["szu_board"].filtered_l1 == 1
    assert board_col.detail_called_urls == []

    # L2 拦截也不请求详情页，仅 L2 放行条目才拉取正文
    assert by_id["szu_ce"].filtered_l2 == 1
    assert by_id["szu_ce"].passed_l2 == 1
    assert ce_col.detail_called_urls == [l2_passed.url]

    with temp_db.session() as db:
        rows = {r.url: r for r in db.scalars(select(RawNotice)).all()}
        assert rows[l1_blocked.url].status == "filtered_l1"
        assert rows[l1_blocked.url].content_text is None
        assert rows[l2_blocked.url].status == "filtered_l2"
        assert rows[l2_blocked.url].content_text is None
        assert any("-45 喜报" in hit for hit in rows[l2_blocked.url].l2_hits)
        assert rows[l2_passed.url].status == "pending_l3"
        assert "已拉取正文" in (rows[l2_passed.url].content_text or "")

    # 二次同步应幂等去重（不重复入库，也不再触发详情抓取）
    ce_col.detail_called_urls.clear()
    summaries_second = service.sync_all(source_ids=["szu_board", "szu_ce"], skip_llm=True)
    assert all(s.new_total == 0 for s in summaries_second)
    assert ce_col.detail_called_urls == []


def test_offline_source_does_not_block_other_sources(
    app_config: AppConfig, temp_db: DatabaseManager
) -> None:
    offline_board = MockSourceCollector("szu_board", [], fail_offline=True)
    ok_cpipc = MockSourceCollector(
        "cpipc",
        [
            FetchedNotice(
                source_id="cpipc",
                channel="研创网资讯|智慧城市",
                department="组委会",
                title="第十二届中国研究生智慧城市技术与创意设计大赛参赛报名通知",
                url="https://cpipc.acge.org.cn/cw/detail/999",
                published_at="2026-04-01",
            )
        ],
    )

    service = SyncService(
        config=app_config,
        db=temp_db,
        collectors={"szu_board": offline_board, "cpipc": ok_cpipc},
    )
    summaries = service.sync_all(source_ids=["szu_board", "cpipc"], skip_llm=True)
    by_id = {s.source_id: s for s in summaries}
    assert by_id["szu_board"].status == "offline"
    assert by_id["cpipc"].status == "ok"
    assert by_id["cpipc"].passed_l2 == 1


def test_llm_client_safe_skip_and_mocked_json_mode() -> None:
    # 1. 未配置 Key 时安全跳过
    unconfigured = LLMClient(LLMConfig(provider="deepseek", api_key=""))
    assert not unconfigured.is_configured
    resp = unconfigured.chat_json("sys", "user")
    assert resp.skipped is True
    assert resp.data is None

    # 2. Markdown 围栏 JSON 提取健壮性
    parsed = extract_json_object('```json\n{"is_important": true, "priority": "P0"}\n```')
    assert parsed["is_important"] is True
    assert parsed["priority"] == "P0"

    # 3. httpx JSON mode 模拟 DeepSeek API 返回
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["Authorization"] == "Bearer sk-test-deepseek"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": '{"is_important": true, "priority": "P0", "category": "奖助评优"}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    client = LLMClient(
        LLMConfig(
            provider="deepseek",
            base_url="https://api.deepseek.com",
            model="deepseek-chat",
            api_key="sk-test-deepseek",
        ),
        http_client=mock_http,
        use_httpx=True,
    )
    ok_resp = client.chat_json("system prompt", "user prompt")
    assert ok_resp.ok is True
    assert ok_resp.data is not None
    assert ok_resp.data["priority"] == "P0"
    assert ok_resp.prompt_tokens == 120
    assert ok_resp.completion_tokens == 45
