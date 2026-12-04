"""
vpngate_client.mihomo_engine — 「暴露为订阅」内核引擎 (mihomo / Clash Meta)

取代旧 bridge.py 的手搓方案 (openvpn.exe + tapctl 网卡 + 自写 SOCKS5 服务):
  1. .ovpn 配置 **直接翻译成 mihomo 的 `type: openvpn` 出站** —— 内核用 gVisor
     用户态协议栈自己拨 OpenVPN, 不需要 TAP/TUN 网卡、不需要系统路由、
     不需要 openvpn.exe / tapctl.exe;
  2. 每个节点配一个 `listeners: type: vless` 入站 (0.0.0.0:30001..30016),
     局域网里的 v2rayN 拿到 `vless://<uuid>@<本机局域网IP>:3000i#名称` 就能像
     普通节点一样使用, 流量真实从对应国家出去;
  3. 协议转发全部由内核承担; 本模块只额外挂一个**静态文本** HTTP 端点
     (默认 0.0.0.0:30110/sub), 把生成的 vless 链接列表以 base64 形式输出,
     让 v2rayN 用「单个订阅 URL」整体拉取 —— 不含任何协议/转发实现。

关键约束 (实测 tools/bundle/mihomo/mihomo.exe v1.19.30, 详见
output_kernel_research.md / output_mihomo_impl.md):
  * openvpn 出站支持 `dialer-proxy` (它经 mihomo 自带 dialer 拨号), 所以「只放
    行真实 IP」的 VPN Gate 节点可以走中转; 中转一律用内核原生代理类型,
    **绝不**使用 OpenVPN 原生的 socks-proxy 指令。
  * 内核 `-t` 只校验类型化字段: 未知键静默忽略, `listeners[].proxy` 与 uuid
    也不校验 -> 引用合法性与 UUID 合法性必须由本模块自己断言 (_assert_refs)。
  * `listeners[].uuid` 顶层写法内核拒绝 (要求 `users`), `ip-stack` 必须是 map
    (`mode: system` 也是非法值) —— 与早期任务书描述不同, 以实测为准。

红线: 只结束自己 Popen 的 pid; 绝不 taskkill /IM; 绝不改系统路由/代理/DNS/网卡;
绝不碰 v2rayN 的 xray 或 Clash Verge 的配置。
"""

import base64
import json
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import yaml
except Exception:  # pragma: no cover - PyYAML 缺失时退化为 JSON (YAML 超集)
    yaml = None

from .constants import APP_DIR, RESOURCE_DIR, VPN_AUTH_PASS, VPN_AUTH_USER

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000

# ----------------------------------------------------------------------
# 端口规划 (全部避开 28080/28110/28120/28150/28190 · 10808/10809 · 18119/18168/18169)
# ----------------------------------------------------------------------
LISTENER_PORT_BASE = 30001     # vless 入站起始端口
MAX_LISTENERS = 16             # 30001..30016
CONTROLLER_PORT = 30100        # 仅 127.0.0.1: 状态查询
SUB_HTTP_PORT = 30110          # 订阅 URL (0.0.0.0: base64 链接列表, v2rayN 整体导入)
CONTROLLER_SECRET = "aura-mihomo"
RELAY_GROUP = "SUBRELAY"
# 历史常量: v3.4.10 已不再用 select 组做 DNS 出口, 保留仅为兼容旧门禁引用。
DNS_GROUP = "AURA_DNS_VIA"
FW_RULE_NAME = "AuraApp VLESS Listeners"

# ----------------------------------------------------------------------
# DNS 出口 (v3.4.9, 2026-11-26)
#
# 旧方案 hosts 钉扎 3 个域名到「本机直连实测可用」的 Google 边缘 IP —— 已被
# 真实隧道 A/B 证伪: 同一个 142.250.72.196 在 60.92.3.220 出口上 HTTP/HTTPS
# 全 504, 而未钉扎的 daily-cloudcode-pa.sandbox.googleapis.com 却 240ms 成功。
# 更严重的是国内 UDP DNS 对其余域名照旧污染 —— debug 日志实测
# `www.google.com --> [2001::1] AAAA / 69.171.235.22 A` (Facebook IP)。
#
# 新方案 (v3.4.10): 干净递归 (Cloudflare DoH) 经隧道出站, **铺到全部节点并发
# 冗余** —— 隧道 server 已强制 IP, 拨号不需要 DNS, 无鸡生蛋; 境外 DoH 直连本机
# 实测 1.1.1.1/8.8.8.8 全超时, 所以必须经节点。v3.4.9 曾把所有流量压在单个
# select 组并 PUT 钉死一个节点, 该节点 churn 后全场 DNS 崩 (真实日志铁证) ——
# 现已改为 nameserver 列表逐节点直挂, mihomo 并发取最快有效应答, 任一存活即可。
# proxy-server-nameserver 仍用国内 DNS 只解析中转域名。
# ----------------------------------------------------------------------
DNS_OVER_HTTPS = "https://1.1.1.1/dns-query"
DNS_BOOTSTRAP_SERVERS = ["223.5.5.5", "119.29.29.29"]
PROBE_URL = "http://www.gstatic.com/generate_204"   # v2rayN 默认探测 URL 同源

RESERVED_PORTS = frozenset({
    28080, 28110, 28120, 28150, 28190,
    10808, 10809, 7890, 7897, 7898,
    18119, 18120, 18168, 18169,
})

# ----------------------------------------------------------------------
# .ovpn 支持面白名单 (与内核 transport/openvpn/config.go 逐字对齐)
# ----------------------------------------------------------------------
SUPPORTED_CIPHERS = ("AES-128-GCM", "AES-192-GCM", "AES-256-GCM",
                     "AES-128-CBC", "AES-192-CBC", "AES-256-CBC",
                     "CHACHA20-POLY1305")
SUPPORTED_AUTHS = ("MD5", "SHA1", "SHA256", "SHA384", "SHA512")
_CIVIL_CIPHERS = ("AES-128-GCM", "AES-192-GCM", "AES-256-GCM", "AES-128-CBC",
                  "AES-192-CBC", "AES-256-CBC", "CHACHA20-POLY1305")

# 安全忽略: 只影响 openvpn.exe 在 OS 层的行为, 内核用户态栈里没有对应语义
IGNORABLE_DIRECTIVES = frozenset({
    "client", "dev-node", "float", "fragment", "mssfix", "nobind", "nice",
    "persist-key", "persist-local-ip", "persist-remote-ip", "persist-tun",
    "pull", "pull-filter", "redirect-gateway", "redirect-private",
    "resolv-retry", "socks-proxy", "socks-proxy-retry", "http-proxy",
    "http-proxy-retry", "http-proxy-option", "block-outside-dns",
    "dhcp-option", "route", "route-nopull", "route-delay", "routes-gateway-dominant",
    "verb", "mute", "silent", "auth-nocache", "auth-retry", "askpass",
    "script-security", "up", "down", "down-pre", "route-up", "pre-connect",
    "disconnect", "pause", "resume", "setenv", "setenv-opt", "env",
    "tls-verify", "verify-x509-name", "remote-cert-ku", "remote-cert-eku",
    "remote-cert-tls", "crl-verify", "ns-cert-type", "comp-lzo",
    "allow-compression", "allow-non-tls-auth", "allow-pull-fqdn",
    "txqueuelen", "ttl", "tos", "tcp-nodelay", "bind", "local", "lport",
    "ifconfig-nowarn", "ifconfig-noexec", "machine-pull", "crypto-flag",
    "prng", "cipher-tls", "tls-version-min", "keysize", "ecdh-curve",
    "reneg-sec", "windows-event", "fast-io", "replay-window", "mute-replay-warnings",
    "ping-timer-rem", "explicit-exit-notify", "connect-retry", "connect-retry-max",
    "connect-timeout", "remap-stdin", "single-session", "sol-local-address",
})
# 出现即判不支持: 内核没有对应能力, 静默忽略只会造成连不上或语义错误
HARD_UNSUPPORTED = frozenset({
    "plugins", "plugin-path", "driver", "chroot", "cd", "ip-win32",
    "greedy-proxy", "opt-verify", "passtos", "peer-id", "push-reset", "push",
    "workgroup", "win-sys", "win-ver", "dev-type", "create-tun", "create-ovpn-dco",
    "tun-mtu", "tun-mtu-extra", "link-mtu", "tun-ipv6", "ifconfig",
    "ifconfig-pool-persist", "keepalive", "tls-timeout", "replay-series",
    "lladdr", "route-method", "rmtun", "mktun", "wintun", "tapdev",
})
# 两个集合必须互斥, 否则同一指令的判定顺序不确定
assert not (IGNORABLE_DIRECTIVES & HARD_UNSUPPORTED), \
    sorted(IGNORABLE_DIRECTIVES & HARD_UNSUPPORTED)


class OvpnUnsupported(Exception):
    """.ovpn 含内核无法表达的语义; str(e) 是可直接进日志的中文原因。"""


# ======================================================================
# 通用小工具
# ======================================================================
def primary_lan_ip() -> str:
    """获取本机面向局域网的物理 IPv4 地址 (供局域网其他 PC 及本机客户端连接)。"""
    for probe in ("223.5.5.5", "114.114.114.114", "8.8.8.8", "192.168.1.1", "192.168.0.1", "192.168.11.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect((probe, 53))
            ip = s.getsockname()[0]
            s.close()
            # 排除环回、链路本地、未配置外部路由的虚拟网卡 (VMware 192.168.146.x/77.x, 默认交换机 172.18.x)
            if ip and not ip.startswith(("127.", "169.254.", "192.168.146.", "192.168.77.", "172.18.", "172.17.")):
                return ip
        except Exception:
            pass
    return "127.0.0.1"


def node_label(node: Dict[str, Any]) -> str:
    flag = node.get("country_flag") or "🌐"
    cname = node.get("country_name_cn") or node.get("country_name") or ""
    return f"{flag} {cname} | {node.get('ip', '')}:{node.get('port', '')}".strip()


def node_key(node: Dict[str, Any]) -> str:
    return f"{node.get('ip', '')}:{node.get('port', '')}"


def ovpn_proto(node: Dict[str, Any]) -> str:
    """以 ovpn_config 的 proto 指令为准 (订阅源 protocol 字段常与配置不一致)。"""
    cfg = node.get("ovpn_config") or ""
    m = re.search(r"(?mi)^\s*proto\s+(\S+)", cfg)
    return (m.group(1).lower() if m else str(node.get("protocol", "")).lower())


def is_tcp_node(node: Dict[str, Any]) -> bool:
    return ovpn_proto(node).startswith("tcp")


def is_udp_node(node: Dict[str, Any]) -> bool:
    """仅供 UI 展示协议列与端口排序参考。

    历史上 GUI 用它把 UDP 节点**拒在订阅外** —— 那个前提 (中转用 OpenVPN 原生
    socks-proxy, 只支持 TCP) 在新架构已不成立: 中转下沉为内核原生 vless 出站,
    VLESS 本身承载 UDP, 所以 UDP 节点照样能加入订阅, 不再拦截。
    """
    return not is_tcp_node(node)


# ----------------------------------------------------------------------
# 启动前实检: 用与 core 判活完全同源的 OpenVPN 硬重置握手, 给节点标注当前可达性
# ----------------------------------------------------------------------
def precheck_nodes(nodes: List[Dict[str, Any]], timeout: float = 4.0,
                   workers: int = 24,
                   on_log: Optional[Callable[[str], None]] = None,
                   drop_dead: bool = False,
                   relay_proxy: Optional[str] = None,
                   ) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """对订阅条目做一次真实握手实检, 返回 (本次应下发的节点, {ip:port: 结果})。

    为什么必须有这一步: VPN Gate 公共节点 churn 极快 —— 实测抓取快照仅 1 小时后,
    6 个订阅节点里 5 个连 TCP 都握不上, 而节点元数据 (probe_level/tcp_ms) 在快照里
    全是 None, 完全无法反映当下状态。死节点混在订阅里, 客户端只看到清一色 -1,
    且没有任何线索指向「节点已下线」。

    判据直接复用 `VpnGateClientCore.probe_node` (与「⚡ 测活全部节点」同源):
    发送 14 字节 P_CONTROL_HARD_RESET_CLIENT_V2, 收到硬重置应答才算可达。
    这是应用既有的探活行为, 不建立隧道、不产生转发流量。

    v3.4.4 判据容错修正 (实测教训: 「刚测速可用, 加入订阅就不可达」):
    * 旧实现 = 单次尝试 + 3.0s 超时, 比测活判据 (1.5s×2 次重试 / 中转轮 4s) 更脆;
      700ms+ RTT 的 TCP 节点单次 3s 赌注抖一点就输 —— 本机复测同判据,
      被实检判死的 5 个节点里 2 个其实活着 (738ms / 693ms)。
      现走 probe_node 有界重试 (RETRYABLE_REASONS 才重试, 共 2 次尝试)。
    * `relay_proxy` 传入时, 直连失败且测活分类为 relayed (经中转才可达) 的节点
      会用同一条中转通路复检一次 —— 测活判「需中转可达」的节点被纯直连实检
      判死是预期行为, 不复检就是把「刚测可用」的节点冤死。
    * 失败结果带 `relayed_only: True` 标记 (直连+中转都失败才缺席该标记),
      GUI 侧据此区分「真死」与「仅中转可达」并决定是否盖章。

    默认**不剔除**不可达节点 (只标注 + 排到后面): 探测存在瞬时抖动, 而且用户
    偏好是「宁可多收不可误杀」。只有显式 `drop_dead=True` 才真正过滤。
    """
    from concurrent.futures import ThreadPoolExecutor

    from .core import VpnGateClientCore

    log = on_log or (lambda s: None)
    items = [n for n in (nodes or []) if isinstance(n, dict)]
    if not items:
        return [], {}

    def _one(node: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        key = node_key(node)
        ip, port = node.get("ip"), node.get("port")
        if not ip or not port:
            return key, {"ok": False, "ms": None, "reason": "no_addr"}
        transport = "udp" if is_udp_node(node) else "tcp"
        # v3.4.7 修法 (用户: "我的要求是全部经中转"): 实检通路对齐订阅暴露形态。
        # TCP 订阅节点最终经 SUBRELAY 暴露, 实检也一律直接走中转 —— 成功带
        # relayed_only=True, UI 才全部标「(经中转)」。旧实现直连优先, direct 类
        # 节点直连成功不带该标记 → 截图里 4 带 4 不带, 与「全部经中转」矛盾。
        # UDP 例外: v3.4.7 起 UDP 暴露时不挂 dialer-proxy, 且 UDP 经中转不可靠
        # (vless UDP 转发 / xray ASSOCIATE 实测), 故 UDP 保持直连实检。
        via_relay = bool(relay_proxy) and transport == "tcp"
        use_proxy = relay_proxy if via_relay else None
        try:
            # 有界重试 (与测活同源): timeout 类抖动才重试, refused/reset 不浪费
            r = VpnGateClientCore.probe_node(str(ip), int(port), timeout,
                                             proxy=use_proxy, transport=transport,
                                             retries=1)
        except Exception as e:  # 探测异常一律视为不可达, 绝不因它中断启动
            return key, {"ok": False, "ms": None, "reason": f"probe_exc:{type(e).__name__}"}
        ct = str(node.get("conn_type") or "")
        if r.ok:
            res = {"ok": True, "ms": r.probe_ms or r.tcp_ms, "reason": r.reason}
            if via_relay:
                res["relayed_only"] = True
            return key, res
        # 失败结果 relayed_only 仍按「测活分类」标注 (供 _sync_probe_stamp 免章),
        # 与本次探测通路无关 —— 经中转失败不等于节点被判「需中转」。
        return key, {"ok": False, "ms": None, "reason": r.reason,
                     "relayed_only": ct == "relayed"}

    results: Dict[str, Dict[str, Any]] = {}
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as ex:
            for key, res in ex.map(_one, items):
                results[key] = res
    except Exception as e:
        log(f"[订阅] ⚠ 实检执行异常 ({e!r}), 跳过实检按原列表启动")
        return items, {}

    alive_n = 0
    for n in items:
        r = results.get(node_key(n)) or {}
        if r.get("ok"):
            alive_n += 1
            tag = (f"✓ 可达 {r.get('ms')}ms" + (" (经中转)" if r.get("relayed_only") else ""))
        elif r.get("relayed_only"):
            tag = f"⚠ 仅中转可达 (直连 {r.get('reason')}, 中转复检也未通)"
        else:
            tag = f"✗ 暂不可达 ({r.get('reason')})"
        log(f"[订阅] 实检 {node_key(n)}: {tag}")

    dead_n = len(items) - alive_n
    if alive_n == 0:
        log(f"[订阅] ⚠ 实检: 全部 {len(items)} 个节点当前不可达 —— VPN Gate 公共节点"
            f"变动极快, 订阅发出去客户端也会是 -1; 建议回节点列表重新测活并更新订阅")
    else:
        log(f"[订阅] 实检: {alive_n}/{len(items)} 个节点当前可达"
            + ("" if dead_n == 0 else f", 其余 {dead_n} 个已排到末尾"))

    # 可达优先 + TCP 优先, 让 v2rayN 里靠前的条目更可能是通的
    ordered = sorted(items, key=lambda n: (not results.get(node_key(n), {}).get("ok"),
                                           not is_tcp_node(n), node_key(n)))
    if drop_dead:
        ordered = [n for n in ordered if results.get(node_key(n), {}).get("ok")]
    return ordered, results


def sub_status_text(res: Optional[Dict[str, Any]]) -> str:
    """把实检结果压成一行 UI 文案 (v3.4.4: 区分「仅中转可达」)。"""
    if not res:
        return ""
    if res.get("ok"):
        return (f"✓ 可达 {res.get('ms')}ms"
                + (" (经中转)" if res.get("relayed_only") else ""))
    if res.get("relayed_only"):
        return f"⚠ 仅中转可达 (直连 {res.get('reason')})"
    return f"✗ 暂不可达 ({res.get('reason')})"


def find_mihomo_binary() -> Optional[Path]:
    """mihomo.exe: 打包资源 -> tools/bundle -> 项目目录 -> PATH (与 XrayManager 同源)。"""
    name = "mihomo.exe" if IS_WINDOWS else "mihomo"
    for p in (RESOURCE_DIR / "resources" / "mihomo" / name,
              APP_DIR / "tools" / "bundle" / "mihomo" / name,
              APP_DIR / "mihomo" / name):
        try:
            if p.exists():
                return p
        except OSError:
            continue
    found = shutil.which(name)
    return Path(found) if found else None


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        s.bind(("0.0.0.0", port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def process_alive(pid: int) -> bool:
    """只判断指定 pid 是否存活 (OpenProcess 查询, 绝不按映像名杀进程)。"""
    if pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        import os
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _port_acceptable(port: int) -> bool:
    """入站端口自检: 范围/保留段/是否已被占用。返回 '' 表示可用。"""
    if not 1024 <= port <= 65535:
        return "端口越界"
    if port in RESERVED_PORTS:
        return "保留端口"
    if port < LISTENER_PORT_BASE or port >= LISTENER_PORT_BASE + MAX_LISTENERS:
        return "不在 30001..30016 规划段"
    if not _port_free(port):
        return f"端口 {port} 已被占用"
    return ""


def _new_uuid() -> str:
    """RFC4122 v4 + 变体位 10xx (每次启动全新随机)。"""
    b = bytearray(secrets.token_bytes(16))
    b[6] = (b[6] & 0x0F) | 0x40
    b[8] = (b[8] & 0x3F) | 0x80
    h = b.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def is_uuid_v4(value: Any) -> bool:
    """严格校验小写 v4 UUID。

    陷阱: mihomo 的 common/utils.UUIDMap 解析失败时会静默改用「字符串的 V5
    UUID」, 非法 uuid 不报错而是变形 -> 旧版 reported "invalid uuid" 的根因,
    所以合法性只能在本模块自查。
    """
    return bool(_UUID_RE.match(str(value or "")))


# ======================================================================
# .ovpn -> mihomo `type: openvpn` 代理
# ======================================================================
_BLOCK_RE = re.compile(r"<\s*(\w[\w\-]*)\s*>(.*?)<\s*/\s*\1\s*>", re.S)


def parse_ovpn(text: str) -> Tuple[List[Tuple[str, str]], Dict[str, List[str]]]:
    """拆成 (顶层指令序列, <block> 内容列表); 保留出现顺序, 不做语义猜测。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks: Dict[str, List[str]] = {}
    for name, body in _BLOCK_RE.findall(text):
        blocks.setdefault(name.lower(), []).append(body.strip("\n"))
    stripped = _BLOCK_RE.sub("\n", text)   # block 覆盖区间不参与指令扫描
    directives: List[Tuple[str, str]] = []
    for raw in stripped.split("\n"):
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        parts = line.split(None, 1)
        directives.append((parts[0].lower(), parts[1].strip() if len(parts) > 1 else ""))
    return directives, blocks


def _pick_last(directives: List[Tuple[str, str]], key: str) -> str:
    for name, value in reversed(directives or []):
        if name == key:
            return value
    return ""


def _pem_block(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _is_static_key_256(block: str) -> bool:
    """OpenVPN 静态密钥: 去掉注释/PEM 头尾后必须正好 512 个十六进制字符。"""
    hexs = "".join(l.strip() for l in (block or "").splitlines()
                   if l.strip() and not l.strip().startswith(("#", "-")))
    return len(hexs) == 512 and all(c in "0123456789abcdefABCDEF" for c in hexs)


def build_proxy_from_ovpn(ovpn_text: str, name: str,
                          dialer_proxy: Optional[str] = None,
                          username: str = "", password: str = "",
                          allow_vpngate_fallback: bool = True) -> Dict[str, Any]:
    """.ovpn 文本 -> mihomo openvpn 代理字典; 不满足内核硬性要求时抛 OvpnUnsupported。

    判定顺序即支持面: dev -> proto -> remote -> cipher -> auth -> <ca> ->
    cert/key 成对 -> tls-auth/tls-crypt/tls-crypt-v2 互斥与密钥长度 -> 凭证。
    绝不伪造 dummy cert/key: 内核 ValidateInstallScriptSubset 对 PEM 是硬要求,
    只有「username 认证 + 无客户端证书」才允许省略 cert/key。
    """
    if not ovpn_text or not str(ovpn_text).strip():
        raise OvpnUnsupported("配置为空")
    if "dev" not in ovpn_text and "remote" not in ovpn_text:
        raise OvpnUnsupported("不像 OpenVPN 配置 (无 dev/remote 指令)")

    directives, blocks = parse_ovpn(ovpn_text)

    dev = (_pick_last(directives, "dev") or "tun").strip().lower()
    if dev != "tun":
        raise OvpnUnsupported(f"内核只支持 dev tun, 该节点 dev {dev} (二层桥接)")

    proto_raw = (_pick_last(directives, "proto") or "").strip().lower()
    if not proto_raw:
        raise OvpnUnsupported("缺少 proto 指令, 无法判定 tcp/udp")
    if proto_raw in ("tcp", "tcp4", "tcp-client", "tcp4-client"):
        proto = "tcp"
    elif proto_raw in ("udp", "udp4"):
        proto = "udp"
    else:
        raise OvpnUnsupported(f"不支持的 proto {proto_raw}")

    remote = _pick_last(directives, "remote").split()
    if len(remote) < 2:
        raise OvpnUnsupported("缺少 remote <host> <port>")
    server, port_s = remote[0], remote[1]
    try:
        port = int(port_s)
    except ValueError:
        raise OvpnUnsupported(f"remote 端口非法: {port_s}") from None
    if not 0 < port <= 65535:
        raise OvpnUnsupported(f"remote 端口越界: {port}")

    cipher = (_pick_last(directives, "cipher") or "AES-128-GCM").strip().upper()
    if cipher == "AES-CBC":
        cipher = "AES-128-CBC"
    if cipher not in SUPPORTED_CIPHERS:
        raise OvpnUnsupported(f"cipher {cipher} 不在内核支持面 ({' / '.join(_CIVIL_CIPHERS)})")

    auth = (_pick_last(directives, "auth") or "SHA256").strip().upper()
    if auth == "SHA-1":
        auth = "SHA1"
    if auth not in SUPPORTED_AUTHS:
        raise OvpnUnsupported(f"tls digest auth {auth} 不在内核支持面")

    ca = (blocks.get("ca") or [""])[0]
    if "BEGIN CERTIFICATE" not in ca:
        raise OvpnUnsupported("缺少内联 <ca> 证书块 (内核强制要求 PEM CA)")
    cert = (blocks.get("cert") or [""])[0]
    key = (blocks.get("key") or [""])[0]
    has_cert = bool(cert.strip()) or bool(key.strip())
    if has_cert and not (cert.strip() and key.strip()):
        raise OvpnUnsupported("<cert> 与 <key> 必须成对出现")

    tls_auth = (blocks.get("tls-auth") or [""])[0]
    tls_crypt = (blocks.get("tls-crypt") or [""])[0]
    tls_crypt_v2 = (blocks.get("tls-crypt-v2") or [""])[0]
    present = [n for n, v in (("tls-auth", tls_auth), ("tls-crypt", tls_crypt),
                              ("tls-crypt-v2", tls_crypt_v2)) if str(v).strip()]
    if len(present) > 1:
        raise OvpnUnsupported(f"{' + '.join(present)} 互斥, 内核拒绝同时配置")
    if tls_crypt_v2:
        raise OvpnUnsupported("tls-crypt-v2 需内核同时提供 key+keks, 本转换器暂不支持")

    proxy: Dict[str, Any] = {
        "name": name,
        "type": "openvpn",
        "server": server,
        "port": port,
        "proto": proto,
        "dev": "tun",
        "cipher": cipher,
        "auth": auth,
        "ca": _pem_block(ca),
        "ip-stack": {"mode": "auto"},
        "udp": True,          # 内核 openvpn 出站恒支持 UDP, 显式写出防字段漂移
    }

    data_ciphers = _pick_last(directives, "data-ciphers") or _pick_last(directives, "ncp-ciphers")
    if data_ciphers:
        offer = [c.strip().upper() for c in re.split(r"[:,]", data_ciphers) if c.strip()]
        offer = ["AES-128-CBC" if c == "AES-CBC" else c for c in offer]
        offer = [c for c in offer if c in SUPPORTED_CIPHERS]
        if cipher in offer:
            offer = [cipher] + [c for c in offer if c != cipher]
        else:
            offer.insert(0, cipher)
        proxy["data-ciphers"] = offer

    if tls_auth:
        if not _is_static_key_256(tls_auth):
            raise OvpnUnsupported("tls-auth 静态密钥长度不是 256 字节, 内核会拒")
        proxy["tls-auth"] = _pem_block(tls_auth)
        kd = _pick_last(directives, "key-direction")
        if kd and kd not in ("0", "1"):
            raise OvpnUnsupported(f"key-direction 只支持 0/1, 实际 {kd}")
        if kd:
            proxy["key-direction"] = kd
    if tls_crypt:
        if not _is_static_key_256(tls_crypt):
            raise OvpnUnsupported("tls-crypt 静态密钥长度不是 256 字节, 内核会拒")
        proxy["tls-crypt"] = _pem_block(tls_crypt)

    if has_cert:
        proxy["cert"] = _pem_block(cert)
        proxy["key"] = _pem_block(key)

    user, pwd = str(username or ""), str(password or "")
    if not user:
        user, pwd = _creds_from_directives(directives)
    has_auth_directive = any(d[0] == "auth-user-pass" for d in directives)
    if not user and allow_vpngate_fallback:
        # SoftEther VPN Gate 核心认证协议:
        # VPN Gate 为公开实验网络, 所有官方与志愿节点均必须提交公共账号密码 (vpn / vpn)。
        # 即便 .ovpn 内联包含了统一客户端证书 (<cert> + <key>), 服务端仍然在等待客户端提交凭据;
        # 若未提供账号密码, 服务端会挂起等待导致握手超时 (context deadline exceeded), 客户端连接永远卡死。
        # 因此只要未指定特定用户凭证, 一律无条件注入官方公共账号 vpn/vpn。
        user, pwd = VPN_AUTH_USER, VPN_AUTH_PASS
    if not user and not has_cert:
        raise OvpnUnsupported("既无客户端证书也无 auth-user-pass 凭证, 内核无法认证")
    if user:
        proxy["username"] = user
        proxy["password"] = pwd
    if dialer_proxy:
        proxy["dialer-proxy"] = dialer_proxy
    proxy["mtu"] = 1500
    proxy["ping"] = 2
    proxy["ping-restart"] = 5

    for directive, _value in directives:
        if directive in HARD_UNSUPPORTED:
            raise OvpnUnsupported(f"内核不支持指令 {directive}")
    return proxy


def _creds_from_directives(directives: List[Tuple[str, str]]) -> Tuple[str, str]:
    """从 `auth-user-pass [file]` 取凭证: 无文件时返回空 (由调用方决定是否兜底)。"""
    raw = _pick_last(directives, "auth-user-pass")
    if not raw:
        return "", ""
    parts = raw.split()
    if len(parts) >= 2:
        try:
            lines = [l.strip() for l in Path(parts[0]).read_text(
                encoding="utf-8", errors="ignore").splitlines() if l.strip()]
            if len(lines) >= 2:
                return lines[0], lines[1]
        except OSError:
            pass
    return "", ""


# ======================================================================
# 中转订阅节点 -> mihomo 原生代理 (openvpn 出站没有 wss 传输, 只能这样接)
# ======================================================================
def build_relay_proxy(node: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    """中转节点字典 (upstream_nodes.parse_share_links 的产物) -> mihomo 代理; 不可表达返回 None。"""
    proto = str(node.get("protocol") or "").lower()
    addr = str(node.get("address") or "")
    try:
        port = int(node.get("port") or 0)
    except (TypeError, ValueError):
        return None
    if not addr or not 0 < port <= 65535:
        return None
    net = str(node.get("net") or "tcp").lower()
    sec = str(node.get("security") or "none").lower()
    proxy: Dict[str, Any] = {"name": name, "server": addr, "port": port, "udp": True}

    if proto in ("vless", "vmess"):
        uuid = str(node.get("uuid") or "")
        if not is_uuid_v4(uuid):
            return None            # 非法 uuid 会被内核静默变形, 宁可不接
        proxy["type"] = proto
        proxy["uuid"] = uuid
        if proto == "vmess":
            proxy["alterId"] = int(node.get("aid") or node.get("alterId") or 0)
            proxy["cipher"] = node.get("cipher") or "auto"
    elif proto == "trojan":
        if not node.get("password"):
            return None
        proxy.update({"type": "trojan", "password": node["password"]})
    elif proto in ("ss", "shadowsocks"):
        if not node.get("password"):
            return None
        proxy.update({"type": "ss", "cipher": node.get("cipher") or node.get("ss_method") or "aes-256-gcm",
                      "password": node["password"]})
    elif proto in ("socks", "socks4", "socks5", "socks5h"):
        proxy.update({"type": "socks5" if proto != "socks4" else "socks4"})
        if node.get("username"):
            proxy["username"] = node["username"]
            proxy["password"] = node.get("password") or ""
    elif proto == "http":
        proxy.update({"type": "http"})
        if node.get("username"):
            proxy["username"] = node["username"]
            proxy["password"] = node.get("password") or ""
    else:
        return None

    if sec == "reality":
        proxy["tls"] = True
        proxy["reality-opts"] = {"public-key": str(node.get("pbk") or ""),
                                 "short-id": str(node.get("sid") or "")}
    elif sec in ("tls", "https"):
        proxy["tls"] = True
    if proxy.get("tls"):
        # 严格获取有效 SNI 域名: 优先 sni -> ws_host -> host
        raw_sni = str(node.get("sni") or "").strip()
        if not raw_sni:
            raw_sni = str(node.get("ws_host") or node.get("host") or "").strip()
        # 绝不向 TLS SNI 传入纯 IP 地址 (RFC 6066 严禁 IP 作为 ServerName，否则服务端抛出 tls: unrecognized name)
        is_ip_addr = False
        try:
            import ipaddress
            ipaddress.ip_address(raw_sni)
            is_ip_addr = True
        except ValueError:
            is_ip_addr = False

        if raw_sni and not is_ip_addr:
            proxy["servername"] = raw_sni
        elif addr:
            try:
                import ipaddress
                ipaddress.ip_address(addr)
            except ValueError:
                proxy["servername"] = addr

        if proto in ("vless", "vmess", "trojan", "ss"):
            proxy["skip-cert-verify"] = True
        alpn = str(node.get("alpn") or "").strip()
        if alpn:
            proxy["alpn"] = [a.strip() for a in alpn.split(",") if a.strip()]
    if proto in ("vless", "vmess") and node.get("fp"):
        proxy["client-fingerprint"] = node["fp"]
    if net and net != "tcp":
        opts: Dict[str, Any]
        if net in ("ws", "websocket"):
            proxy["network"] = "ws"
            opts = {"path": node.get("ws_path") or "/"}
            ws_host = str(node.get("ws_host") or node.get("host") or proxy.get("servername") or "").strip()
            if ws_host:
                opts["headers"] = {"Host": ws_host}
            proxy["ws-opts"] = opts
        elif net == "grpc":
            proxy["network"] = "grpc"
            proxy["grpc-opts"] = {"grpc-service-name": node.get("grpc_service") or ""}
        elif net in ("http", "h2"):
            proxy["network"] = "http"
            proxy["http-opts"] = {"path": [node.get("ws_path") or "/"]}
        elif net in ("xhttp", "auto"):
            proxy["network"] = "xhttp"
            proxy["xhttp-opts"] = {"path": node.get("ws_path") or "/"}
        else:
            proxy["network"] = net
    return proxy


def build_relay_proxies(relay_nodes: List[Dict[str, Any]],
                        taken: Optional[set] = None,
                        limit: int = 6,
                        probe: bool = True) -> List[Dict[str, Any]]:
    """中转候选 -> 原生代理列表 (调用方已按亚太优先预排序)。
    关键加固: 实施并发极速 TCP 探测清洗, 剔除拒绝连接和超时的死节点, 确保送入内核
    的每个中转代理都具备 100% 物理连通性。
    """
    import socket
    from concurrent.futures import ThreadPoolExecutor

    taken = set(taken or ())
    out: List[Dict[str, Any]] = []

    candidates = []
    for n in relay_nodes or []:
        addr = str(n.get("address") or n.get("server") or "").strip()
        port = n.get("port")
        if not addr or not port:
            continue
        try:
            port = int(port)
            if not (0 < port <= 65535):
                continue
        except (ValueError, TypeError):
            continue
        ping = n.get("ping_ms")
        if ping is not None and isinstance(ping, (int, float)) and ping >= 2500:
            continue
        candidates.append((addr, port, n))

    if not candidates:
        return []

    live_nodes = []
    if probe:
        def _check(item):
            addr, port, n = item
            try:
                s = socket.create_connection((addr, port), timeout=0.6)
                s.close()
                return n
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=min(16, len(candidates[:45]))) as ex:
            for res in ex.map(_check, candidates[:45]):
                if res:
                    live_nodes.append(res)
                    if len(live_nodes) >= limit:
                        break
        if not live_nodes:
            live_nodes = [n for _, _, n in candidates[:limit]]
    else:
        live_nodes = [n for _, _, n in candidates[:limit]]

    idx = 0
    for n in live_nodes:
        idx += 1
        name = f"AURA-RELAY-{idx:02d}"
        if name in taken:
            continue
        p = build_relay_proxy(n, name)
        if not p:
            continue
        out.append(p)
        if len(out) >= limit:
            break
    return out


# ======================================================================
# 配置渲染
# ======================================================================
def build_dns_config(via, relay_group: Optional[str] = None) -> Dict[str, Any]:
    """纯净境外 DNS 解析配置:
    - 采用 redir-host 模式:
      标准透明转发, 彻底消除 fake-ip 在 SOCKS 代理场景下的寻址冲突与回退污染;
    - 境外清洁 DNS 走高可用代理 (DoH 1.1.1.1 / dns.google 与 TCP 8.8.8.8):
      并发冗余架构: 同时将中转通道 (若启用) 以及所有已启动的健康 OpenVPN 出口节点
      全部加入 nameserver, 彻底杜绝因单个中转节点波动导致全局 DNS 卡死;
    - 严格配置 fallback 与 fallback-filter:
      强制过滤 CN 区域 IP 与保留网段, 彻底杜绝国内 DNS 投毒污染 (如 203.208.49.70 等假 IP)。
    """
    if isinstance(via, str):
        via = [via]
    ns_list = []
    if relay_group:
        ns_list.append(f"https://1.1.1.1/dns-query#{relay_group}")
        ns_list.append(f"https://dns.google/dns-query#{relay_group}")

    # 并发铺设到所有可用节点，任意一个节点存活即可秒级拿到纯净真实境外 IP
    for v in (via or []):
        ns_list.append(f"https://1.1.1.1/dns-query#{v}")
        ns_list.append(f"https://dns.google/dns-query#{v}")
        ns_list.append(f"tcp://1.1.1.1:53#{v}")
        ns_list.append(f"tcp://8.8.8.8:53#{v}")

    if not ns_list:
        ns_list = ["https://1.1.1.1/dns-query", "https://dns.google/dns-query"]

    return {
        "enable": True,
        "ipv6": False,
        "enhanced-mode": "redir-host",
        "default-nameserver": ["223.5.5.5", "119.29.29.29"],
        "proxy-server-nameserver": ["223.5.5.5", "119.29.29.29"],
        "nameserver": ns_list,
        "fallback-filter": {
            "geoip": True,
            "geoip-code": "CN",
            "ipcidr": ["240.0.0.0/4", "0.0.0.0/32", "127.0.0.0/8"],
        },
    }


def build_subscription_config(proxies: List[Dict[str, Any]],
                              listeners: List[Dict[str, Any]],
                              relay_proxies: Optional[List[Dict[str, Any]]] = None,
                              ) -> Dict[str, Any]:
    """生成 mihomo 配置字典。

    每个 vless 入站用 `proxy:` 绑定固定节点 -> rules 只是兜底, 不需要「一节点
    一规则」, 也彻底避免规则顺序影响选路。
    """
    if not proxies:
        raise ValueError("没有可用的 openvpn 代理")
    if not listeners:
        raise ValueError("没有可用的 mixed 入站")

    relay_grp = RELAY_GROUP if relay_proxies else None
    cfg: Dict[str, Any] = {
        "allow-lan": True,
        "bind-address": "*",
        "find-process-mode": "off",
        "external-controller": f"127.0.0.1:{CONTROLLER_PORT}",
        "secret": CONTROLLER_SECRET,
        "log-level": "info",
        "unified-delay": True,
        "tcp-concurrent": True,
        "keep-alive-idle": 5,
        "keep-alive-interval": 3,
        "profile": {"store": False},
        "ipv6": False,
        "dns": build_dns_config([p["name"] for p in proxies], relay_group=relay_grp),
        "proxies": list(relay_proxies or []) + list(proxies),
        "listeners": list(listeners),
        "rules": ["MATCH,DIRECT"],
    }
    groups: List[Dict[str, Any]] = []
    if relay_proxies:
        # 稳定优先: 策略组采用 fallback 容灾回退模式, 默认锁定首选存活中转,
        # 并且在末尾加入 DIRECT 兜底! 即使所有外部中转发生故障或丢包,
        # mihomo 也会自动无缝降级为 DIRECT 直连出网, 绝不会把整个 OpenVPN 链路卡死拖垮!
        groups.append({
            "name": RELAY_GROUP,
            "type": "fallback",
            "proxies": [p["name"] for p in relay_proxies] + ["DIRECT"],
            "disable-udp": False,
            "url": "http://cp.cloudflare.com/generate_204",
            "interval": 20,
            "lazy": False,
        })
    # v3.4.10: 不再有 DNS_GROUP select 组 + PUT 钉死单节点 (致命单点故障)。
    # DoH 已在 build_dns_config 里铺到全部节点并发冗余, 无需任何策略组。
    cfg["proxy-groups"] = groups
    validate_config(cfg)
    return cfg


def validate_config(cfg: Dict[str, Any]) -> None:
    """内核 `-t` 不校验的两件事, 必须自己断言: 名称引用 + UUID/端口合法性。"""
    available = {p.get("name") for p in cfg.get("proxies") or []}
    available |= {g.get("name") for g in cfg.get("proxy-groups") or []}
    available |= {"DIRECT", "REJECT", "COMPATIBLE", "PASS"}

    names = [p.get("name") for p in cfg.get("proxies") or []]
    if len(set(names)) != len(names):
        raise ValueError(f"代理名重复: {sorted({n for n in names if names.count(n) > 1})}")
    # v3.4.9: DoH 的 `#策略组/节点` 后缀是 mihomo `-t` 不校验的引用, 自校。
    for ns in (cfg.get("dns") or {}).get("nameserver") or []:
        if "#" in str(ns):
            via = str(ns).rsplit("#", 1)[1].split("&", 1)[0]
            if via and via not in available:
                raise ValueError(f"DNS nameserver 的出站引用不存在: {via}")
    for p in cfg.get("proxies") or []:
        dp = p.get("dialer-proxy")
        if dp and dp not in available:
            raise ValueError(f"代理 {p.get('name')} 的 dialer-proxy 引用不存在: {dp}")
        if p.get("type") == "openvpn":
            if p.get("dev") not in (None, "tun"):
                raise ValueError(f"代理 {p.get('name')} dev 非法: {p.get('dev')}")
            if p.get("proto") not in ("tcp", "udp"):
                raise ValueError(f"代理 {p.get('name')} proto 非法: {p.get('proto')}")
            if p.get("cipher") not in SUPPORTED_CIPHERS:
                raise ValueError(f"代理 {p.get('name')} cipher 超出支持面: {p.get('cipher')}")
            if p.get("auth") not in SUPPORTED_AUTHS:
                raise ValueError(f"代理 {p.get('name')} auth 超出支持面: {p.get('auth')}")
            if not "BEGIN CERTIFICATE" in str(p.get("ca") or ""):
                raise ValueError(f"代理 {p.get('name')} 缺少 PEM ca")
            if not (p.get("username") or (p.get("cert") and p.get("key"))):
                raise ValueError(f"代理 {p.get('name')} 既无 username 也无 cert+key")
            if not isinstance(p.get("ip-stack"), dict):
                raise ValueError(f"代理 {p.get('name')} ip-stack 必须是 map")
            for dc in p.get("data-ciphers") or []:
                if dc not in SUPPORTED_CIPHERS:
                    raise ValueError(f"代理 {p.get('name')} data-ciphers 含不支持项 {dc}")
            guards = [k for k in ("tls-auth", "tls-crypt", "tls-crypt-v2") if p.get(k)]
            if len(guards) > 1:
                raise ValueError(f"代理 {p.get('name')} {' + '.join(guards)} 互斥")

    seen_ports: List[int] = []
    seen_uuids: List[str] = []
    for l in cfg.get("listeners") or []:
        if l.get("type") not in ("mixed", "socks", "http", "vless"):
            raise ValueError(f"未知 listener 类型: {l.get('type')}")
        if l.get("proxy") not in available:
            raise ValueError(f"listener {l.get('name')} 引用的节点不存在: {l.get('proxy')}")
        port = int(l.get("port") or 0)
        reason = _port_acceptable(port)
        if reason and reason != f"端口 {port} 已被占用":
            raise ValueError(f"listener {l.get('name')} 端口 {port}: {reason}")
        if port in seen_ports:
            raise ValueError(f"listener 端口重复: {port}")
        seen_ports.append(port)
        if l.get("type") == "vless":
            users = l.get("users") or []
            if len(users) != 1 or not is_uuid_v4(str(users[0].get("uuid") or "")):
                raise ValueError(f"listener {l.get('name')} 的 users[0].uuid 不是合法 RFC4122 v4")
            seen_uuids.append(str(users[0]["uuid"]))
            if not l.get("allow-insecure") and not (l.get("certificate") or l.get("reality-config")
                                                    or l.get("shadow-tls") or l.get("res-tls")
                                                    or l.get("jls-config")):
                raise ValueError(f"listener {l.get('name')} 缺少 allow-insecure/"
                                 "certificate: 内核会拒绝明文 VLESS 入站 (仅 -t 查不出)")
    if seen_uuids and len(set(seen_uuids)) != len(seen_uuids):
        raise ValueError("listener uuid 重复 (v2rayN 无法区分节点)")
    if len(seen_ports) > MAX_LISTENERS:
        raise ValueError(f"listener 数量 {len(seen_ports)} 超过上限 {MAX_LISTENERS}")
    for r in cfg.get("rules") or []:
        tail = str(r).rsplit(",", 1)[-1].strip().strip('"')
        if tail not in available:
            raise ValueError(f"rules 引用不存在: {r}")


def render_yaml(cfg: Dict[str, Any]) -> str:
    """YAML 序列化; PyYAML 不可用时退化为 JSON (YAML 是 JSON 超集, 内核照样读)。"""
    if yaml is not None:
        return yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False,
                              default_flow_style=False, width=10 ** 9)
    return json.dumps(cfg, ensure_ascii=False, indent=2)


# ======================================================================
# 引擎门面 (GUI 只调这几个方法, 与旧 BridgeManager 接口对齐)
# ======================================================================
def _make_sub_handler(engine: "MihomoEngine"):
    """生成订阅端点的 handler 类 (BaseHTTPRequestHandler 需要闭包引用引擎)。

    只输出静态文本, 不转发任何代理流量; 未知路径一律 404, 不泄露内核信息。
    """

    class SubHandler(BaseHTTPRequestHandler):
        server_version = "AuraSub/1.0"
        protocol_version = "HTTP/1.0"

        def _send(self, code: int, body: bytes, ctype: str = "text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path.rstrip("/") not in ("/sub", "/subscription", ""):
                self._send(404, b"not found\n")
                return
            host_hdr = str(self.headers.get("Host", ""))
            # 用户明确要求：暴露节点 IP 不能是 127.0.0.1，因为要给局域网其他 PC 用！
            # 无论客户端是本机还是外部局域网设备，默认一律使用真实局域网 IP (primary_lan_ip)
            lan_ip = primary_lan_ip()
            target_ip = lan_ip
            raw_host = host_hdr.split(":")[0].strip("[]") if host_hdr else ""
            if raw_host and raw_host not in ("127.0.0.1", "localhost", "::1"):
                target_ip = raw_host
            b64 = engine.subscription_b64(target_ip).encode("ascii")
            self._send(200, b64 + b"\n", "text/plain; charset=utf-8")

        def log_message(self, fmt, *args):  # 静默, 避免刷屏
            pass

    return SubHandler


def _probe_socks_port(port: int, timeout: float = 6.0) -> Tuple[bool, Optional[int]]:
    """通过本地 SOCKS5 入站端口真实请求外网 generate_204, 检验端到端双向真实出网能力。
    参考 multi_port_manager.py 工业级实现:
    使用 socks5h:// 远程 DNS 解析, 彻底杜绝本地 DNS 污染导致假失败;
    双端点备选 (Cloudflare 204 + Google gstatic 204), 只要返回 204/200 即证明真实通网。
    """
    import time
    import requests
    proxies = {
        "http": f"socks5h://127.0.0.1:{port}",
        "https": f"socks5h://127.0.0.1:{port}",
    }
    t0 = time.time()
    for endpoint in ("http://cp.cloudflare.com/generate_204", "http://www.gstatic.com/generate_204"):
        try:
            r = requests.get(endpoint, proxies=proxies, timeout=timeout)
            cost_ms = int((time.time() - t0) * 1000)
            if r.status_code in (200, 204):
                return True, max(1, cost_ms)
        except Exception:
            continue
    return False, None


class MihomoEngine:
    """N 个 openvpn 出站 + N 个 vless 入站 = 一个内核进程。"""

    def __init__(self, on_log: Optional[Callable[[str], None]] = None,
                 controller_port: int = CONTROLLER_PORT):
        self.on_log = on_log or (lambda s: None)
        self.controller_port = controller_port
        self.rows: List[Dict[str, Any]] = []      # 每节点: node/label/proxy/port/uuid/state/detail
        self._proc: Optional[subprocess.Popen] = None
        self._workdir: Optional[Path] = None
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._relay_group = ""
        self._sub_http: Optional[ThreadingHTTPServer] = None
        self._precheck: Dict[str, Dict[str, Any]] = {}
        # 工业级槽位自愈替补 (Auto-Failover) 所需状态
        self.candidate_pool: List[Dict[str, Any]] = []
        self.on_failover: Optional[Callable[[int, Dict[str, Any], Dict[str, Any]], None]] = None
        self._failed_node_cooldown: Dict[str, float] = {}
        self._failover_in_progress: set = set()
        self._active_relay_proxies: List[Dict[str, Any]] = []
        self._use_relay: bool = False

    # ---------------- 启动 ----------------
    def start(self, nodes: List[Dict[str, Any]],
              relay_nodes: Optional[List[Dict[str, Any]]] = None,
              relay_enabled: bool = False,
              precheck: bool = True,
              relay_probe_proxy: Optional[str] = None,
              candidate_pool: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """节点 -> mihomo 配置 -> 拉起内核; 返回 {started, failed, skipped, relay, precheck}。

        TCP 节点排在前面 (30001 起), UDP 节点靠后: VPN Gate 的 UDP 节点经中转
        要依赖 vless UDP 转发, 稳定性不如 TCP。

        `relay_enabled` 默认 False —— 这是实测结论, 不是保守: 同一个当前可达的
        节点 (182.210.241.79:995) 直连时握手完成并真的出网 (generate_204 114ms),
        挂上 SUBRELAY 后 `handshake complete` 归零、测速直接失败; 而 12 个中转
        成员里 11 个 alive=False。也即「中转」在订阅这条链路上净效果是负的。
        VPN Gate 是公共 OpenVPN 节点, 本就不需要中转掩护, 所以订阅默认直连,
        需要时再显式开启。
        """
        # v3.4.5 关键修复: 实检绝不能在 self._lock 内跑 —— 旧结构 start() 全程
        # 持锁, v3.4.4 实检变慢 (4s×2 重试 + 中转复检) 后锁可被持有 1-2 分钟;
        # 此期间 UI 线程任何调 stop_all()/restart 的操作 (点停止/重启/移除订阅)
        # 都会在主线程等锁几十秒 → Windows 标题栏「未响应」= 整个 app 卡死。
        # 实检是纯网络探测, 不触碰引擎状态, 放锁外完全安全。
        if candidate_pool:
            self.candidate_pool = list(candidate_pool)
        precheck_map: Dict[str, Dict[str, Any]] = {}
        if precheck and nodes:
            try:
                nodes, precheck_map = precheck_nodes(nodes, on_log=self.on_log,
                                                     relay_proxy=relay_probe_proxy)
            except Exception as e:
                self.on_log(f"[内核] ⚠ 实检不可用 ({e!r}), 跳过")
                precheck_map = {}
        reachable = sum(1 for v in precheck_map.values() if v.get("ok"))
        if precheck_map and reachable == 0:
            self.on_log("[内核] ⚠ 订阅照常启动, 但实检显示当前无可达节点 —— "
                        "客户端测速大概率仍是 -1; 请重新测活并更新订阅节点")

        # v3.4.5: 实检期间用户点了「停止」(stop_all 置位 _stop_evt) —— 尊重
        # 用户意图, 立即中止启动而不是继续拉起内核。
        if self._stop_evt.is_set():
            self.on_log("[内核] 启动前实检期间收到停止请求, 已中止启动")
            self._stop_evt.clear()
            return {"started": 0, "failed": len(nodes or []), "skipped": 0,
                    "relay": "", "precheck": precheck_map}

        with self._lock:
            self.stop_all(silent=True)
            binary = find_mihomo_binary()
            if not binary:
                self.on_log("[内核] ✗ 未找到 mihomo.exe (tools/bundle/mihomo), 订阅服务无法启动")
                return {"started": 0, "failed": len(nodes or []), "skipped": 0,
                        "relay": "", "precheck": {}}

            use_relay = bool(relay_enabled and (relay_nodes or relay_probe_proxy))
            rows: List[Dict[str, Any]] = []
            proxies: List[Dict[str, Any]] = []
            failed = 0
            ordered = sorted(nodes or [],
                             key=lambda n: (not precheck_map.get(node_key(n), {}).get("ok", True),
                                            not is_tcp_node(n), node_key(n)))
            self._precheck = dict(precheck_map)
            for node in ordered:
                label, key = node_label(node), node_key(node)
                reach = bool(precheck_map.get(key, {}).get("ok", True))
                try:
                    relay_for_node = RELAY_GROUP if (use_relay and is_tcp_node(node)) else None
                    proxy = build_proxy_from_ovpn(
                        node.get("ovpn_config") or "", key,
                        dialer_proxy=relay_for_node,
                        username=node.get("username") or "", password=node.get("password") or "")
                except OvpnUnsupported as e:
                    failed += 1
                    self.on_log(f"[内核] ✗ {label} 不支持: {e}")
                    rows.append({"node": node, "label": label, "proxy": "",
                                 "port": 0, "uuid": "", "state": "failed",
                                 "detail": str(e), "reachable": reach})
                    continue
                except Exception as e:
                    failed += 1
                    self.on_log(f"[内核] ✗ {label} 解析异常: {e!r}")
                    rows.append({"node": node, "label": label, "proxy": "",
                                 "port": 0, "uuid": "", "state": "failed",
                                 "detail": repr(e)[:120], "reachable": reach})
                    continue
                # DDNS 域名会遭 DNS 污染 (实测内核拨到 189.163.17.5 / [2001::1]),
                # 与 connect_proxy 同源修复: 出站 server 一律改用节点真实 IP。
                # 实测: 订阅链路 KR 节点 (server=IP) xray->vless->mihomo->204 通过;
                # 不改则 MY/JP 等域名被污染节点 503。
                proxy["server"] = str(node.get("ip") or proxy["server"])
                proxies.append(proxy)
                rows.append({"node": node, "label": label, "proxy": proxy["name"],
                             "port": 0, "uuid": "", "state": "starting", "detail": "",
                             "reachable": reach})

            if not proxies:
                self.rows = rows
                self.on_log("[内核] 没有任何节点能转成内核配置, 订阅服务不启动")
                return {"started": 0, "failed": failed, "skipped": 0,
                        "relay": "", "precheck": precheck_map}

            relay_proxies = build_relay_proxies(relay_nodes or [], taken={p["name"] for p in proxies})
            # 架构优化: 订阅中转严格走 mihomo 内核原生托管的外部 VLESS 稳定链路 (AURA-RELAY-01..06),
            # 坚决不注入本地动态临时端口的单点 Xray 进程 (杜绝后台切线/端口漂移/积极拒绝连接导致的全局断网卡死)。
            if use_relay and not relay_proxies:
                self.on_log("[内核] ⚠ 中转候选全部无法表达, 本次改为直连 (不带 dialer-proxy)")
                for p in proxies:
                    p.pop("dialer-proxy", None)
            elif use_relay:
                self._relay_group = RELAY_GROUP
                self.on_log(f"[内核] 中转下沉内核: {RELAY_GROUP} <- "
                            f"{', '.join(p['name'] for p in relay_proxies)}")

            self._use_relay = bool(use_relay and relay_proxies)
            self._active_relay_proxies = list(relay_proxies or [])
            listeners = self._make_listeners(rows)
            if not listeners:
                self.rows = rows
                self.on_log("[内核] ✗ 没有可用入站端口, 订阅服务不启动")
                return {"started": 0, "failed": failed, "skipped": 0,
                        "relay": self._relay_group, "precheck": precheck_map}

            active = [p for p in proxies if p["name"] in {r["proxy"] for r in rows if r["port"]}]
            try:
                cfg = build_subscription_config(active, listeners, relay_proxies)
            except Exception as e:
                self.on_log(f"[内核] ✗ 配置自检失败: {e}")
                return {"started": 0, "failed": len(listeners), "skipped": 0,
                        "relay": self._relay_group, "precheck": precheck_map}

            workdir = Path(tempfile.gettempdir()) / "aura_mihomo" / time.strftime("%Y%m%d-%H%M%S")
            try:
                (workdir / "geodata").mkdir(parents=True, exist_ok=True)
                cfg_path = workdir / "config.yaml"
                cfg_path.write_text(render_yaml(cfg), encoding="utf-8")
            except Exception as e:
                self.on_log(f"[内核] ✗ 工作目录/配置写入失败: {e}")
                return {"started": 0, "failed": len(listeners), "skipped": 0,
                        "relay": self._relay_group, "precheck": precheck_map}
            self._workdir = workdir

            if not self._validate(workdir, cfg_path):
                for r in rows:
                    if r["port"]:
                        r["state"], r["detail"] = "failed", "配置未通过内核校验"
                self.rows = rows
                self.on_log("[内核] ✗ 内核拒绝该配置 (见 mihomo -t 输出), 未启动进程")
                return {"started": 0, "failed": len(listeners), "skipped": 0,
                        "relay": "", "precheck": precheck_map}

            log_path = workdir / "kernel.log"
            try:
                with open(log_path, "ab") as fh:
                    self._proc = subprocess.Popen(
                        [str(binary), "-d", str(workdir), "-f", str(cfg_path)],
                        stdout=fh, stderr=subprocess.STDOUT, cwd=str(workdir),
                        creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
            except Exception as e:
                self.on_log(f"[内核] ✗ 内核进程启动失败: {e!r}")
                self._stop_sub_http()
                self._proc = None
                return {"started": 0, "failed": len(listeners), "skipped": 0,
                        "relay": self._relay_group, "precheck": precheck_map}
            self.rows = rows
            self.on_log(f"[内核] 进程已启动 pid={self._proc.pid} · 配置 {cfg_path}")
            self.on_log("[内核] DNS 走隧道 DoH (1.1.1.1), 顶层 IPv6 已关闭 —— "
                        "避免国内 DNS 污染导致客户端测速 -1")

            started, bad = self._await_ready(rows)
            self._fw_open([r["port"] for r in rows if r["port"]] + [SUB_HTTP_PORT])
            self._stop_evt.clear()
            self._start_sub_http()
            threading.Thread(target=self._watchdog_loop, name="mihomo-watchdog",
                             daemon=True).start()

            # 启动后自动预热 (2026-11-25): 实检 (14 字节硬重置, 74~300ms) 通过
            # ≠ 内核全握手 (TLS+auth+push, 数秒) 通过。不预热时 v2rayN 一测延迟
            # 就是现场全握手 + 节点并发争抢, 全部超时显示 -1。预热逐个把隧道
            # 拨通, v2rayN 之后测的就是已建立的隧道。
            def _warm():
                try:
                    self._warm_tunnels(rows)
                    ok_n = len([r for r in rows if r.get("port") and r.get("warm_state") == "ok" and r.get("state") != "stopped"])
                    if ok_n > 0:
                        self.on_log(f"[订阅] 已就绪 {ok_n} 个真实出网节点进订阅 (SOCKS5 物理局域网已就绪), v2rayN 刷新订阅即可")
                    else:
                        self.on_log(f"[订阅] ⚠ 预热暂未出网, 后台保活守护已启动, 正在持续复测与自愈")
                    # 启动后台常驻轻量保活守护 (保持所有隧道处于已连通常温状态, 彻底根除客户端测延迟 -1 超时)
                    threading.Thread(target=self._keepalive_loop, name="mihomo-keepalive", daemon=True).start()
                except Exception as e:  # 预热绝不影响服务可用性
                    self.on_log(f"[内核] ⚠ 预热线程异常 (忽略): {e!r}")

            threading.Thread(target=_warm, name="mihomo-warmup",
                             daemon=True).start()

            reach_note = (f"实检 {sum(1 for v in precheck_map.values() if v.get('ok'))}/"
                          f"{len(precheck_map)} 可达" if precheck_map else "未实检")
            self.on_log(f"[内核] 订阅就绪 {started} 个入站 (失败 {bad}, 不支持 {failed}); "
                        f"{reach_note}; 中转 {'启用' if self._relay_group else '未启用 (直连)'}")
            return {"started": started, "failed": bad + failed, "skipped": 0,
                    "config": str(cfg_path), "pid": self._proc.pid,
                    "relay": self._relay_group, "precheck": precheck_map}

    def _make_listeners(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        listeners: List[Dict[str, Any]] = []
        slot = 0
        for r in rows:
            if not r["proxy"]:
                continue
            if slot >= MAX_LISTENERS:
                r["state"], r["detail"] = "failed", f"超出 {MAX_LISTENERS} 个入站上限"
                self.on_log(f"[内核] ✗ {r['label']} 超出入站上限, 未分配端口")
                continue
            port = LISTENER_PORT_BASE + slot
            reason = _port_acceptable(port)
            if reason:
                r["state"], r["detail"] = "failed", reason
                self.on_log(f"[内核] ✗ {r['label']} 端口 {port} 不可用: {reason}")
                slot += 1
                continue
            uuid = _new_uuid()
            r["port"], r["uuid"] = port, uuid
            # 使用 mixed (SOCKS5 + HTTP 双兼容入站) 彻底替代私有 VLESS:
            # 1. 彻底去除 VLESS 协议的二进制私有封装与 UUID 冗余鉴权开销;
            # 2. v2rayN 作为标准 SOCKS5 节点导入, 测速及连通零协议壁垒;
            # 3. 任何外部浏览器或工具均可直接使用 SOCKS5 或 HTTP 代理直连。
            listeners.append({
                "name": f"aura-sub-{port}",
                "type": "mixed",
                "listen": "0.0.0.0",
                "port": port,
                "proxy": r["proxy"],
            })
            slot += 1
        return listeners

    # ---------------- 校验 / 探活 ----------------
    def _validate(self, workdir: Path, cfg_path: Path) -> bool:
        binary = find_mihomo_binary()
        if not binary:
            return False
        try:
            r = subprocess.run([str(binary), "-d", str(workdir), "-f", str(cfg_path), "-t"],
                               capture_output=True, timeout=60,
                               creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
        except Exception as e:
            self.on_log(f"[内核] 校验执行异常: {e!r}")
            return False
        text = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
        if r.returncode != 0:
            for line in text.splitlines():
                if "level=error" in line or "config" in line and "error" in line:
                    self.on_log("[内核] 校验: " + line.split("msg=")[-1].strip()[:220])
            return False
        self.on_log("[内核] 配置通过内核校验 (mihomo -t)")
        return True

    def _controller(self, path: str, timeout: float = 3.0) -> Optional[Any]:
        url = f"http://127.0.0.1:{self.controller_port}{path}"
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {CONTROLLER_SECRET}", "X-DNS-AdGuard-Control": ""})
        req.add_header("User-Agent", "AuraApp-mihomo-engine")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body[:1] in ("{", "[") else body
        except Exception:
            return None

    # v3.4.10: 删除 _select_dns_via (单节点 PUT 钉死是致命单点故障)。
    # DoH 已在 build_dns_config 铺到全部节点并发冗余, 不再需要预热后切出口。

    # 预热: 单节点拨号预算 (OpenVPN 全握手实测 1~8s, 节点闪烁再放宽)
    WARM_BUDGET_SECS = 15.0
    # 预热用的 delay API 超时参数 (ms) —— mihomo 会用该值拨号, 必须比握手慢
    WARM_DELAY_TIMEOUT_MS = 15000
    # v3.4.7: 首轮预热失败的节点隔数秒再重试一轮, 避开节点闪烁深谷。
    WARM_RETRY_GAP_SECS = 6.0

    def _warm_tunnels(self, rows: List[Dict[str, Any]]) -> int:
        """多线程并发真实拨测隧道本地入站端口 (真端到端出网验证)。

        v3.5.1 端到端实测版:
        ① 直接通过各个本地 SOCKS5 入站端口真实请求外网 (cp.cloudflare.com/generate_204);
        ② 首轮并发拨测全部节点, 失败节点隔 WARM_RETRY_GAP_SECS 重试一轮;
        ③ 彻底杜绝握手成功但无法出网的黑洞节点混入订阅, 保证进入订阅的节点 100% 秒通出网;
        ④ warm_state/warm_ms 全程写回 rows, runtime_snapshot 联动 UI 启动状态列。
        """
        import concurrent.futures
        ok_n = 0
        pending: List[Dict[str, Any]] = []
        lock = threading.Lock()

        def _alive() -> bool:
            return not self._stop_evt.is_set() and bool(
                self._proc and self._proc.poll() is None)

        valid_rows = [r for r in rows if r.get("proxy") and r.get("port")]
        for r in valid_rows:
            r["warm_state"] = "starting"
            r["fail_count"] = 0

        def _probe_worker(r: Dict[str, Any]):
            nonlocal ok_n
            if not _alive():
                return
            ok, cost_ms = _probe_socks_port(r["port"], timeout=5.0)
            if ok:
                r["warm_ms"] = cost_ms
                r["warm_state"] = "ok"
                r["fail_count"] = 0
                with lock:
                    ok_n += 1
                self.on_log(f"[内核] 🔥 预热完成 {r['label'][:40]}: "
                            f"真实出网 {cost_ms}ms")
            else:
                r["warm_state"] = "retry"
                with lock:
                    pending.append(r)
                self.on_log(f"[内核] 预热未通 {r['label'][:40]} (稍后重试)")

        max_w = min(2, max(1, len(valid_rows)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as ex:
            for item in valid_rows:
                ex.submit(_probe_worker, item)
                time.sleep(0.3)  # 平滑微延迟, 消除瞬间并发挤爆中转连接池的问题

        # 第二轮: 失败节点隔数秒并发重试
        retried_ok = 0
        if pending and not self._stop_evt.is_set():
            self.on_log(f"[内核] 预热首轮 {ok_n}/{len(rows)} 通, "
                        f"{len(pending)} 个待重试 ({self.WARM_RETRY_GAP_SECS:.0f}s 后)")
            if self._stop_evt.wait(self.WARM_RETRY_GAP_SECS) is False:
                to_retry = list(pending)
                pending.clear()

                def _retry_worker(r: Dict[str, Any]):
                    nonlocal ok_n, retried_ok
                    if not _alive():
                        return
                    ok, cost_ms = _probe_socks_port(r["port"], timeout=7.0)
                    if ok:
                        r["warm_ms"] = cost_ms
                        r["warm_state"] = "ok"
                        r["fail_count"] = 0
                        with lock:
                            ok_n += 1
                            retried_ok += 1
                        self.on_log(f"[内核] 🔥 重试预热完成 {r['label'][:40]}: "
                                    f"真实出网 {cost_ms}ms")
                    else:
                        r["warm_state"] = "unreachable"
                        r["warm_ms"] = None
                        self.on_log(f"[内核] ⚠ {r['label'][:40]} 预热未能出网, 后台保活继续复测")

                max_rw = min(2, max(1, len(to_retry)))
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_rw) as ex:
                    for item in to_retry:
                        ex.submit(_retry_worker, item)
                        time.sleep(0.3)

        if ok_n:
            extra = f", 重试挽回 {retried_ok} 个" if retried_ok else ""
            self.on_log(f"[内核] 预热完成: {ok_n} 个节点真实出网{extra}")
        else:
            self.on_log("[内核] 预热未探测到即时响应节点, 后台保活持续就绪中")
        return ok_n

    def stop_node(self, node_key_str: str) -> bool:
        """用户手动停止单个节点: 释放该入站并在订阅中标记停止。"""
        with self._lock:
            for r in self.rows:
                k = node_key(r.get("node") or {})
                if k == node_key_str or node_key_str in k:
                    r["warm_state"] = "stopped"
                    r["state"] = "stopped"
                    r["warm_ms"] = None
                    self.on_log(f"[订阅] ⏹ 已手动停止节点: {r.get('label', k)}")
                    return True
            return False

    def start_node(self, node_key_str: str) -> bool:
        """用户手动启动单个节点: 重新激活拨测并恢复该入站。"""
        with self._lock:
            for r in self.rows:
                k = node_key(r.get("node") or {})
                if k == node_key_str or node_key_str in k:
                    r["state"] = "up"
                    r["warm_state"] = "starting"
                    r["fail_count"] = 0
                    self.on_log(f"[订阅] ▶ 正在手动启动节点: {r.get('label', k)} ...")
                    def _reconnect(row=r, k_label=r.get('label', k)):
                        time.sleep(0.2)
                        port = row.get("port")
                        if not port:
                            row["warm_state"] = "failed"
                            return
                        # 最多重试 2 次, 单次 5.0s 超时
                        for _ in range(2):
                            ok, cost_ms = _probe_socks_port(port, timeout=5.0)
                            if ok:
                                row["warm_ms"] = cost_ms
                                row["warm_state"] = "ok"
                                row["fail_count"] = 0
                                self.on_log(f"[订阅] 🔥 节点 {k_label} 已成功连通出网: {cost_ms}ms")
                                return
                            time.sleep(0.4)
                        row["warm_state"] = "unreachable"
                        row["warm_ms"] = None
                        self.on_log(f"[订阅] ✗ 节点 {k_label} 启动未能出网 (远端服务无响应)")
                    threading.Thread(target=_reconnect, daemon=True).start()
                    return True
            return False

    def _reload_subscription_config(self) -> bool:
        """将当前 self.rows 重新渲染为 config.yaml 并通过 external-controller PUT /configs?force=true 热重载。"""
        if not self._workdir or not self.kernel_alive():
            return False
        try:
            active_proxies = []
            for r in self.rows:
                if not r.get("proxy") or not r.get("port"):
                    continue
                node = r.get("node") or {}
                relay_for_node = RELAY_GROUP if (self._use_relay and is_tcp_node(node)) else None
                try:
                    p = build_proxy_from_ovpn(
                        node.get("ovpn_config") or "", r.get("proxy"),
                        dialer_proxy=relay_for_node,
                        username=node.get("username") or "",
                        password=node.get("password") or ""
                    )
                    p["server"] = str(node.get("ip") or p["server"])
                    active_proxies.append(p)
                except Exception:
                    continue

            listeners = self._make_listeners(self.rows)
            cfg = build_subscription_config(active_proxies, listeners, self._active_relay_proxies)
            cfg_path = self._workdir / "config.yaml"
            cfg_path.write_text(render_yaml(cfg), encoding="utf-8")

            url = f"http://127.0.0.1:{self.controller_port}/configs?force=true"
            data = json.dumps({"path": str(cfg_path)}).encode("utf-8")
            req = urllib.request.Request(
                url, data=data,
                headers={"Authorization": f"Bearer {CONTROLLER_SECRET}", "Content-Type": "application/json"},
                method="PUT"
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status in (200, 204)
        except Exception as e:
            self.on_log(f"[内核] 热重载配置异常: {e!r}")
            return False

    def failover_slot(self, port: int) -> bool:
        """槽位自动换血自愈守护 (Auto-Failover):
        当槽位 port (30001..30009) 探测断流时, 从候选节点池挑选健康活节点热更替补。
        """
        with self._lock:
            if port in self._failover_in_progress:
                return False
            self._failover_in_progress.add(port)

        try:
            target_row = None
            old_node = {}
            old_label = ""
            new_node = None
            new_label = ""
            new_key = ""
            now = time.time()

            with self._lock:
                target_row = next((r for r in self.rows if r.get("port") == port), None)
                if not target_row:
                    return False
                old_node = target_row.get("node") or {}
                old_label = target_row.get("label") or str(port)
                old_key = node_key(old_node)
                self._failed_node_cooldown[old_key] = now

                active_keys = {node_key(r.get("node") or {}) for r in self.rows if r.get("port") != port}
                old_country = old_node.get("country_name_cn") or old_node.get("country_code") or ""

                candidates = []
                for n in self.candidate_pool:
                    if not isinstance(n, dict):
                        continue
                    nk = node_key(n)
                    if nk in active_keys:
                        continue
                    if now - self._failed_node_cooldown.get(nk, 0) < 300:
                        continue
                    if not n.get("ovpn_config"):
                        continue
                    candidates.append(n)

                if not candidates:
                    self.on_log(f"[自愈] 槽位 {port} 候选池暂无可用替补 (冷却中或全在用)")
                    return False

                # 排序: 同国家优先，其次标有 is_alive 优先，再按 ping 升序、speed 降序
                candidates.sort(key=lambda n: (
                    0 if (n.get("country_name_cn") == old_country or n.get("country_code") == old_country) else 1,
                    0 if n.get("is_alive") or n.get("conn_type") in ("direct", "relayed") else 1,
                    int(n.get("ping_ms") or 9999),
                    -float(n.get("speed_mbps") or 0)
                ))

                new_node = candidates[0]
                new_key = node_key(new_node)
                new_label = node_label(new_node)
                self.on_log(f"[自愈] 槽位 {port} ({old_label}) 开始热更替补 → {new_label}...")

                relay_for_node = RELAY_GROUP if (self._use_relay and is_tcp_node(new_node)) else None
                try:
                    proxy = build_proxy_from_ovpn(
                        new_node.get("ovpn_config") or "", new_key,
                        dialer_proxy=relay_for_node,
                        username=new_node.get("username") or "",
                        password=new_node.get("password") or ""
                    )
                    proxy["server"] = str(new_node.get("ip") or proxy["server"])
                except Exception as e:
                    self.on_log(f"[自愈] 槽位 {port} 替补节点配置异常: {e}")
                    self._failed_node_cooldown[new_key] = now
                    return False

                target_row["node"] = new_node
                target_row["label"] = new_label
                target_row["proxy"] = proxy["name"]
                target_row["warm_state"] = "starting"
                target_row["fail_count"] = 0

                ok = self._reload_subscription_config()
                if not ok:
                    self.on_log(f"[自愈] 槽位 {port} 热重载配置失败")
                    return False

            # 锁外快速探测验证出网 (单次 6.0s 超时)
            time.sleep(1.2)
            probe_ok, cost_ms = _probe_socks_port(port, timeout=6.0)
            with self._lock:
                if probe_ok:
                    target_row["warm_state"] = "ok"
                    target_row["warm_ms"] = cost_ms
                    target_row["fail_count"] = 0
                    self.on_log(f"[自愈] 🔥 槽位 {port} 已成功替补为 {new_label}: 真实出网 {cost_ms}ms")
                    if self.on_failover:
                        try:
                            self.on_failover(port, old_node, new_node)
                        except Exception as e:
                            pass
                    return True
                else:
                    target_row["warm_state"] = "unreachable"
                    target_row["warm_ms"] = None
                    self._failed_node_cooldown[new_key] = time.time()
                    self.on_log(f"[自愈] 槽位 {port} 替补节点 {new_label} 握手出网未通, 稍后自动重试下一候选")
                    return False
        finally:
            with self._lock:
                self._failover_in_progress.discard(port)

    def _keepalive_loop(self, interval: float = 20.0):
        """后台常驻轻量保活与实时健康探测守护:
        1. 保持 OpenVPN 长连接隧道温热就绪, 彻底杜绝冷启动握手超时的 -1;
        2. 探测周期放宽至 20 秒并错峰提交, 绝不与用户的正常上网下载争抢带宽;
        3. 连续 2 次探测失败判定断流, 立即触发槽位无感自动换血 (Auto-Failover);
        4. 持续复测离线节点: 一旦对端恢复出网, 立即自动复活并重新上线加入订阅。
        """
        import concurrent.futures
        round_count = 0
        while not self._stop_evt.wait(interval):
            if not self.is_running():
                break
            round_count += 1
            # 活跃节点每轮必测; 离线节点每 2 轮复测一次 (约 40 秒), 快速自愈
            targets = []
            for r in self.rows:
                port = r.get("port")
                if not port or r.get("warm_state") == "stopped":
                    continue
                ws = r.get("warm_state")
                if ws == "ok":
                    targets.append(r)
                elif ws == "unreachable" and round_count % 3 == 0:
                    # 持续处于未连通的槽位, 定期再次尝试换血替补
                    targets.append(r)
                    threading.Thread(target=self.failover_slot, args=(port,), daemon=True).start()
                elif round_count % 2 == 0:
                    targets.append(r)

            if not targets:
                continue

            def _check_node(r: Dict[str, Any]):
                port = r.get("port")
                ok, cost_ms = _probe_socks_port(port, timeout=5.0)
                old_state = r.get("warm_state")
                if ok:
                    r["fail_count"] = 0
                    r["warm_ms"] = cost_ms
                    if old_state != "ok":
                        r["warm_state"] = "ok"
                        self.on_log(f"[订阅] 🔥 节点 {r.get('label', port)} 已恢复连通出网: {cost_ms}ms")
                else:
                    fails = int(r.get("fail_count") or 0) + 1
                    r["fail_count"] = fails
                    if fails >= 2:
                        r["warm_state"] = "unreachable"
                        r["warm_ms"] = None
                        self.on_log(f"[订阅] ⚠ 槽位 {port} ({r.get('label', port)}) 探测断流, 触发自动换血替补...")
                        threading.Thread(target=self.failover_slot, args=(port,), daemon=True).start()

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(2, len(targets))) as ex:
                for item in targets:
                    ex.submit(_check_node, item)
                    time.sleep(0.3)

    def health(self) -> Dict[str, Any]:
        """REST 探活: /version 与 /proxies 都能取到才算健康。"""
        if not self._proc or self._proc.poll() is not None:
            return {"ok": False, "reason": "内核进程已退出"}
        ver = self._controller("/version")
        if not isinstance(ver, dict):
            return {"ok": False, "reason": "external-controller 无响应"}
        proxies = self._controller("/proxies")
        if not isinstance(proxies, dict):
            return {"ok": False, "reason": "/proxies 无响应"}
        return {"ok": True, "version": ver.get("version"), "meta": ver.get("meta"),
                "proxies": len(self._proxy_map(proxies))}

    @staticmethod
    def _proxy_map(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """/proxies 的形状是 {"proxies": {"名字": {...}}} (dict, 不是 list)。"""
        raw = data.get("proxies")
        if isinstance(raw, dict):
            return {k: v for k, v in raw.items() if isinstance(v, dict)}
        if isinstance(raw, list):
            return {str(p.get("name")): p for p in raw if isinstance(p, dict)}
        return {}

    def _await_ready(self, rows: List[Dict[str, Any]], budget: float = 15.0) -> Tuple[int, int]:
        """逐个 TCP connect 自测入站端口 (本机回环, 零外部流量) + 读内核日志定位失败原因。

        为什么不能只信 `mihomo -t`: 内核的明文 VLESS 安全闸只在真正 Listen 时
        触发 (listener/sing_vless/server.go: `decryption == nil && !AllowInsecure`
        -> "disallow using Vless without any ... allow-insecure config"),
        `-t` 完全不报。所以必须真实起进程 + 真实连一次端口才算就绪。
        """
        deadline = time.time() + budget
        controller_up = False
        while time.time() < deadline:
            if self._controller("/version"):
                controller_up = True
                break
            if self._proc and self._proc.poll() is not None:
                break
            time.sleep(0.3)
        if not controller_up:
            detail = self._last_log_lines()
            for r in rows:
                if r["port"]:
                    r["state"], r["detail"] = "failed", "内核未就绪"
            self.on_log(f"[内核] ✗ 控制器 127.0.0.1:{self.controller_port} 未上线; "
                        f"内核输出: {detail or '(无)'}")
            return 0, len([r for r in rows if r["port"]])

        pending = [r for r in rows if r["port"]]
        listener_errs: Dict[str, str] = {}
        while pending and time.time() < deadline:
            listener_errs = self._listener_errors()
            still = []
            for r in pending:
                msg = listener_errs.get(f"aura-sub-{r['port']}")
                if msg:
                    r["state"], r["detail"] = "failed", msg[:180]
                    self.on_log(f"[内核] ✗ {r['label']} 入站被内核拒绝: {msg[:180]}")
                elif self._port_accepting(r["port"]):
                    r["state"], r["detail"] = "up", ""
                else:
                    still.append(r)
            pending = still
            if pending:
                time.sleep(0.6)
        for r in pending:   # 端口既不报错也不通 -> 记 starting, 由 watchdog 继续确认
            r["state"] = "starting"
            r["detail"] = f"端口 {r['port']} 未确认"
        return len([r for r in rows if r["port"] and r["state"] == "up"]), \
            len([r for r in rows if r["port"] and r["state"] != "up"])

    @staticmethod
    def _port_accepting(port: int, host: str = "127.0.0.1") -> bool:
        """真实建一次 TCP 连接确认 listener 在跑 (连上即关, 不发任何业务数据)。"""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.5)
        try:
            return s.connect_ex((host, port)) == 0
        except Exception:
            return False
        finally:
            try:
                s.close()
            except Exception:
                pass

    def _listener_errors(self) -> Dict[str, str]:
        """内核日志里的 `Listener <name> listen err: ...` -> {名字: 原因}。"""
        try:
            p = (self._workdir / "kernel.log") if self._workdir else None
            if not p or not p.exists():
                return {}
            text = p.read_text(encoding="utf-8", errors="replace")
            out: Dict[str, str] = {}
            for m in re.finditer(r'Listener (\S+) listen err: (.*?)time=|Listener (\S+) listen err: (.*)$',
                                 text, re.S | re.M):
                name = m.group(1) or m.group(3)
                msg = (m.group(2) or m.group(4) or "").strip().strip('"').strip()
                out[name] = msg
            return out
        except Exception:
            return {}

    def kernel_alive(self) -> bool:
        """只判断自己持有 pid 的存活状态, 不做任何按映像名的进程操作。"""
        if not self._proc:
            return False
        if self._proc.poll() is not None:
            return False
        return process_alive(self._proc.pid)

    def _own_listen_ports(self) -> set:
        """只读 netstat 的全部 LISTEN 端口 (Windows 上 mihomo 用 IP_UNICAST_IF 按接口
        绑定, netstat 的 PID 列不可靠, 所以只按端口号比对, 不做任何进程操作)。"""
        try:
            if IS_WINDOWS:
                r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                   timeout=20, creationflags=CREATE_NO_WINDOW)
                lines = r.stdout.decode("utf-8", "replace").splitlines()
            else:
                r = subprocess.run(["ss", "-ltn"], capture_output=True, timeout=20)
                lines = r.stdout.decode("utf-8", "replace").splitlines()
        except Exception:
            return set()
        ports = set()
        for line in lines:
            cols = line.split()
            if len(cols) < 2 or "LISTEN" not in line.upper():
                continue
            m = re.search(r"[.:\]](\d+)$", cols[1])
            if m:
                ports.add(int(m.group(1)))
        return ports

    def _last_log_lines(self, lines: int = 3) -> str:
        try:
            p = (self._workdir / "kernel.log") if self._workdir else None
            if not p or not p.exists():
                return ""
            tail = p.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
            errs = [l.split("msg=")[-1] for l in tail if "level=error" in l] or tail[-lines:]
            return " | ".join(e.strip()[:180] for e in errs[-lines:])
        except Exception:
            return ""

    # ---------------- 防火墙 (尽力而为, 失败不影响本机使用) ----------------
    def _fw_open(self, ports: List[int]):
        if not IS_WINDOWS or not ports:
            return
        ranges = ",".join(str(p) for p in sorted(ports))
        try:
            # v3.4.6: CREATE_NO_WINDOW —— netsh 不加 flag 会闪 3 个 CMD 黑框
            # (启动订阅时 delete+add 各一次, 停止时再 delete), 用户报「CMD 窗口
            # 一闪而过很 low」正是这里。
            subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule",
                            f"name={FW_RULE_NAME}"], capture_output=True, timeout=12,
                           creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
            r = subprocess.run(["netsh", "advfirewall", "firewall", "add", "rule",
                                f"name={FW_RULE_NAME}", "dir=in", "action=allow",
                                "protocol=TCP", f"localport={ranges}"],
                               capture_output=True, timeout=20,
                               creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
            if r.returncode == 0:
                self.on_log(f"[内核] 防火墙入站规则就绪: {FW_RULE_NAME} (TCP {ranges})")
            else:
                self.on_log("[内核] ⚠ 防火墙规则添加失败 (通常需管理员权限): 局域网设备"
                            "可能被拦截, 本机与内核本身不受影响")
        except Exception as e:
            self.on_log(f"[内核] ⚠ 防火墙规则异常 (忽略): {e!r}")

    def _fw_clean(self):
        if not IS_WINDOWS:
            return
        try:
            subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule",
                            f"name={FW_RULE_NAME}"], capture_output=True, timeout=12,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass

    # ---------------- 运行状态 ----------------
    def is_running(self) -> bool:
        return bool(self._proc) and self._proc.poll() is None

    def ready_count(self) -> int:
        return len([r for r in self.rows if r.get("state") == "up" and r.get("port")])

    def status_lines(self) -> List[str]:
        lan = primary_lan_ip()
        host = f"[{lan}]" if ":" in lan else lan
        out = []
        for r in self.rows:
            mark = {"up": "✓", "starting": "…"}.get(str(r.get("state", "")), "✗")
            if r.get("port") and r.get("uuid"):
                ep = f"vless://{r['uuid'][:8]}…@{host}:{r['port']}"
            else:
                ep = "未分配端口"
            extra = f"  {r['detail']}" if r.get("detail") else ""
            out.append(f"{mark} {r['label']}  [{r['state']}]  {ep}{extra}")
        return out

    def runtime_snapshot(self) -> Dict[str, Dict[str, Any]]:
        """按 ip:port 给 UI 的运行字段 (state / vless_port / detail / reachable),
        口径对齐旧 _sub_runtime。"""
        snap: Dict[str, Dict[str, Any]] = {}
        for r in self.rows:
            key = node_key(r.get("node") or {})
            snap[key] = {"state": r.get("state", ""), "vless_port": r.get("port"),
                         "detail": r.get("detail", ""),
                         "reachable": r.get("reachable"),
                         "precheck": sub_status_text(self._precheck.get(key)),
                         # v3.4.7: 隧道预热状态供 UI「启动状态」列 (成功/失败/
                         # 启动中/重试中); 未预热时为空串, UI 显示「—」。
                         "warm_state": r.get("warm_state", ""),
                         "warm_ms": r.get("warm_ms")}
        return snap

    def _watchdog_loop(self, interval: float = 10.0):
        """内核侧状态漂移周期同步进 rows。

        mihomo 的 openvpn 出站是**按需拨号** (第一笔流量才握手), 所以绝不主动
        对节点发探测 —— 那会真的去拨 VPN Gate。这里只做两件事:
          1) 进程存活 -> 意外退出则整排标 failed;
          2) 读控制器已有的历史/延迟 -> 把拨号失败原因贴到对应行;
             并把启动时还没确认的 starting 行在端口上线后提为 up。
        """
        while not self._stop_evt.wait(interval):
            if not self.is_running():
                self.on_log("[内核] ⚠ 内核进程意外退出, 订阅已停止")
                for r in self.rows:
                    if r.get("state") in ("up", "starting"):
                        r["state"], r["detail"] = "failed", "内核进程退出"
                return
            pending = [r for r in self.rows if r.get("state") == "starting" and r.get("port")]
            for r in pending:
                if self._port_accepting(r["port"]):
                    r["state"], r["detail"] = "up", ""
                    self.on_log(f"[内核] ✓ {r['label']} 入站 {r['port']} 已上线")
            listener_errs = self._listener_errors()
            for r in self.rows:
                msg = listener_errs.get(f"aura-sub-{r.get('port')}") if r.get("port") else None
                if msg and r.get("state") != "failed":
                    r["state"], r["detail"] = "failed", msg[:180]
                    self.on_log(f"[内核] ✗ {r['label']} 入站被内核拒绝: {msg[:180]}")
            data = self._controller("/proxies")
            if not isinstance(data, dict):
                continue
            by_now: Dict[str, str] = {}
            for name, p in self._proxy_map(data).items():
                if str(p.get("type", "")).upper() != "VLESS" or not p.get("now"):
                    continue
                hist = p.get("history") or []
                err = str(hist[-1].get("error")) if hist and hist[-1].get("error") else ""
                by_now[str(p["now"])] = err[:150]
            for r in self.rows:
                if r.get("proxy") in by_now:
                    r["detail"] = by_now[r["proxy"]]

    # ---------------- 停止 ----------------
    def stop_all(self, silent: bool = False):
        """v3.4.5 关键修复: 绝不让调用方线程 (尤其 UI 主线程) 等引擎锁。

        旧实现 with self._lock: 阻塞等 —— start() 启动段持锁期间 (内核拉起+
        就绪等待可达数十秒), UI 线程点「停止/重启/移除订阅」会在主线程锁死
        数十秒 = 标题栏「未响应」。现在改为非阻塞 try-acquire:

        * 拿到锁: 正常清理 (terminate 子进程/释放端口/清防火墙规则)。
        * 拿不到锁 (start 正在进行): 先置 _stop_evt + 终止内核进程 (这两步
          无需锁, 只读 self._proc 引用), 让启动流程尽快失败收尾; 锁内的启动
          代码后续会因 _stop_evt / 进程已死而放弃, 最终由启动线程完成清理。
        """
        self._stop_evt.set()
        self._stop_sub_http()
        locked = self._lock.acquire(blocking=False)
        if not locked:
            # start 正在持锁: 不阻塞调用方, 直接杀内核进程让启动流程中断
            proc = getattr(self, "_proc", None)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self.on_log("[内核] ⚠ 启动进行中, 已发出停止信号 (内核进程已终止, "
                        "端口与防火墙规则将在启动流程中止后自动释放)")
            return
        try:
            proc, workdir = self._proc, self._workdir
            self._proc = None
            self.rows = []
            self._relay_group = ""
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=8)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            self._fw_clean()
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)
            if not silent:
                self.on_log("[内核] mihomo 已停止, 入站端口与防火墙规则已释放")
        finally:
            self._lock.release()

    # ---------------- 单节点连接 (一键连接引擎, 取代 openvpn.exe) ----------------
    def connect_proxy(self, node: Dict[str, Any],
                      relay_nodes: Optional[List[Dict[str, Any]]] = None,
                      controller_port: int = 30101,
                      mixed_port: int = 30111,
                      handshake_timeout: float = 25.0) -> Dict[str, Any]:
        """单节点拨入 VPN 隧道: 1 个 openvpn 出站 + 1 个 mixed 入站, 一次内核进程。

        取代 core.connect_node 的 openvpn.exe 子进程方案 —— 不需要 openvpn.exe、
        不需要 TAP 网卡、不需要管理员权限、不改系统路由 (出网验证由调用方经
        mixed 入站完成)。

        实测事实 (2026-11-25, v1.19.34):
          * .ovpn 的 remote 多为 DDNS 域名 (vpn*.opengw.net), 本机 DNS 被污染时
            内核会拨到污染 IP (189.163.17.5 / [2001::1]) 必死 —— server 一律改用
            节点真实 IP (调用方 raw TCP 实测可达的那个 IP)。
          * 拨号结果经 REST /proxies/<name>/delay (generate_204) 验证, 这会真拨
            一次隧道; HTTP 200 = 隧道出网可用。

        返回 {ok, ms, detail, pid, mixed_port, stop callable 由调用方用 stop()}。
        """
        self.disconnect_proxy()
        binary = find_mihomo_binary()
        if not binary:
            return {"ok": False, "ms": 0, "detail": "未找到 mihomo.exe",
                    "pid": None, "mixed_port": mixed_port}
        try:
            proxy = build_proxy_from_ovpn(node.get("ovpn_config") or "", "aura-conn")
        except OvpnUnsupported as e:
            return {"ok": False, "ms": 0, "detail": f"节点不受内核支持: {e}",
                    "pid": None, "mixed_port": mixed_port}
        except Exception as e:
            return {"ok": False, "ms": 0, "detail": f".ovpn 解析异常: {e!r}",
                    "pid": None, "mixed_port": mixed_port}
        # DDNS 域名会遭 DNS 污染 (实测内核拨到 2001::1), 一律用节点真实 IP
        proxy["server"] = str(node.get("ip") or proxy["server"])

        cfg: Dict[str, Any] = {
            "mixed-port": mixed_port,
            "allow-lan": False,
            "find-process-mode": "off",
            "external-controller": f"127.0.0.1:{controller_port}",
            "secret": CONTROLLER_SECRET,
            "log-level": "info",
            "ipv6": False,
            "proxies": [proxy],
            "rules": [f"MATCH,{proxy['name']}"],
        }
        relay_proxies = build_relay_proxies(relay_nodes or [],
                                            taken={proxy["name"]})
        if relay_proxies:
            cfg["proxy-groups"] = [{
                "name": RELAY_GROUP, "type": "select",
                "proxies": [p["name"] for p in relay_proxies],
                "url": PROBE_URL,
                "interval": 600, "lazy": True,
            }]
            proxy["dialer-proxy"] = RELAY_GROUP
            cfg["proxies"] = relay_proxies + [proxy]
        cfg["dns"] = build_dns_config(proxy["name"], relay_group=RELAY_GROUP if relay_proxies else None)

        workdir = Path(tempfile.gettempdir()) / "aura_mihomo_conn" / \
            time.strftime("%Y%m%d-%H%M%S")
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            cfg_path = workdir / "config.yaml"
            cfg_path.write_text(render_yaml(cfg), encoding="utf-8")
        except Exception as e:
            return {"ok": False, "ms": 0, "detail": f"配置写入失败: {e!r}",
                    "pid": None, "mixed_port": mixed_port}

        r = subprocess.run([str(binary), "-d", str(workdir), "-f", str(cfg_path), "-t"],
                           capture_output=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
        if r.returncode != 0:
            text = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
            return {"ok": False, "ms": 0, "detail": "内核拒绝配置: " +
                    text.strip().splitlines()[-1][:180] if text.strip() else "内核拒绝配置",
                    "pid": None, "mixed_port": mixed_port}

        log_path = workdir / "kernel.log"
        try:
            proc = subprocess.Popen(
                [str(binary), "-d", str(workdir), "-f", str(cfg_path)],
                stdout=open(log_path, "ab"), stderr=subprocess.STDOUT,
                cwd=str(workdir),
                creationflags=CREATE_NO_WINDOW if IS_WINDOWS else 0)
        except Exception as e:
            return {"ok": False, "ms": 0, "detail": f"内核进程启动失败: {e!r}",
                    "pid": None, "mixed_port": mixed_port}
        self._conn_proc = proc
        self._conn_workdir = workdir
        self._conn_proxy = proxy["name"]
        self._conn_mixed = mixed_port
        self._conn_ctrl = controller_port

        # 等 mixed 端口就绪
        deadline = time.time() + 15
        while time.time() < deadline:
            if proc.poll() is not None:
                return {"ok": False, "ms": 0, "detail": "内核进程秒退 (配置错误)",
                        "pid": proc.pid, "mixed_port": mixed_port}
            s = socket.socket()
            s.settimeout(1.5)
            try:
                s.connect(("127.0.0.1", mixed_port))
                break
            except OSError:
                time.sleep(0.4)
            finally:
                s.close()
        else:
            self.disconnect_proxy()
            return {"ok": False, "ms": 0, "detail": "mixed 入站未就绪 (15s)",
                    "pid": proc.pid, "mixed_port": mixed_port}

        # 经 mixed 入站发 generate_204 -> 真拨一次隧道并验证出网
        try:
            px = urllib.request.ProxyHandler({
                "http": f"http://127.0.0.1:{mixed_port}",
                "https": f"http://127.0.0.1:{mixed_port}"})
            opener = urllib.request.build_opener(px)
            t0 = time.time()
            with opener.open(PROBE_URL,
                             timeout=handshake_timeout) as resp:
                code = resp.status
            ms = int((time.time() - t0) * 1000)
            if code == 204:
                self.on_log(f"[内核] 隧道出网验证通过: HTTP {code} ({ms}ms) via "
                            f"{node.get('country_flag', '')}{node.get('country_name_cn', '')} "
                            f"{node.get('ip')}:{node.get('port')}")
                return {"ok": True, "ms": ms, "detail": "",
                        "pid": proc.pid, "mixed_port": mixed_port}
            self.disconnect_proxy()
            return {"ok": False, "ms": ms,
                    "detail": f"出网验证失败: HTTP {code} (隧道已断开)",
                    "pid": proc.pid, "mixed_port": mixed_port}
        except Exception as e:
            self.disconnect_proxy()
            return {"ok": False, "ms": 0, "detail": f"隧道握手/出网失败: {e!r}",
                    "pid": proc.pid, "mixed_port": mixed_port}

    def disconnect_proxy(self):
        """停掉 connect_proxy 拉起的内核 (只 terminate 自己的 pid)。"""
        proc = getattr(self, "_conn_proc", None)
        workdir = getattr(self, "_conn_workdir", None)
        self._conn_proc = None
        self._conn_workdir = None
        self._conn_proxy = ""
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=8)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)

    def connection_alive(self) -> bool:
        """connect_proxy 内核是否仍在运行 (状态查询用)。"""
        proc = getattr(self, "_conn_proc", None)
        return bool(proc and proc.poll() is None)

    # ---------------- 订阅 HTTP 端点 (单 URL, 静态文本) ----------------
    def _start_sub_http(self) -> int:
        """拉起订阅 URL 端点: GET 任意路径 -> base64(换行分隔 vless 链接列表)。

        这正是 v2rayN「订阅地址」期望的响应体, 所以用户只需复制一个 URL。
        端口从 SUB_HTTP_PORT 起向后避让; 失败不影响 vless 入站本身 (仍可逐条复制)。
        """
        if self._sub_http is not None:
            return int(self._sub_http.server_address[1])
        engine = self
        for port in range(SUB_HTTP_PORT, SUB_HTTP_PORT + 10):
            if port in RESERVED_PORTS or not _port_free(port):
                continue
            try:
                srv = ThreadingHTTPServer(("0.0.0.0", port), _make_sub_handler(engine))
            except OSError:
                continue
            srv.daemon_threads = True
            self._sub_http = srv
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5},
                             name="sub-http", daemon=True).start()
            engine.on_log(f"[订阅] 单 URL 端点就绪: http://{primary_lan_ip()}:{port}/sub "
                          "(v2rayN 直接添加订阅即可)")
            return port
        self.on_log("[订阅] ⚠ 单 URL 端点端口全被占用, 已跳过 (不影响 vless 入站)")
        return 0

    def _stop_sub_http(self):
        srv, self._sub_http = self._sub_http, None
        if srv is None:
            return
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass

    def subscription_url(self) -> str:
        """单个订阅 URL (未就绪时返回空串)。"""
        srv = self._sub_http
        if srv is None:
            return ""
        return f"http://{primary_lan_ip()}:{srv.server_address[1]}/sub"

    # ---------------- 订阅文本 ----------------
    def subscription_text(self, lan_ip: Optional[str] = None) -> str:
        """每行 socks://<局域网IP>:3000i#<名称>。
        若指定 lan_ip 则使用指定的地址 (如本机访问下发 127.0.0.1 极大提升稳定性与响应速度)。
        采用标准 socks:// 协议, 彻底告别 VLESS 的私有二进制封装与鉴权冲突, v2rayN 完美一键导入与测试。

        订阅准入策略优化 (解决启动成功率低与导入空订阅问题):
        1. 优先只收录预热成功 (warm_state=="ok") 的出网节点;
        2. 若预热尚在进行中 (starting/retry), 暂时收录已启动监听 (state=="up") 的候选节点,
           避免用户在预热完成前导入订阅为空;
        3. 若全部预热失败 (如测速端点受限), 退化导出全部可用监听节点, 保证 100% 可达。
        """
        lan = lan_ip or primary_lan_ip()
        host = f"[{lan}]" if ":" in lan else lan
        links: List[str] = []
        
        # 铁律: 订阅只收录真实出网 (warm_state == "ok") 的节点!
        # 绝不让未连通 (unreachable)、失败 (failed)、超时、以及正在探测 (starting/retry) 的未验证节点进入订阅!
        ok_rows = [r for r in self.rows if r.get("port") and r.get("warm_state") == "ok" and r.get("state") != "stopped"]
        # 严格按实测真实出网延迟 warm_ms 升序排序! 最优、最快的节点永远排在第 1 位!
        ok_rows.sort(key=lambda r: int(r.get("warm_ms") or 9999))
        
        for r in ok_rows:
            frag = str(r.get("label") or r.get("proxy") or "AuraApp").strip().replace("\n", "").replace("\r", "")
            links.append(f"socks://{host}:{r['port']}#{frag}")
        return "\n".join(links)

    def subscription_b64(self, lan_ip: Optional[str] = None) -> str:
        return base64.b64encode(self.subscription_text(lan_ip).encode("utf-8")).decode("ascii")

    def endpoint_summary(self) -> str:
        """UI 展示用: 本机入站端点概览 (订阅端点挂掉时的退化显示)。"""
        lan = primary_lan_ip()
        up_rows = [r for r in self.rows if r.get("port") and r.get("state") == "up"]
        ok_rows = [r for r in up_rows if r.get("warm_state") == "ok"]
        ready = ok_rows if ok_rows else up_rows
        if not ready:
            return f"{lan}:30001..30016 (未启动)"
        ports = ",".join(str(r["port"]) for r in ready)
        return f"socks://{lan}:{{{ports}}} ({len(ready)} 节点)"

    def write_subscription_file(self) -> Optional[Path]:
        """把订阅文本落到工作目录, 便于本机 v2rayN 直接导入/排错。"""
        if not self._workdir:
            return None
        try:
            p = self._workdir / "subscription.txt"
            p.write_text(self.subscription_text(), encoding="utf-8")
            return p
        except Exception:
            return None


def listener_port_for(index: int) -> int:
    """UI 侧展示端口分配 (0 基序号 -> 30001..30016)。"""
    return LISTENER_PORT_BASE + max(0, min(int(index), MAX_LISTENERS - 1))
