"""
vpngate_client/build_installer.py — 一键编译 Windows 安装程序

用法:
    python vpngate_client/build_installer.py              # 完整流程 (清理->打包->安装器)
    python vpngate_client/build_installer.py --exe-only   # 仅生成绿色版单文件 EXE
    python vpngate_client/build_installer.py --no-iso     # 跳过 Inno Setup, 仅打包

产物:
  dist/AuraApp.exe                          # 绿色版单文件, 免安装可运行
  dist/installer/AuraApp_Setup.exe          # Windows 安装程序 (Inno Setup, 双击安装)

依赖:
  pip install pyinstaller
  Inno Setup 6 (可选, 用于生成安装包): https://jrsoftware.org/isdl.php
"""

import argparse
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Optional

import requests

# Windows GBK 控制台编码兜底 (emoji / 中文输出)
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
INSTALLER_DIR = DIST / "installer"
EXE_NAME = "AuraApp"
XRAY_DIR = ROOT / "tools" / "bundle" / "xray"

INNO_SCRIPT = r"""
; AuraApp Inno Setup Script (auto-generated)
[Setup]
AppName=Aura
AppVersion={VERSION}
AppPublisher=freesubplus
DefaultDirName={autopf}\AuraApp
DefaultGroupName=Aura
UninstallDisplayIcon={app}\AuraApp.exe
OutputDir=installer
OutputBaseFilename=AuraNarcissus_Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
WizardStyle=modern

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "{EXE_PATH}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{README_PATH}"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
{OVPN_FILES}

[Icons]
Name: "{group}\Aura"; Filename: "{app}\AuraApp.exe"
Name: "{group}\卸载 Aura"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Aura"; Filename: "{app}\AuraApp.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Run]
Filename: "{app}\AuraApp.exe"; Description: "立即运行 Aura"; Flags: nowait postinstall skipifsilent shellexec

[UninstallDelete]
; 安装到 Program Files 时应用数据写入 %LOCALAPPDATA%\AuraApp, 卸载时一并清理
Type: filesandordirs; Name: "{localappdata}\AuraApp"
{OVPN_CODE}
"""


def _sh(cmd, cwd=None, check=True):
    print(f"  $ {' '.join(str(c) for c in cmd)}")
    r = subprocess.run(cmd, cwd=cwd or ROOT, shell=False,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       encoding="utf-8", errors="replace")
    if r.stdout:
        print(r.stdout[-3000:])
    if check and r.returncode != 0:
        raise SystemExit(f"命令失败 (exit {r.returncode}): {' '.join(str(c) for c in cmd)}")
    return r


def clean():
    print("[1/4] 清理旧构建产物...")
    for d in (BUILD, DIST, ROOT / "VPNGateClient.spec", ROOT / "AuraApp.spec"):
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
        elif d.is_file():
            d.unlink()
    print("  ✓ 已清理 build/ dist/ 旧 spec")


def _collect_tcl_tk():
    """
    Anaconda 环境下 PyInstaller 常漏收 Tcl/Tk 的 DLL 与脚本库 (报
    "DLL load failed while importing _tkinter")。这里显式收集。
    返回 --add-binary/--add-data 参数列表。
    """
    import os
    args = []
    prefix = sys.base_prefix
    dll_dir = os.path.join(prefix, "Library", "bin")
    lib_dir = os.path.join(prefix, "Library", "lib")

    for dll in ("tcl86t.dll", "tk86t.dll", "zlib.dll", "ffi.dll", "ffi-7.dll", "ffi-8.dll"):
        p = os.path.join(dll_dir, dll)
        if os.path.isfile(p):
            args += ["--add-binary", f"{p};."]
    for lib in ("tcl8.6", "tk8.6", "tcl8"):
        p = os.path.join(lib_dir, lib)
        if os.path.isdir(p):
            args += ["--add-data", f"{p};tcl_{lib.replace('.', '_')}"]
    return args


def build_exe():
    print("[2/4] PyInstaller 打包 (onedir 模式, 免解压秒启动)...")
    cmd = [sys.executable, "-m", "PyInstaller",
           "--onedir", "--noconsole",
           "--name", EXE_NAME,
           "--hidden-import", "tkinter",
           "--hidden-import", "socks",
           "--hidden-import", "ssl",
           "--collect-all", "ssl",
           "--hidden-import", "vpngate_client",
           "--hidden-import", "vpngate_client.core",
           "--hidden-import", "vpngate_client.gui",
           "--hidden-import", "vpngate_client.cli",
           "--hidden-import", "vpngate_client.local_proxy",
           "--hidden-import", "vpngate_client.tun_manager",
           "--hidden-import", "vpngate_client.win_proxy",
           "--hidden-import", "vpngate_client.upstream_nodes",
           "--hidden-import", "vpngate_client.mihomo_engine",
           "--collect-all", "customtkinter",
           "--collect-all", "darkdetect"]
    # 内置 xray-core (中转订阅自动选线, 运行时释放到 resources/xray/)
    xray_exe = XRAY_DIR / ("xray.exe" if sys.platform == "win32" else "xray")
    if xray_exe.exists():
        cmd += ["--add-binary", f"{xray_exe};resources/xray"]
    else:
        print(f"  ⚠ 未找到 {xray_exe}, 自动中转功能将不可用")
    # 内置 mihomo 内核 (订阅暴露: .ovpn -> type:openvpn 出站 + vless 入站,
    # 运行时释放到 resources/mihomo/, 与 find_mihomo_binary 的查找顺序对应)
    mihomo_dir = ROOT / "tools" / "bundle" / "mihomo"
    mihomo_exe = mihomo_dir / ("mihomo.exe" if sys.platform == "win32" else "mihomo")
    if mihomo_exe.exists():
        cmd += ["--add-binary", f"{mihomo_exe};resources/mihomo"]
        print(f"  ✓ 内置 mihomo 内核: {mihomo_exe}")
    else:
        print(f"  ⚠ 未找到 {mihomo_exe}, 订阅暴露功能将不可用")
    # Anaconda 的 libssl/libcrypto DLL 在 Library/bin 下, PyInstaller 默认不收集
    _lib_bin = Path(sys.prefix) / "Library" / "bin"
    for _dll in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
        _p = _lib_bin / _dll
        if _p.exists():
            cmd += ["--add-binary", f"{_p};."]
    cmd += _collect_tcl_tk()
    cmd += ["run_app.py"]
    _sh(cmd)
    out = DIST / EXE_NAME / f"{EXE_NAME}.exe"
    if not out.exists():
        raise SystemExit(f"打包失败: 未找到 {out}")
    size_mb = sum(f.stat().st_size for f in (DIST / EXE_NAME).rglob("*") if f.is_file()) / 1024 / 1024
    print(f"  ✓ 生成 {out.parent} ({size_mb:.1f} MB)")
    return out


def _obtain_openvpn_msi() -> Optional[Path]:
    """获取 OpenVPN MSI: 本地 tools/bundle 已有则用之, 否则尝试下载 (可经 OVPN_PROXY)"""
    import os
    ver = "2.6.14"
    name = f"OpenVPN-{ver}-I001-amd64.msi"
    bundled = ROOT / "tools" / "bundle" / name
    if bundled.exists() and bundled.stat().st_size > 1_000_000:
        return bundled
    bundled.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://swupdate.openvpn.org/community/releases/{name}"
    proxies = []
    if os.environ.get("OVPN_PROXY"):
        proxies.append(os.environ["OVPN_PROXY"])
    proxies.append(None)
    for px in proxies:
        try:
            px_desc = f"经代理 {px}" if px else "直连"
            print(f"  ↓ 下载 {name} ({px_desc})...")
            with open(bundled, "wb") as f:
                with requests.get(url, stream=True, timeout=(10, 120),
                                  proxies={"http": px, "https": px} if px else None) as r:
                    r.raise_for_status()
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
            if bundled.stat().st_size > 1_000_000:
                print(f"  ✓ 已下载 {bundled} ({bundled.stat().st_size / 1048576:.1f} MB)")
                return bundled
        except Exception as e:
            print(f"  ⚠ 下载失败: {e}")
        if bundled.exists():
            bundled.unlink(missing_ok=True)
    return None


def build_installer(exe_path: Path, version: str = "2.0.0"):
    print("[3/4] 生成 Inno Setup 安装程序...")
    iss_file = BUILD / "installer.iss"
    iss_file.parent.mkdir(parents=True, exist_ok=True)

    # OpenVPN 嵌入 (获取失败则不嵌入, 目标机需自备)
    ovpn_files_line = ""
    ovpn_code_section = ""
    msi = _obtain_openvpn_msi()
    if msi:
        msi_name = msi.name
        ovpn_files_line = f'Source: "{msi}"; DestDir: "{{tmp}}"; Flags: ignoreversion deleteafterinstall'
        ovpn_code_section = f'''
[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
begin
  if CurStep = ssPostInstall then
    Exec('msiexec.exe',
         '/i "' + ExpandConstant('{{tmp}}\\{msi_name}') + '" /qn /norestart',
         '', SW_SHOW, ewWaitUntilTerminated, ResultCode);
end;
'''
    else:
        print("  ⚠ OpenVPN MSI 获取失败, 安装程序将不含 OpenVPN (可手动放入 tools/bundle/ 后重跑)")

    readme = ROOT / "README.md"
    iss_content = INNO_SCRIPT.replace("{VERSION}", version) \
        .replace("{EXE_PATH}", str(exe_path)) \
        .replace("{README_PATH}", str(readme) if readme.exists() else "README.md") \
        .replace("{OVPN_FILES}", ovpn_files_line) \
        .replace("{OVPN_CODE}", ovpn_code_section)
    iss_file.write_text(iss_content, encoding="utf-8")

    # 查找 Inno Setup 编译器
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        ROOT / "tools" / "InnoSetup" / "ISCC.exe",
    ]
    iscc = next((c for c in candidates if c.exists()), None)
    if not iscc:
        print("  ⚠ 未检测到 Inno Setup 6 (ISCC.exe)。")
        print("    · 安装后重跑: https://jrsoftware.org/isdl.php")
        print("    · 或将 ISCC.exe 放到 tools/InnoSetup/ 目录")
        webbrowser.open("https://jrsoftware.org/isdl.php")
        return None

    INSTALLER_DIR.mkdir(parents=True, exist_ok=True)
    _sh([str(iscc), str(iss_file), f"/O{INSTALLER_DIR}"], cwd=BUILD)
    out = INSTALLER_DIR / "AuraNarcissus_Setup.exe"
    if out.exists():
        print(f"  ✓ 生成安装包 {out} ({out.stat().st_size / 1024 / 1024:.1f} MB)")
        return out
    return None


def main():
    ap = argparse.ArgumentParser(description="一键编译 Windows 安装程序")
    ap.add_argument("--exe-only", action="store_true", help="仅生成绿色版单文件 EXE (跳过安装器)")
    ap.add_argument("--no-iso", action="store_true", help="跳过 Inno Setup 安装器")
    ap.add_argument("--version", default="2.0.0", help="安装包版本号")
    args = ap.parse_args()

    print("=" * 60)
    print(" 🚀 VPN Gate Client 一键构建 (Windows)")
    print("=" * 60)

    # 依赖自检
    try:
        import PyInstaller  # noqa
    except ImportError:
        print("[!] 缺少 pyinstaller, 正在自动安装...")
        _sh([sys.executable, "-m", "pip", "install", "-U", "pyinstaller"])

    clean()
    exe = build_exe()

    if args.exe_only or args.no_iso:
        print("[3/4] 跳过安装器生成 (--exe-only / --no-iso)")
    else:
        setup = build_installer(exe, version=args.version)

    print("\n[4/4] 构建完成 ✅")
    print(f"  · 绿色版目录: {DIST / EXE_NAME} (入口: {EXE_NAME}.exe)")
    if not (args.exe_only or args.no_iso):
        setup_path = INSTALLER_DIR / "AuraNarcissus_Setup.exe"
        print(f"  · 安装程序:     {setup_path if setup_path.exists() else '(未生成, 见上方提示)'}")
    print("\n提示: 分发到其他 PC 无需 Python 环境; TUN 模式需目标机管理员权限。")


if __name__ == "__main__":
    main()
