"""深大校园公文通 7 天 CASTGC 跨域名自动换票续签与多域 CookieJar 持久化离线单元测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

from app.collectors.szu_auth import (
    load_szu_auth_cookies,
    save_szu_auth_cookies,
)
from app.collectors.szu_board import SzuBoardCollector


def test_szu_board_castgc_sso_auto_renewal_and_cookie_persistence(tmp_path: Path) -> None:
    """模拟短期 ASPSESSIONID 过期 -> 302 跳转 authserver.szu.edu.cn 出示 CASTGC -> 换发新 ASPSESSIONID -> 重拉 infolist.asp 并回写状态文件。"""
    state_path = tmp_path / "szu_auth_state.json"
    future_exp = time.time() + 7 * 86400
    save_szu_auth_cookies(
        state_path,
        [
            {
                "name": "CASTGC",
                "value": "TGT-7DAYS-VALID-TICKET",
                "domain": "authserver.szu.edu.cn",
                "path": "/authserver",
                "expires": future_exp,
                "secure": True,
            },
            {
                "name": "ASPSESSIONIDOLD",
                "value": "EXPIRED_SESSION_000",
                "domain": "www1.szu.edu.cn",
                "path": "/",
                "expires": None,
                "secure": False,
            },
        ],
    )

    observed_requests: list[tuple[str, str]] = []
    list_html = """
    <html><head><meta charset="gb18030"></head><body>
      <table>
        <tr>
          <td>1</td><td>教务</td><td>教务部</td>
          <td><a href="view.asp?id=589999">关于2026年推荐免试攻读研究生资格认定的通知</a></td>
          <td></td><td>2026-11-25</td>
        </tr>
      </table>
    </body></html>
    """.encode("gb18030")

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        cookie_hdr = req.headers.get("cookie", "")
        observed_requests.append((url, cookie_hdr))

        # 绝对不能携带被 .env 静态 Cookie 头污染的旧值！
        assert "STALE_ENV_STATIC_COOKIE" not in cookie_hdr

        # 1. 首次请求 infolist.asp，尚未持有新 ASPSESSIONID -> 302 去 caslogin.asp
        if "www1.szu.edu.cn/board/infolist.asp" in url and "NEW_SESSION_999" not in cookie_hdr:
            return httpx.Response(
                302,
                headers={"Location": "https://www1.szu.edu.cn/manage/caslogin.asp?rurl=%2Fboard%2F"},
            )

        # 2. caslogin.asp 无 ticket -> 302 去 authserver.szu.edu.cn
        if "www1.szu.edu.cn/manage/caslogin.asp" in url and "ticket=" not in url:
            return httpx.Response(
                302,
                headers={
                    "Location": "https://authserver.szu.edu.cn/authserver/login?service=https%3A%2F%2Fwww1.szu.edu.cn%2Fmanage%2Fcaslogin.asp%3Frurl%3D%252Fboard%252F"
                },
            )

        # 3. authserver.szu.edu.cn 校验客户端自动出示了 7 天 CASTGC 票据 -> 签发 ST ticket 跳回 caslogin.asp
        if "authserver.szu.edu.cn/authserver/login" in url:
            assert "CASTGC=TGT-7DAYS-VALID-TICKET" in cookie_hdr
            assert "ASPSESSIONIDOLD" not in cookie_hdr  # 跨域名 Cookie 严格隔离
            return httpx.Response(
                302,
                headers={"Location": "https://www1.szu.edu.cn/manage/caslogin.asp?rurl=%2Fboard%2F&ticket=ST-999"},
            )

        # 4. caslogin.asp 验票成功，下发全新 ASPSESSIONID 并 302 导回 /board/ 首页
        if "www1.szu.edu.cn/manage/caslogin.asp" in url and "ticket=ST-999" in url:
            return httpx.Response(
                302,
                headers={
                    "Location": "https://www1.szu.edu.cn/board/",
                    "Set-Cookie": "ASPSESSIONIDNEW=NEW_SESSION_999; Path=/",
                },
            )

        # 5. /board/ 首页（登录后重定向落点）
        if url.rstrip("/") == "https://www1.szu.edu.cn/board":
            assert "ASPSESSIONIDNEW=NEW_SESSION_999" in cookie_hdr
            return httpx.Response(200, content="<html><body>公文通首页</body></html>".encode("utf-8"))

        # 6. 采集器检测到落点在 /board/ 而非 infolist.asp，自动携新会话重拉 infolist.asp！
        if "www1.szu.edu.cn/board/infolist.asp" in url and "ASPSESSIONIDNEW=NEW_SESSION_999" in cookie_hdr:
            return httpx.Response(
                200,
                content=list_html,
                headers={"Content-Type": "text/html; charset=gb18030"},
            )

        return httpx.Response(404)

    # 故意在 source_config.headers 中放一个旧的 .env 静态 Cookie，验证多域 CookieJar 生效时会将其剥离！
    mock_client = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"Cookie": "ASPSESSIONID=STALE_ENV_STATIC_COOKIE"},
        follow_redirects=True,
    )
    collector = SzuBoardCollector(
        {
            "name": "深大校园公文通",
            "list_url": "https://www1.szu.edu.cn/board/infolist.asp",
            "headers": {"Cookie": "ASPSESSIONID=STALE_ENV_STATIC_COOKIE"},
        },
        http_client=mock_client,
        auth_state_path=state_path,
    )

    page = collector.fetch_list_page(1, collector.get_channels()[0])
    assert len(page.items) == 1
    assert page.items[0].title == "关于2026年推荐免试攻读研究生资格认定的通知"
    assert page.items[0].department == "教务部"
    assert page.items[0].published_at == "2026-11-25"

    # 验证持久化状态文件已更新包含全新 ASPSESSIONIDNEW 且完整保留了 7 天 CASTGC！
    persisted = load_szu_auth_cookies(state_path)
    cookie_map = {(c["domain"], c["name"]): c["value"] for c in persisted}
    assert cookie_map[("authserver.szu.edu.cn", "CASTGC")] == "TGT-7DAYS-VALID-TICKET"
    assert any(name == "ASPSESSIONIDNEW" and val == "NEW_SESSION_999" for (_, name), val in cookie_map.items())

    raw_json = json.loads(state_path.read_text(encoding="utf-8"))
    assert raw_json["has_castgc"] is True
    mock_client.close()


def test_szu_board_auth_expired_when_castgc_invalid_and_ui_markers(tmp_path: Path) -> None:
    state_path = tmp_path / "expired_state.json"
    save_szu_auth_cookies(
        state_path,
        [
            {
                "name": "CASTGC",
                "value": "EXPIRED_TGT",
                "domain": "authserver.szu.edu.cn",
                "path": "/authserver",
                "expires": time.time() + 3600,
            }
        ],
    )

    def cas_login_handler(req: httpx.Request) -> httpx.Response:
        if "www1.szu.edu.cn" in str(req.url):
            return httpx.Response(
                302,
                headers={"Location": "https://authserver.szu.edu.cn/authserver/login?service=board"},
            )
        return httpx.Response(200, text="<html><title>深圳大学统一身份认证平台</title></html>")

    collector = SzuBoardCollector(
        {"name": "深大校园公文通", "list_url": "https://www1.szu.edu.cn/board/infolist.asp"},
        http_client=httpx.Client(
            transport=httpx.MockTransport(cas_login_handler), follow_redirects=True
        ),
        auth_state_path=state_path,
    )
    res = collector.fetch_incremental()
    assert res.status == "auth_expired"
    assert "扫码续期" in (res.error_message or "")

    # 验证前端包含一键扫码续期交互与接口调用
    root = Path(__file__).resolve().parent.parent
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    css = (root / "web" / "styles.css").read_text(encoding="utf-8")
    assert "/api/sources/szu_board/login" in js
    assert "🔑 扫码续期" in js
    assert ".btn-szu-login" in css


def test_szu_auth_stale_lock_cleanup_and_login_api_error_guard(
    tmp_path: Path, monkeypatch
) -> None:
    from app.api import main as api_main
    from app.collectors.szu_auth import (
        SZU_CAS_LOGIN_URL,
        _cleanup_stale_profile_locks,
        build_szu_browser_cmd,
    )
    from app.config_loader import load_config
    from app.db.session import DatabaseManager

    cmd = build_szu_browser_cmd("msedge.exe", tmp_path / "prof", 9222)
    assert "--no-proxy-server" in cmd
    assert "--new-window" in cmd
    assert "--window-size=980,760" in cmd
    assert f"--app={SZU_CAS_LOGIN_URL}" in cmd

    prof = tmp_path / "profile"
    prof.mkdir()
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        (prof / name).write_text("stale", encoding="utf-8")
    (prof / "Preferences").write_text("{}", encoding="utf-8")

    _cleanup_stale_profile_locks(prof)
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        assert not (prof / name).exists()
    assert (prof / "Preferences").exists()

    # 验证 /api/sources/szu_board/login 捕获底层异常并返回清晰中文 JSON（绝不抛出 500），且支持 force 参数
    cfg = load_config(project_root=Path(__file__).resolve().parent.parent)
    db = DatabaseManager(f"sqlite:///{(tmp_path / 'login_guard.db').as_posix()}")
    db.init_db()
    app = api_main.create_app(config=cfg, db=db, ics_path=tmp_path / "t.ics")

    seen_force: list[bool] = []

    def _boom(*args, **kwargs):
        seen_force.append(bool(kwargs.get("force", False)))
        raise RuntimeError("模拟 Edge 启动异常")

    monkeypatch.setattr(api_main, "interactive_login_szu_board", _boom)
    route_fn = next(
        r.endpoint
        for r in app.routes
        if getattr(r, "path", None) == "/api/sources/szu_board/login"
    )
    resp = route_fn(force=True)
    assert resp["ok"] is False
    assert "模拟 Edge 启动异常" in resp["message"]
    assert resp["sync"] is None
    assert seen_force == [True]

    js_src = (Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    assert "?force=true" in js_src
    assert "login_szu_board.bat" in js_src
