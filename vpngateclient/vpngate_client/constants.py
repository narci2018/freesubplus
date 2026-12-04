"""
vpngate_client.constants — 全局常量与路径解析

路径规则:
  - RESOURCE_DIR: 只读资源基准目录 (frozen 下为解包目录/EXE 目录)。
  - APP_DIR:      EXE/项目所在目录, 绿色版场景下可直接写入。
  - DATA_DIR:     可写数据目录 (config.json / logs)。
      * EXE 目录可写 (便携版、用户目录) -> 直接用 APP_DIR, 便于查看/备份/迁移;
      * EXE 目录不可写 (如 Program Files, 普通用户无写权限) ->
        自动回退 %LOCALAPPDATA%\\VPNGateClient, 否则连日志目录都建不出来,
        在 logging 模块 import 阶段就会 PermissionError 崩溃。
"""

import os
import sys
from pathlib import Path

IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    # PyInstaller --onefile: 资源解压到 sys._MEIPASS; onedir: 同级 _internal
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    # 可执行文件所在目录
    APP_DIR = Path(sys.executable).resolve().parent
else:
    RESOURCE_DIR = Path(__file__).resolve().parent.parent
    APP_DIR = RESOURCE_DIR


def _ensure_writable(d: Path) -> bool:
    """尽力创建目录并做真实写入探测 (仅 ACL 检查不可靠, Program Files 亦然)"""
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_probe"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except Exception:
        return False


if _ensure_writable(APP_DIR):
    DATA_DIR = APP_DIR
else:
    _local_appdata = os.environ.get("LOCALAPPDATA")
    DATA_DIR = Path(_local_appdata) if _local_appdata else (Path.home() / "AppData" / "Local")
    DATA_DIR = DATA_DIR / "AuraApp"
    _ensure_writable(DATA_DIR)  # 尽力而为; 再失败则由各调用方自行兜底

CONFIG_FILE = DATA_DIR / "config.json"
LOG_DIR = DATA_DIR / "logs"
CACHE_DIR = DATA_DIR / "cache"
RELAY_CACHE_FILE = CACHE_DIR / "relay_subscription.json"
NODES_CACHE_FILE = CACHE_DIR / "residential_nodes.json"

# 上游默认上游代理端口 (v2rayN / Nekoray 常用)
DEFAULT_UPSTREAM_PROXY = "127.0.0.1:10808"

# 中转节点订阅 (VLESS 等分享链接; 自动测延迟/测速后由内置 xray 转本地 SOCKS5)
DEFAULT_UPSTREAM_SUB_URL = (
    "https://tkricher.kdns.fr/sub?token=96f686f9b492f2358769cf03d139ce63"
)

# 订阅源 (jsDelivr CDN 加速 + GitHub Raw + 本地探针服务三重容灾)
DEFAULT_SUBSCRIPTION_URL = (
    "https://cdn.jsdelivr.net/gh/narci2018/freesubplus@main/output/residential_nodes.json"
)
BACKUP_SUBSCRIPTION_URLS = [
    "https://raw.githubusercontent.com/narci2018/freesubplus/main/output/residential_nodes.json",
    "http://127.0.0.1:18168/api/residential/nodes.json",
]

# VPN Gate 官方公共源 (6个端点: CSV + HTML 格式, 经中转并发拉取, 合并去重多多益善)
VPNGATE_OFFICIAL_API_URLS = (
    "http://v-dot-pn-tok.opengw.net:33304/api/iphone/",   # CSV
    "http://v-dot-pn-ams1.opengw.net:33304/en/",         # HTML
    "https://www.vpngate.net/en/",                       # HTML
    "http://v-dot-pn-ams1.opengw.net:33304/api/iphone/",  # CSV
    "http://www.vpngate.net/api/iphone/",                # CSV
    "https://www.vpngate.net/api/iphone/",               # CSV
)

# 测速源 (多源容灾)
SPEED_TEST_URLS = [
    "https://speed.cloudflare.com/__down?bytes=100000000",
    "https://cachefly.cachefly.net/100mb.test",
    "https://proof.ovh.net/files/100Mb.dat",
    "https://dl.google.com/dl/android/aosp/fastboot.zip",
]

# HTTP 超时 (秒)
HTTP_TIMEOUT = 15
HTTP_TIMEOUT_FALLBACK = 10

# TCP 探活
PING_TIMEOUT = 2.5
PING_TIMEOUT_EXPLORING = 3.5

# VPN Gate 官方公共凭证 (固定账号密码)
VPN_AUTH_USER = "vpn"
VPN_AUTH_PASS = "vpn"
