"""深大校园公文通 (szu_board) 采集器离线单元测试。"""

from __future__ import annotations

import httpx

from app.collectors.szu_board import SzuBoardCollector, decode_szu_bytes


def test_decode_szu_bytes_gb18030_and_rare_chars() -> None:
    sample_html = (
        '<html><head><meta http-equiv="Content-Type" content="text/html; charset=gb2312"></head>'
        "<body>深圳大学公文通：关于2026年陶镕、王喆同学奖学金公示〇一</body></html>"
    )
    raw_gb18030 = sample_html.encode("gb18030")
    decoded = decode_szu_bytes(raw_gb18030, "text/html; charset=gb2312")
    assert "深圳大学公文通" in decoded
    assert "陶镕" in decoded
    assert "王喆" in decoded
    assert "〇一" in decoded


def test_decode_szu_bytes_utf8_auto() -> None:
    raw_utf8 = "<html><body>UTF-8 深圳大学研究生院通知</body></html>".encode("utf-8")
    decoded = decode_szu_bytes(raw_utf8, "text/html; charset=utf-8")
    assert "深圳大学研究生院通知" in decoded


def test_szu_board_parse_list_and_detail_gb18030() -> None:
    list_html = """
    <html>
    <head><meta charset="gb2312"></head>
    <body>
      <table>
        <tr>
          <td>1</td>
          <td>通知公告</td>
          <td>研究生院</td>
          <td><img src="top.gif"><a href="view.asp?id=500001">[置顶] 关于2026年硕士学位论文盲审工作的通知</a></td>
          <td>2026-03-10</td>
        </tr>
        <tr>
          <td>2</td>
          <td>学生活动</td>
          <td>校团委</td>
          <td><a href="view.asp?id=500002">关于2026年“荔园挑战”创新创业大赛作品征集的通知</a></td>
          <td>2026-03-12</td>
        </tr>
      </table>
      <a href="infolist.asp?page=2">下一页</a>
    </body>
    </html>
    """.encode("gb18030")

    detail_html = """
    <html>
    <head><meta charset="gbk"></head>
    <body>
      <table>
        <tr>
          <td id="content">
            请各学院同学于2026年4月10日17:00前提交报名材料至致工楼A座。
            <a href="/board/upload/2026_guide.pdf">附件1：荔园挑战申报指南.pdf</a>
            <a href="download.asp?id=88">附件2：报名汇总表.xlsx</a>
          </td>
        </tr>
      </table>
    </body>
    </html>
    """.encode("gb18030")

    def handler(request: httpx.Request) -> httpx.Response:
        if "infolist.asp" in str(request.url):
            return httpx.Response(
                200,
                content=list_html,
                headers={"Content-Type": "text/html; charset=gb2312"},
            )
        if "view.asp?id=500002" in str(request.url):
            return httpx.Response(
                200,
                content=detail_html,
                headers={"Content-Type": "text/html; charset=gbk"},
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SzuBoardCollector(
        {
            "name": "深圳大学校园公文通",
            "list_url": "https://www1.szu.edu.cn/board/infolist.asp",
            "max_pages": 1,
        },
        http_client=client,
    )

    res = collector.fetch_incremental(max_pages=1)
    assert res.status == "ok"
    assert len(res.notices) == 2

    first, second = res.notices
    assert first.extra_meta["is_pinned"] is True
    assert first.department == "研究生院"
    assert first.channel == "通知公告"
    assert first.published_at == "2026-03-10"
    assert first.url == "https://www1.szu.edu.cn/board/view.asp?id=500001"

    assert second.department == "校团委"
    assert "荔园挑战" in second.title
    assert second.extra_meta["is_pinned"] is False

    enriched = collector.fetch_detail(second)
    assert "2026年4月10日17:00" in enriched.content_text
    assert len(enriched.attachments) == 2
    assert enriched.attachments[0].url == "https://www1.szu.edu.cn/board/upload/2026_guide.pdf"
    assert "download.asp?id=88" in enriched.attachments[1].url


def test_szu_board_offline_timeout_graceful_degradation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("campus intranet unreachable", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SzuBoardCollector(
        {
            "name": "深圳大学校园公文通",
            "list_url": "https://www1.szu.edu.cn/board/infolist.asp",
            "max_pages": 3,
        },
        http_client=client,
    )

    res = collector.fetch_incremental()
    assert res.status == "offline"
    assert res.notices == []
    assert res.error_message and "超时" in res.error_message
