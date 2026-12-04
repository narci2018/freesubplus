"""
run_app.py — PyInstaller 打包入口

打包命令:
    pyinstaller --onefile --noconsole --name VPNGateClient run_app.py
"""
import sys

from vpngate_client.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
