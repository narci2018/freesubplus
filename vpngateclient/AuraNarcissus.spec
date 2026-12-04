# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('C:\\Users\\narci\\anaconda3\\Library\\lib\\tcl8.6', 'tcl_tcl8_6'), ('C:\\Users\\narci\\anaconda3\\Library\\lib\\tk8.6', 'tcl_tk8_6'), ('C:\\Users\\narci\\anaconda3\\Library\\lib\\tcl8', 'tcl_tcl8'), ('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\xray\\geoip.dat', 'resources/xray'), ('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\xray\\geosite.dat', 'resources/xray'), ('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\xray\\wintun.dll', 'resources/xray')]
binaries = [('C:\\Users\\narci\\anaconda3\\Library\\bin\\tcl86t.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\tk86t.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\zlib.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi-7.dll', '.'), ('C:\\Users\\narci\\anaconda3\\Library\\bin\\ffi-8.dll', '.'), ('C:\\Tools2\\freesub\\vpngateclient\\tools\\bundle\\xray\\xray.exe', 'resources/xray')]
hiddenimports = ['tkinter', 'socks']
tmp_ret = collect_all('vpngate_client')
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
    a.binaries,
    a.datas,
    [],
    name='AuraNarcissus',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
)
