"""
vpngate_client/__main__.py — frozen 打包后的程序入口

PyInstaller 打包时指定 entry `vpngate_client.__main__:main`，
exe 双击即启动 GUI；控制台日志同时写入 logs/ 目录便于排查。
"""

import sys
import traceback

from .constants import IS_FROZEN
from .logging_util import get_logger, log_exception

logger = get_logger("main")


def main():
    try:
        # Windows 终端编码兜底
        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

        # 默认启动 GUI; 支持 --cli 进入命令行模式
        if "--cli" in sys.argv or (not IS_FROZEN and "--nogui" in sys.argv):
            from .cli import run_cli
            return run_cli()

        from .gui import run_gui
        return run_gui()
    except Exception as e:
        import traceback
        try:
            with open("crash.txt", "w", encoding="utf-8") as f:
                f.write(traceback.format_exc())
        except Exception:
            pass
        log_exception(logger, "启动异常: ")
        if not IS_FROZEN:
            traceback.print_exc()
        # frozen + noconsole 模式下 stdin 不可用, input() 会永久挂住进程
        return 1


if __name__ == "__main__":
    sys.exit(main())
