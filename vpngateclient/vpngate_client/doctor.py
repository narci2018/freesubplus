"""
vpngate_client.doctor — 依赖完整性体检

一次性检查连接所需的全链路依赖, 在 GUI 启动与 CLI 连接前给出明确结论:
  1. OpenVPN 核心程序 (openvpn.exe)     — 仅 TUN 全局模式必须 (系统代理模式不需要)
  2. TAP-Windows6 虚拟网卡驱动          — 仅 TUN 全局模式必须
  3. PySocks (经上游代理探测时需要)
  4. 数据目录可写 (config/logs 落盘)
  5. 上游代理连通性 (启用时)

注: 系统代理模式为纯用户态转发 (本地 HTTP 代理 → 本地 SOCKS5/xray),
只需 xray 内核可用, 不依赖 OpenVPN/TAP/管理员权限。
"""

import shutil
import socket
import subprocess
import sys
from typing import Dict, List, Optional

from .constants import DATA_DIR
from .logging_util import get_logger

logger = get_logger("doctor")

IS_WINDOWS = sys.platform == "win32"

# 与 tun_manager 保持一致的驱动检测关键字
_TAP_HWID = "tap0901"


def _run_quiet(cmd: List[str], timeout: int = 10) -> subprocess.CompletedProcess:
    try:
        # CREATE_NO_WINDOW: 防止体检时弹出 CMD 窗口一闪而过。
        # 显式 utf-8 + replace: 中文系统下子进程可能输出 GBK (如 netsh),
        # text=True 的默认解码器可能直接抛 UnicodeDecodeError 崩掉读取线程。
        return subprocess.run(cmd, capture_output=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              creationflags=0x08000000 if IS_WINDOWS else 0)
    except Exception:
        return subprocess.CompletedProcess(cmd, -1, "", "")


def check_openvpn() -> Dict:
    """检查 OpenVPN 核心: 返回 {ok, version, path, detail}"""
    from .core import VpnGateClientCore

    path = VpnGateClientCore.find_openvpn_binary()
    if not path:
        return {
            "name": "OpenVPN 核心程序",
            "ok": False,
            "detail": "未找到 openvpn.exe (需要 OpenVPN Community 2.4+)",
            "version": None,
            "path": None,
        }
    try:
        r = _run_quiet([path, "--version"], timeout=10)
        first = (r.stdout or "").splitlines()[0] if (r.stdout or "").strip() else ""
        # 例: OpenVPN 2.6.14 x86_64-w64-mingw32 ...
        version = first.split()[1] if first.lower().startswith("openvpn") and len(first.split()) > 1 else None
    except Exception:
        version = None
    ok = bool(version) and tuple(int(x) for x in version.split(".")[:2] if x.isdigit()) >= (2, 4)
    return {
        "name": "OpenVPN 核心程序",
        "ok": ok,
        "detail": f"{path} ({version or '版本未知'})",
        "version": version,
        "path": path,
    }


def check_tap_driver() -> Dict:
    """检查 TAP-Windows6 驱动 (TUN 模式必需)"""
    if not IS_WINDOWS:
        return {"name": "TAP-Windows6 驱动", "ok": True, "detail": "非 Windows, 跳过"}
    r = _run_quiet(["netcfg", "-q", _TAP_HWID], timeout=15)
    installed = (r.returncode == 0) and (_TAP_HWID in (r.stdout or ""))
    return {
        "name": "TAP-Windows6 驱动",
        "ok": installed,
        "detail": "已安装" if installed else "未安装 (TUN 全局模式需要; OpenVPN 2.4+ MSI 自带)",
        "version": None,
        "path": None,
    }


def check_pysocks() -> Dict:
    """PySocks: 走上游代理探测/拉取时需要"""
    try:
        import socks  # noqa: F401
        ok = True
        detail = "已安装"
    except ImportError:
        ok = False
        detail = "未安装 (启用上游代理时探测/拉取需要)"
    return {"name": "PySocks 模块", "ok": ok, "detail": detail, "version": None, "path": None}


def check_data_dir() -> Dict:
    """数据目录可写性 (config.json / logs 落盘)"""
    probe = DATA_DIR / ".doctor_probe"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
        probe.unlink()
        return {"name": "数据目录", "ok": True, "detail": str(DATA_DIR), "version": None, "path": str(DATA_DIR)}
    except Exception as e:
        return {"name": "数据目录", "ok": False, "detail": f"{DATA_DIR} 不可写: {e}", "version": None, "path": str(DATA_DIR)}


def check_upstream_proxy(host: str = "127.0.0.1", port: int = 10808, timeout: float = 2.0) -> Dict:
    """上游代理 TCP 可达性 (仅连通性, 不做协议握手)"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {
                "name": "上游代理",
                "ok": True,
                "detail": f"{host}:{port} 可达",
                "version": None,
                "path": None,
            }
    except Exception as e:
        return {
            "name": "上游代理",
            "ok": False,
            "detail": f"{host}:{port} 不可达: {type(e).__name__}",
            "version": None,
            "path": None,
        }


def run_full_check(include_proxy: Optional[str] = None) -> List[Dict]:
    """
    运行完整体检, 返回结果列表。
    include_proxy: "127.0.0.1:10808" 形式则附带上游代理连通性检查。

    v3.3: OpenVPN/TAP 检查已移除 —— 连接引擎为 mihomo 内核用户态隧道,
    全链路零 openvpn.exe / TAP / 管理员依赖。
    """
    results = [check_pysocks(), check_data_dir()]
    if include_proxy:
        try:
            h, _, p = include_proxy.partition(":")
            results.append(check_upstream_proxy(h, int(p or 10808)))
        except Exception:
            pass
    for r in results:
        (logger.info if r["ok"] else logger.warning)("体检 %s: %s", r["name"], r["detail"])
    return results


def format_report(results: List[Dict]) -> str:
    lines = []
    for r in results:
        flag = "✓" if r["ok"] else "✗"
        lines.append(f"  [{flag}] {r['name']}: {r['detail']}")
    return "\n".join(lines)
