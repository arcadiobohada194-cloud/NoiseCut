"""本地免 Docker SQLite 版 wewe-rss 服务自动检测与无窗口后台拉起保活模块。"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

WEWE_DEFAULT_PORT = 4000
WEWE_DEFAULT_ORIGIN = f"http://127.0.0.1:{WEWE_DEFAULT_PORT}"


def get_wewe_server_dir(project_root: Path) -> Path:
    return project_root / "tools" / "wewe-rss" / "apps" / "server"


def is_wewe_rss_built(project_root: Path) -> bool:
    server_dir = get_wewe_server_dir(project_root)
    return (server_dir / "dist" / "main.js").exists() or (server_dir / "dist" / "main").exists()


def _resolve_node_exe() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    for cand in (r"E:\Node.js\node.exe", r"C:\Program Files\nodejs\node.exe"):
        if Path(cand).exists():
            return cand
    return None


def is_wewe_rss_healthy(port: int = WEWE_DEFAULT_PORT, timeout: float = 1.5) -> bool:
    """探测本地 127.0.0.1:<port> 的 wewe-rss 服务是否已就绪。"""
    base = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=True) as client:
            resp = client.get(f"{base}/feeds/all.atom")
            if resp.status_code < 500:
                return True
            resp2 = client.get(base)
            return resp2.status_code < 500
    except Exception:
        return False


def ensure_wewe_rss_running(
    project_root: Path,
    *,
    port: int = WEWE_DEFAULT_PORT,
    wait_seconds: float = 12.0,
) -> bool:
    """若本地 tools/wewe-rss 已构建且端口未监听，则静默在后台拉起并等待就绪。"""
    if is_wewe_rss_healthy(port=port):
        return True
    if not is_wewe_rss_built(project_root):
        return False

    node_exe = _resolve_node_exe()
    if not node_exe:
        logger.warning("[wewe-rss] 未找到 node.exe，跳过自动拉起")
        return False

    server_dir = get_wewe_server_dir(project_root)
    entry_js = server_dir / "dist" / "main.js"
    if not entry_js.exists():
        entry_js = server_dir / "dist" / "main"

    log_dir = project_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "wewe_rss.log"

    env = dict(os.environ)
    env.setdefault("NODE_ENV", "production")
    env["PORT"] = str(port)
    env["DATABASE_TYPE"] = "sqlite"
    env["DATABASE_URL"] = "file:../data/wewe-rss.db"
    env["SERVER_ORIGIN_URL"] = f"http://127.0.0.1:{port}"
    env.setdefault("MAX_REQUEST_PER_MINUTE", "30")
    env.setdefault("AUTH_CODE", "")
    env.setdefault("FEED_MODE", "fulltext")
    q_engine = server_dir / "node_modules" / "@prisma" / "engines" / "query_engine-windows.dll.node"
    if q_engine.exists():
        env["PRISMA_QUERY_ENGINE_LIBRARY"] = str(q_engine)

    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )

    try:
        log_fh = log_file.open("a", encoding="utf-8")
        subprocess.Popen(
            [node_exe, str(entry_js)],
            cwd=str(server_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            close_fds=True,
            creationflags=creationflags,
        )
        log_fh.close()
    except Exception as exc:
        logger.warning("[wewe-rss] 后台拉起失败: %s", exc)
        return False

    deadline = time.time() + max(1.0, wait_seconds)
    while time.time() < deadline:
        if is_wewe_rss_healthy(port=port, timeout=1.0):
            logger.info("[wewe-rss] 本地公众号服务已自动启动就绪: http://127.0.0.1:%d", port)
            return True
        time.sleep(0.5)

    logger.warning("[wewe-rss] 已拉起进程但 %.0fs 内尚未就绪，请检查 logs/wewe_rss.log", wait_seconds)
    return False
