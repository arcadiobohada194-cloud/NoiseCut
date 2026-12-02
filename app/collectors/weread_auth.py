"""官方微信读书（weread.qq.com）零第三方中转一键可视化扫码登录与多域 Cookie 持久化模块。

特点：
- 彻底摆脱第三方中转服务（如 weread.111965.xyz 502 故障），直连官方 `https://weread.qq.com/#login`；
- 复用本机 Edge/Chrome 可视化弹窗与零依赖标准库 CDP WebSocket，由用户本人微信扫码登录；
- 检测到 `wr_vid` 与 `wr_skey` 同时出现后自动提取 `*.weread.qq.com` Cookie 持久化至
  `data/weread_auth_state.json` 并优雅关闭弹窗。
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.collectors.szu_auth import _cdp_call, _pick_free_local_port, find_system_browser

logger = logging.getLogger(__name__)

WEREAD_LOGIN_URL = "https://weread.qq.com/#login"

# 内置已知深大土木相关公众号 fakeid -> 微信读书 bookId 映射
BUILTIN_ACCOUNT_FAKEIDS: dict[str, str] = {
    "深大土木与交通工程学院校友会": "MzIxMDYxOTkwMg==",
}


@dataclass
class WeReadLoginResult:
    """官方微信读书可视化扫码登录执行结果。"""

    ok: bool
    message: str
    cookie_count: int = 0
    wr_vid: str = ""
    state_path: str = ""


def get_weread_auth_state_path(project_root: Path) -> Path:
    return project_root / "data" / "weread_auth_state.json"


def get_weread_browser_profile_dir(project_root: Path) -> Path:
    return project_root / "data" / "weread_browser_profile"


def fakeid_to_weread_book_id(fakeid: str) -> str:
    """将微信公众号 base64 `fakeid`（如 `MzIxMDYxOTkwMg==`）转换为微信读书 `MP_WXS_<biz>`。"""
    cleaned = (fakeid or "").strip()
    if not cleaned:
        return ""
    if cleaned.upper().startswith("MP_WXS_"):
        return cleaned
    if cleaned.isdigit():
        return f"MP_WXS_{cleaned}"
    try:
        padded = cleaned + ("=" * ((4 - len(cleaned) % 4) % 4))
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore").strip()
        if decoded.isdigit():
            return f"MP_WXS_{decoded}"
    except Exception:
        pass
    return ""


def load_weread_auth_cookies(state_path: Path) -> list[dict[str, Any]]:
    """读取 `data/weread_auth_state.json` 中尚未过期的微信读书 Cookie 列表。"""
    if not state_path.exists():
        return []
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        entries = raw.get("cookies") if isinstance(raw, dict) else []
        if not isinstance(entries, list):
            return []
    except Exception:
        return []

    now_ts = time.time()
    valid: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        domain = str(item.get("domain") or "").strip()
        if not name or not domain:
            continue
        expires = item.get("expires")
        if isinstance(expires, (int, float)) and expires > 0 and expires < now_ts:
            continue
        valid.append(
            {
                "name": name,
                "value": value,
                "domain": domain,
                "path": str(item.get("path") or "/"),
                "expires": expires if isinstance(expires, (int, float)) else None,
                "secure": bool(item.get("secure", False)),
            }
        )
    return valid


def save_weread_auth_cookies(state_path: Path, cookies: list[dict[str, Any]]) -> tuple[int, str]:
    """持久化 `*.weread.qq.com` 多域 Cookie 至 JSON 文件，返回 `(保存条数, wr_vid)`。"""
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    wr_vid = ""
    for item in cookies:
        name = str(item.get("name") or "").strip()
        domain = str(item.get("domain") or "").strip()
        path = str(item.get("path") or "/")
        if not name or not domain or "weread.qq.com" not in domain.lower():
            continue
        val = str(item.get("value") or "")
        if name == "wr_vid" and val:
            wr_vid = val
        dedup[(domain.lower(), path, name)] = {
            "name": name,
            "value": val,
            "domain": domain,
            "path": path,
            "expires": item.get("expires") if isinstance(item.get("expires"), (int, float)) else None,
            "secure": bool(item.get("secure", False)),
        }

    saved_list = list(dedup.values())
    has_skey = any(c["name"] == "wr_skey" and c["value"] for c in saved_list)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "wr_vid": wr_vid,
        "has_skey": has_skey,
        "cookie_count": len(saved_list),
        "cookies": saved_list,
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(saved_list), wr_vid


def build_weread_cookie_header_and_meta(state_path: Path) -> tuple[str, dict[str, str]]:
    """构造微信读书直连请求所需的 `Cookie` 头与关键键值字典（`wr_vid` / `wr_skey` / `wr_rt`）。"""
    entries = load_weread_auth_cookies(state_path)
    if not entries:
        return "", {}
    kv: dict[str, str] = {}
    for item in entries:
        kv[item["name"]] = item["value"]
    cookie_header = "; ".join(f"{k}={v}" for k, v in kv.items() if k and v)
    return cookie_header, kv


def interactive_login_weread(
    project_root: Path,
    *,
    timeout_seconds: int = 180,
) -> WeReadLoginResult:
    """弹出系统 Edge/Chrome 直连官方微信读书登录页，用户微信扫码后提取凭证并自动关闭窗口。"""
    browser_exe = find_system_browser()
    state_path = get_weread_auth_state_path(project_root)
    if not browser_exe:
        return WeReadLoginResult(
            ok=False,
            message="未在本机找到 Microsoft Edge 或 Google Chrome，无法弹出微信读书扫码窗口",
            state_path=str(state_path),
        )

    profile_dir = get_weread_browser_profile_dir(project_root)
    profile_dir.mkdir(parents=True, exist_ok=True)
    port = _pick_free_local_port()

    cmd = [
        browser_exe,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        f"--app={WEREAD_LOGIN_URL}",
    ]

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        return WeReadLoginResult(
            ok=False,
            message=f"启动微信读书扫码窗口失败：{exc}",
            state_path=str(state_path),
        )

    deadline = time.time() + max(30, int(timeout_seconds))
    cdp_http_url = f"http://127.0.0.1:{port}/json"
    cdp_ver_url = f"http://127.0.0.1:{port}/json/version"

    try:
        with httpx.Client(timeout=2.0, trust_env=False) as client:
            while time.time() < deadline:
                if proc.poll() is not None:
                    return WeReadLoginResult(
                        ok=False,
                        message="微信读书登录窗口已提前关闭，未完成扫码",
                        state_path=str(state_path),
                    )
                try:
                    resp = client.get(cdp_http_url)
                    if resp.status_code != 200:
                        time.sleep(0.6)
                        continue
                    targets = resp.json()
                except Exception:
                    time.sleep(0.6)
                    continue

                page_target = None
                for t in targets if isinstance(targets, list) else []:
                    if t.get("type") == "page" and "weread.qq.com" in str(t.get("url") or "").lower():
                        page_target = t
                        break
                if page_target is None:
                    time.sleep(0.6)
                    continue

                ws_url = str(page_target.get("webSocketDebuggerUrl") or "").strip()
                if not ws_url:
                    time.sleep(0.6)
                    continue

                try:
                    cookie_result = _cdp_call(ws_url, "Network.getAllCookies", timeout=5.0)
                except Exception:
                    time.sleep(0.8)
                    continue

                all_cookies = cookie_result.get("cookies") or []
                wr_cookies = [
                    c
                    for c in all_cookies
                    if isinstance(c, dict) and "weread.qq.com" in str(c.get("domain") or "").lower()
                ]
                cookie_map = {str(c.get("name") or ""): str(c.get("value") or "") for c in wr_cookies}
                if not (cookie_map.get("wr_vid") and cookie_map.get("wr_skey")):
                    time.sleep(1.0)
                    continue

                # 检测到 wr_vid 与 wr_skey 齐全，等待 0.6s 确保辅助 Cookie 写入后保存并优雅关闭窗口
                time.sleep(0.6)
                try:
                    cookie_result = _cdp_call(ws_url, "Network.getAllCookies", timeout=5.0)
                    all_cookies = cookie_result.get("cookies") or all_cookies
                    wr_cookies = [
                        c
                        for c in all_cookies
                        if isinstance(c, dict) and "weread.qq.com" in str(c.get("domain") or "").lower()
                    ]
                except Exception:
                    pass

                saved_count, wr_vid = save_weread_auth_cookies(state_path, wr_cookies)
                try:
                    ver_ws = str(client.get(cdp_ver_url).json().get("webSocketDebuggerUrl") or ws_url)
                    _cdp_call(ver_ws, "Browser.close", timeout=3.0)
                except Exception:
                    pass

                return WeReadLoginResult(
                    ok=True,
                    message=f"官方微信读书扫码登录成功（直连 weread.qq.com，已保存 {saved_count} 条会话凭证）",
                    cookie_count=saved_count,
                    wr_vid=wr_vid,
                    state_path=str(state_path),
                )

        return WeReadLoginResult(
            ok=False,
            message=f"等待微信读书扫码超时（{timeout_seconds} 秒），已自动关闭登录窗口",
            state_path=str(state_path),
        )
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=4)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
