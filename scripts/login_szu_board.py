"""独立一键弹窗登录深大校园公文通（获取 7 天 CASTGC 多域票据）。"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.collectors.szu_auth import interactive_login_szu_board


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    print("============================================================")
    print("  深大校园公文通 · 免 F12 一键可视化扫码登录")
    print("  即将弹出深大统一身份认证窗口，请勾选「7天免登录」后完成扫码/登录")
    print("  登录成功进入公文通后窗口将自动关闭并保存 7 天自动换票凭证")
    print("============================================================")
    res = interactive_login_szu_board(PROJECT_ROOT, timeout_seconds=180)
    if res.ok:
        print(f"[成功] {res.message}")
        return 0
    print(f"[未完成] {res.message}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
