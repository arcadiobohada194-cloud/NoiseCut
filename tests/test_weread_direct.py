"""官方微信读书直连采集器、凭证持久化、土木教育基金会栏目与扫码登录 UI 单元测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from app.collectors.wechat_rss import WEREAD_EMPTY_GUIDANCE, WechatRssCollector
from app.collectors.weread_auth import (
    BUILTIN_ACCOUNT_FAKEIDS,
    build_weread_cookie_header_and_meta,
    fakeid_to_weread_book_id,
    load_weread_auth_cookies,
    save_weread_auth_cookies,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _write_valid_weread_state(tmp_path: Path) -> Path:
    state_path = tmp_path / "weread_auth_state.json"
    future_exp = time.time() + 7 * 86400
    save_weread_auth_cookies(
        state_path,
        [
            {
                "name": "wr_vid",
                "value": "987654321",
                "domain": ".weread.qq.com",
                "path": "/",
                "expires": future_exp,
            },
            {
                "name": "wr_skey",
                "value": "mock_skey_abcdef",
                "domain": ".weread.qq.com",
                "path": "/",
                "expires": future_exp,
            },
            {
                "name": "wr_rt",
                "value": "mock_rt_xyz",
                "domain": "weread.qq.com",
                "path": "/",
                "expires": future_exp,
            },
            {
                "name": "unrelated",
                "value": "ignore_me",
                "domain": ".example.com",
                "path": "/",
                "expires": future_exp,
            },
        ],
    )
    return state_path


def test_fakeid_to_weread_book_id_conversions() -> None:
    assert fakeid_to_weread_book_id("MzIxMDYxOTkwMg==") == "MP_WXS_3210619902"
    assert (
        fakeid_to_weread_book_id(BUILTIN_ACCOUNT_FAKEIDS["深大土木与交通工程学院校友会"])
        == "MP_WXS_3210619902"
    )
    assert fakeid_to_weread_book_id("MP_WXS_3210619902") == "MP_WXS_3210619902"
    assert fakeid_to_weread_book_id("3210619902") == "MP_WXS_3210619902"
    assert fakeid_to_weread_book_id("") == ""
    assert fakeid_to_weread_book_id("not-numeric-base64") == ""


def test_weread_auth_state_save_load_and_expiry(tmp_path: Path) -> None:
    state_path = tmp_path / "weread_auth_state.json"
    future_exp = time.time() + 3600
    past_exp = time.time() - 60

    saved_count, wr_vid = save_weread_auth_cookies(
        state_path,
        [
            {
                "name": "wr_vid",
                "value": "123456",
                "domain": ".weread.qq.com",
                "path": "/",
                "expires": future_exp,
            },
            {
                "name": "wr_skey",
                "value": "skey_ok",
                "domain": ".weread.qq.com",
                "path": "/",
                "expires": future_exp,
            },
            {
                "name": "expired_ck",
                "value": "old",
                "domain": ".weread.qq.com",
                "path": "/",
                "expires": past_exp,
            },
            {
                "name": "other_domain",
                "value": "skip",
                "domain": ".qq.com",
                "path": "/",
                "expires": future_exp,
            },
        ],
    )
    assert saved_count == 3  # only *.weread.qq.com saved
    assert wr_vid == "123456"

    loaded = load_weread_auth_cookies(state_path)
    names = {c["name"] for c in loaded}
    assert names == {"wr_vid", "wr_skey"}

    header, meta = build_weread_cookie_header_and_meta(state_path)
    assert "wr_vid=123456" in header
    assert "wr_skey=skey_ok" in header
    assert meta["wr_vid"] == "123456"
    assert meta["wr_skey"] == "skey_ok"


def test_weread_direct_primary_web_mp_articles_parsing(tmp_path: Path) -> None:
    state_path = _write_valid_weread_state(tmp_path)
    called_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        if "/web/mp/articles" in str(request.url):
            assert request.url.params.get("bookId") == "MP_WXS_3210619902"
            assert "wr_vid=987654321" in request.headers.get("Cookie", "")
            return httpx.Response(
                200,
                json={
                    "articles": [
                        {
                            "title": "关于2026年正中砺木铸才基金奖学金申报的通知",
                            "url": "https://mp.weixin.qq.com/s/test_foundation_001",
                            "publish_time": 1763942400,
                            "abstract": "面向深大土木与交通工程学院全日制本科生及研究生开放申请",
                        }
                    ]
                },
            )
        if "mp.weixin.qq.com/s/test_foundation_001" in str(request.url):
            return httpx.Response(
                200,
                text='<div id="js_content"><p>奖学金申请截止时间为2026年12月5日。</p></div>',
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        collector = WechatRssCollector(
            source_config={
                "name": "微信公众号订阅",
                "feeds": [
                    {
                        "name": "占位",
                        "url": "http://127.0.0.1:8001/feed/szu_ce_alumni.rss",
                    }
                ],
                "mp_accounts": ["深大土木与交通工程学院校友会"],
                "mp_token": "should_be_deprioritized",
                "mp_cookie": "should_be_deprioritized",
            },
            http_client=client,
            weread_state_path=state_path,
        )
        channels = collector.get_channels()
        assert len(channels) == 1
        assert channels[0]["mode"] == "weread_direct"
        assert channels[0]["book_id"] == "MP_WXS_3210619902"

        result = collector.fetch_incremental(existing_url_hashes=set())
        assert result.status == "ok"
        assert len(result.notices) == 1
        notice = collector.fetch_detail(result.notices[0])

    assert notice.title == "关于2026年正中砺木铸才基金奖学金申报的通知"
    assert notice.url == "https://mp.weixin.qq.com/s/test_foundation_001"
    assert notice.extra_meta["format"] == "weread_direct"
    assert notice.extra_meta["book_id"] == "MP_WXS_3210619902"
    assert "2026年12月5日" in notice.content_text
    assert any("/web/mp/articles" in u for u in called_urls)


def test_weread_direct_fallback_to_i_weread_book_articles(tmp_path: Path) -> None:
    state_path = _write_valid_weread_state(tmp_path)
    called_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        if request.url.host == "weread.qq.com":
            return httpx.Response(200, json={"articles": []})
        if request.url.host == "i.weread.qq.com":
            assert request.headers.get("vid") == "987654321"
            assert request.headers.get("skey") == "mock_skey_abcdef"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "articleTitle": "土木校友爱心基金2026年度助学金评选公告",
                            "mp_url": "https://mp.weixin.qq.com/s/test_foundation_002",
                            "publishTime": "2026-11-20",
                            "digest": "面向家庭经济困难本科生资助",
                        }
                    ]
                },
            )
        return httpx.Response(
            200, text='<div id="js_content">助学金详情正文</div>'
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        collector = WechatRssCollector(
            source_config={
                "name": "微信公众号订阅",
                "mp_accounts": ["深大土木与交通工程学院校友会"],
            },
            http_client=client,
            weread_state_path=state_path,
        )
        result = collector.fetch_incremental(existing_url_hashes=set())

    assert result.status == "ok"
    assert len(result.notices) == 1
    assert result.notices[0].title == "土木校友爱心基金2026年度助学金评选公告"
    assert result.notices[0].published_at == "2026-11-20"
    assert "weread.qq.com" in called_hosts
    assert "i.weread.qq.com" in called_hosts


@pytest.mark.parametrize(
    "status_code,body",
    [
        (200, {"errcode": -2010, "errmsg": "登录超时"}),
        (200, {"errCode": -2012, "errMsg": "invalid skey"}),
        (401, {"errmsg": "unauthorized"}),
    ],
)
def test_weread_direct_auth_expired_detection(
    tmp_path: Path, status_code: int, body: dict[str, Any]
) -> None:
    state_path = _write_valid_weread_state(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=body)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        collector = WechatRssCollector(
            source_config={
                "name": "微信公众号订阅",
                "mp_accounts": ["深大土木与交通工程学院校友会"],
            },
            http_client=client,
            weread_state_path=state_path,
        )
        result = collector.fetch_incremental(existing_url_hashes=set())

    assert result.status == "auth_expired"
    assert "扫码登录" in result.error_message


def test_weread_direct_empty_articles_returns_friendly_guidance(tmp_path: Path) -> None:
    state_path = _write_valid_weread_state(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"articles": []})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        collector = WechatRssCollector(
            source_config={
                "name": "微信公众号订阅",
                "mp_accounts": ["深大土木与交通工程学院校友会"],
            },
            http_client=client,
            weread_state_path=state_path,
        )
        result = collector.fetch_incremental(existing_url_hashes=set())

    assert result.status == "empty"
    assert result.error_message == WEREAD_EMPTY_GUIDANCE
    assert "在微信读书中打开" in result.error_message
    assert "土木教育基金会官网通知" in result.error_message


def test_foundation_channels_and_three_active_sources_wiring(tmp_path: Path) -> None:
    from app.api.main import _serialize_sources
    from app.config_loader import load_config
    from app.db.session import DatabaseManager

    sources_cfg = yaml.safe_load(
        (PROJECT_ROOT / "config" / "sources.yaml").read_text(encoding="utf-8")
    )
    ce_urls = [c["url"] for c in sources_cfg["sources"]["szu_ce"]["channels"]]
    assert "https://cceaa.szu.edu.cn/xwzx/tzgg.htm" in ce_urls
    assert "https://cceaa.szu.edu.cn/xwzx/xwdt.htm" in ce_urls
    assert sources_cfg["sources"]["wechat_rss"]["enabled"] is False

    cfg = load_config(project_root=PROJECT_ROOT)
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'sources_check.db').as_posix()}")
    db.init_db()
    active_sources = _serialize_sources(cfg, db)
    assert [s["source_id"] for s in active_sources] == ["szu_board", "szu_ce", "cpipc"]

    api_src = (PROJECT_ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    assert "/api/sources/szu_board/login" in api_src
    assert "/api/sources/wechat_rss/login" not in api_src

    js_src = (PROJECT_ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "🔑 扫码续期" in js_src
    assert "/api/sources/szu_board/login" in js_src
    assert 'data-action="wechat-rss-login"' not in js_src

    html_src = (PROJECT_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "?v=c11" in html_src
    assert 'value="wechat_rss"' not in html_src

    bat_src = (PROJECT_ROOT / "start_dashboard.bat").read_text(encoding="utf-8")
    assert "run_server.py" in bat_src
    run_srv_src = (PROJECT_ROOT / "scripts" / "run_server.py").read_text(encoding="utf-8")
    assert "_kill_stale_port_listener" in run_srv_src
    assert "taskkill" in run_srv_src
