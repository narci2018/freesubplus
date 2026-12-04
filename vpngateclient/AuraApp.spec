# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('C:\\Users\\narci\\anaconda3\\Library\\lib\\tcl8.6', 'tcl_tcl8_6'), ('C:\\Users\\narci\\anaconda3\\Library\\lib\\tk8.6', 'tcl_tk8_6'), ('C:\\Users\\narci\\anaconda3\\Library\\lib\\tcl8', 'tcl_tcl8')]
binaries = [('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\xray\\xray.exe', 'resources/xray'), ('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\mihomo\\mihomo.exe', 'resources/mihomo'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\libssl-3-x64.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\libcrypto-3-x64.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\tcl86t.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\tk86t.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\zlib.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi-7.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi-8.dll', '.')]
hiddenimports = ['tkinter', 'socks', 'ssl', 'vpngate_client', 'vpngate_client.core', 'vpngate_client.gui', 'vpngate_client.cli', 'vpngate_client.local_proxy', 'vpngate_client.tun_manager', 'vpngate_client.win_proxy', 'vpngate_client.upstream_nodes', 'vpngate_client.mihomo_engine']
tmp_ret = collect_all('ssl')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('customtkinter')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('darkdetect')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['run_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='AuraApp',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='AuraApp',
)
