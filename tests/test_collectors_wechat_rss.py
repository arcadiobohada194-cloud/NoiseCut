"""微信公众号 RSS / Atom / JSON Feed (wechat_rss) 采集器离线单元测试。"""

from __future__ import annotations

import httpx

from app.collectors.wechat_rss import WechatRssCollector


def test_wechat_rss_xml_and_html_cleaning() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
      <channel>
        <title>深大土木与交通工程学院校友会</title>
        <item>
          <title>基金会 | 2026年正中关爱助学金评选通知</title>
          <link>https://mp.weixin.qq.com/s/zhengzhong2026</link>
          <pubDate>Wed, 18 Mar 2026 09:30:00 +0800</pubDate>
          <content:encoded><![CDATA[
            <div><p>面向土木与交通工程学院全日制学生，资助标准5000元/人。</p>
            <script>alert("noise")</script>
            <p>报名截止时间：2026年4月15日17:00。</p></div>
          ]]></content:encoded>
        </item>
      </channel>
    </rss>
    """

    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text=rss_xml, headers={"Content-Type": "application/xml"})
        )
    )
    collector = WechatRssCollector(
        {
            "name": "微信公众号订阅",
            "feeds": [{"name": "校友会", "url": "http://127.0.0.1:8001/feed/alumni.rss"}],
        },
        http_client=client,
    )

    res = collector.fetch_incremental()
    assert res.status == "ok"
    assert len(res.notices) == 1
    item = res.notices[0]
    assert item.url == "https://mp.weixin.qq.com/s/zhengzhong2026"
    assert "正中关爱助学金" in item.title
    assert "alert(" not in item.content_text
    assert "5000元/人" in item.content_text
    assert item.published_at == "2026-03-18"


def test_wechat_atom_and_json_feed() -> None:
    atom_xml = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>wewe-rss 校友会</title>
      <entry>
        <title>校友会 | 2026年春季专场招聘通知</title>
        <link href="https://mp.weixin.qq.com/s/job2026" />
        <updated>2026-03-20T08:00:00Z</updated>
        <summary type="html">&lt;p&gt;18家校友企业实习生招募&lt;/p&gt;</summary>
      </entry>
    </feed>
    """
    json_feed = {
        "title": "we-mp-rss JSON",
        "items": [
            {
                "title": "11月16日！深大土木校友会徒步联谊活动报名啦",
                "url": "https://mp.weixin.qq.com/s/hiking2026",
                "date_published": "2026-11-01T10:00:00+08:00",
                "content_html": "<p>梧桐山秋季徒步联谊</p>",
            }
        ],
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if "atom" in str(req.url):
            return httpx.Response(200, text=atom_xml, headers={"Content-Type": "application/atom+xml"})
        return httpx.Response(200, json=json_feed)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    collector = WechatRssCollector(
        {
            "name": "微信公众号订阅",
            "feeds": [
                {"name": "Atom源", "url": "http://127.0.0.1:8001/atom.xml"},
                {"name": "JSON源", "url": "http://127.0.0.1:8001/feed.json"},
            ],
        },
        http_client=client,
    )

    res = collector.fetch_incremental()
    assert res.status == "ok"
    assert len(res.notices) == 2
    assert res.notices[0].url == "https://mp.weixin.qq.com/s/job2026"
    assert res.notices[1].url == "https://mp.weixin.qq.com/s/hiking2026"
    assert "梧桐山秋季徒步联谊" in res.notices[1].content_text


def test_wechat_rss_empty_and_auth_expired_alerts() -> None:
    # 1. 未配置订阅源 -> empty
    empty_cfg_collector = WechatRssCollector({"name": "公众号", "feeds": []})
    res_unconfigured = empty_cfg_collector.fetch_incremental()
    assert res_unconfigured.status == "empty"

    # 2. HTTP 401 -> auth_expired
    client_401 = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(401, text="Unauthorized"))
    )
    collector_401 = WechatRssCollector(
        {"name": "公众号", "feeds": [{"name": "校友会", "url": "http://127.0.0.1:8001/rss"}]},
        http_client=client_401,
    )
    res_401 = collector_401.fetch_incremental()
    assert res_401.status == "auth_expired"

    # 3. 响应体包含登录失效提示 -> auth_expired
    client_expired = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text='{"error": "微信登录失效，请重新扫码登录"}')
        )
    )
    collector_expired = WechatRssCollector(
        {"name": "公众号", "feeds": [{"name": "校友会", "url": "http://127.0.0.1:8001/rss"}]},
        http_client=client_expired,
    )
    res_expired = collector_expired.fetch_incremental()
    assert res_expired.status == "auth_expired"
    assert "登录态失效" in (res_expired.error_message or "")

    # 4. 空 RSS 列表 -> empty
    empty_rss = "<rss version='2.0'><channel><title>Empty</title></channel></rss>"
    client_empty = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=empty_rss))
    )
    collector_empty = WechatRssCollector(
        {"name": "公众号", "feeds": [{"name": "校友会", "url": "http://127.0.0.1:8001/rss"}]},
        http_client=client_empty,
    )
    res_empty = collector_empty.fetch_incremental()
    assert res_empty.status == "empty"


def test_wechat_mp_native_searchbiz_appmsgpublish_and_detail() -> None:
    import json

    publish_info_str = json.dumps(
        {
            "appmsgex": [
                {
                    "title": "基金会 | 2026年正中关爱助学金评选通知",
                    "link": "https://mp.weixin.qq.com/s/native_zz_2026",
                    "digest": "面向深大土木学院全日制学生，资助5000元/人",
                    "update_time": 1773811200,
                }
            ]
        },
        ensure_ascii=False,
    )
    publish_page_str = json.dumps(
        {"publish_list": [{"publish_info": publish_info_str}]},
        ensure_ascii=False,
    )

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "cgi-bin/searchbiz" in url:
            assert "Cookie" in req.headers
            return httpx.Response(
                200,
                json={
                    "base_resp": {"ret": 0, "err_msg": "ok"},
                    "list": [
                        {"nickname": "深大土木与交通工程学院校友会", "fakeid": "MzA5OTk5OTk5=="}
                    ],
                },
            )
        if "cgi-bin/appmsgpublish" in url:
            assert req.url.params.get("fakeid") == "MzA5OTk5OTk5=="
            return httpx.Response(
                200,
                json={"base_resp": {"ret": 0, "err_msg": "ok"}, "publish_page": publish_page_str},
            )
        if "mp.weixin.qq.com/s/native_zz_2026" in url:
            return httpx.Response(
                200,
                text="<html><body><div id='js_content'><p>申请时间：2026年11月25日至12月5日。</p></div></body></html>",
            )
        return httpx.Response(404)

    collector = WechatRssCollector(
        {
            "name": "微信公众号订阅",
            "mp_token": "99887766",
            "mp_cookie": "slave_user=gh_test; slave_sid=abc",
            "mp_accounts": ["深大土木与交通工程学院校友会"],
        },
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    res = collector.fetch_incremental()
    assert res.status == "ok"
    assert len(res.notices) == 1
    assert res.notices[0].url == "https://mp.weixin.qq.com/s/native_zz_2026"
    assert res.notices[0].extra_meta["format"] == "mp_native"

    detailed = collector.fetch_detail(res.notices[0])
    assert "2026年11月25日至12月5日" in detailed.content_text


def test_wechat_mp_native_auth_expired_ret_codes() -> None:
    for ret_code in (200003, 200040):
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda req, code=ret_code: httpx.Response(
                    200, json={"base_resp": {"ret": code, "err_msg": "invalid session"}}
                )
            )
        )
        collector = WechatRssCollector(
            {
                "name": "微信公众号订阅",
                "mp_token": "expired_tok",
                "mp_cookie": "expired_cookie",
                "mp_accounts": ["深大土木与交通工程学院校友会"],
            },
            http_client=client,
        )
        res = collector.fetch_incremental()
        assert res.status == "auth_expired"
        assert str(ret_code) in (res.error_message or "")


def test_wechat_mp_fallback_to_list_ex_and_rate_limit_status() -> None:
    # 1. appmsgpublish 触发 200013，自动降级到 appmsg?action=list_ex 成功拉取
    def fallback_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "cgi-bin/searchbiz" in url:
            return httpx.Response(
                200,
                json={
                    "base_resp": {"ret": 0, "err_msg": "ok"},
                    "list": [{"nickname": "深大土木与交通工程学院校友会", "fakeid": "MzIxMDYxOTkwMg=="}],
                },
            )
        if "cgi-bin/appmsgpublish" in url:
            return httpx.Response(200, json={"base_resp": {"ret": 200013, "err_msg": "freq control"}})
        if "cgi-bin/appmsg" in url:
            assert req.url.params.get("action") == "list_ex"
            assert req.url.params.get("count") == "5"
            return httpx.Response(
                200,
                json={
                    "base_resp": {"ret": 0, "err_msg": "ok"},
                    "app_msg_list": [
                        {
                            "title": "基金会 | 2026年正中关爱助学金评选通知",
                            "link": "https://mp.weixin.qq.com/s/list_ex_ok",
                            "digest": "面向深大土木学院在读学生开放申请。",
                            "update_time": 1775000000,
                        }
                    ],
                },
            )
        return httpx.Response(404)

    col_ok = WechatRssCollector(
        {
            "name": "微信公众号订阅",
            "mp_token": "tok",
            "mp_cookie": "ck",
            "mp_accounts": ["深大土木与交通工程学院校友会"],
        },
        http_client=httpx.Client(transport=httpx.MockTransport(fallback_handler)),
    )
    res_ok = col_ok.fetch_incremental()
    assert res_ok.status == "ok"
    assert len(res_ok.notices) == 1
    assert res_ok.notices[0].url == "https://mp.weixin.qq.com/s/list_ex_ok"

    # 2. 双接口均 200013 -> 返回 rate_limited（绝非 offline 或 error）
    def rate_limit_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "cgi-bin/searchbiz" in url:
            return httpx.Response(
                200,
                json={
                    "base_resp": {"ret": 0, "err_msg": "ok"},
                    "list": [{"nickname": "深大土木与交通工程学院校友会", "fakeid": "MzIxMDYxOTkwMg=="}],
                },
            )
        return httpx.Response(200, json={"base_resp": {"ret": 200013, "err_msg": "freq control"}})

    col_rl = WechatRssCollector(
        {
            "name": "微信公众号订阅",
            "mp_token": "tok",
            "mp_cookie": "ck",
            "mp_accounts": ["深大土木与交通工程学院校友会"],
        },
        http_client=httpx.Client(transport=httpx.MockTransport(rate_limit_handler)),
    )
    res_rl = col_rl.fetch_incremental()
    assert res_rl.status == "rate_limited"
    assert "200013" in (res_rl.error_message or "")


def test_collectors_and_domestic_llm_ignore_system_proxy(monkeypatch) -> None:
    from app.config_loader import LLMConfig
    from app.pipeline.llm_client import _build_llm_httpx_client, _is_domestic_llm_url

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.delenv("HTTP_PROXY_COLLECTOR", raising=False)
    monkeypatch.delenv("HTTP_PROXY_LLM", raising=False)

    col = WechatRssCollector({"name": "test"})
    try:
        assert col.client._trust_env is False
    finally:
        col.close()

    assert _is_domestic_llm_url("https://api.deepseek.com") is True
    assert _is_domestic_llm_url("https://api.openai.com/v1") is False
    llm_http = _build_llm_httpx_client(LLMConfig().base_url, 30.0)
    try:
        assert llm_http._trust_env is False
    finally:
        llm_http.close()

    # 配置了真实 wewe-rss Feed 时优先于 mp_native
    col_rss = WechatRssCollector(
        {
            "name": "公众号",
            "mp_token": "tok",
            "mp_cookie": "ck",
            "mp_accounts": ["深大土木与交通工程学院校友会"],
            "feeds": [{"name": "wewe", "url": "http://127.0.0.1:4000/feeds/MP_WXS_3210619902.atom"}],
        }
    )
    channels = col_rss.get_channels()
    assert len(channels) == 1
    assert channels[0]["mode"] == "rss"


