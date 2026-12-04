"""
vpngate_client.win_proxy — 系统代理模式 (Windows WinINET / 注册表)

实现 Windows "Internet 选项 -> 连接 -> 局域网设置" 中的代理开关，即绝大多数
桌面软件 (Chrome/Edge 及所有走 WinINET/WinHTTP 的程序) 遵循的系统级代理。

原理: 直接改写 HKCU\\...\\Internet Settings 的 ProxyEnable/ProxyServer/Override,
并通过 InternetSetOption(NULL, INTERNET_OPTION_SETTINGS_CHANGED / REFRESH, ...)
广播让正在运行的程序立即感知，无需重启。

注意: 该设置是 per-user (HKCU) 的，仅影响当前用户会话。
"""

import ctypes
import socket
import sys
from typing import Optional, Tuple

from .logging_util import get_logger

logger = get_logger("win_proxy")

IS_WINDOWS = sys.platform == "win32"

_INTERNET_OPTION_REFRESH = 37
_INTERNET_OPTION_SETTINGS_CHANGED = 39

_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
# 本程序占用系统代理时写入的快照标记/备份值 (用于崩溃后恢复用户原有代理设置)
_OWNED_FLAG = "Aura_Proxy_Owned"
_BAK_ENABLE = "Aura_Bak_ProxyEnable"
_BAK_SERVER = "Aura_Bak_ProxyServer"
_BAK_OVERRIDE = "Aura_Bak_ProxyOverride"


def _wininet_refresh():
    """广播设置变更，让已运行的程序立即感知"""
    try:
        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(None, _INTERNET_OPTION_SETTINGS_CHANGED, None, 0)
        wininet.InternetSetOptionW(None, _INTERNET_OPTION_REFRESH, None, 0)
        return True
    except Exception as e:
        logger.error("WinINET 刷新失败: %s", e)
        return False


def _reg():
    import winreg
    return winreg


def get_windows_system_proxy() -> Optional[str]:
    """读取当前 Windows 系统代理 (IE/WinINET 设置), 返回 "http://host:port" 或 None。

    用途: 官方源拉取的"系统代理竞速"路径 —— 有些网络环境下官方站点只有经
    用户已有的系统代理 (v2rayN/Clash 等) 才可达。
    """
    if not IS_WINDOWS:
        return None
    try:
        k = _reg().OpenKey(_reg().HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enable = int(_read_value(k, "ProxyEnable", 0) or 0)
        srv = _read_value(k, "ProxyServer", "") or ""
        _reg().CloseKey(k)
        if not enable or not srv:
            return None
        if "=" in srv:  # 形如 http=...;https=...
            for part in srv.split(";"):
                if part.lower().startswith(("http=", "https=")):
                    srv = part.split("=", 1)[1]
                    break
        if "://" not in srv:
            srv = "http://" + srv
        return srv
    except Exception:
        return None


def _read_value(k, name, default):
    import winreg
    try:
        return winreg.QueryValueEx(k, name)[0]
    except FileNotFoundError:
        return default


def set_system_proxy(proxy_host: str, proxy_port: int,
                     override: str = "<local>") -> Tuple[bool, str]:
    """
    启用系统代理。启用前把用户原有设置快照到注册表备份值,
    供 clear_system_proxy 还原或程序崩溃后自愈。
    """
    if not IS_WINDOWS:
        return False, "仅支持 Windows"

    server = f"{proxy_host}:{proxy_port}"
    try:
        winreg = _reg()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _KEY_PATH, 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as k:
            # 仅在非本程序持有时快照, 避免重复连接覆盖用户的原始设置
            owned = _read_value(k, _OWNED_FLAG, 0)
            if not owned:
                winreg.SetValueEx(k, _BAK_ENABLE, 0, winreg.REG_DWORD,
                                  int(_read_value(k, "ProxyEnable", 0) or 0))
                srv = _read_value(k, "ProxyServer", "") or ""
                winreg.SetValueEx(k, _BAK_SERVER, 0, winreg.REG_SZ, srv)
                ovr = _read_value(k, "ProxyOverride", "") or ""
                winreg.SetValueEx(k, _BAK_OVERRIDE, 0, winreg.REG_SZ, ovr)
                winreg.SetValueEx(k, _OWNED_FLAG, 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, server)
            winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, override or "<local>")
        ok = _wininet_refresh()
        msg = f"系统代理已启用 -> {server}"
        if not ok:
            msg += " (提示: 部分程序需重启后生效)"
        logger.info(msg)
        return True, msg
    except Exception as e:
        logger.error("启用系统代理失败: %s", e)
        return False, f"启用系统代理失败: {e}"


def _delete_value(k, name):
    import winreg
    try:
        winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def set_system_proxy_disabled() -> Tuple[bool, str]:
    """TUN 模式下临时关闭系统代理 (但保留用户原有代理快照备份, 供断开时完整恢复)"""
    if not IS_WINDOWS:
        return False, "仅支持 Windows"
    try:
        winreg = _reg()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _KEY_PATH, 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as k:
            owned = _read_value(k, _OWNED_FLAG, 0)
            if not owned:
                winreg.SetValueEx(k, _BAK_ENABLE, 0, winreg.REG_DWORD,
                                  int(_read_value(k, "ProxyEnable", 0) or 0))
                srv = _read_value(k, "ProxyServer", "") or ""
                winreg.SetValueEx(k, _BAK_SERVER, 0, winreg.REG_SZ, srv)
                ovr = _read_value(k, "ProxyOverride", "") or ""
                winreg.SetValueEx(k, _BAK_OVERRIDE, 0, winreg.REG_SZ, ovr)
                winreg.SetValueEx(k, _OWNED_FLAG, 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
        _wininet_refresh()
        return True, "TUN 模式: 已临时停用系统代理 (已备份用户原代理设置)"
    except Exception as e:
        logger.error("临时停用系统代理失败: %s", e)
        return False, f"临时停用系统代理失败: {e}"


def clear_system_proxy() -> Tuple[bool, str]:
    """关闭系统代理; 仅在本程序持有快照 (owned=1) 时恢复用户原有代理设置。

    所有权保护 (v2rayN/Clash 共存修复): owned=0 时绝不动 ProxyEnable ——
    系统代理可能正被 v2rayN 等第三方持有, 无条件清零会把别人的代理设置
    抹掉 (症状: 启动 Aura 后 v2rayN 断网, 重启 v2rayN 才恢复)。
    """
    if not IS_WINDOWS:
        return False, "仅支持 Windows"
    try:
        winreg = _reg()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _KEY_PATH, 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as k:
            owned = _read_value(k, _OWNED_FLAG, 0)
            if not owned:
                # 不是本程序占用的代理: 观望, 不做任何改写。
                # (唯一例外: 注册表里残留指向本程序 18119 端口的孤儿代理,
                #  由 recover_stale_system_proxy 在启动时显式处理)
                msg = "系统代理非本程序占用, 保持现状不动"
                logger.info(msg)
                return True, msg
            # 本程序持有: 恢复用户原设置
            bak_enable = int(_read_value(k, _BAK_ENABLE, 0) or 0)
            bak_server = _read_value(k, _BAK_SERVER, "") or ""
            bak_override = _read_value(k, _BAK_OVERRIDE, "") or ""
            # 备份有效性校验: 若快照为空 (快照时机恰逢第三方代理未开启),
            # 恢复成 ProxyEnable=0 等于替用户关掉第三方代理, 保持关闭前状态即可
            if bak_enable and bak_server:
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, bak_server)
                if bak_override:
                    winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, bak_override)
                else:
                    _delete_value(k, "ProxyOverride")
                msg = f"系统代理已关闭, 已恢复用户原有代理设置 -> {bak_server}"
            else:
                # 原本就没有第三方代理: 安全关闭
                winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
                _delete_value(k, "ProxyServer")
                _delete_value(k, "ProxyOverride")
                msg = "系统代理已关闭 (断开前无第三方代理)"
            for name in (_OWNED_FLAG, _BAK_ENABLE, _BAK_SERVER, _BAK_OVERRIDE):
                _delete_value(k, name)
        _wininet_refresh()
        logger.info(msg)
        return True, msg
    except Exception as e:
        logger.error("关闭系统代理失败: %s", e)
        return False, f"关闭系统代理失败: {e}"


def recover_stale_system_proxy(listen_port: int = 18119,
                               host: str = "127.0.0.1") -> bool:
    """崩溃自愈: 若注册表里的系统代理仍指向本程序但本地端口已无人监听,
    说明上次异常退出, 恢复用户原设置。返回是否执行了恢复。"""
    if not IS_WINDOWS:
        return False
    try:
        winreg = _reg()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY_PATH, 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            owned = _read_value(k, _OWNED_FLAG, 0)
            server = str(_read_value(k, "ProxyServer", "") or "")
        if not owned and f"{host}:{listen_port}" not in server:
            return False
        # 端口仍在服务 → 正常运行中, 不动
        try:
            with socket.create_connection((host, listen_port), timeout=0.4):
                return False
        except OSError:
            pass
        logger.warning("检测到系统代理残留 (指向 %s 但端口无服务), 自动恢复原设置", server)
        if owned:
            clear_system_proxy()
            return True
        # 孤儿残留 (owned 标记丢失但 ProxyServer 仍指向本程序 18119):
        # 直接关闭该指向死端口的代理; 若备份快照存在则按备份还原
        try:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _KEY_PATH, 0,
                                    winreg.KEY_READ | winreg.KEY_WRITE) as k:
                bak_enable = int(_read_value(k, _BAK_ENABLE, 0) or 0)
                bak_server = _read_value(k, _BAK_SERVER, "") or ""
                bak_override = _read_value(k, _BAK_OVERRIDE, "") or ""
                if bak_enable and bak_server:
                    winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 1)
                    winreg.SetValueEx(k, "ProxyServer", 0, winreg.REG_SZ, bak_server)
                    if bak_override:
                        winreg.SetValueEx(k, "ProxyOverride", 0, winreg.REG_SZ, bak_override)
                else:
                    winreg.SetValueEx(k, "ProxyEnable", 0, winreg.REG_DWORD, 0)
                    _delete_value(k, "ProxyServer")
                for name in (_OWNED_FLAG, _BAK_ENABLE, _BAK_SERVER, _BAK_OVERRIDE):
                    _delete_value(k, name)
            _wininet_refresh()
        except Exception as e:
            logger.debug("孤儿代理清理失败: %s", e)
        return True
    except Exception as e:
        logger.debug("自愈检查失败: %s", e)
        return False


def get_system_proxy() -> Tuple[bool, Optional[str]]:
    """读取当前系统代理状态 (enabled, server)"""
    if not IS_WINDOWS:
        return False, None
    try:
        winreg = _reg()
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            enabled, _ = winreg.QueryValueEx(k, "ProxyEnable")
            try:
                server, _ = winreg.QueryValueEx(k, "ProxyServer")
            except FileNotFoundError:
                server = None
        return bool(enabled), server
    except Exception:
        return False, None


def run_as_admin(params: str = "") -> bool:
    """请求以管理员权限重新启动当前程序 (ShellExecuteW runas)"""
    if not IS_WINDOWS:
        return False
    try:
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, params, None, 1  # SW_SHOWNORMAL
        )
        return ret > 32  # <=32 表示失败/用户取消
    except Exception as e:
        logger.error("提权重启失败: %s", e)
        return False
