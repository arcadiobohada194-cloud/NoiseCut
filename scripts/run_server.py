"""一键启动本地 FastAPI 看板服务并自动打开浏览器。"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _kill_stale_port_listener(port: int) -> None:
    """启动前自动清理占用指定端口的旧残留服务进程，防止路由版本错位。"""
    if sys.platform != "win32":
        return
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=5,
        )
        pids: set[str] = set()
        marker = f":{port}"
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[1].endswith(marker) and parts[3].upper() == "LISTENING":
                pid = parts[4]
                if pid.isdigit() and pid != "0" and int(pid) != os.getpid():
                    pids.add(pid)
        for pid in pids:
            print(f"[INFO] 检测到端口 {port} 已被旧进程 PID={pid} 占用，正在自动重启清理...")
            subprocess.run(
                ["taskkill", "/F", "/PID", pid],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        if pids:
            time.sleep(0.8)
    except Exception:
        pass


def _open_browser_later(url: str, delay: float = 1.2) -> None:
    time.sleep(delay)
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 NoiseCut（降噪台）主动降噪信息监控工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args(argv)

    _kill_stale_port_listener(args.port)
    url = f"http://{args.host}:{args.port}"

    print(f"============================================================")
    print(f"  NoiseCut（降噪台）· 主动降噪信息监控工作台正在启动")
    print(f"  看板地址 : {url}")
    print(f"  日历订阅 : {url}/api/calendar.ics")
    print(f"  接口文档 : {url}/api/docs")
    print(f"  配置文件 : config/site.yaml · config/sources.yaml · config/keywords.yaml")
    print(f"  按 Ctrl+C 停止服务")
    print(f"============================================================")

    if not args.no_browser:
        threading.Thread(
            target=_open_browser_later, args=(url,), daemon=True
        ).start()

    uvicorn.run("app.api.main:app", host=args.host, port=args.port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
