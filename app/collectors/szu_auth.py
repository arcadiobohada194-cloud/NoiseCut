"""深大校园公文通免 F12 可视化一键登录与多域 CookieJar（含 7 天 CASTGC）持久化模块。

合规说明：
- 仅使用系统自带 Edge/Chrome 弹出可见的深大官方统一身份认证窗口，由用户本人扫码或登录（推荐勾选「7天免登录」）；
- 绝不绕过任何验证码或 MFA，登录跳转至公文通列表后通过本地 CDP 仅提取 `*.szu.edu.cn` 会话票据保存至
  `data/szu_auth_state.json` 并自动关闭弹窗，供后台静默同步在 7 天内自动换票续签。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

SZU_CAS_LOGIN_URL = (
    "https://authserver.szu.edu.cn/authserver/login"
    "?service=https%3A%2F%2Fwww1.szu.edu.cn%2Fboard%2F"
)

_active_login_lock = threading.Lock()
_active_login_proc: subprocess.Popen[Any] | None = None


def terminate_active_login_proc() -> bool:
    """安全终止当前仍在运行的残留公文通扫码浏览器子进程，避免 409 卡死。"""
    global _active_login_proc
    with _active_login_lock:
        proc = _active_login_proc
    if proc is None:
        return False
    terminated = False
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
            terminated = True
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
                terminated = True
            except Exception:
                pass
    with _active_login_lock:
        if _active_login_proc is proc:
            _active_login_proc = None
    return terminated


def build_szu_browser_cmd(browser_exe: str, profile_dir: Path, port: int) -> list[str]:
    """构造强制绕过系统全局代理、直连校园网并前台新窗显示的浏览器启动命令。"""
    return [
        browser_exe,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        "--no-proxy-server",
        "--new-window",
        "--window-size=980,760",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        f"--app={SZU_CAS_LOGIN_URL}",
    ]


@dataclass
class SzuLoginResult:
    """可视化扫码登录执行结果。"""

    ok: bool
    message: str
    cookie_count: int = 0
    has_castgc: bool = False
    state_path: str = ""


def get_szu_auth_state_path(project_root: Path) -> Path:
    return project_root / "data" / "szu_auth_state.json"


def get_szu_browser_profile_dir(project_root: Path) -> Path:
    return project_root / "data" / "szu_browser_profile"


def find_system_browser() -> str | None:
    """自动定位系统自带 Edge（优先）或 Chrome 可执行文件路径。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("msedge"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome"),
    ]
    for cand in candidates:
        if cand and Path(cand).exists():
            return str(cand)
    return None


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _ws_recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("CDP WebSocket connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def _ws_send_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask_key = os.urandom(4)
    header = bytearray([0x81])  # FIN + text opcode
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv_text(sock: socket.socket) -> str:
    fragments: list[bytes] = []
    while True:
        b1, b2 = _ws_recv_exact(sock, 2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", _ws_recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _ws_recv_exact(sock, 8))[0]
        mask_key = _ws_recv_exact(sock, 4) if masked else b""
        data = _ws_recv_exact(sock, length) if length else b""
        if masked:
            data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
        if opcode == 0x8:  # close
            raise ConnectionError("CDP WebSocket closed by peer")
        if opcode == 0x9:  # ping -> pong
            continue
        if opcode in (0x1, 0x2, 0x0):
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")


def _cdp_call(ws_url: str, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
    """零第三方依赖的标准库 RFC 6455 WebSocket CDP 调用（仅连本机 127.0.0.1）。"""
    parts = urlsplit(ws_url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 80
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"

    ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
    handshake = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {ws_key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    )

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(handshake.encode("ascii"))
        resp_buf = bytearray()
        while b"\r\n\r\n" not in resp_buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake failed")
            resp_buf.extend(chunk)
        header_part = bytes(resp_buf).split(b"\r\n\r\n", 1)[0].decode("latin1", errors="ignore")
        if " 101 " not in header_part.splitlines()[0]:
            raise ConnectionError(f"CDP WebSocket handshake rejected: {header_part.splitlines()[0]}")

        req_id = 1
        _ws_send_text(
            sock,
            json.dumps({"id": req_id, "method": method, "params": params or {}}),
        )
        for _ in range(50):
            msg = json.loads(_ws_recv_text(sock))
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result") or {}
    return {}


def load_szu_auth_cookies(state_path: Path) -> list[dict[str, Any]]:
    """读取 `data/szu_auth_state.json` 中尚未过期的深大域 Cookie 列表。"""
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


def save_szu_auth_cookies(state_path: Path, cookies: list[dict[str, Any]]) -> int:
    """持久化深大多域 Cookie 元数据至 JSON 文件。"""
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in cookies:
        name = str(item.get("name") or "").strip()
        domain = str(item.get("domain") or "").strip()
        path = str(item.get("path") or "/")
        if not name or not domain or "szu.edu.cn" not in domain.lower():
            continue
        dedup[(domain.lower(), path, name)] = {
            "name": name,
            "value": str(item.get("value") or ""),
            "domain": domain,
            "path": path,
            "expires": item.get("expires") if isinstance(item.get("expires"), (int, float)) else None,
            "secure": bool(item.get("secure", False)),
        }

    saved_list = list(dedup.values())
    has_castgc = any(c["name"].upper() == "CASTGC" for c in saved_list)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "has_castgc": has_castgc,
        "cookie_count": len(saved_list),
        "cookies": saved_list,
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(saved_list)


def build_httpx_cookies_from_state(state_path: Path) -> httpx.Cookies | None:
    """将持久化多域 Cookie 挂载为 `httpx.Cookies`（支持按域名自动选发 `CASTGC` 与 `ASPSESSIONID`）。"""
    entries = load_szu_auth_cookies(state_path)
    if not entries:
        return None
    jar = httpx.Cookies()
    for item in entries:
        jar.set(
            name=item["name"],
            value=item["value"],
            domain=item["domain"],
            path=item["path"] or "/",
        )
    return jar


def save_httpx_cookies_to_state(state_path: Path, cookies: httpx.Cookies) -> int:
    """将 `httpx.Cookies` 中的最新多域 Cookie 与已有状态合并回写（保留 CASTGC 并更新新 ASPSESSIONID）。"""
    merged: list[dict[str, Any]] = list(load_szu_auth_cookies(state_path))
    for ck in cookies.jar:
        domain = (ck.domain or "").strip()
        if not domain or "szu.edu.cn" not in domain.lower():
            continue
        merged.append(
            {
                "name": ck.name,
                "value": ck.value or "",
                "domain": domain,
                "path": ck.path or "/",
                "expires": float(ck.expires) if ck.expires is not None else None,
                "secure": bool(ck.secure),
            }
        )
    if not merged:
        return 0
    return save_szu_auth_cookies(state_path, merged)


def _cleanup_stale_profile_locks(profile_dir: Path) -> None:
    """清理独立浏览器配置目录中残留的锁文件，避免上次异常退出导致新窗口秒退。"""
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"):
        lock_file = profile_dir / lock_name
        if lock_file.exists() or lock_file.is_symlink():
            try:
                lock_file.unlink()
            except OSError:
                pass


def interactive_login_szu_board(
    project_root: Path,
    *,
    timeout_seconds: int = 180,
    force: bool = False,
) -> SzuLoginResult:
    """弹出系统 Edge/Chrome 深大统一身份认证窗口，待用户本人登录成功后抓取多域 Cookie 并自动关闭窗口。"""
    global _active_login_proc
    browser_exe = find_system_browser()
    state_path = get_szu_auth_state_path(project_root)
    if not browser_exe:
        return SzuLoginResult(
            ok=False,
            message="未在本机找到 Microsoft Edge 或 Google Chrome，无法弹出扫码登录窗口",
            state_path=str(state_path),
        )

    if force:
        terminate_active_login_proc()

    profile_dir = get_szu_browser_profile_dir(project_root)
    profile_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_profile_locks(profile_dir)
    port = _pick_free_local_port()

    cmd = build_szu_browser_cmd(browser_exe, profile_dir, port)

    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 1  # SW_SHOWNORMAL：强制前台可见窗口
        popen_kwargs["startupinfo"] = si
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except Exception as exc:
        return SzuLoginResult(
            ok=False,
            message=f"启动浏览器登录窗口失败：{exc}",
            state_path=str(state_path),
        )

    with _active_login_lock:
        _active_login_proc = proc

    deadline = time.time() + max(30, int(timeout_seconds))
    cdp_http_url = f"http://127.0.0.1:{port}/json"
    cdp_ver_url = f"http://127.0.0.1:{port}/json/version"

    try:
        with httpx.Client(timeout=2.0, trust_env=False) as client:
            while time.time() < deadline:
                if proc.poll() is not None:
                    return SzuLoginResult(
                        ok=False,
                        message="登录窗口已提前关闭，未完成深大公文通认证",
                        state_path=str(state_path),
                    )
                try:
                    resp = client.get(cdp_http_url)
                    if resp.status_code != 200:
                        time.sleep(0.25)
                        continue
                    targets = resp.json()
                except Exception:
                    time.sleep(0.25)
                    continue

                board_target = None
                for t in targets if isinstance(targets, list) else []:
                    t_url = str(t.get("url") or "").lower()
                    if (
                        t.get("type") == "page"
                        and "www1.szu.edu.cn/board" in t_url
                        and "authserver.szu.edu.cn" not in t_url
                        and "caslogin.asp" not in t_url
                    ):
                        board_target = t
                        break

                if board_target is None:
                    time.sleep(0.3)
                    continue

                # 等待公文通首页 ASPSESSIONID 写入稳定（支持 7 天免登录秒跳回 /board/ 时 <1s 捕获关闭）
                time.sleep(0.4)
                ws_url = str(board_target.get("webSocketDebuggerUrl") or "").strip()
                ver_ws = ""
                try:
                    ver = client.get(cdp_ver_url).json()
                    ver_ws = str(ver.get("webSocketDebuggerUrl") or "").strip()
                except Exception:
                    pass
                if not ws_url:
                    ws_url = ver_ws

                if not ws_url:
                    return SzuLoginResult(
                        ok=False,
                        message="已检测到公文通页面但未获取到调试会话地址，请重试",
                        state_path=str(state_path),
                    )

                all_cookies: list[Any] = []
                last_cdp_err: Exception | None = None
                for _attempt in range(3):
                    try:
                        cookie_result = _cdp_call(ws_url, "Network.getAllCookies", timeout=5.0)
                        all_cookies = cookie_result.get("cookies") or []
                        if all_cookies:
                            break
                    except Exception as cdp_exc:
                        last_cdp_err = cdp_exc
                        if ver_ws and ver_ws != ws_url:
                            try:
                                cookie_result = _cdp_call(ver_ws, "Storage.getCookies", timeout=5.0)
                                all_cookies = cookie_result.get("cookies") or []
                                if all_cookies:
                                    break
                            except Exception as storage_exc:
                                last_cdp_err = storage_exc
                    time.sleep(0.25)

                szu_cookies = [
                    c
                    for c in all_cookies
                    if isinstance(c, dict) and "szu.edu.cn" in str(c.get("domain") or "").lower()
                ]
                saved_count = save_szu_auth_cookies(state_path, szu_cookies)
                has_castgc = any(str(c.get("name") or "").upper() == "CASTGC" for c in szu_cookies)

                # 优雅关闭浏览器登录窗口
                try:
                    close_ws = ver_ws or ws_url
                    _cdp_call(close_ws, "Browser.close", timeout=3.0)
                except Exception:
                    pass

                if saved_count == 0:
                    detail = f"（{last_cdp_err}）" if last_cdp_err else ""
                    return SzuLoginResult(
                        ok=False,
                        message=f"未能从浏览器提取到 szu.edu.cn 会话 Cookie{detail}，请重试登录",
                        state_path=str(state_path),
                    )

                castgc_note = "（已获取 7 天免登录 CASTGC 票据，后续将全自动换票续签）" if has_castgc else "（建议下次登录时勾选「7天免登录」以启用全自动换票）"
                return SzuLoginResult(
                    ok=True,
                    message=f"深大公文通登录成功，已保存 {saved_count} 条多域会话凭证{castgc_note}",
                    cookie_count=saved_count,
                    has_castgc=has_castgc,
                    state_path=str(state_path),
                )

        return SzuLoginResult(
            ok=False,
            message=f"等待扫码登录超时（{timeout_seconds} 秒），已自动关闭登录窗口",
            state_path=str(state_path),
        )
    except Exception as exc:
        logger.exception("深大公文通可视化扫码登录出现异常")
        return SzuLoginResult(
            ok=False,
            message=f"深大公文通扫码登录过程出错：{exc}",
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
        with _active_login_lock:
            if _active_login_proc is proc:
                _active_login_proc = None
