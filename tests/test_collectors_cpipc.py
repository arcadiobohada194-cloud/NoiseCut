"""中国研究生创新实践系列大赛 (cpipc) 采集器离线单元测试。"""

from __future__ import annotations

import httpx

from app.collectors.cpipc import CpipcCollector


def test_cpipc_json_api_pagination_and_focus_tracks() -> None:
    page1_payload = {
        "code": 200,
        "data": {
            "pages": 2,
            "records": [
                {
                    "id": 101,
                    "title": "第十二届中国研究生智慧城市技术与创意设计大赛参赛报名通知",
                    "publishTime": "2026-04-01 10:00:00",
                    "summary": "欢迎各培养单位研究生报名参赛，报名截止7月20日。",
                    "categoryName": "赛事公告",
                },
                {
                    "id": 102,
                    "title": "第二十三届中国研究生数学建模竞赛报名通知",
                    "publishTime": "2026-03-28",
                    "summary": "研创网系统填报开启。",
                    "categoryName": "赛事公告",
                },
            ],
        },
    }
    page2_payload = {
        "code": 200,
        "data": {
            "pages": 2,
            "records": [
                {
                    "id": 103,
                    "title": "中国研究生工程建造与智能机器人专题赛通知",
                    "publishTime": "2026-03-20",
                    "categoryName": "赛事公告",
                }
            ],
        },
    }
    detail_payload = {
        "code": 200,
        "data": {
            "content": "<p>大赛报名截止时间为2026年7月20日17:00。</p><a href='/files/rules.pdf'>大赛章程.pdf</a>"
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "cw/hp/1" in str(request.url):
            page = request.url.params.get("page", "1")
            return httpx.Response(
                200,
                json=page1_payload if page == "1" else page2_payload,
            )
        if "cw/detail/101" in str(request.url):
            return httpx.Response(200, json=detail_payload)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = CpipcCollector(
        {
            "name": "中国研究生创新实践系列大赛",
            "base_url": "https://cpipc.acge.org.cn/",
            "api_url": "https://cpipc.acge.org.cn/cw/hp/1",
            "max_pages": 3,
            "focus_tracks": ["智慧城市", "数学建模", "工程建造", "机器人"],
        },
        http_client=client,
    )

    res = collector.fetch_incremental(max_pages=3)
    assert res.status == "ok"
    assert res.pages_fetched == 2
    assert len(res.notices) == 3

    assert res.notices[0].extra_meta["matched_tracks"] == ["智慧城市"]
    assert "智慧城市" in res.notices[0].channel
    assert res.notices[0].url == "https://cpipc.acge.org.cn/cw/detail/101"
    assert set(res.notices[2].extra_meta["matched_tracks"]) == {"工程建造", "机器人"}

    detail = collector.fetch_detail(res.notices[0])
    assert "2026年7月20日17:00" in detail.content_text
    assert len(detail.attachments) == 1
    assert detail.attachments[0].url == "https://cpipc.acge.org.cn/files/rules.pdf"


def test_cpipc_fallback_to_html_when_api_fails() -> None:
    fallback_html = """
    <html><body>
      <ul>
        <li>
          <a href="/cw/detail/205">2026年中国研究生能源装备创新设计大赛申报指南</a>
          <span>2026-04-05</span>
        </li>
      </ul>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "cw/hp/1" in str(request.url):
            return httpx.Response(500, text="Internal Error")
        return httpx.Response(200, text=fallback_html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = CpipcCollector(
        {
            "name": "研创网",
            "base_url": "https://cpipc.acge.org.cn/",
            "api_url": "https://cpipc.acge.org.cn/cw/hp/1",
            "fallback_html_url": "https://cpipc.acge.org.cn/notices",
            "focus_tracks": ["能源装备"],
        },
        http_client=client,
    )

    res = collector.fetch_incremental(max_pages=1)
    assert res.status == "ok"
    assert len(res.notices) == 1
    assert res.notices[0].extra_meta["matched_tracks"] == ["能源装备"]
    assert res.notices[0].published_at == "2026-04-05"
