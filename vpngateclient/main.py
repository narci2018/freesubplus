"""
main.py — 项目入口 (兼容旧命令行用法)

无参数 → 启动桌面 GUI
带参数 → 进入 CLI 模式 (代理模式可选 TUN / 系统代理)

打包入口见 run_app.py 与 vpngate_client/build_installer.py。
"""

import sys

# 兼容 Windows 终端编码 (GBK/CP936/UTF-8)
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from vpngate_client.constants import DEFAULT_SUBSCRIPTION_URL  # noqa: F401
from vpngate_client.cli import run_cli
from vpngate_client.gui import run_gui


def main():
    # 无参数 → GUI; 仅 --gui → GUI; 其余任何参数 (含 -h/--help/未知参数) → CLI argparse 处理
    cli_flags = {"--gui", "gui"}
    user_args = sys.argv[1:]
    is_cli = bool(user_args) and not all(a in cli_flags for a in user_args)
    if not is_cli:
        try:
            run_gui()
            return
        except Exception as e:
            print(f"[警告] 启动 GUI 失败 ({e})，切换为 CLI 命令行输出模式。\n")
    run_cli()


if __name__ == "__main__":
    main()
