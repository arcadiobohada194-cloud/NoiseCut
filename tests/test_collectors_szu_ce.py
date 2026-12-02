"""深大土木与交通工程学院官网 (szu_ce) 采集器离线单元测试。"""

from __future__ import annotations

import httpx

from app.collectors.szu_ce import SzuCeCollector


def test_szu_ce_parse_relative_links_pagination_and_attachments() -> None:
    page1_html = """
    <html><body>
      <ul class="news-list">
        <li>
          <a href="../info/1025/9001.htm" title="关于申报2026年金种子创新创业项目的通知">关于申报2026年金种子创新创业项目的通知</a>
          <span>2026-03-15</span>
        </li>
        <li>
          <a href="info/1025/9000.htm">2026年全国大学生结构设计竞赛校内选拔赛报名指南</a>
          <span>2026-03-12</span>
        </li>
      </ul>
      <a class="Next" href="tzgg/2.htm">下页</a>
    </body></html>
    """
    page2_html = """
    <html><body>
      <ul class="news-list">
        <li>
          <a href="../info/1025/8999.htm">土木与交通工程学院2026年大创立项通知</a>
          <span>2026-03-08</span>
        </li>
      </ul>
    </body></html>
    """
    detail_html = """
    <html><body>
      <div id="vsb_content">
        <p>请于2026年4月1日前将申报表发送至学院竞赛负责老师邮箱。</p>
        <p><a href="/__local/A/B/guide.pdf">附件1：竞赛章程.pdf</a></p>
        <p><a href="/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=1&wbfileid=99">附件2：报名汇总表.docx</a></p>
        <p><a href="../files/pack.zip">附件3：模型材料说明.zip</a></p>
      </div>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/tzgg.htm"):
            return httpx.Response(200, text=page1_html)
        if url.endswith("/tzgg/2.htm"):
            return httpx.Response(200, text=page2_html)
        if url.endswith("/info/1025/9001.htm"):
            return httpx.Response(200, text=detail_html)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = SzuCeCollector(
        {
            "name": "深大土木与交通工程学院官网",
            "base_url": "https://ce.szu.edu.cn/",
            "max_pages": 3,
            "channels": [{"name": "通知公告", "url": "https://ce.szu.edu.cn/tzgg.htm"}],
        },
        http_client=client,
    )

    res = collector.fetch_incremental(max_pages=3)
    assert res.status == "ok"
    assert res.pages_fetched == 2
    assert len(res.notices) == 3
    assert res.notices[0].url == "https://ce.szu.edu.cn/info/1025/9001.htm"
    assert res.notices[0].department == "土木与交通工程学院"
    assert res.notices[0].channel == "通知公告"
    assert res.notices[0].published_at == "2026-03-15"

    detail = collector.fetch_detail(res.notices[0])
    assert "2026年4月1日" in detail.content_text
    assert len(detail.attachments) == 3
    att_urls = [a.url for a in detail.attachments]
    assert "https://ce.szu.edu.cn/__local/A/B/guide.pdf" in att_urls
    assert any("download.jsp" in u for u in att_urls)
    assert any(u.endswith("/files/pack.zip") for u in att_urls)
