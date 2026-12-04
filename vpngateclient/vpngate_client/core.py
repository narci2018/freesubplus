"""
vpngate_client.core — 核心模块

提供节点订阅拉取、高并发 TCP 延迟测活、网络测速与 OpenVPN 引擎生命周期管理。
frozen (PyInstaller) 与源码两种运行方式均支持。

相对旧版 client_core.py 的修复与增强:
  1. 配置/日志路径 frozen 感知: 优先 EXE 同目录 (便携), 目录不可写时
     自动回退 %LOCALAPPDATA%\\VPNGateClient (安装到 Program Files 场景)。
  2. batch_ping 并发计数加锁, 修复多线程下 completed += 1 的竞态。
  3. connect/disconnect 全程持锁, 修复并发调用导致的僵尸 OpenVPN 进程。
  4. OpenVPN 进程退出后 wait() 回收, 不再泄漏进程句柄。
  5. generate_ovpn_config 支持全局接管 (TUN) / 不改路由两种模式, 导出配置时
     不再写入指向本机临时目录的 auth-user-pass 行 (旧版导出配置到其他电脑会连不上)。
  6. 注入 block-outside-dns (Windows) 防止 VPN 连接后 DNS 泄漏。
"""

import os
import sys
import re
import csv
import ssl
import time

# 兼容 Windows 损坏证书库, 防止 SSLError: [ASN1: NOT_ENOUGH_DATA]
try:
    ssl.create_default_context()
except Exception:
    try:
        import certifi
        _orig_create_ctx = ssl.create_default_context
        def _safe_create_ctx(*args, **kwargs):
            if "cafile" not in kwargs:
                kwargs["cafile"] = certifi.where()
            return _orig_create_ctx(*args, **kwargs)
        ssl.create_default_context = _safe_create_ctx
        ssl._create_default_https_context = _safe_create_ctx
    except Exception:
        pass

import socket
import json
import struct
import base64
import tempfile
import threading
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from typing import Dict, List, Optional, Any, Callable, Tuple

import requests

try:
    import socks
except ImportError:
    socks = None

from .constants import (
    CONFIG_FILE,
    DEFAULT_SUBSCRIPTION_URL,
    BACKUP_SUBSCRIPTION_URLS,
    VPNGATE_OFFICIAL_API_URLS,
    SPEED_TEST_URLS,
    HTTP_TIMEOUT,
    HTTP_TIMEOUT_FALLBACK,
    PING_TIMEOUT,
    DEFAULT_UPSTREAM_PROXY,
    NODES_CACHE_FILE,
    CACHE_DIR,
    VPN_AUTH_USER,
    VPN_AUTH_PASS,
    IS_FROZEN,
)
from .logging_util import get_logger
from .texts import t
from .win_proxy import get_windows_system_proxy

logger = get_logger("core")

IS_WINDOWS = sys.platform == "win32"

# 常见国家/地区中文名映射 (VPN Gate 官方源仅有英文名, 缺失时回退英文)
COUNTRY_NAME_CN = {
    "US": "美国", "JP": "日本", "KR": "韩国", "SG": "新加坡", "HK": "香港",
    "TW": "台湾", "DE": "德国", "GB": "英国", "FR": "法国", "NL": "荷兰",
    "CA": "加拿大", "AU": "澳大利亚", "RU": "俄罗斯", "IN": "印度", "BR": "巴西",
    "IT": "意大利", "ES": "西班牙", "SE": "瑞典", "CH": "瑞士", "TH": "泰国",
    "VN": "越南", "MY": "马来西亚", "ID": "印度尼西亚", "PH": "菲律宾",
    "TR": "土耳其", "UA": "乌克兰", "PL": "波兰", "CZ": "捷克", "AT": "奥地利",
    "BE": "比利时", "NO": "挪威", "DK": "丹麦", "FI": "芬兰", "IE": "爱尔兰",
    "PT": "葡萄牙", "RO": "罗马尼亚", "MX": "墨西哥", "AR": "阿根廷",
    "CL": "智利", "CO": "哥伦比亚", "NZ": "新西兰", "IL": "以色列",
    "AE": "阿联酋", "SA": "沙特阿拉伯", "ZA": "南非", "EG": "埃及",
    "GR": "希腊", "HU": "匈牙利", "BG": "保加利亚", "SK": "斯洛伐克",
    "SI": "斯洛文尼亚", "EE": "爱沙尼亚", "LV": "拉脱维亚", "LT": "立陶宛",
    "LU": "卢森堡", "IS": "冰岛", "CN": "中国", "MD": "摩尔多瓦",
    "RS": "塞尔维亚", "HR": "克罗地亚", "GE": "格鲁吉亚", "AM": "亚美尼亚",
    "KZ": "哈萨克斯坦", "PE": "秘鲁", "UY": "乌拉圭", "EC": "厄瓜多尔",
    "MA": "摩洛哥", "KE": "肯尼亚", "NG": "尼日利亚", "PK": "巴基斯坦",
    "BD": "孟加拉国", "LK": "斯里兰卡", "NP": "尼泊尔", "MN": "蒙古",
    "KH": "柬埔寨", "LA": "老挝", "MM": "缅甸", "BY": "白俄罗斯",
    "AZ": "阿塞拜疆", "IQ": "伊拉克", "IR": "伊朗", "QA": "卡塔尔",
    "KW": "科威特", "OM": "阿曼", "JO": "约旦", "LB": "黎巴嫩",
}


def _flag_emoji(code: str) -> str:
    """由两位国家码生成旗帜 emoji, 无效时回退地球图标"""
    try:
        letters = [c for c in (code or "").upper() if "A" <= c <= "Z"]
        if len(letters) != 2:
            return "🌐"
        return "".join(chr(0x1F1E6 + ord(c) - 65) for c in letters)
    except Exception:
        return "🌐"


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


DEFAULT_CONFIG = {
    "subscription_url": DEFAULT_SUBSCRIPTION_URL,
    "upstream_sub_url": "",
}


def load_client_config() -> Dict[str, Any]:
    """读取本地持久化配置，若不存在则生成默认配置"""
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return {**DEFAULT_CONFIG, **data}
        except Exception as e:
            logger.warning("配置文件损坏, 使用默认配置: %s", e)
    save_client_config(DEFAULT_CONFIG)
    return dict(DEFAULT_CONFIG)


def save_client_config(cfg: Dict[str, Any]):
    """持久化保存客户端配置"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error("保存配置文件失败: %s", e)


def parse_proxy(proxy_str: Optional[str]) -> Optional[Dict[str, Any]]:
    """
    智能解析上游代理地址，默认按 SOCKS5 协议解析。
    支持格式:
      - 127.0.0.1:10808
      - socks5://127.0.0.1:10808
      - socks5h://127.0.0.1:10808
      - socks4://127.0.0.1:10808
      - http://127.0.0.1:10808
    """
    if not proxy_str or not str(proxy_str).strip():
        return None
    p = str(proxy_str).strip()
    if "://" not in p:
        p = "socks5://" + p
    try:
        u = urlparse(p)
        scheme = (u.scheme or "socks5").lower()
        host = u.hostname or "127.0.0.1"
        port = u.port or 10808
        return {
            "raw": p,
            "scheme": scheme,
            "host": host,
            "port": port,
            "username": u.username,
            "password": u.password,
        }
    except Exception:
        return None


def _requests_proxy_url(parsed: Dict[str, Any]) -> str:
    """根据解析结果构造 requests 可用的代理 URL"""
    scheme = parsed["scheme"]
    if scheme.startswith("socks5"):
        return f"socks5h://{parsed['host']}:{parsed['port']}"
    if scheme.startswith("socks4"):
        return f"socks4a://{parsed['host']}:{parsed['port']}"
    return f"http://{parsed['host']}:{parsed['port']}"


def detect_tap_adapter_ip() -> Optional[str]:
    """
    检测 TAP/TUN 虚拟网卡的 IPv4 地址 (OpenVPN 默认 TAP 网段 10.x.x.x)。
    系统代理模式需要绑定该 IP 作为本地代理出口, 让代理流量进隧道。
    """
    if not IS_WINDOWS:
        return None
    try:
        import ipaddress
        import socket as _s
        hostname = _s.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ipaddress.ip_address(ip).is_private and not ip.startswith("127."):
                # 排除常见家用局域网网段, 剩余 10.x 即 TAP 默认网段
                if ip.startswith("10.") and not ip.startswith("10.255.255."):
                    return ip
        return None
    except Exception:
        return None


# ======================================================================
# 探测层 v2: 结构化结果 / 失败分类 / 有界重试 / SOCKS5 UDP ASSOCIATE
# ======================================================================
# 探测结果级别 (强 -> 弱):
#   ovpn : 收到合法 OpenVPN 硬重置应答 (0x40)  —— 唯一计入"可用"的强判据
#   tls  : TLS 握手成功但无 OpenVPN 应答       —— 诊断标签, 不计入可用
#   tcp  : 仅 TCP 握手成功 (端口开着, 不应答)   —— 诊断标签, 不计入可用
#   dead : 不可达 / 超时 / 应答为空
LV_OVPN, LV_TLS, LV_TCP, LV_DEAD = "ovpn", "tls", "tcp", "dead"

# 失败原因分类 (用于诊断与有界重试):
#   timeout  对方或中转在超时内无响应          —— 可重试
#   no_reply TCP/UDP 已通但对探测包无应用层应答 —— 可重试
#   empty    中转路径下 recv 返回空 (xray 对不可达目标 ~2s 后关连接) —— 可重试
#   refused  TCP RST / ICMP 端口不可达         —— 不重试
#   reset    连接被重置                        —— 不重试
#   dns      域名解析失败                      —— 不重试
#   proxy_error  SOCKS5/HTTP 代理本身故障      —— 不重试 (是中转的问题不是节点的问题)
#   auth     SOCKS5 认证被拒                   —— 不重试
#   其他异常类型名小写                          —— 不重试
RETRYABLE_REASONS = {"timeout", "no_reply", "empty"}

# SOCKS5 UDP ASSOCIATE 探测开关 (探测层 v2.1):
# 实测判决 (2026-11-23): xray 系 SOCKS5 的 UDP ASSOCIATE 对 OpenVPN 私有协议
# 流量必死 —— 同一条通路 DNS 查询 8.8.8.8:53 完美应答 (证明 UDP 转发路径健康),
# OpenVPN 硬重置包却必超时 (xray sniffing/路由把私有协议 UDP 包丢弃)。
# 默认 False: UDP 节点 + 代理 的探测组合一律拒绝发起 ASSOCIATE, 按
# "udp_proxy_disabled" 判死, 避免假阴性; UDP 中转轮已回退直连。
# 仅当确知前置代理支持透明转发任意 UDP 负载时设为 True。
ENABLE_UDP_ASSOCIATE_PROBE = False

# 中转健康金丝雀: 对公网 443 做真实 TLS 握手 (SOCKS5 connect 单独成功不算健康)。
# 三元组: (ip, port, sni)。实测教训: Cloudflare 边缘 (1.1.1.1 / 104.16.x.x)
# 对裸 IP SNI 直接拒绝握手 (SSLV3_ALERT_HANDSHAKE_FAILURE), 必须携带匹配
# 的 SNI; 8.8.8.8 (Google) 无 SNI 可正常握手, 经前置代理实测稳定。
CANARY_TARGETS = [
    ("8.8.8.8", 443, None),                  # Google DNS: 无 SNI 可握手, 首选
    ("1.1.1.1", 443, "cloudflare-dns.com"),  # Cloudflare: 必须带 SNI
]


class ProbeResult:
    """单次探测的结构化结果, 替代裸 9999 哨兵值。

    ok 属性 = 可用判据 (仅 level == LV_OVPN; tls/tcp 只是诊断标签)。
    tcp_ms  = 纯 TCP/UDP 握手耗时 (失败时为 None)
    probe_ms= 从发起到拿到应用层应答的耗时 (失败时为 None)
    attempts= 实际尝试次数
    """

    __slots__ = ("level", "reason", "transport", "tcp_ms", "probe_ms", "attempts")

    def __init__(self, level: str = LV_DEAD, reason: str = "timeout",
                 transport: str = "tcp", tcp_ms: Optional[int] = None,
                 probe_ms: Optional[int] = None, attempts: int = 1):
        self.level = level
        self.reason = reason
        self.transport = transport
        self.tcp_ms = tcp_ms
        self.probe_ms = probe_ms
        self.attempts = attempts

    @property
    def ok(self) -> bool:
        return self.level == LV_OVPN

    def __repr__(self) -> str:  # pragma: no cover
        return (f"ProbeResult(level={self.level}, reason={self.reason}, "
                f"transport={self.transport}, tcp_ms={self.tcp_ms}, "
                f"probe_ms={self.probe_ms}, attempts={self.attempts})")


def _classify_exc(e: Exception) -> str:
    """异常 -> 失败原因短标签"""
    if isinstance(e, socket.timeout):
        return "timeout"
    if isinstance(e, ConnectionRefusedError):
        return "refused"
    if isinstance(e, ConnectionResetError):
        return "reset"
    if isinstance(e, socket.gaierror):
        return "dns"
    name = type(e).__name__
    return "proxy_error" if "Proxy" in name else name.lower()


class Socks5Udp:
    """最小 SOCKS5 UDP ASSOCIATE 客户端 (PySocks 不支持 UDP ASSOCIATE)。

    ⚠ 探测层 v2.1 (2026-11-23): 该通路对 OpenVPN 私有协议流量不可靠 ——
    xray 系 SOCKS5 的 sniffing/路由会把 OpenVPN UDP 包丢弃 (同通路 DNS
    查询却完美应答, 证明转发机制本身活着)。由 ENABLE_UDP_ASSOCIATE_PROBE
    开关 (默认 False) 控制 _probe_once 是否走此路径; 关闭时 UDP+代理
    组合直接判 udp_proxy_disabled。本类仍保留: DNS/诊断类 UDP 流量、
    以及明确支持透明 UDP 转发的代理环境可用。
    仅实现无认证分支; xray inbound 已开 udp:true。
    """

    def __init__(self, host: str, port: int, timeout: float = 5.0):
        self._timeout = timeout
        # 控制通道: TCP 握手 + UDP ASSOCIATE
        self.ctrl = socket.create_connection((host, port), timeout)
        self.ctrl.settimeout(timeout)
        self.ctrl.sendall(b"\x05\x01\x00")            # methods: no-auth
        resp = self._rx_exact(2)
        if resp[0] != 5 or resp[1] != 0:
            raise OSError(f"socks5 auth rejected: {resp.hex()}")
        # UDP ASSOCIATE: DST.ADDR/PORT 仅作为期望的出口参考, xray 接受 0.0.0.0:0
        self.ctrl.sendall(b"\x05\x03\x00\x01" + b"\x00" * 4 + b"\x00\x00")
        rep = self._rx_exact(4)
        if rep[1] != 0:
            raise OSError(f"udp associate rep={rep[1]}")
        atyp = rep[3]
        if atyp == 1:
            relay = socket.inet_ntoa(self._rx_exact(4))
        elif atyp == 3:
            relay = self._rx_exact(self._rx_exact(1)[0]).decode("idna", "ignore")
        elif atyp == 4:
            relay = socket.inet_ntop(socket.AF_INET6, self._rx_exact(16))
        else:
            raise OSError(f"udp associate bad atyp={atyp}")
        rport = struct.unpack("!H", self._rx_exact(2))[0]
        if relay in ("0.0.0.0", "::"):
            relay = host                              # 一些实现回 0.0.0.0, 用控制通道地址
        self.relay = (relay, rport)
        # 数据通道
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.settimeout(timeout)

    def _rx_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.ctrl.recv(n - len(buf))
            if not chunk:
                raise OSError("socks5 control channel closed")
            buf += chunk
        return buf

    def sendto(self, data: bytes, host: str, port: int):
        # UDP 请求头: RSV(2)+FRAG(1)+ATYP(1,IPv4)+ADDR(4)+PORT(2)
        pkt = b"\x00\x00\x00\x01" + socket.inet_aton(host) + struct.pack("!H", port) + data
        self.udp.sendto(pkt, self.relay)

    def recvfrom(self, bufsize: int = 1024):
        pkt, addr = self.udp.recvfrom(bufsize + 32)
        # 回包剥掉 RSV(2)+FRAG(1)+ATYP(1)+ADDR(4)+PORT(2) = 10 字节头
        return pkt[10:], addr

    def close(self):
        for s in (self.udp, self.ctrl):
            try:
                s.close()
            except Exception:
                pass


# 黑洞自检目标: 永远不可能有真实服务的地址, 新判据必须全部判死
BLACKHOLE_TARGETS = [("192.0.2.1", 80), ("10.255.255.1", 80),
                     ("1.2.3.4", 9999), ("240.0.0.1", 80)]

_SELFTEST_CACHE: Dict[str, Any] = {"ts": 0.0, "ok": False}
_SELFTEST_TTL = 300.0  # 5 分钟内不重复自检

# 探测快照: 记录每个节点最近一次判活的探测结果, TTL 内复用 (增量测活)
PROBE_SNAPSHOT_TTL = 600.0  # 10 分钟


class VpnGateClientCore:
    def __init__(self, default_url: Optional[str] = None):
        self.config = load_client_config()
        self.subscription_url = default_url or self.config.get(
            "subscription_url", DEFAULT_SUBSCRIPTION_URL
        )
        self.upstream_proxy: str = DEFAULT_UPSTREAM_PROXY  # 本地 xray SOCKS5 (由自动选优驱动)
        self.use_upstream_proxy: bool = False              # xray 启动后置 True
        self.xray = None                                   # XrayManager 实例 (兼容旧引用)
        self.upstream_node: Optional[Dict[str, Any]] = None

        # 智能中转调度中枢 (订阅缓存 / 快速选 HK / 后台全量测速 / 静默切换 / 手选)
        from .upstream_nodes import RelayManager
        self.relay = RelayManager()
        self.relay.on_relay_changed = self._on_relay_changed

        self.nodes: List[Dict[str, Any]] = []
        self.countries: List[Dict[str, Any]] = []
        self.metadata: Dict[str, Any] = {}

        # 运行状态
        self.active_process: Optional[subprocess.Popen] = None
        self.active_node: Optional[Dict[str, Any]] = None
        self.connection_status: str = "disconnected"  # disconnected/connecting/connected/error
        self.status_message: str = "未连接"
        self._conn_lock = threading.RLock()
        self._temp_dir = Path(tempfile.gettempdir()) / "vpngate_client"
        try:
            self._temp_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            self._temp_dir = Path(".")
        self._stop_speedtest = False
        self.vpn_local_ip: Optional[str] = None  # 隧道本地出口 (内核方案下不再用 TAP IP)
        self.conn_mixed_port: Optional[int] = None  # mihomo mixed 入站端口 (系统代理出口)
        self.connected_event = threading.Event()
        self.error_event = threading.Event()

    def wait_connected(self, timeout: float = 25.0) -> bool:
        """同步等待 OpenVPN 握手完成。成功返回 True; 失败或超时返回 False。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.connected_event.is_set():
                return True
            if self.error_event.is_set():
                return False
            if self.active_process and self.active_process.poll() is not None:
                return False
            time.sleep(0.15)
        return self.connected_event.is_set()

    # ------------------------------------------------------------------
    # 智能中转 (缓存秒启 / 快速选 HK / 后台全量测速 / 静默切换 / 手动选择)
    # ------------------------------------------------------------------
    def _on_relay_changed(self, node: Dict[str, Any]):
        """RelayManager 正式链路切换回调: 同步旧的代理属性供既有逻辑消费"""
        self.xray = self.relay.active
        self.upstream_node = node
        if self.relay.is_ready:
            self.use_upstream_proxy = True
            self.upstream_proxy = self.relay.socks()
        else:
            self.use_upstream_proxy = False

    def boot_relay(self, url: str,
                   log_cb: Optional[Callable[[str], None]] = None,
                   progress_cb: Optional[Callable[[str], None]] = None,
                   nodes_cb: Optional[Callable[[], None]] = None) -> bool:
        """启动中转: 有缓存秒启, 无缓存拉订阅; 后台自动复测/测速。须在后台线程调用。"""
        self.relay.on_log = log_cb
        self.relay.on_progress = progress_cb
        self.relay.on_nodes_changed = nodes_cb
        self.relay.on_relay_changed = self._on_relay_changed
        ok = self.relay.ensure_boot(url)
        if ok:
            self._on_relay_changed(self.relay.selected_node() or {})
            self.config["upstream_sub_url"] = url
            save_client_config(self.config)
        return ok

    def update_relay_subscription(self, url: str,
                                  log_cb: Optional[Callable[[str], None]] = None,
                                  progress_cb: Optional[Callable[[str], None]] = None,
                                  nodes_cb: Optional[Callable[[], None]] = None) -> bool:
        """手动『更新中转订阅』: 强制重新拉取订阅并重新选线。"""
        self.relay.on_log = log_cb
        self.relay.on_progress = progress_cb
        self.relay.on_nodes_changed = nodes_cb
        self.relay.on_relay_changed = self._on_relay_changed
        ok = self.relay.refresh(url)
        if ok:
            self._on_relay_changed(self.relay.selected_node() or {})
            self.config["upstream_sub_url"] = url
            save_client_config(self.config)
        return ok

    def shutdown_upstream(self):
        """停止本地 xray 中转内核 (含后台探测实例)"""
        try:
            self.relay.shutdown()
        except Exception:
            pass
        self.xray = None
        self.upstream_node = None
        self.use_upstream_proxy = False

    def get_requests_proxies(self, proxy_str: Optional[str] = "_AUTO_") -> Optional[Dict[str, str]]:
        """构建适用于 requests 的代理字典 (自动模式实时读取中转 xray 动态端口)"""
        if proxy_str == "_AUTO_":
            effective_proxy = self.relay.socks() if self.relay.is_ready else None
            # 同步旧属性, 供 OpenVPN 等非 requests 消费点使用
            if effective_proxy:
                self.use_upstream_proxy = True
                self.upstream_proxy = effective_proxy
        else:
            effective_proxy = proxy_str
        if not effective_proxy:
            return None
        parsed = parse_proxy(effective_proxy)
        if not parsed:
            return None
        p_url = _requests_proxy_url(parsed)
        return {"http": p_url, "https": p_url}

    # ------------------------------------------------------------------
    # 订阅拉取
    # ------------------------------------------------------------------
    def fetch_nodes(self, url: Optional[str] = None,
                    wait_official_secs: float = 150.0) -> Dict[str, Any]:
        """从订阅地址拉取住宅节点配置列表，支持上游代理并在失败时自动回退直连。

        同时并行从 VPN Gate 官方公共 API 实时拉取节点并合并去重 (key = ip+port),
        官方源失败时不影响订阅源结果。

        wait_official_secs: 等待官方源并行拉取的最长时间。
        GUI 传 0 → 订阅源结果立即渲染, 官方节点由调用方后台补合并 (避免界面卡在加载中)。
        """
        # wait_official_secs=0 (GUI 刷新路径): 由 GUI 后台线程异步合并, 此处不重复启动线程
        official_result: Dict[str, List[Dict[str, Any]]] = {}
        official_thread = None
        if wait_official_secs and wait_official_secs > 0:
            def _fetch_official():
                official_result["nodes"] = self._fetch_official_vpngate_nodes(
                    max_rounds=2,
                    progress_cb=lambda *args, **kwargs: logger.info(
                        "VPN Gate 官方源拉取: %s", args[0] if args else ""))

            official_thread = threading.Thread(target=_fetch_official, daemon=True)
            official_thread.start()

        target_url = url or self.subscription_url
        self.subscription_url = target_url
        urls_to_try = [target_url] + [u for u in BACKUP_SUBSCRIPTION_URLS if u != target_url]

        last_err = None
        data = None
        proxies = self.get_requests_proxies()

        for u in urls_to_try:
            # 1. 若配置了代理，优先使用代理拉取
            if proxies:
                try:
                    r = requests.get(
                        u, proxies=proxies, timeout=HTTP_TIMEOUT,
                        headers={"User-Agent": "VPNGateClient/1.0", "Accept": "application/json"},
                    )
                    if r.status_code == 200:
                        data = r.json()
                        if "nodes" in data:
                            break
                except Exception as e:
                    last_err = e

            # 2. 直连尝试
            try:
                r = requests.get(
                    u, timeout=HTTP_TIMEOUT_FALLBACK,
                    headers={"User-Agent": "VPNGateClient/1.0", "Accept": "application/json"},
                )
                if r.status_code == 200:
                    data = r.json()
                    if "nodes" in data:
                        break
            except Exception as e:
                last_err = e
                continue

        if not data or "nodes" not in data:
            raise RuntimeError(f"无法拉取节点列表，请检查网络或订阅链接: {last_err}")

        raw_nodes = data.get("nodes", [])
        seen_ids = set()
        deduped_nodes = []
        for idx, n in enumerate(raw_nodes):
            nid = n.get("node_id") or f"{n.get('ip')}:{n.get('port')}"
            if nid in seen_ids:
                nid = f"{nid}_{idx}"
                n["node_id"] = nid
            seen_ids.add(nid)
            deduped_nodes.append(n)

        # 合并 VPN Gate 官方源实时节点 (失败不影响订阅源结果), 按 (ip, port) 去重。
        # wait_official_secs=0 (GUI 刷新路径): 不等待, 订阅源结果立即渲染;
        # 官方源线程把结果放进 official_result 后自行结束, 由后台合并补入。
        if wait_official_secs and wait_official_secs > 0:
            official_thread.join(timeout=wait_official_secs)
        official_nodes = official_result.get("nodes") or []
        if official_nodes:
            seen_keys = {(n.get("ip"), str(n.get("port"))) for n in deduped_nodes}
            merged_count = 0
            for n in official_nodes:
                key = (n.get("ip"), str(n.get("port")))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                deduped_nodes.append(n)
                merged_count += 1
            logger.info("VPN Gate 官方源合并: 新增 %d 节点 (官方源共 %d, 重复剔除 %d)",
                        merged_count, len(official_nodes),
                        len(official_nodes) - merged_count)
        else:
            # 官方源尚未返回 (后台仍在并发拉取): 先保留原有的官方节点，避免刷新瞬间节点总数骤降到 100
            existing_official = [n for n in self.nodes if n.get("source") == "vpngate_official"]
            if existing_official:
                seen_keys = {(n.get("ip"), str(n.get("port"))) for n in deduped_nodes}
                for n in existing_official:
                    key = (n.get("ip"), str(n.get("port")))
                    if key not in seen_keys:
                        seen_keys.add(key)
                        deduped_nodes.append(n)

        self.nodes = deduped_nodes
        # 依据合并后的节点重新聚合国家列表 (订阅源国家优先保留, 官方源国家补充)
        self.countries = self._merge_countries(data.get("countries", []), self.nodes)
        official_failed = not official_nodes
        self.metadata = {
            "version": data.get("version", "1.0"),
            "updated_at": data.get("updated_at", 0),
            "updated_at_utc": data.get("updated_at_utc", ""),
            "total_alive": len(self.nodes),
            "countries_count": len(self.countries),
            "subscription_count": len(raw_nodes),
            "official_merged": len(official_nodes),
            "official_source_failed": official_failed,
        }
        data["nodes"] = self.nodes
        data["countries"] = self.countries
        data["official_source_failed"] = official_failed
        self._save_nodes_cache(target_url, data)
        return data

    # ------------------------------------------------------------------
    # 节点列表本地缓存 (下次启动免拉取, 点『刷新节点』才更新)
    # ------------------------------------------------------------------
    def _save_nodes_cache(self, url: str, data: Dict[str, Any]):
        try:
            NODES_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            payload = {"url": url, "fetched_at": int(time.time()), "data": data}
            tmp = NODES_CACHE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(NODES_CACHE_FILE)
            logger.info("节点列表已缓存: %d 个节点", len(data.get("nodes", [])))
        except Exception as e:
            logger.warning("节点缓存写入失败: %s", e)

    def load_cached_nodes(self, url: Optional[str] = None,
                          max_age_secs: float = 1800.0) -> Optional[Dict[str, Any]]:
        """读取本地节点缓存并恢复运行态; url 不匹配或文件损坏返回 None。

        持久化语义 (2026-11-25 用户要求): 节点列表本身不再因 30 分钟过期被丢弃
        (max_age_secs<=0 时跳过过期检查); 调用方传 0 即「重启保留, 手动刷新才更新」。
        测活结果由 restore_probe_results 独立恢复, 不受本缓存 TTL 影响。
        """
        try:
            if not NODES_CACHE_FILE.exists():
                return None
            payload = json.loads(NODES_CACHE_FILE.read_text(encoding="utf-8"))
            if url and payload.get("url") != url:
                return None
            fetched_at = payload.get("fetched_at", 0)
            age = time.time() - fetched_at
            if max_age_secs > 0 and age > max_age_secs:
                logger.info("节点缓存已过期 (%.0f 分钟), 将重新拉取", age / 60)
                return None
            data = payload.get("data") or {}
            if not data.get("nodes"):
                return None
            self.nodes = data["nodes"]
            self.countries = data.get("countries", [])
            self.metadata = {
                "total_alive": len(self.nodes),
                "countries_count": len(self.countries),
                "official_merged": sum(1 for n in self.nodes
                                       if n.get("source") == "vpngate_official"),
                "official_source_failed": bool(data.get("official_source_failed")),
                "cached_at": payload.get("fetched_at", 0),
                "from_cache": True,
            }
            return data
        except Exception as e:
            logger.warning("节点缓存读取失败: %s", e)
            return None

    # ------------------------------------------------------------------
    # VPN Gate 官方公共源
    # ------------------------------------------------------------------
    # 官方 API 是 ASP.NET 页面, 必须先访问主页拿到 sid 会话 Cookie,
    # 否则 /api/iphone/ 只返回 561 字节的空表单错误页 (表现酷似"被限流")。
    OFFICIAL_WARMUP_URL = "https://www.vpngate.net/en/"

    @staticmethod
    def _new_session(proxies: Optional[Dict[str, str]]) -> requests.Session:
        s = requests.Session()
        if proxies:
            s.proxies.update(proxies)
        else:
            s.trust_env = False  # 屏蔽系统/环境代理干扰
        s.headers.update({
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0.0.0 Safari/537.36"),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        return s

    def _warmup_official_session(self, proxies: Optional[Dict[str, str]],
                                 timeout: float) -> Optional[requests.Session]:
        """访问主页获取 sid Cookie; 返回带 Cookie 的会话。"""
        s = self._new_session(proxies)
        for u in (self.OFFICIAL_WARMUP_URL, "https://www.vpngate.net/"):
            try:
                r = s.get(u, timeout=timeout)
                if r.status_code == 200 and len(r.content) > 5000:
                    logger.info("VPN Gate 主页握手成功, 会话 Cookie: %s",
                                list(s.cookies.get_dict().keys()))
                    return s
            except Exception as e:
                logger.warning("VPN Gate 主页握手失败 (%s): %s", u, type(e).__name__, exc_info=True)
        return None

    VPNGATE_TEMPLATE_CERTS = """<ca>
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
</ca>
<cert>
-----BEGIN CERTIFICATE-----
MIICxjCCAa4CAQAwDQYJKoZIhvcNAQEFBQAwKTEaMBgGA1UEAxMRVlBOR2F0ZUNs
aWVudENlcnQxCzAJBgNVBAYTAkpQMB4XDTEzMDIxMTAzNDk0OVoXDTM3MDExOTAz
MTQwN1owKTEaMBgGA1UEAxMRVlBOR2F0ZUNsaWVudENlcnQxCzAJBgNVBAYTAkpQ
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA5h2lgQQYUjwoKYJbzVZA
5VcIGd5otPc/qZRMt0KItCFA0s9RwReNVa9fDRFLRBhcITOlv3FBcW3E8h1Us7RD
4W8GmJe8zapJnLsD39OSMRCzZJnczW4OCH1PZRZWKqDtjlNca9AF8a65jTmlDxCQ
CjntLIWk5OLLVkFt9/tScc1GDtci55ofhaNAYMPiH7V8+1g66pGHXAoWK6AQVH67
XCKJnGB5nlQ+HsMYPV/O49Ld91ZN/2tHkcaLLyNtywxVPRSsRh480jju0fcCsv6h
p/0yXnTB//mWutBGpdUlIbwiITbAmrsbYnjigRvnPqX1RNJUbi9Fp6C2c/HIFJGD
ywIDAQABMA0GCSqGSIb3DQEBBQUAA4IBAQChO5hgcw/4oWfoEFLu9kBa1B//kxH8
hQkChVNn8BRC7Y0URQitPl3DKEed9URBDdg2KOAz77bb6ENPiliD+a38UJHIRMqe
UBHhllOHIzvDhHFbaovALBQceeBzdkQxsKQESKmQmR832950UCovoyRB61UyAV7h
+mZhYPGRKXKSJI6s0Egg/Cri+Cwk4bjJfrb5hVse11yh4D9MHhwSfCOH+0z4hPUT
Fku7dGavURO5SVxMn/sL6En5D+oSeXkadHpDs+Airym2YHh15h0+jPSOoR6yiVp/
6zZeZkrN43kuS73KpKDFjfFPh8t4r1gOIjttkNcQqBccusnplQ7HJpsk
-----END CERTIFICATE-----
</cert>
<key>
-----BEGIN RSA PRIVATE KEY-----
MIIEpAIBAAKCAQEA5h2lgQQYUjwoKYJbzVZA5VcIGd5otPc/qZRMt0KItCFA0s9R
wReNVa9fDRFLRBhcITOlv3FBcW3E8h1Us7RD4W8GmJe8zapJnLsD39OSMRCzZJnc
zW4OCH1PZRZWKqDtjlNca9AF8a65jTmlDxCQCjntLIWk5OLLVkFt9/tScc1GDtci
55ofhaNAYMPiH7V8+1g66pGHXAoWK6AQVH67XCKJnGB5nlQ+HsMYPV/O49Ld91ZN
/2tHkcaLLyNtywxVPRSsRh480jju0fcCsv6hp/0yXnTB//mWutBGpdUlIbwiITbA
mrsbYnjigRvnPqX1RNJUbi9Fp6C2c/HIFJGDywIDAQABAoIBAERV7X5AvxA8uRiK
k8SIpsD0dX1pJOMIwakUVyvc4EfN0DhKRNb4rYoSiEGTLyzLpyBc/A28Dlkm5eOY
fjzXfYkGtYi/Ftxkg3O9vcrMQ4+6i+uGHaIL2rL+s4MrfO8v1xv6+Wky33EEGCou
QiwVGRFQXnRoQ62NBCFbUNLhmXwdj1akZzLU4p5R4zA3QhdxwEIatVLt0+7owLQ3
lP8sfXhppPOXjTqMD4QkYwzPAa8/zF7acn4kryrUP7Q6PAfd0zEVqNy9ZCZ9ffho
zXedFj486IFoc5gnTp2N6jsnVj4LCGIhlVHlYGozKKFqJcQVGsHCqq1oz2zjW6LS
oRYIHgECgYEA8zZrkCwNYSXJuODJ3m/hOLVxcxgJuwXoiErWd0E42vPanjjVMhnt
KY5l8qGMJ6FhK9LYx2qCrf/E0XtUAZ2wVq3ORTyGnsMWre9tLYs55X+ZN10Tc75z
4hacbU0hqKN1HiDmsMRY3/2NaZHoy7MKnwJJBaG48l9CCTlVwMHocIECgYEA8jby
dGjxTH+6XHWNizb5SRbZxAnyEeJeRwTMh0gGzwGPpH/sZYGzyu0SySXWCnZh3Rgq
5uLlNxtrXrljZlyi2nQdQgsq2YrWUs0+zgU+22uQsZpSAftmhVrtvet6MjVjbByY
DADciEVUdJYIXk+qnFUJyeroLIkTj7WYKZ6RjksCgYBoCFIwRDeg42oK89RFmnOr
LymNAq4+2oMhsWlVb4ejWIWeAk9nc+GXUfrXszRhS01mUnU5r5ygUvRcarV/T3U7
TnMZ+I7Y4DgWRIDd51znhxIBtYV5j/C/t85HjqOkH+8b6RTkbchaX3mau7fpUfds
Fq0nhIq42fhEO8srfYYwgQKBgQCyhi1N/8taRwpk+3/IDEzQwjbfdzUkWWSDk9Xs
H/pkuRHWfTMP3flWqEYgW/LW40peW2HDq5imdV8+AgZxe/XMbaji9Lgwf1RY005n
KxaZQz7yqHupWlLGF68DPHxkZVVSagDnV/sztWX6SFsCqFVnxIXifXGC4cW5Nm9g
va8q4QKBgQCEhLVeUfdwKvkZ94g/GFz731Z2hrdVhgMZaU/u6t0V95+YezPNCQZB
wmE9Mmlbq1emDeROivjCfoGhR3kZXW1pTKlLh6ZMUQUOpptdXva8XxfoqQwa3enA
M7muBbF0XN7VO80iJPv+PmIZdEIAkpwKfi201YB+BafCIuGxIF50Vg==
-----END RSA PRIVATE KEY-----
</key>"""

    @staticmethod
    def _synthesize_ovpn_config(ip: str, port: int, proto: str) -> str:
        return (
            f"client\n"
            f"dev tun\n"
            f"proto {proto}\n"
            f"remote {ip} {port}\n"
            f"cipher AES-128-CBC\n"
            f"auth SHA1\n"
            f"resolv-retry infinite\n"
            f"nobind\n"
            f"persist-key\n"
            f"persist-tun\n"
            f"verb 3\n"
            f"auth-user-pass\n"
            f"{VpnGateClientCore.VPNGATE_TEMPLATE_CERTS}\n"
        )

    @staticmethod
    def _try_fetch_url(url: str, proxies: Optional[Dict[str, str]], timeout: float,
                       cookies: Optional[Dict[str, str]] = None) -> Optional[Tuple[str, str, str]]:
        try:
            s = VpnGateClientCore._new_session(proxies)
            if cookies:
                for k, v in cookies.items():
                    s.cookies.set(k, v)
            r = s.get(url, timeout=timeout)
            if r.status_code == 200:
                text = r.text
                if "#HostName" in text or "*vpn_servers" in text:
                    return ("csv", text, url)
                if "vg_hosts_table_id" in text or ("<table" in text and "openvpn_download" in text):
                    return ("html", text, url)
        except Exception as e:
            logger.warning("官方源请求失败 (%s, direct=%s): %s",
                           url, proxies is None, type(e).__name__, exc_info=True)
        return None

    def _fetch_official_vpngate_nodes(self, max_rounds: int = 2,
                                      progress_cb=None) -> List[Dict[str, Any]]:
        """从 VPN Gate 官方公共源 (6个端点: CSV + HTML) 并发拉取并合并去重。

        通过中转代理并发请求全部 6 个端点 (直连与系统代理作为补充竞速)。
        对所有成功的 CSV 和 HTML 端点分别解析，按 (ip, port) 去重合并，
        最大化发现活跃住宅节点 (多多益善)。
        """
        import concurrent.futures
        delays = [2, 4, 8]
        for rnd in range(1, max_rounds + 1):
            proxies = self.get_requests_proxies()
            if progress_cb:
                progress_cb(f"正在拉取官方源 (第 {rnd}/{max_rounds} 轮, 6个端点并发)...")

            sys_px = get_windows_system_proxy()
            relay_cookies: Dict[str, str] = {}
            if proxies:
                warm = self._warmup_official_session(proxies, 10)
                if warm is not None:
                    relay_cookies = warm.cookies.get_dict()

            if not proxies and not sys_px:
                logger.warning("未配置有效中转代理且无系统代理，跳过官方源直连 (GFW 拦截)")
                return []

            ex = concurrent.futures.ThreadPoolExecutor(
                max_workers=min(12, len(VPNGATE_OFFICIAL_API_URLS) * 2))
            all_official_nodes: List[Dict[str, Any]] = []
            seen_urls = set()
            try:
                futures = {}
                for u in VPNGATE_OFFICIAL_API_URLS:
                    if proxies:
                        f = ex.submit(self._try_fetch_url, u, proxies, 10, relay_cookies)
                        futures[f] = u
                    if sys_px:
                        f = ex.submit(self._try_fetch_url, u, {"http": sys_px, "https": sys_px}, 10)
                        futures[f] = u

                for fut in concurrent.futures.as_completed(futures):
                    try:
                        res = fut.result()
                        if not res:
                            continue
                        fmt, text, u = res
                        if u in seen_urls:
                            continue
                        seen_urls.add(u)
                        parsed = self._parse_official_csv(text) if fmt == "csv" else self._parse_official_html(text)
                        if parsed:
                            logger.info("官方端点 %s 解析成功, 获取 %d 个节点", u, len(parsed))
                            all_official_nodes.extend(parsed)
                            # CSV 包含全量官方节点，一旦成功获取完整 CSV 立即停止等待其余并发请求，秒级返回
                            if fmt == "csv" and len(parsed) >= 50:
                                break
                    except Exception:
                        continue
            finally:
                ex.shutdown(wait=False, cancel_futures=True)

            if all_official_nodes:
                # 去重: 优先保留 CSV 提供的原生配置 (若存在)
                deduped: Dict[Tuple[str, str], Dict[str, Any]] = {}
                for n in all_official_nodes:
                    k = (n.get("ip"), str(n.get("port")))
                    if k not in deduped:
                        deduped[k] = n
                    elif len(n.get("ovpn_config", "")) > len(deduped[k].get("ovpn_config", "")):
                        deduped[k] = n
                res_nodes = list(deduped.values())
                logger.info("官方源并发合并完成: 从 %d 个成功端点共解析 %d 个唯一节点",
                            len(seen_urls), len(res_nodes))
                if progress_cb:
                    progress_cb(f"官方源拉取成功: 6端点共合并 {len(res_nodes)} 个节点")
                return res_nodes

            logger.warning("VPN Gate 官方源第 %d/%d 轮拉取无响应%s",
                           rnd, max_rounds,
                           f", {delays[min(rnd - 1, len(delays) - 1)]}s 后重试"
                           if rnd < max_rounds else "")
            if rnd < max_rounds:
                time.sleep(delays[min(rnd - 1, len(delays) - 1)])
        return []

    def fetch_official_nodes_blocking(self, max_rounds: int = 3,
                                      wait_relay_secs: float = 30.0,
                                      progress_cb=None,
                                      cancel_event=None) -> List[Dict[str, Any]]:
        """供 GUI 后台线程调用: 等待中转就绪 -> 多轮拉取官方 6 端点 (CSV+HTML) 并发去重合并。"""
        deadline = time.time() + wait_relay_secs
        while time.time() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return []
            if self.relay.is_ready:
                break
            if progress_cb:
                remain = int(deadline - time.time())
                progress_cb(f"等待中转链路就绪 ({remain}s)...")
            time.sleep(1.0)
        return self._fetch_official_vpngate_nodes(max_rounds=max_rounds,
                                                  progress_cb=progress_cb)

    def merge_official_nodes(self, official_nodes: List[Dict[str, Any]],
                             persist: bool = True) -> int:
        """把官方源节点合并进当前节点列表, 刷新国家聚合与缓存。

        官方源是实时快照: 先移除内存中的旧官方节点 (避免已下线节点永久残留),
        再按 (ip, port) 去重并入新拉取的节点。返回新增节点数。
        """
        if not official_nodes:
            return 0
        # 1) 剔除旧官方节点 (实时列表以本次拉取为准)
        self.nodes = [n for n in self.nodes if n.get("source") != "vpngate_official"]
        # 2) 新官方节点去重并入 (官方内部可能重复 / 与订阅重复)
        seen_keys = {(n.get("ip"), str(n.get("port"))) for n in self.nodes}
        added = 0
        for n in official_nodes:
            key = (n.get("ip"), str(n.get("port")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            self.nodes.append(n)
            added += 1
        if not added:
            return 0
        self.countries = self._merge_countries(self.countries, self.nodes)
        sub_count = sum(1 for n in self.nodes if n.get("source") != "vpngate_official")
        self.metadata.update({
            "total_alive": len(self.nodes),
            "countries_count": len(self.countries),
            "subscription_count": sub_count,
            "official_merged": sum(1 for n in self.nodes
                                   if n.get("source") == "vpngate_official"),
            "official_source_failed": False,
        })
        if persist:
            # 官方源合并会整体换掉旧官方节点 (新节点不带测活分类);
            # 先按快照回填再落盘, 否则磁盘缓存里的分类会被这次合并清掉
            self.restore_probe_results(self.nodes)
            self._persist_nodes_cache()
        logger.info("VPN Gate 官方源后台合并: 新增 %d 节点, 当前共 %d",
                    added, len(self.nodes))
        return added

    def _persist_nodes_cache(self):
        """把当前内存中的节点/国家/元数据整体写回本地缓存。"""
        try:
            data = {
                "nodes": self.nodes,
                "countries": self.countries,
            }
            data.update(self.metadata or {})
            self._save_nodes_cache(self.subscription_url, data)
        except Exception as e:
            logger.warning("节点缓存更新失败: %s", e)

    @staticmethod
    def _parse_official_csv(text: str) -> List[Dict[str, Any]]:
        """解析官方 CSV: 表头为 #HostName,IP,Score,PingSpeed,Operator,Long,Speed,
        CountryLong,CountryShort,NumVpnSession,Uptime,...,OpenVPN_ConfigData_Base64。
        端口/协议需 base64 解码 OpenVPN 配置后从 remote/proto 行提取。"""
        try:
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if len(lines) < 2:
                return []
            # 官方 CSV 首行是 "*vpn_servers" 标记行, 表头是首个以 # 开头的行
            header_idx = next((i for i, ln in enumerate(lines) if ln.startswith("#")), None)
            if header_idx is None:
                logger.warning("VPN Gate 官方 CSV 未找到表头行, 放弃解析")
                return []
            header = [h.strip().lstrip("#").strip() for h in next(csv.reader([lines[header_idx]]))]
            idx = {name: i for i, name in enumerate(header)}
            for k in ("IP", "CountryShort", "CountryLong", "OpenVPN_ConfigData_Base64"):
                if k not in idx:
                    logger.warning("VPN Gate 官方 CSV 缺少列 %s, 放弃解析", k)
                    return []

            nodes: List[Dict[str, Any]] = []
            for row in csv.reader(lines[header_idx + 1:]):
                try:
                    if len(row) < len(header):
                        continue
                    if row[0].startswith(("*", "#")):  # 跳过 "*vpn_servers" 等标记行
                        continue
                    ip = (row[idx["IP"]] or "").strip()
                    if not ip:
                        continue

                    b64 = row[idx["OpenVPN_ConfigData_Base64"]].strip()
                    port, proto, cfg = 0, "udp", ""
                    if b64:
                        try:
                            cfg = base64.b64decode(
                                b64 + "=" * (-len(b64) % 4)).decode("utf-8", "ignore")
                            m = re.search(r"(?m)^\s*remote\s+\S+\s+(\d+)", cfg)
                            if m:
                                port = int(m.group(1))
                            mp = re.search(r"(?mi)^\s*proto\s+(tcp|udp)", cfg)
                            if mp:
                                proto = mp.group(1).lower()
                        except Exception:
                            port = 0
                    if port <= 0:
                        continue

                    code = (row[idx["CountryShort"]] or "??").strip().upper()[:2]
                    cname = (row[idx["CountryLong"]] or code).strip()
                    speed_bps = _safe_int(row[idx["Speed"]]) if "Speed" in idx else 0
                    # 官方 API 表头历史上出现过 PingSpeed / Ping 两种写法
                    ping_col = "PingSpeed" if "PingSpeed" in idx else ("Ping" if "Ping" in idx else None)
                    ping_ms = _safe_int(row[idx[ping_col]]) if ping_col else 0
                    uptime_h = _safe_int(row[idx["Uptime"]]) / 3600.0 if "Uptime" in idx else 0.0
                    sessions = _safe_int(row[idx["NumVpnSession"]]) if "NumVpnSession" in idx else 0
                    operator = (row[idx["Operator"]] if "Operator" in idx else "") or ""

                    nodes.append({
                        "node_id": f"vg_{ip}_{port}",
                        "ip": ip,
                        "port": port,
                        "protocol": proto,
                        "country_code": code,
                        "country_name": cname,
                        "country_name_cn": COUNTRY_NAME_CN.get(code, cname),
                        "country_flag": _flag_emoji(code),
                        "operator": operator.strip(),
                        "ping_ms": ping_ms if ping_ms > 0 else 999,
                        "speed_mbps": round(speed_bps / 1_000_000, 1),
                        "uptime_hours": round(uptime_h, 1),
                        "sessions": sessions,
                        "source": "vpngate_official",
                        "ovpn_config": cfg,
                    })
                except Exception:
                    continue
            return nodes
        except Exception as e:
            logger.warning("VPN Gate 官方 CSV 解析失败: %s", e)
            return []

    @staticmethod
    def _parse_official_html(html_text: str) -> List[Dict[str, Any]]:
        """解析 VPN Gate 官方网页 (HTML 格式):
        提取 <table id="vg_hosts_table_id"> 内的各行数据,
        包括国家代码、IP地址、OpenVPN 端口与协议、延迟、带宽、运营商等。
        """
        import urllib.parse
        nodes: List[Dict[str, Any]] = []
        try:
            tbl_m = re.search(r'<table[^>]*id=["\']vg_hosts_table_id["\'][^>]*>(.*?)</table>',
                              html_text, re.DOTALL | re.IGNORECASE)
            table_content = tbl_m.group(1) if tbl_m else html_text
            rows = re.findall(r'<tr[^>]*>(.*?)</tr>', table_content, re.DOTALL | re.IGNORECASE)
            if not rows:
                return []

            for r in rows:
                link_m = re.search(r'href=["\']/?(common/openvpn_download\.aspx\?[^"\']+)["\']',
                                   r, re.IGNORECASE)
                if not link_m:
                    continue
                raw_qs = link_m.group(1).replace("&amp;", "&")
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_qs).query)

                ip = (qs.get("host") or qs.get("ip") or [""])[0].strip()
                if not ip:
                    ip_m = re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b', r)
                    if ip_m:
                        ip = ip_m.group(0)
                if not ip:
                    continue

                port_str = (qs.get("port") or ["0"])[0].strip()
                try:
                    port = int(port_str)
                except ValueError:
                    port = 0
                if port <= 0:
                    continue

                is_udp = "udp" in qs or qs.get("udp") == ["1"]
                proto = "udp" if is_udp else "tcp"

                flag_m = re.search(r'flags/([A-Za-z]{2})\.png', r)
                code = flag_m.group(1).upper() if flag_m else "??"
                cname = COUNTRY_NAME_CN.get(code, code)

                ping_m = re.search(r'(\d+)\s*ms', r, re.IGNORECASE)
                ping_ms = int(ping_m.group(1)) if ping_m else 999

                speed_m = re.search(r'([\d\.]+)\s*(?:M|m)bps', r)
                speed_mbps = float(speed_m.group(1)) if speed_m else 0.0

                sess_m = re.search(r'(\d+)\s*session', r, re.IGNORECASE)
                sessions = int(sess_m.group(1)) if sess_m else 0

                uptime_m = re.search(r'(\d+)\s*(?:day|hour|min)', r, re.IGNORECASE)
                uptime_h = float(uptime_m.group(1)) * 24.0 if uptime_m and "day" in uptime_m.group(0).lower() else (
                    float(uptime_m.group(1)) if uptime_m else 0.0
                )

                op_m = re.search(r'<b>\s*By\s+([^<]+)</b>', r, re.IGNORECASE)
                operator = op_m.group(1).strip() if op_m else ""

                cfg = VpnGateClientCore._synthesize_ovpn_config(ip, port, proto)

                nodes.append({
                    "node_id": f"vg_{ip}_{port}",
                    "ip": ip,
                    "port": port,
                    "protocol": proto,
                    "country_code": code,
                    "country_name": cname,
                    "country_name_cn": COUNTRY_NAME_CN.get(code, cname),
                    "country_flag": _flag_emoji(code),
                    "operator": operator,
                    "ping_ms": ping_ms if ping_ms > 0 else 999,
                    "speed_mbps": speed_mbps,
                    "uptime_hours": uptime_h,
                    "sessions": sessions,
                    "source": "vpngate_official",
                    "ovpn_config": cfg,
                })
        except Exception as e:
            logger.warning("VPN Gate 官方 HTML 解析失败: %s", e)
        return nodes

    @staticmethod
    def _merge_countries(base: List[Dict[str, Any]],
                         nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按合并后的节点重新统计各国 alive_count; 订阅源国家条目优先, 官方源新国家追加"""
        counts: Dict[str, int] = {}
        for n in nodes:
            code = (n.get("country_code") or "").upper()
            if code:
                counts[code] = counts.get(code, 0) + 1

        merged: Dict[str, Dict[str, Any]] = {}
        for c in (base or []):
            code = (c.get("country_code") or "").upper()
            if not code:
                continue
            merged[code] = {
                "country_code": code,
                "country_name_cn": c.get("country_name_cn", c.get("country_name", code)),
                "country_name": c.get("country_name", code),
                "country_flag": c.get("country_flag", _flag_emoji(code)),
                "alive_count": counts.get(code, 0),
            }
        for n in nodes:
            code = (n.get("country_code") or "").upper()
            if code and code not in merged:
                merged[code] = {
                    "country_code": code,
                    "country_name_cn": n.get("country_name_cn", n.get("country_name", code)),
                    "country_name": n.get("country_name", code),
                    "country_flag": n.get("country_flag", _flag_emoji(code)),
                    "alive_count": counts.get(code, 0),
                }
        result = list(merged.values())
        result.sort(key=lambda x: x.get("alive_count", 0), reverse=True)
        return result

    # ------------------------------------------------------------------
    # 探活与测速
    # ------------------------------------------------------------------
    @staticmethod
    def _ovpn_reset_packet() -> bytes:
        """构造合法的 OpenVPN P_CONTROL_HARD_RESET_CLIENT_V2 报文 (无 tls-auth)。

        协议结构 (OpenVPN 源码 ssl_pkt.h, 与 caddy-l4 / arkime / openvpn-parser
        等独立实现一致):
            首字节      0x38    = opcode(7, P_CONTROL_HARD_RESET_CLIENT_V2) << 3
                               | key_id(0)
            session_id  8 字节  任意, 不能全零
            ack_array_len 1 字节 必须为 0
            packet_id  4 字节  必须为 0
            合计 14 字节。注意: 无 tls-auth 的报文**没有 timestamp 字段**,
            多出 timestamp (17B) 或漏掉 ack_array_len (13B) 都是畸形包,
            服务端会直接 RST 或静默丢弃。
        """
        session_id = os.urandom(8)
        while session_id == b"\x00" * 8:
            session_id = os.urandom(8)
        return b"\x38" + session_id + b"\x00" + struct.pack("!I", 0)

    @staticmethod
    def ping_node(ip: str, port: int, timeout: float = PING_TIMEOUT, proxy: Optional[str] = None) -> int:
        """兼容薄包装: 探测节点可用性, 可用返回延迟毫秒, 不可用返回 9999。

        新代码请用 probe_node() (返回 ProbeResult, 含失败原因与重试)。
        判据与直连/中转路径完全一致 (见 _probe_once): 直连与中转都必须
        收到 OpenVPN 硬重置应答才算可用; TLS 握手只是诊断标签不计入可用。
        """
        r = VpnGateClientCore.probe_node(ip, port, timeout=timeout, proxy=proxy)
        return r.probe_ms if r.ok else 9999

    # ------------------------------------------------------------------
    # 探测层 v2: 统一判据 / 失败分类 / 有界重试
    # ------------------------------------------------------------------
    @staticmethod
    def _probe_once(ip: str, port: int, timeout: float,
                    proxy: Optional[str], transport: str) -> ProbeResult:
        """单次端到端探测 (直连与中转共用同一判据)。

        判据: 发送 14 字节 OpenVPN P_CONTROL_HARD_RESET_CLIENT_V2,
        收到 0x40 (P_CONTROL_HARD_RESET_SERVER_V2) 硬重置应答才算可用。
        TCP 传输每个 OpenVPN 记录带 2 字节大端长度前缀, UDP 无前缀。

        语义差异 (重要):
          - 直连路径 recv 空  -> level=tcp (端口开着但不应答, 是 L1 类节点)
          - 中转路径 recv 空  -> level=dead (xray 对不可达目标 ~2s 后关连接,
            SOCKS5 connect 是乐观应答, 空数据即目标不可达)
        TLS 兜底不再计入可用 (191 个配置全无 tls-auth/tls-crypt, 服务端必答
        明文硬重置; TLS 兜底只会把 443 上跑着别的服务误判活), 已移除。
        """
        t0 = time.perf_counter()
        transport = (transport or "tcp").lower()
        parsed_proxy = parse_proxy(proxy) if proxy else None
        pkt = VpnGateClientCore._ovpn_reset_packet()

        # ---------------- UDP ----------------
        if transport == "udp":
            u = None
            try:
                if parsed_proxy:
                    # 开关检查: SOCKS5 UDP ASSOCIATE 对 OpenVPN 私有协议流量
                    # 实测必死 (xray 系丢弃非标 UDP 负载), 默认拒绝发起,
                    # 明确标记 udp_proxy_disabled 而不是超时 (区分于真死)。
                    if not ENABLE_UDP_ASSOCIATE_PROBE:
                        return ProbeResult(LV_DEAD, "udp_proxy_disabled", "udp",
                                           None, None, 0)
                    u = Socks5Udp(parsed_proxy["host"], parsed_proxy["port"], timeout)
                    # t_tcp = 控制通道 (SOCKS5 握手 + UDP ASSOCIATE) 建立耗时
                    t_tcp = int((time.perf_counter() - t0) * 1000) or 1
                    u.sendto(pkt, ip, port)
                    data, _ = u.recvfrom(512)
                else:
                    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    u.settimeout(timeout)
                    # UDP 无握手阶段, t_tcp 记 socket 建立耗时 (~1ms)
                    t_tcp = int((time.perf_counter() - t0) * 1000) or 1
                    u.sendto(pkt, (ip, port))
                    data, _ = u.recvfrom(512)
                ms = int((time.perf_counter() - t0) * 1000) or 1
                if not data:
                    return ProbeResult(LV_TCP, "empty", "udp", t_tcp, None, 1)
                # UDP 无长度前缀, opcode 在首字节 (服务端硬重置 opcode=8)
                if (data[0] >> 3) == 8:
                    return ProbeResult(LV_OVPN, "ok", "udp", t_tcp, ms, 1)
                return ProbeResult(LV_TCP, "no_reply", "udp", t_tcp, None, 1)
            except socket.timeout:
                return ProbeResult(LV_DEAD, "timeout", "udp", None, None, 1)
            except Exception as e:
                # SOCKS5 控制通道/UDP 关联失败均归为中转侧问题
                return ProbeResult(LV_DEAD, _classify_exc(e), "udp", None, None, 1)
            finally:
                if u is not None:
                    try:
                        u.close()
                    except Exception:
                        pass

        # ---------------- TCP ----------------
        s = None
        try:
            if parsed_proxy and socks:
                s = socks.socksocket(socket.AF_INET, socket.SOCK_STREAM)
                ptype = socks.SOCKS5
                if parsed_proxy["scheme"] == "socks4":
                    ptype = socks.SOCKS4
                elif parsed_proxy["scheme"] == "http":
                    ptype = socks.HTTP
                s.set_proxy(
                    proxy_type=ptype,
                    addr=parsed_proxy["host"],
                    port=parsed_proxy["port"],
                    username=parsed_proxy.get("username"),
                    password=parsed_proxy.get("password"),
                )
            elif parsed_proxy:
                # 要求走代理但 PySocks 不可用: 绝不能静默降级为直连 (判据失真)
                return ProbeResult(LV_DEAD, "proxy_error", "tcp", None, None, 1)
            else:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect((ip, port))
        except Exception as e:
            # 连接阶段失败: 纯 connect 失败不可能判活
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
            return ProbeResult(LV_DEAD, _classify_exc(e), "tcp", None, None, 1)

        t_tcp = int((time.perf_counter() - t0) * 1000) or 1
        try:
            s.sendall(len(pkt).to_bytes(2, "big") + pkt)
            data = s.recv(512)
        except socket.timeout:
            return ProbeResult(LV_TCP if not parsed_proxy else LV_DEAD,
                               "no_reply", "tcp", t_tcp, None, 1)
        except Exception as e:
            reason = _classify_exc(e)
            return ProbeResult(LV_TCP if (not parsed_proxy and reason == "reset")
                               else LV_DEAD, reason, "tcp", t_tcp, None, 1)
        finally:
            try:
                s.close()
            except Exception:
                pass

        ms = int((time.perf_counter() - t0) * 1000) or 1
        if not data:
            # 直连: 端口开着但不应答 -> tcp (诊断); 中转: 目标不可达 -> dead
            return ProbeResult(LV_TCP if not parsed_proxy else LV_DEAD,
                               "empty", "tcp", t_tcp, None, 1)
        # TCP 应答前 2 字节是长度前缀, opcode 在第 3 字节
        op = (data[2] >> 3) if len(data) >= 3 else (data[0] >> 3)
        if op == 8:
            return ProbeResult(LV_OVPN, "ok", "tcp", t_tcp, ms, 1)
        return ProbeResult(LV_TCP, "no_reply", "tcp", t_tcp, None, 1)

    @classmethod
    def probe_node(cls, ip: str, port: int, timeout: float = PING_TIMEOUT,
                   proxy: Optional[str] = None, transport: str = "tcp",
                   retries: int = 1) -> ProbeResult:
        """带失败分类与有界重试的探测入口。

        - RETRYABLE_REASONS (timeout/no_reply/empty) 才重试, 最多 retries 次;
        - refused/reset/dns/proxy_error 立即返回, 重试只会耗时翻倍结论不变;
        - 每次尝试都写回 attempts。
        """
        last = ProbeResult(LV_DEAD, "timeout", transport, None, None, 1)
        for i in range(max(1, retries + 1)):
            r = cls._probe_once(ip, port, timeout, proxy, transport)
            r.attempts = i + 1
            last = r
            if r.ok:
                return r
            if r.reason not in RETRYABLE_REASONS:
                break
        return last

    @staticmethod
    def _relay_canary(proxy: str, timeout: float = 6.0) -> bool:
        """中转健康金丝雀: 经 proxy 对公网 443 做真实 TLS 握手。

        SOCKS5 connect 是乐观应答, 单独成功不代表中转健康; 必须完成
        应用层 TLS 往返。任一金丝雀通过即视为健康。
        """
        parsed = parse_proxy(proxy)
        if not parsed:
            return False
        if socks is None:
            # PySocks 不可用时无法经代理做 TLS, 中转健康性无从验证
            return False
        ctx = ssl._create_unverified_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except Exception:
            pass
        for ip, tp, sni in CANARY_TARGETS:
            s = None
            try:
                s = socks.socksocket(socket.AF_INET, socket.SOCK_STREAM)
                ptype = socks.SOCKS5
                if parsed["scheme"] == "socks4":
                    ptype = socks.SOCKS4
                elif parsed["scheme"] == "http":
                    ptype = socks.HTTP
                s.set_proxy(
                    proxy_type=ptype,
                    addr=parsed["host"],
                    port=parsed["port"],
                    username=parsed.get("username"),
                    password=parsed.get("password"),
                )
                s.settimeout(timeout)
                s.connect((ip, tp))
                tls = ctx.wrap_socket(s, server_hostname=sni)
                tls.close()
                return True
            except Exception:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
                continue
        return False

    @classmethod
    def _self_test(cls, log_callback=None) -> bool:
        """黑洞自检 harness: 验证当前探测判据没有坏掉。

        4 个黑洞地址必须全部判死; 3 个公网 TLS 金丝雀 (直连) 至少 1 通。
        失败说明判据/网络环境异常, 本次测活结果不可信。
        结果缓存 5 分钟, 避免每次测活都多花 2 秒。
        """
        now = time.time()
        if now - _SELFTEST_CACHE["ts"] < _SELFTEST_TTL:
            return _SELFTEST_CACHE["ok"]

        ok = True
        for ip, tp in BLACKHOLE_TARGETS:
            r = cls._probe_once(ip, tp, timeout=3.0, proxy=None, transport="tcp")
            if r.ok:
                ok = False
                if log_callback:
                    log_callback(f"[自检] 异常: 黑洞 {ip}:{tp} 被判活 (level={r.level})")

        tls_ok = 0
        for ip, tp, sni in CANARY_TARGETS:
            s = None
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(3.0)
                s.connect((ip, tp))
                ctx = ssl._create_unverified_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except Exception:
                    pass
                tls = ctx.wrap_socket(s, server_hostname=sni)
                tls.close()
                tls_ok += 1
            except Exception:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
        if tls_ok == 0:
            # 本机对 443 可能被阻断 (用户网络实测特性), 只警告不判不可信
            if log_callback:
                log_callback("[自检] 警告: 直连公网 443 全部失败 (本机出网限制), 仅作提示")

        _SELFTEST_CACHE["ts"] = now
        _SELFTEST_CACHE["ok"] = ok
        return ok

    @staticmethod
    def ping_node_udp(ip: str, port: int, timeout: float = PING_TIMEOUT,
                      proxy: Optional[str] = None) -> int:
        """兼容薄包装: UDP OpenVPN 探测, 可用返回延迟毫秒, 不可用返回 9999。

        新代码请用 probe_node(..., transport="udp")。
        proxy 不为 None 时经 SOCKS5 UDP ASSOCIATE 走中转。
        """
        r = VpnGateClientCore.probe_node(ip, port, timeout=timeout,
                                         proxy=proxy, transport="udp")
        return r.probe_ms if r.ok else 9999

    def batch_ping(self, nodes: Optional[List[Dict[str, Any]]] = None,
                   progress_callback: Optional[Callable[[int, int, Dict[str, Any]], None]] = None,
                   max_workers: int = 20,
                   proxy: Optional[str] = "_AUTO_") -> List[Dict[str, Any]]:
        """多线程并发批量测延迟，支持上游代理 (进度计数线程安全)"""
        import concurrent.futures

        effective_proxy = (
            self.upstream_proxy
            if (proxy == "_AUTO_" and self.use_upstream_proxy)
            else (proxy if proxy != "_AUTO_" else None)
        )
        target_nodes = nodes if nodes is not None else self.nodes
        total = len(target_nodes)
        completed = 0
        counter_lock = threading.Lock()

        def _task(node):
            nonlocal completed
            tr = self._node_transport(node)
            r = self.probe_node(node["ip"], int(node["port"]),
                                timeout=PING_TIMEOUT,
                                proxy=effective_proxy, transport=tr)
            node["real_ping_ms"] = r.probe_ms if r.ok else 9999
            node["probe_level"] = r.level
            node["probe_reason"] = r.reason
            node["tcp_ms"] = r.tcp_ms if r.tcp_ms is not None else 9999
            with counter_lock:
                completed += 1
                done = completed
            if progress_callback:
                try:
                    progress_callback(done, total, node)
                except Exception:
                    pass
            return node

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            list(executor.map(_task, target_nodes))

        return target_nodes

    def test_node_speed(self, node: Dict[str, Any], duration_secs: int = 5,
                        progress_callback: Optional[Callable[[float, float], None]] = None,
                        proxy: Optional[str] = "_AUTO_") -> float:
        """测量下行速度 (Mbps)，HTTP 流式下载采样，支持上游代理"""
        self._stop_speedtest = False

        effective_proxy = (
            self.upstream_proxy
            if (proxy == "_AUTO_" and self.use_upstream_proxy)
            else (proxy if proxy != "_AUTO_" else None)
        )
        req_proxies = None
        if effective_proxy:
            parsed = parse_proxy(effective_proxy)
            if parsed:
                p_url = _requests_proxy_url(parsed)
                req_proxies = {"http": p_url, "https": p_url}

        # 测速策略 (修复旧版恒为 0 的 bug):
        #  1) 任一源只要返回 >= MIN_USEFUL_BYTES 的真实数据才被采纳,
        #     否则 (超时/错误页/几 KB 空响应) 继续尝试下一个源;
        #     旧版 total_bytes > 0 即 break, 几 KB 的错误页也会中止测速,
        #     导致排在后面的可用源永远轮不到。
        #  2) 速率只统计从收到第一块真实数据起的“有效窗口”,
        #     上游代理黑洞/超时等待不再稀释速率。
        #  3) 全局 deadline 兜底, 失败源不会无限拖长整体耗时。
        MIN_USEFUL_BYTES = 262144  # 256KB
        total_bytes = 0
        start_time = time.time()
        window_start: Optional[float] = None
        deadline = start_time + duration_secs * len(SPEED_TEST_URLS) + 4

        for url in SPEED_TEST_URLS:
            if self._stop_speedtest:
                break
            if time.time() > deadline:
                break
            url_bytes = 0
            try:
                with requests.get(
                    url, stream=True, proxies=req_proxies, timeout=(5, 8),
                    headers={"User-Agent": "Mozilla/5.0 (compatible; VPNGateClient-SpeedTest/1.0)",
                             "Accept": "*/*"},
                ) as r:
                    r.raise_for_status()
                    for chunk in r.iter_content(chunk_size=65536):
                        if self._stop_speedtest:
                            break
                        if not chunk:
                            continue
                        url_bytes += len(chunk)
                        if window_start is None:
                            window_start = time.time()
                        elapsed = time.time() - window_start
                        speed_mbps = (url_bytes * 8) / (elapsed * 1000000) if elapsed > 0 else 0.0
                        if progress_callback:
                            progress_callback(speed_mbps, elapsed)
                        if elapsed >= duration_secs:
                            break
            except Exception as e:
                logger.debug("测速源失败 %s: %s", url, e)
            # 采纳判定: 只有拿到足量真实数据 (或用户手动停止) 才算成功,
            # 否则丢弃本源 (错误页/空响应/中途超时), 继续尝试下一个源
            if url_bytes >= MIN_USEFUL_BYTES or self._stop_speedtest:
                total_bytes = url_bytes
                break
            window_start = None  # 重置采样窗口, 避免失败源的等待稀释下个源的速率

        if window_start is None:
            return 0.0
        elapsed = max(0.1, time.time() - window_start)
        final_speed_mbps = round((total_bytes * 8) / (elapsed * 1000000), 2)
        return final_speed_mbps

    def stop_speed_test(self):
        self._stop_speedtest = True

    @staticmethod
    def _node_transport(node: Dict[str, Any]) -> str:
        """判定节点的真实传输协议 (tcp/udp)。

        以 ovpn_config 中的 `proto` 指令为准: 订阅源 37 个节点的
        `protocol` 字段与自身 ovpn_config 不一致 (字段标 tcp 但配置
        是 proto udp), 按字段打 TCP 探测对 UDP-only 端口必然失败,
        造成假死。配置里没有 proto 指令时回退到 protocol 字段。
        """
        cfg = node.get("ovpn_config") or ""
        m = re.search(r"(?mi)^\s*proto\s+(\S+)", cfg)
        if m:
            return m.group(1).lower()
        return str(node.get("protocol", "tcp")).lower()

    # ------------------------------------------------------------------
    # 直连/中转分类探测
    # ------------------------------------------------------------------
    @staticmethod
    def _load_probe_snapshot() -> Dict[str, Any]:
        """读取探测快照 cache/probe_snapshot.json ({node_id: {ts, level, probe_ms, tcp_ms}})。"""
        try:
            p = CACHE_DIR / "probe_snapshot.json"
            if not p.exists():
                return {}
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.debug("探测快照读取失败: %s", e)
            return {}

    @staticmethod
    def _save_probe_snapshot(snapshot: Dict[str, Any]) -> None:
        """写探测快照 (仅在节点判活时写入, TTL 由 PROBE_SNAPSHOT_TTL 控制)。"""
        if not snapshot:
            return
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            p = CACHE_DIR / "probe_snapshot.json"
            # 合并旧快照中仍新鲜的条目, 避免本轮未探测到的节点丢失判活记录
            old = {}
            if p.exists():
                try:
                    old = json.loads(p.read_text(encoding="utf-8")) or {}
                except Exception:
                    old = {}
            now = time.time()
            # 持久化语义: 条目软上限 2 小时 (防止远古死节点无限残留)。
            # PROBE_SNAPSHOT_TTL (10 分钟) 只约束 classify_nodes 的「快照复用跳探测」,
            # 与这里的落盘保留期是两个口径。
            merged = {k: v for k, v in old.items()
                      if isinstance(v, dict) and (now - v.get("ts", 0)) < 7200}
            merged.update(snapshot)
            p.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            logger.debug("探测快照写入失败: %s", e)

    def restore_probe_results(self, nodes: Optional[List[Dict[str, Any]]] = None) -> int:
        """把探测快照里的判活结果回填到节点 (持久化恢复, 重启后保留「可用」分类)。

        快照条目保留 2 小时, 超过 2 小时的历史记录不予恢复 (避免死节点伪装成可用)。
        返回恢复的节点数。
        """
        snapshot = self._load_probe_snapshot()
        if not snapshot:
            return 0
        target = nodes if nodes is not None else self.nodes
        restored = 0
        for n in target:
            nid = f"{n.get('ip')}:{n.get('port')}"
            ent = snapshot.get(nid)
            if not isinstance(ent, dict) or ent.get("level") != LV_OVPN:
                continue
            # 2 小时软上限: 过期条目不恢复, 避免历史幽灵死节点进入可用列表
            if (time.time() - float(ent.get("ts") or 0)) >= 7200:
                continue
            ct = ent.get("conn_type") or "direct"
            n["conn_type"] = ct
            n["real_ping_ms"] = ent.get("probe_ms") or 9999
            n["probe_level"] = LV_OVPN
            n["probe_reason"] = "restored"
            n["tcp_ms"] = ent.get("tcp_ms") or 9999
            restored += 1
        if restored:
            logger.info("测活结果持久化恢复: %d 个节点保留上次分类", restored)
        return restored

    def classify_nodes(self, nodes: Optional[List[Dict[str, Any]]] = None,
                       max_workers: int = 16,
                       progress_callback: Optional[Callable[[float, str, Optional[Dict[str, Any]]], None]] = None,
                       proxy: Optional[str] = "_AUTO_",
                       log_callback: Optional[Callable[[str], None]] = None,
                       force: bool = False) -> Dict[str, int]:
        """
        单轮中转测活 (v3.4.6, 用户指令: 「测活不搞 2 轮, 直接中转测活」):

        0. 开跑前做黑洞自检 (判据坏掉则本次结果标记不可信)。
        1. force=False 时快照 TTL 内的判活记录复用跳探测; force=True 时强制重测全部节点。
        2. 全量节点一律经中转探测 (不再先直连一轮):
           - 旧两轮制第 1 轮直连是纯时间开销: 直连轮整批等 1.5-3s, 之后
             中转轮再来一遍, 两轮串行总耗时 ≈ 单轮 2 倍;
           - 探测前先做中转金丝雀 (真实 TLS 握手), 不健康则中止并把结果
             标记为不可信 (trustworthy=False), 避免把中转故障伪装成"节点全死";
           - TCP 节点经 SOCKS5 中转; UDP 节点回退直连 (v2.1: xray 系
             SOCKS5 UDP ASSOCIATE 对 OpenVPN 流量必死, 实测判决 2026-11-23)。
        3. 分类语义不变: 经中转成功 = relayed; UDP 回退直连成功 = direct
           (按真实通路标注, v2.1 语义); 失败 = unreachable + probe_reason。
        4. 满足严格恒等式: total = direct + relayed + unreachable。
        """
        import concurrent.futures

        target_nodes = nodes if nodes is not None else self.nodes
        total = len(target_nodes)
        if total == 0:
            if progress_callback:
                progress_callback(1.0, "节点列表为空", None)
            return {"direct": 0, "relayed": 0, "unreachable": 0, "total": 0}

        # -------------------------------------------------------------
        # 0. 黑洞自检 + 快照增量
        # -------------------------------------------------------------
        selftest_ok = self._self_test(log_callback)
        if not selftest_ok and log_callback:
            log_callback("[警告] 黑洞自检未通过: 探测判据可能异常, 本次结果将标记为不可信")

        # 重置上轮结果: 二次测活时节点已带 conn_type, 不重置会导致本轮全部跳过探测
        for n in target_nodes:
            n["conn_type"] = ""

        snapshot = self._load_probe_snapshot()
        now_ts = time.time()
        snapshot_updated: Dict[str, Any] = {}
        reused = 0
        if not force:
            for n in target_nodes:
                nid = f"{n.get('ip')}:{n.get('port')}"
                ent = snapshot.get(nid)
                if ent and (now_ts - ent.get("ts", 0)) < PROBE_SNAPSHOT_TTL \
                        and ent.get("level") == LV_OVPN:
                    # TTL 内的判活记录直接复用, 并保留其原有归类 (direct/relayed)
                    reused += 1
                    snapshot_updated[nid] = ent
                    n["conn_type"] = ent.get("conn_type") or "direct"
                    n["real_ping_ms"] = ent.get("probe_ms") or 9999
                    n["probe_level"] = LV_OVPN
                    n["probe_reason"] = "cached"
                    n["tcp_ms"] = ent.get("tcp_ms") or 9999
            if reused and log_callback:
                log_callback(f"[测活] 快照复用: {reused} 个节点沿用 {PROBE_SNAPSHOT_TTL//60:.0f} 分钟内的判活结果, 跳过探测")
        else:
            if log_callback:
                log_callback("[测活] 实时测活: 强制实时探测所有节点真实状态 (跳过快照缓存)")

        # -------------------------------------------------------------
        # 单轮制: 获取中转通路 + 金丝雀预检 (全量节点都走这条通路)
        # -------------------------------------------------------------
        to_probe = [n for n in target_nodes if n.get("conn_type") == ""]
        relay_proxy = None
        relay_name = "中转节点"
        if hasattr(self, "relay") and self.relay:
            if self.relay.is_ready:
                relay_proxy = self.relay.socks()
                sel = self.relay.selected_node()
                if sel:
                    relay_name = sel.get("name", relay_proxy or "中转节点")

        if not relay_proxy and self.use_upstream_proxy and self.upstream_proxy:
            relay_proxy = self.upstream_proxy
            relay_name = self.upstream_proxy

        if not relay_proxy:
            # 必须有可用中转节点: 不存在时剩余节点归入不可用, 且明确标记结果不可信
            # (否则"中转没起"会伪装成"节点全死", 正是旧版可用率被低估的机制之一)
            err_msg = "未检测到可用的中转节点 (中转未启动或无就绪节点)，无法测活！节点已全部归入「不可用」。"
            if log_callback:
                log_callback(f"[错误] {err_msg}")
            for n in to_probe:
                n["conn_type"] = "unreachable"
                n["real_ping_ms"] = 9999
                n["probe_reason"] = "no_relay"

            self._save_probe_snapshot(snapshot_updated)
            if progress_callback:
                try:
                    progress_callback(1.0, f"✓ 测活完成: 中转不可用, 其余 {len(to_probe)} 个归入不可用", None)
                except Exception:
                    pass
            return {"direct": reused, "relayed": 0,
                    "unreachable": len(to_probe),
                    "total": total, "trustworthy": False}

        # 中转金丝雀: 探测前验证中转本身健康 (真实 TLS 握手, SOCKS5 connect 不算)
        if not self._relay_canary(relay_proxy):
            err_msg = (f"中转「{relay_name}」({relay_proxy}) 金丝雀预检失败 "
                       f"(公网 443 TLS 握手不通), 本次中转测活结果不可信! "
                       f"{len(to_probe)} 个节点已归入「不可用」, 但这不是节点的真实状态。")
            if log_callback:
                log_callback(f"[错误] {err_msg}")
            for n in to_probe:
                n["conn_type"] = "unreachable"
                n["real_ping_ms"] = 9999
                n["probe_reason"] = "relay_unhealthy"

            self._save_probe_snapshot(snapshot_updated)
            if progress_callback:
                try:
                    progress_callback(1.0, "✗ 中转不健康, 本次结果不可信", None)
                except Exception:
                    pass
            return {"direct": reused, "relayed": 0,
                    "unreachable": len(to_probe),
                    "total": total, "trustworthy": False}

        if log_callback:
            log_callback(f"[测活] 单轮中转测活: 经「{relay_name}」({relay_proxy}) 并发探测 {len(to_probe)} 个节点...")

        completed = 0
        lock_p = threading.Lock()

        def _probe_task(node):
            nonlocal completed
            ip, port = node.get("ip"), int(node.get("port", 0) or 0)
            tr = self._node_transport(node)
            # 用户原则 (2026-11-26): 只测中转能用即可 (住宅IP无法直连, 严禁直连假测活)。
            # 由于 SOCKS5 中转不支持 OpenVPN UDP 流量, UDP 节点在中转模式下一律判定为不可用,
            # 避免直连测活通过后在订阅中转下 100% 启动失败。
            if tr == "udp":
                r = ProbeResult(LV_DEAD, "udp_relay_unsupported", "udp", None, None, 0)
            else:
                use_proxy = relay_proxy
                r = self.probe_node(ip, port, timeout=4.0, proxy=use_proxy,
                                    transport=tr, retries=1) if (ip and port) else \
                    ProbeResult(LV_DEAD, "timeout", tr, None, None, 0)

            with lock_p:
                completed += 1
                done = completed
                node["probe_level"] = r.level
                node["probe_reason"] = r.reason
                node["tcp_ms"] = r.tcp_ms if r.tcp_ms is not None else 9999
                if r.ok:
                    # UDP 回退直连成功的节点实际是"直连可达", 按真实通路标注
                    # (relayed 仅表示经中转探测成功; 标注错误会误导 GUI 展示)
                    ct = "direct" if use_proxy is None else "relayed"
                    node["conn_type"] = ct
                    node["real_ping_ms"] = r.probe_ms or 1
                    snapshot_updated[f"{ip}:{port}"] = {
                        "ts": now_ts, "level": r.level, "conn_type": ct,
                        "probe_ms": node["real_ping_ms"], "tcp_ms": node["tcp_ms"],
                    }
                else:
                    node["conn_type"] = "unreachable"
                    node["real_ping_ms"] = 9999

            if progress_callback:
                try:
                    frac = (done / max(len(to_probe), 1)) * 1.0
                    msg = f"中转测活: {done}/{len(to_probe)} ({int(done/max(len(to_probe), 1)*100)}%)"
                    progress_callback(frac, msg, node)
                except Exception:
                    pass

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            list(executor.map(_probe_task, to_probe))

        # -------------------------------------------------------------
        # 严格恒等式校验
        # -------------------------------------------------------------
        nd = sum(1 for n in target_nodes if n.get("conn_type") == "direct")
        nr = sum(1 for n in target_nodes if n.get("conn_type") == "relayed")
        nu = sum(1 for n in target_nodes if n.get("conn_type") == "unreachable")

        self._save_probe_snapshot(snapshot_updated)
        # 持久化: 测活结果随节点缓存落盘 (用户未重新测活/清除则重启保留)
        self._persist_nodes_cache()

        if log_callback:
            # v3.4.7 文案: 单轮中转是唯一测活轮次, nd 只来自 UDP 回退直连。
            # 旧文案「可直连 N」会让人误以为又跑了一轮直连测活, 与单轮制矛盾。
            log_callback(f"[测活] 单轮中转测活完成: 经中转 {nr} + UDP直连回退 {nd} "
                         f"+ 不可用 {nu} = 总计 {total}")

        if progress_callback:
            progress_callback(1.0, f"✓ 单轮中转测活完成: 经中转 {nr} + UDP直连回退 {nd} "
                                   f"+ 不可用 {nu} = 全部 {total}", None)

        return {
            "direct": nd,
            "relayed": nr,
            "unreachable": nu,
            "total": total,
            "trustworthy": selftest_ok,
        }

    # ------------------------------------------------------------------
    # OpenVPN 引擎
    # ------------------------------------------------------------------
    @staticmethod
    def find_openvpn_binary() -> Optional[str]:
        """自动在系统中查找 OpenVPN 可执行文件"""
        import shutil
        path_bin = shutil.which("openvpn") or shutil.which("openvpn.exe")
        if path_bin and os.path.isfile(path_bin):
            return path_bin

        from .constants import APP_DIR, RESOURCE_DIR
        common_paths = [
            r"C:\Program Files\OpenVPN\bin\openvpn.exe",
            r"C:\Program Files (x86)\OpenVPN\bin\openvpn.exe",
            str(APP_DIR / "openvpn" / "bin" / "openvpn.exe"),
            str(APP_DIR / "openvpn" / "openvpn.exe"),
            str(RESOURCE_DIR / "openvpn" / "bin" / "openvpn.exe"),
            r"C:\Program Files\OpenVPN Technologies\OpenVPN Client\core\ovpncli.exe",
            r"C:\OpenVPN\bin\openvpn.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\OpenVPN\bin\openvpn.exe"),
        ]
        for p in common_paths:
            if os.path.isfile(p):
                return p
        return None

    @staticmethod
    def _cleanup_stale_routes(log_callback=None):
        """检测并删除 OpenVPN 劫持路由残留 (0.0.0.0/1, 128.0.0.0/1 且网关是 TAP 网段)。

        正常断开时 OpenVPN 自己删路由, 本方法无副作用; 只有进程被强杀时才会
        发现残留并以管理员权限 (当前进程已是管理员) 执行 route delete。
        """
        try:
            r = subprocess.run(["route", "print"], capture_output=True,
                               creationflags=0x08000000)
            out = r.stdout.decode("gbk", errors="ignore") if isinstance(r.stdout, bytes) else (r.stdout or "")
            victims = []
            for ln in out.splitlines():
                parts = ln.split()
                # 结构: 网络目标 网络掩码 网关 接口 度量
                if len(parts) >= 5:
                    # 1) OpenVPN 全局 TUN 劫持路由 (0.0.0.0/1 与 128.0.0.0/1)
                    if parts[0] in ("0.0.0.0", "128.0.0.0") and parts[1] == "128.0.0.0":
                        victims.append((parts[0], parts[1], parts[2]))
                    # 2) 系统代理模式写入的高度量 TAP 默认路由 (0.0.0.0/0 metric >= 1000)
                    elif parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                        try:
                            metric = int(parts[4])
                            if metric >= 1000 and (parts[2].startswith("10.") or parts[2].startswith("172.") or parts[2].startswith("192.168.")):
                                victims.append((parts[0], parts[1], parts[2]))
                        except (ValueError, IndexError):
                            pass
            if not victims:
                return
            for dst, mask, gw in victims:
                try:
                    subprocess.run(["route", "delete", dst, "mask", mask, gw],
                                   capture_output=True, creationflags=0x08000000)
                except Exception:
                    pass
            if log_callback:
                log_callback(t("conn.log.route_cleaned", n=len(victims)))
            logger.info("清理 OpenVPN 残留路由: %d 条 (%s)", len(victims), victims)
        except Exception as e:
            logger.warning("残留路由检查失败: %s", e)

    @staticmethod
    def is_admin() -> bool:
        """检查当前进程是否具备系统管理员权限"""
        if IS_WINDOWS:
            try:
                import ctypes
                return ctypes.windll.shell32.IsUserAnAdmin() != 0
            except Exception:
                return False
        return os.geteuid() == 0 if hasattr(os, "geteuid") else True

    def generate_ovpn_config(self, node: Dict[str, Any], proxy: Optional[str] = "_AUTO_",
                             global_mode: bool = True,
                             auth_file: Optional[Path] = None,
                             with_auth_file: bool = True) -> str:
        """
        根据节点原始配置生成优化后的 .ovpn 文本。

        参数:
          global_mode: True = redirect-gateway 全局接管 (TUN 模式);
                       False = route-nopull, 仅建立隧道不改系统路由。
          auth_file:   指定 auth-user-pass 凭证文件路径 (默认使用本机临时目录)。
          with_auth_file: False 时生成"干净"配置 (导出用): 移除所有 auth-user-pass 行,
                       OpenVPN 运行时会提示输入 (VPN Gate 惯例 vpn/vpn)。
        """
        ovpn_text = node.get("ovpn_config", "")
        if not ovpn_text:
            return ""

        if auth_file is None:
            auth_file = self._temp_dir / "auth.txt"
        effective_proxy = (
            self.upstream_proxy
            if (proxy == "_AUTO_" and self.use_upstream_proxy)
            else (proxy if proxy != "_AUTO_" else None)
        )
        parsed_proxy = parse_proxy(effective_proxy) if effective_proxy else None

        lines = ovpn_text.splitlines()
        clean_lines = []
        has_auth = False
        has_redirect = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("auth-user-pass"):
                has_auth = True
                # 导出干净配置: 移除指向本机临时文件的凭证行
                if not with_auth_file:
                    continue
            if stripped.startswith("socks-proxy") or stripped.startswith("http-proxy"):
                # 清理原始配置中可能存在的代理指令, 由本程序统一注入
                continue
            if stripped.startswith("redirect-gateway"):
                has_redirect = True
                if not global_mode:
                    continue
            clean_lines.append(line)

        if with_auth_file:
            if not has_auth:
                # OpenVPN 配置文件中反斜杠会被当作转义符, 必须用正斜杠
                clean_lines.append(f'auth-user-pass "{auth_file.as_posix()}"')
            try:
                with open(auth_file, "w", encoding="utf-8") as f:
                    f.write(f"{VPN_AUTH_USER}\n{VPN_AUTH_PASS}\n")
            except Exception as e:
                logger.error("写入凭证文件失败: %s", e)

        # 注入上游代理指令 (经本地代理中转连接 VPN 节点)
        if parsed_proxy:
            proxy_host = parsed_proxy["host"]
            proxy_port = parsed_proxy["port"]
            scheme = parsed_proxy["scheme"]
            if scheme.startswith("http"):
                clean_lines.append(f"http-proxy {proxy_host} {proxy_port}")
                clean_lines.append("http-proxy-retry")
            else:
                clean_lines.append(f"socks-proxy {proxy_host} {proxy_port}")
                clean_lines.append("socks-proxy-retry")
            # 代理非本机时必须静态路由直连代理主机, 防止 VPN 默认网关覆盖造成断流
            if proxy_host not in ("127.0.0.1", "localhost", "::1"):
                clean_lines.append(f"route {proxy_host} 255.255.255.255 net_gateway")
            else:
                # 关键修复: 本地中转代理 (Xray/SOCKS5) 连接的是远端中转机场服务器。
                # OpenVPN 全局接管 (redirect-gateway def1) 会把 Xray 发往中转服务器的流量也吸入 TUN/TAP 网卡,
                # 导致 Xray 与中转服务器断连形成死锁回环 (Routing Loop), 造成连上后无法访问外网!
                # 必须把当前激活的中转节点远端服务器真实 IP 注入静态直连路由 (net_gateway),
                # 确保 Xray 底层传输流量直接走物理网卡出站。
                relay_node = None
                if hasattr(self, "relay") and self.relay:
                    relay_node = self.relay.selected_node()
                if not relay_node:
                    relay_node = getattr(self, "upstream_node", None)

                if relay_node:
                    hosts_to_resolve = set()
                    for attr in ("address", "server", "host", "ws_host", "sni"):
                        h = relay_node.get(attr)
                        if h and isinstance(h, str) and h.strip():
                            hosts_to_resolve.add(h.strip())
                    for host_str in hosts_to_resolve:
                        try:
                            for res in socket.getaddrinfo(host_str, None, socket.AF_INET, socket.SOCK_STREAM):
                                rip = res[4][0]
                                if rip and not rip.startswith("127.") and not rip.startswith("0."):
                                    clean_lines.append(f"route {rip} 255.255.255.255 net_gateway")
                                    logger.info("注入中转放行路由: %s (%s) -> net_gateway", host_str, rip)
                        except Exception as e:
                            logger.warning("解析中转节点地址失败 (%s): %s", host_str, e)
                            if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", host_str):
                                clean_lines.append(f"route {host_str} 255.255.255.255 net_gateway")

        if global_mode:
            # 强制接管系统全局流量 (覆盖默认网关) 并防止 DNS 泄漏
            if not has_redirect:
                clean_lines.append("redirect-gateway def1")
            if IS_WINDOWS:
                clean_lines.append("block-outside-dns")
        else:
            # 系统代理模式的关键路由设计:
            # 不能用 route-nopull —— 那样 TAP 网卡没有任何外网路由, 本地 HTTP 代理
            # 把 socket 绑定到 TAP IP 后, 在 Windows 强主机模型下根本发不出包
            # (浏览器表现: 系统代理开了但所有网站打不开/502)。
            # 正确做法: 忽略服务端的全局路由指令, 改为在 TAP 上挂一条高度量默认
            # 路由。于是:
            #   · 本地代理绑定 TAP IP 的出站连接 -> 强主机模型强制走 TAP -> 进隧道;
            #   · 其余应用的普通连接 -> 物理网卡默认路由度量更低 -> 仍然直连。
            clean_lines.append('pull-filter ignore "redirect-gateway"')
            if IS_WINDOWS:
                clean_lines.append('pull-filter ignore "block-outside-dns"')
            clean_lines.append("route 0.0.0.0 0.0.0.0 vpn_gateway")
            clean_lines.append("route-metric 1000")

        if global_mode:
            clean_lines.append("dhcp-option DNS 8.8.8.8")
            clean_lines.append("dhcp-option DNS 1.1.1.1")
            # 拒绝服务端推送的内网 DNS (实测 PUSH_REPLY 带 dhcp-option, 内网 DNS 经隧道
            # 不可达 -> 浏览器域名全部解析失败, 表现为"已连接但打不开网页")。
            # 只保留我们注入的 8.8.8.8/1.1.1.1, 并显式 register-dns 让 Windows 应用。
            clean_lines.append('pull-filter ignore "dhcp-option"')
            clean_lines.append("register-dns")
        # 系统代理模式不强制 DNS: DNS 由系统正常解析, 避免不可达的 TAP DNS
        # 拖慢全局域名解析 (代理出站仅按 IP 走隧道)。
        clean_lines.append("auth-nocache")
        clean_lines.append("nobind")
        clean_lines.append("verb 3")

        return "\n".join(clean_lines)

    def _probe_socks_can_reach(self, socks_host: str, socks_port: int,
                                target_ip: str, target_port: int,
                                timeout: float = 3.5) -> Tuple[bool, str]:
        """经 SOCKS5 代理对目标节点进行真实端到端连通性检测。

        Xray SOCKS5 本地握手对任何 IP (包括已离线/黑洞IP) 均只要 1~3ms 就会返回连通。
        因此必须对远端进行端到端探测 (TLS 或 OpenVPN 重置包)，在 3 秒内确认节点真实存活。
        若对端超时无任何字节响应，则判定节点已在公网离线，避免用户傻等 25 秒 OpenVPN 超时。
        """
        import socks as pysocks
        import ssl, os

        # 1. 优先尝试 TLS 握手 (覆盖 SoftEther SSL 端口 443, 995, 5555 等绝大多数节点)
        raw = None
        try:
            raw = pysocks.socksocket()
            raw.set_proxy(pysocks.SOCKS5, socks_host, socks_port)
            raw.settimeout(timeout)
            raw.connect((target_ip, target_port))
            try:
                ctx = ssl._create_unverified_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except Exception:
                    pass
                tls = ctx.wrap_socket(raw, server_hostname=None)
                proto = tls.version() or "TLS"
                tls.close()
                return True, f"目标节点在线 ({proto} 握手正常)"
            except Exception:
                pass
        except pysocks.SOCKS5Error as e:
            msg = str(e)
            if "0x05" in msg or "Connection refused" in msg or "unreachable" in msg.lower():
                return False, f"中转出口连接被拒绝 ({msg})"
        except Exception:
            pass
        finally:
            if raw:
                try:
                    raw.close()
                except Exception:
                    pass

        # 2. 尝试 OpenVPN 协议报文 (针对专属 OpenVPN 端口)
        raw2 = None
        try:
            raw2 = pysocks.socksocket()
            raw2.set_proxy(pysocks.SOCKS5, socks_host, socks_port)
            raw2.settimeout(timeout)
            raw2.connect((target_ip, target_port))
            pkt = b"\x38" + os.urandom(8) + b"\x00\x00\x00\x00"
            msg = len(pkt).to_bytes(2, "big") + pkt
            raw2.sendall(msg)
            resp = raw2.recv(1024)
            if resp:
                return True, f"目标节点在线 (OpenVPN 响应 {len(resp)} 字节)"
        except Exception:
            pass
        finally:
            if raw2:
                try:
                    raw2.close()
                except Exception:
                    pass

        return False, "目标住宅节点在公网已无响应 (节点可能已关机/离线，请更换可用节点)"

    def connect_node(self, node: Dict[str, Any],
                     log_callback: Optional[Callable[[str], None]] = None,
                     status_callback: Optional[Callable[[str, str], None]] = None,
                     proxy: Optional[str] = "_AUTO_",
                     global_mode: bool = True,
                     use_relay: Optional[bool] = None) -> bool:
        """用 mihomo 内核 (用户态 OpenVPN) 连接指定住宅节点。

        彻底取代旧 openvpn.exe 子进程方案 (v3.3): 不需要 openvpn.exe / TAP 网卡 /
        管理员权限 / 系统路由。隧道 = 1 个 openvpn 出站 + 1 个 mixed 入站, 出网
        由 connect_proxy 内置的 generate_204 验证 (HTTP 204 才算连接成功)。

        use_relay=True 时 OpenVPN 出站挂 dialer-proxy=SUBRELAY (内核原生链式代理)。
        global_mode 仅保留签名兼容 —— 内核方案不触碰系统路由, TUN 全局接管由
        上层 (gui._on_connect) 决定是否启用; 本函数一律只建隧道。
        """
        with self._conn_lock:
            ovpn_text = node.get("ovpn_config")
            if not ovpn_text:
                msg = t("conn.err.no_ovpn")
                if log_callback:
                    log_callback(f"[错误] {msg}")
                return False

            # 解析"启用中转"开关: 显式指定优先, 未指定时回退自动行为。
            relay_paused = False
            if use_relay is True or (use_relay is None and self.use_upstream_proxy):
                try:
                    self.relay.pause_sweep()
                    relay_paused = True
                except Exception:
                    pass
                if use_relay is True:
                    relay_socks = self.relay.socks()
                    if not relay_socks:
                        msg = t("conn.err.relay_not_ready")
                        if log_callback:
                            log_callback(f"[错误] {msg}")
                        if status_callback:
                            status_callback("error", t("conn.status.relay_not_ready"))
                        if relay_paused:
                            self.relay.resume_sweep()
                            relay_paused = False
                        return False

            # 中转候选: relay 节点以内核可表达的形式传给引擎 (dialer-proxy 链式)。
            relay_nodes_for_kernel: List[Dict[str, Any]] = []
            if relay_paused or (use_relay is None and self.use_upstream_proxy):
                relay_nodes_for_kernel = list(getattr(self.relay, "nodes", None) or [])
            if use_relay is False:
                relay_nodes_for_kernel = []

            # 断开已有连接
            self._disconnect_locked()

            self.connection_status = "connecting"
            self.status_message = t("conn.status.connecting", flag=node['country_flag'],
                                    country=node['country_name_cn'],
                                    addr=f"({node['ip']}:{node['port']})")
            self.active_node = node
            if status_callback:
                status_callback("connecting", self.status_message)
            if log_callback:
                log_callback(t("conn.log.target", flag=node['country_flag'],
                               country=node['country_name_cn'],
                               addr=f"{node['ip']}:{node['port']}"))
                log_callback("[连接] 内核: mihomo 用户态 OpenVPN (无需 openvpn.exe/"
                             "TAP/管理员); 隧道经 mixed 入站出网验证")

            from .mihomo_engine import MihomoEngine
            eng = getattr(self, "_conn_engine", None)
            if eng is None:
                eng = MihomoEngine(on_log=log_callback or (lambda s: None))
                self._conn_engine = eng
            eng.on_log = log_callback or (lambda s: None)

            self.connected_event.clear()
            self.error_event.clear()
            self.vpn_local_ip = None

            res = eng.connect_proxy(node, relay_nodes=relay_nodes_for_kernel)
            try:
                if relay_paused:
                    self.relay.resume_sweep()
                    relay_paused = False
            except Exception:
                pass

            if not res.get("ok"):
                self.connection_status = "error"
                self.status_message = str(res.get("detail") or "隧道建立失败")
                self.error_event.set()
                if status_callback:
                    status_callback("error", self.status_message)
                if log_callback:
                    log_callback(f"[错误] {self.status_message}")
                return False

            self.connection_status = "connected"
            self.status_message = f"已连接: {node['country_flag']} {node['country_name_cn']} ({node['ip']})"
            self.connected_event.set()
            # mixed 入站端口: 系统代理模式的本地出口 (127.0.0.1:<mixed>)
            self.conn_mixed_port = res.get("mixed_port")
            if status_callback:
                status_callback("connected", self.status_message)
            if log_callback:
                ms = res.get("ms")
                log_callback(f"[连接] 隧道就绪 (出网验证 {ms}ms) · mixed 入站 "
                             f"127.0.0.1:{self.conn_mixed_port}")
            return True

    def _disconnect_locked(self):
        """断开当前连接 (mihomo 内核; 调用方需已持有 _conn_lock)"""
        eng = getattr(self, "_conn_engine", None)
        if eng is not None:
            try:
                eng.disconnect_proxy()
            except Exception:
                pass
        self.active_process = None
        self.active_node = None
        self.vpn_local_ip = None
        self.conn_mixed_port = None

    def disconnect(self, log_callback: Optional[Callable[[str], None]] = None,
                   status_callback: Optional[Callable[[str, str], None]] = None):
        """断开当前隧道 (mihomo 内核, 线程安全)"""
        eng = getattr(self, "_conn_engine", None)
        with self._conn_lock:
            had = bool(eng and eng.connection_alive())
            if had and log_callback:
                log_callback(t("conn.log.stopping"))
            self._disconnect_locked()
            self.connection_status = "disconnected"
            self.status_message = "已断开连接"
        if status_callback:
            status_callback("disconnected", self.status_message)
        if log_callback and had:
            log_callback(t("conn.log.stopped"))
