"""
vpngate_client.build spec — PyInstaller 打包配置 (以 .py 形式维护, 便于版本控制)

打包方式 (推荐使用项目根目录的 build_windows_installer.py 一键完成):
    pyinstaller vpngate_client.spec
"""

from PyInstaller.utils.hooks import collect_data_files

block_cipher = None

hiddenimports = [
    "tkinter",
    "requests",
    "socks",
    "vpngate_client",
    "vpngate_client.core",
    "vpngate_client.gui",
    "vpngate_client.cli",
    "vpngate_client.local_proxy",
    "vpngate_client.tun_manager",
    "vpngate_client.win_proxy",
]

a = Analysis(
    ["run_app.py"],
    pathex=["."],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["matplotlib", "numpy", "scipy", "pandas", "PIL", "pytest"],
    cipher=block_cipher,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="VPNGateClient",
    debug=False,
    strip=False,
    upx=True,
    console=False,           # 无黑色控制台窗口
    disable_windowed_traceback=False,
    icon=None,               # 可指定 .ico 路径
)

app = BUNDLE(
    exe,
    name="VPNGateClient.exe",
)
