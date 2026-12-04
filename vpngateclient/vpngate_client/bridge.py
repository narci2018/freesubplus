"""
vpngate_client.bridge — 「暴露为订阅」桥接引擎 (真隧道 + 本地 SOCKS 入口 + 订阅服务)

架构 (v2rayN 无法解析 OpenVPN 协议节点, 本模块是唯一桥梁):
  1. 每个选中节点拉起一条真实 OpenVPN 隧道 (openvpn.exe 子进程):
       - dev tunbr<i>: 动态创建独立 wintun 网卡, 与主程序 TUN 模式互不干扰;
       - socks-proxy <AuraApp 中转>: 经本地 xray 中转连接节点 (复用连接引擎逻辑);
       - route-nopull + 高度量默认路由: 流量入隧道但不劫持系统默认路由;
       - 隧道 IP 从 PUSH_REPLY 日志解析 (ifconfig-noexec 不让 OS 配置, 零路由污染).
  2. 每条隧道配一个本地 SOCKS5 入口 (127.0.0.1:18190+i):
       - 出站 socket 绑定该隧道 IP (强主机模型下流量强制入该隧道);
       - v2rayN 连此入口 = 流量真实从对应 VPN 节点出去.
  3. 本地订阅 HTTP 服务 (127.0.0.1:18169/sub):
       - 返回 base64( 换行分隔的 socks://127.0.0.1:1819x#名称 列表 );
       - socks:// 新版标准 URI, v2rayN SocksFmt.ResolveSocksNew 标准解析路径.
"""
import base64
import re
import socket
import socks
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .logging_util import get_logger

logger = get_logger("bridge")

OPENVPN_BIN = r"C:\Program Files\OpenVPN\bin\openvpn.exe"
SUB_HOST, SUB_PORT = "0.0.0.0", 18169   # 0.0.0.0 = 局域网其他设备可拉取订阅
SOCKS_PORT_BASE = 18190          # socks 入口起始端口 (18190 + 序号)
FW_RULE_NAME = "AuraApp Bridge Subscription"
LOG = logger

READY_MARK = "Initialization Sequence Completed"
WINDOW_GROW_TIMEOUT = 45.0       # 单隧道建立等待上限 (秒)


def primary_lan_ip() -> str:
    """本机主局域网 IP (订阅链接要写给其他设备, 不能写 127.0.0.1)。

    UDP connect 不发包, 仅让 OS 按路由表选源地址, 零流量副作用。
    """
    for probe in ("8.8.8.8", "192.168.11.1", "192.168.1.1", "10.0.0.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect((probe, 53))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                return ip
        except Exception:
            pass
    try:  # 兜底: 枚举本机地址取私网段
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith(("192.168.", "10.", "172.")):
                return ip
    except Exception:
        pass
    return "127.0.0.1"   # 最终兜底: 至少本机可用


def _ensure_wintun_adapters(count: int = 8) -> bool:
    """预创建 tunbr0..count-1 wintun 网卡 (openvpn 直连模式只认 pool 'OpenVPN' 内同名网卡)。

    openvpn.exe 不经 interactive service 时不会自建 --dev-node 网卡 (实测
    "Adapter 'tunbr0' not found -> fatal"), 必须提前创建。工具用 OpenVPN 自带
    tapctl.exe (官方网卡管理 CLI, 幂等: 同名网卡已存在时创建失败仅告警)。
    """
    try:
        import ctypes
        import os
        tapctl = r"C:\Program Files\OpenVPN\bin\tapctl.exe"
        if not Path(tapctl).exists():
            LOG.error("找不到 tapctl.exe, 桥接网卡无法创建")
            return False
        # 实测 (tapctl 0.x): 该版本无 --windows-driver 选项 (会被当未知参数忽略,
        # 默认建 tap-windows6); --hwid 自定义串会 0xe0000203。用最小参数即可,
        # openvpn --dev-node 按名匹配, tap-windows6/wintun 均可绑定出站。
        for i in range(count):
            name = f"tunbr{i}"
            r = subprocess.run(
                [tapctl, "create", "--name", name],
                capture_output=True, timeout=25,
                creationflags=subprocess.CREATE_NO_WINDOW)
            out = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
            if r.returncode == 0:
                LOG.info("tapctl 创建 %s OK (tap-windows6)", name)
            else:
                # 同名已存在时报 DiInstallDevice 错, 校验段会兜底确认
                LOG.warning("tapctl %s rc=%d: %s", name, r.returncode, out[-100:])
        # 校验: openvpn --show-adapters 里能看到的才算数
        r = subprocess.run([r"C:\Program Files\OpenVPN\bin\openvpn.exe", "--show-adapters"],
                           capture_output=True, timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        listing = r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")
        found = [n for n in (f"tunbr{i}" for i in range(count)) if f"'{n}'" in listing]
        LOG.info("桥接网卡就绪: %s", found or "(无!)")
        return len(found) >= 1
    except Exception as e:
        LOG.error("网卡预创建失败: %s", e)
        return False


def _fw_add():
    """防火墙放行订阅+socks 入口入站 (LAN 拉取必须; 需管理员, 失败仅警告)"""
    try:
        subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule",
                        f"name={FW_RULE_NAME}"], capture_output=True, timeout=10)
        subprocess.run(["netsh", "advfirewall", "firewall", "add", "rule",
                        f"name={FW_RULE_NAME}", "dir=in", "action=allow",
                        "protocol=TCP", "localport=18169,18190-18197"],
                       capture_output=True, timeout=10)
        LOG.info("防火墙规则已就绪: %s (TCP 18169,18190-18197)", FW_RULE_NAME)
    except Exception as e:
        LOG.warning("防火墙规则添加失败 (LAN 拉取可能被拦): %s", e)


def _fw_remove():
    try:
        subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule",
                        f"name={FW_RULE_NAME}"], capture_output=True, timeout=10)
    except Exception:
        pass


def relay_nodes_snapshot() -> List[Dict[str, Any]]:
    return []   # 占位: 启动时被 start(relay_nodes=...) 覆盖


def purge_bridge_state(on_log=None):
    """桥接全局清场 (需管理员, 非管理员静默跳过路由部分):
    1. 只杀桥接自己的孤儿 openvpn (命令行含 aura_bridge 工作目录;
       绝不碰主连接的 openvpn —— 无差别 taskkill /IM 会误杀用户正在用的 VPN);
    2. 删 tunbr0..7 上残留的默认路由 (两条同度量默认路由并存 = ECMP 黑洞,
       实测: 旧会话 10.245.126.222 + 新会话 10.245.127.190 并存时 ~50% 流量
       流进死会话, 表现为 socks 出站 TimeoutError)。
    安全边界: 只操作 tunbrN 网卡自己的路由, 物理网卡路由 (metric 35) 永不触碰。
    """
    log = on_log or (lambda s: None)
    try:
        import re as _re
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='openvpn.exe'\" | "
             "Where-Object { $_.CommandLine -like '*aura_bridge*' } | "
             "ForEach-Object { Write-Output $_.ProcessId; Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW)
        killed = [l for l in (r.stdout or b"").decode("utf-8", "replace").split() if l.strip().isdigit()]
        if killed:
            log(f"[桥接] 清场: 已终止桥接孤儿 openvpn (pid {', '.join(killed)})")
    except Exception:
        pass
    for i in range(8):
        dev = f"tunbr{i}"
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"Get-NetRoute -DestinationPrefix '0.0.0.0/0' "
                 f"-InterfaceAlias {dev} -ErrorAction SilentlyContinue | "
                 f"Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue"],
                capture_output=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW)
            if r.returncode == 0:
                log(f"[桥接] 清场: {dev} 孤儿默认路由已清")
        except Exception:
            pass


def _flag_of(node: Dict[str, Any]) -> str:
    return node.get("country_flag") or "🌐"


def node_label(node: Dict[str, Any]) -> str:
    """订阅备注名: 🇯🇵 日本 | 1.2.3.4:443 (AuraApp桥)"""
    return f"{_flag_of(node)} {node.get('country_name_cn') or node.get('country_name') or ''} | {node.get('ip')}:{node.get('port')}".strip()


def is_udp_node(node: Dict[str, Any]) -> bool:
    """桥接模式只支持 TCP 节点: OpenVPN 经 SOCKS5 中转的 UDP 流量不可靠
    (UDP ASSOCIATE 对 OpenVPN 私有协议必超时, 实测 10054 复位 + TLS 握手
    失败, connect-retry-max 后 fatal 退出)。

    协议以 ovpn_config 的 `proto` 指令为准 (订阅源 protocol 字段常与配置
    不一致, 与 core._node_transport 同源), 无 proto 指令时回退字段值。
    """
    cfg = node.get("ovpn_config") or ""
    m = re.search(r"(?mi)^\s*proto\s+(\S+)", cfg)
    proto = m.group(1).lower() if m else str(node.get("protocol", "")).lower()
    return not proto.startswith("tcp")


# ======================================================================
# 本地 SOCKS5 入口 (出站绑定隧道 IP)
# ======================================================================
class SocksIngress:
    """最小 SOCKS5 服务: 每连接一线程, 出站绑定指定源 IP。

    支持 CONNECT (TCP); UDP ASSOCIATE 不实现 (v2rayN 远程解析走 TCP 链路)。
    复用 local_proxy 的握手语义与 _pipe_bidir 转发范式。
    """

    CHUNK = 65536

    def __init__(self, listen_port: int, bind_outbound_ip: Optional[str],
                 on_log: Optional[Callable[[str], None]] = None):
        self.listen_port = listen_port
        self.bind_outbound_ip = bind_outbound_ip   # None = 直连 (隧道未就绪时的降级)
        self.on_log = on_log or (lambda s: None)
        self._srv: Optional[socket.socket] = None
        self._running = threading.Event()
        self.serve_count = 0
        self.last_error = ""
        self.last_dial_error = ""

    def start(self) -> bool:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", self.listen_port))   # LAN 设备直连此 socks 入口
            srv.listen(64)
        except Exception as e:
            self.last_error = str(e)
            LOG.error("SOCKS 入口 %s 监听失败: %s", self.listen_port, e)
            return False
        self._srv = srv
        self._running.set()
        threading.Thread(target=self._accept_loop, daemon=True,
                         name=f"socks-in-{self.listen_port}").start()
        return True

    def stop(self):
        self._running.clear()
        if self._srv:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None

    @property
    def running(self) -> bool:
        return self._running.is_set()

    def _accept_loop(self):
        while self._running.is_set():
            try:
                client, _ = self._srv.accept()
            except OSError:
                break
            self.serve_count += 1
            threading.Thread(target=self._handle, args=(client,),
                             daemon=True).start()

    # ---------------- SOCKS5 核心 ----------------
    def _handle(self, client: socket.socket):
        remote: Optional[socket.socket] = None
        try:
            client.settimeout(20)
            # 1. 方法协商 (no-auth): VER NMETHODS METHODS —— NMETHODS 可变长,
            #    只读 2 字节会把 METHODS 字节漏进下一帧 (实测 0x07 错位 bug)
            head = self._rx(client, 2)
            if head[0] != 5:
                raise OSError("非 SOCKS5")
            nmethods = head[1]
            if nmethods:
                self._rx(client, nmethods)
            client.sendall(b"\x05\x00")
            # 2. 请求: VER CMD RSV ATYP ADDR PORT
            req = self._rx(client, 4)
            cmd, atyp = req[1], req[3]
            if cmd != 1:  # 仅 CONNECT
                client.sendall(b"\x05\x07\x00\x01" + b"\x00" * 6)
                return
            if atyp == 1:
                host = socket.inet_ntoa(self._rx(client, 4))
            elif atyp == 3:
                ln = self._rx(client, 1)[0]
                # SOCKS5 域名是原始字节 (已是 ASCII/IDNA 形式); 用 idna 解码会炸
                # (Python 3.11 idna codec 不支持 errors 参数), 直接 latin-1 还原
                host = self._rx(client, ln).decode("latin-1")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._rx(client, 16))
            else:
                raise OSError(f"ATYP {atyp}")
            port = struct.unpack("!H", self._rx(client, 2))[0]
            client.settimeout(None)

            remote = self._dial(host, port)
            client.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
            self._pipe_bidir(client, remote)
        except Exception as e:
            self.last_dial_error = repr(e)
            self.on_log(f"[socks:{self.listen_port}] 会话失败: {e!r} "
                        f"(bind={self.bind_outbound_ip})")
            try:
                client.sendall(b"\x05\x01\x00\x01" + b"\x00" * 6)
            except Exception:
                pass
        finally:
            for s in (client, remote):
                if s:
                    try:
                        s.close()
                    except Exception:
                        pass

    def _rx(self, s: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            c = s.recv(n - len(buf))
            if not c:
                raise ConnectionError("socks 客户端提前断开")
            buf += c
        return buf

    def _dial(self, host: str, port: int) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(12)
        if self.bind_outbound_ip:
            try:
                s.bind((self.bind_outbound_ip, 0))
            except Exception as e:
                # 隧道 IP 消失 (隧道正在重建/死亡): 降级不绑定, 让失败可见
                self.on_log(f"[socks:{self.listen_port}] bind {self.bind_outbound_ip} "
                            f"失败 ({e!r}), 降级默认路由")
        # 域名解析: 绑定模式下经隧道远端解析 (防本地 DNS 污染)
        if self.bind_outbound_ip and not _is_ip(host):
            resolved = _resolve_via_tunnel_dns(host, self.bind_outbound_ip)
            if resolved != host:
                host = resolved
            else:
                self.on_log(f"[socks:{self.listen_port}] 隧道 DNS 未解析 {host}, "
                            f"回退系统解析")
        s.connect((host, port))
        s.settimeout(None)
        return s

    @staticmethod
    def _pipe_bidir(a: socket.socket, b: socket.socket):
        def _relay(src, dst):
            try:
                while True:
                    data = src.recv(SocksIngress.CHUNK)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except Exception:
                    pass

        t1 = threading.Thread(target=_relay, args=(a, b), daemon=True)
        t2 = threading.Thread(target=_relay, args=(b, a), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()


def _is_ip(host: str) -> bool:
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def _resolve_via_tunnel_dns(host: str, bind_ip: str, timeout: float = 2.5) -> str:
    """绑定隧道 IP 向 8.8.8.8 发 DNS A 查询 (防本地 DNS 污染; 复用 local_proxy 语义)"""
    try:
        q = b"".join(bytes([len(p)]) + p.encode("latin-1", "replace")
                     for p in host.split(".")) + b"\x00"
        pkt = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + q + struct.pack("!HH", 1, 1)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.bind((bind_ip, 0))
            s.sendto(pkt, ("8.8.8.8", 53))
            resp, _ = s.recvfrom(2048)
            if len(resp) > 12:
                # 直接取末 4 字节前最后一个 A 记录的简化解法: 跳过 header+question
                offset = 12 + len(q) + 4
                ancount = struct.unpack("!H", resp[6:8])[0]
                for _ in range(ancount):
                    if offset + 12 > len(resp):
                        break
                    if resp[offset] & 0xC0:
                        offset += 2
                    else:
                        while offset < len(resp) and resp[offset] != 0:
                            offset += 1 + resp[offset]
                        offset += 1
                    rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", resp[offset:offset + 10])
                    offset += 10
                    if rtype == 1 and rdlen == 4:
                        return socket.inet_ntoa(resp[offset:offset + 4])
                    offset += rdlen
        finally:
            s.close()
    except Exception:
        pass
    return host  # 兜底: 交回系统解析


# ======================================================================
# 桥接专用中转 (独立 xray 实例, 静态选线, 与测活/正式链路完全隔离)
# ======================================================================
class BridgeRelay:
    """桥接专用中转管理器。

    为何不用 core.relay (正式中转): 它的 sweep 线程会持续换最优节点重启
    xray (实测 ~6s/次), 每次重启杀掉全部在途 TCP —— 桥接隧道 TLS 握手
    几秒内完不成, 必被 RST 打断 (E2E 实测 10054)。
    本类: 一次性选线 (延迟最低节点) + 启动后永不主动重启, 稳定压倒一切。
    """

    def __init__(self, on_log=None):
        self.on_log = on_log or (lambda s: None)
        self._mgr = None            # XrayManager (懒创建)
        self._node = None
        self._exclude = set()       # 已被证明认证失败的出口 (address, port)
        self._tcp_dead = set()      # 本会话 TCP 探测失败的候选 (免重复磨)
        self._lock = threading.RLock()   # 可重入: rotate() 持锁调 ensure()

    def reset_exclude(self):
        with self._lock:
            self._exclude.clear()

    def rotate(self, relay_nodes: List[Dict[str, Any]]) -> Optional[str]:
        """当前出口被节点拒绝 (AUTH_FAILED) 时换下一个候选出口。"""
        try:
            with self._lock:
                if self._node:
                    self._exclude.add((self._node.get("address"),
                                       int(self._node.get("port", 0))))
                    self.on_log(f"[桥接中转] 出口 {self._node.get('name', '')} "
                                f"加入排除表, 轮换下一候选")
                if self._mgr:
                    try:
                        self._mgr.stop()
                    except Exception as e:
                        self.on_log(f"[桥接中转] 旧 xray 停止异常 (忽略): {e!r}")
                    self._mgr = None
                return self.ensure(relay_nodes)
        except Exception as e:
            import traceback
            self.on_log(f"[桥接中转] rotate 异常: {e!r}\n"
                        + traceback.format_exc())
            return None

    def ensure(self, relay_nodes: List[Dict[str, Any]]) -> Optional[str]:
        """确保专用中转就绪, 返回 'socks5://127.0.0.1:port' 或 None (直连降级)。

        选线三重过滤 (缓存 ping 数据可能数小时旧, 不能直接信):
          1. TCP 活性: 直连 vless 服务器 address:port (2.5s 超时), 拒连/超时跳过;
          2. xray 就绪: _wait_port_open;
          3. 金丝雀: 经本地 socks 出口 TLS 到 8.8.8.8:443 —— 唯一可信的端到端证据。
        任一环失败换下一个候选 (最多 10 个)。
        """
        with self._lock:
            if self._mgr and self._mgr.is_running() and self._mgr.local_socks():
                return f"socks5://127.0.0.1:{self._mgr.socks_port}"
            if not relay_nodes:
                return None
            import ssl as _ssl
            from .upstream_nodes import XrayManager

            ordered = sorted(relay_nodes, key=lambda n: int(n.get("ping_ms", 9999)))
            tried = 0
            for node in ordered:
                if tried >= 10:
                    break
                addr, port = node.get("address"), int(node.get("port", 0))
                if (addr, port) in self._exclude or (addr, port) in self._tcp_dead:
                    continue   # 出口被拒 / TCP 已死过: 均跳过, 免得磨时间
                # 1. TCP 活性预过滤 (缓存数据不可信; 1.2s 快速否决)
                t0 = time.time()
                try:
                    sk = socket.create_connection((addr, port), timeout=1.2)
                    sk.close()
                except Exception:
                    self._tcp_dead.add((addr, port))
                    continue
                tried += 1
                self.on_log(f"[桥接中转] 候选 {node.get('name', '')} "
                            f"(TCP {time.time()-t0:.1f}s 活) -> 启动专用 xray")
                try:
                    if self._mgr is None:
                        self._mgr = XrayManager(tag="bridge")
                    if not self._mgr.start(node, base_port=28150):
                        self.on_log("[桥接中转] xray 未就绪, 换下一候选")
                        continue
                    # 3. 金丝雀: 端到端 TLS (节点 TCP 活 ≠ 出口可用)
                    s = socks.socksocket()
                    s.set_proxy(socks.SOCKS5, "127.0.0.1", self._mgr.socks_port)
                    s.settimeout(8)
                    s.connect(("8.8.8.8", 443))
                    tls = _ssl._create_unverified_context().wrap_socket(s, server_hostname=None)
                    tls.close()
                    self._node = node
                    self.on_log(f"[桥接中转] 就绪 socks 127.0.0.1:{self._mgr.socks_port} "
                                f"(金丝雀 TLS OK, 静态选线不参与测活轮换)")
                    return f"socks5://127.0.0.1:{self._mgr.socks_port}"
                except Exception as e:
                    self.on_log(f"[桥接中转] {node.get('name', '')} 金丝雀失败: {e}, 换下一候选")
                    try:
                        self._mgr.stop()
                    except Exception:
                        pass
            self.on_log("[桥接中转] 10 个候选全部失败, 隧道将以直连模式尝试")
            return None

    def socks(self) -> Optional[str]:
        with self._lock:
            if self._mgr and self._mgr.is_running():
                return f"socks5://127.0.0.1:{self._mgr.socks_port}"
        return None

    def stop(self):
        with self._lock:
            if self._mgr:
                try:
                    self._mgr.stop()
                except Exception:
                    pass
                self._mgr = None


# ======================================================================
# OpenVPN 隧道 (每节点一条)
# ======================================================================
class BridgeTunnel:
    """单节点 OpenVPN 桥接隧道 + 关联的本地 SOCKS 入口。"""

    def __init__(self, node: Dict[str, Any], relay_socks: Optional[str],
                 socks_port: int, dev_name: str, work_dir: Path,
                 on_log: Optional[Callable[[str], None]] = None):
        self.node = node
        self.relay_socks = relay_socks          # "socks5://127.0.0.1:port" 或 None(直连)
        self.socks_port = socks_port
        self.dev_name = dev_name
        self.work_dir = work_dir
        self.on_log = on_log or (lambda s: None)
        self.state = "idle"                     # idle/starting/up/failed/stopped
        self.tunnel_ip: Optional[str] = None
        self.detail = ""
        self.ingress = SocksIngress(socks_port, None, on_log)   # IP 就绪后再绑定
        self._proc: Optional[subprocess.Popen] = None
        self._mgr = None                        # BridgeManager 回调 (AUTH_FAILED 轮换)
        self._gen = 0                           # 生命周期代数 (重建后旧 _wait_ready 退出)
        self._auth_retries = 0                  # AUTH_FAILED 已轮换重建次数
        self._log_path = work_dir / "tunnel.log"
        self._cfg_path = work_dir / "bridge.ovpn"
        self._auth_path = work_dir / "auth.txt"

    # ---------------- 配置生成 ----------------
    def _build_config(self):
        node = self.node
        lines: List[str] = []
        for raw in (node.get("ovpn_config") or "").splitlines():
            st = raw.strip().lower()
            if st.startswith(("dev ", "dev-node", "route ", "redirect-gateway", "dhcp-option",
                              "block-outside-dns", "http-proxy", "socks-proxy", "auth-user-pass",
                              "remote ", "script-security", "up ", "down ", "verb ",
                              "ifconfig-noexec", "route-noexec", "route-nopull")):
                continue
            lines.append(raw)
        if self.relay_socks:
            m = re.match(r"socks5://([^:/]+):(\d+)", self.relay_socks)
            if m:
                lines += [f"socks-proxy {m.group(1)} {m.group(2)}", "socks-proxy-retry"]
        lines += [
            f"remote {node['ip']} {int(node['port'])}",
            "dev tun",
            "DEVNODE_PLACEHOLDER",
            'auth-user-pass "AUTH_PLACEHOLDER"',
            # 路由设计 (与 core.generate_ovpn_config 系统代理模式同源):
            #   忽略服务端全局接管, 在隧道网卡上挂一条高度量 (500) 默认路由。
            #   效果: 系统普通流量仍走物理网卡 (默认度量更低), 但 socket 显式
            #   bind 隧道 IP 后, Windows 强主机模型强制其经隧道出站。
            #   注意: 不能用 ifconfig-noexec —— socks 入口 bind(隧道IP) 的前提
            #   是该 IP 真实挂在网卡上, 否则 bind 直接失败。
            'pull-filter ignore "redirect-gateway"',
            'pull-filter ignore "block-outside-dns"',
            'pull-filter ignore "dhcp-option"',
            "route 0.0.0.0 0.0.0.0 vpn_gateway 500",
            "auth-nocache",
            "nobind",
            "connect-retry-max 4",
            "connect-retry 2",
            "verb 4",
        ]
        self._cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._auth_path.write_text("vpn\nvpn\n", encoding="utf-8")

    def _finalize_config(self):
        text = self._cfg_path.read_text(encoding="utf-8")
        text = text.replace("DEVNODE_PLACEHOLDER", f"dev-node {self.dev_name}")
        text = text.replace("AUTH_PLACEHOLDER", self._auth_path.as_posix())
        self._cfg_path.write_text(text, encoding="utf-8")

    # ---------------- 生命周期 ----------------
    def start(self) -> bool:
        from .core import VpnGateClientCore
        if not VpnGateClientCore.is_admin():
            self.state = "failed"
            self.detail = "需要管理员权限 (创建 wintun 网卡)"
            return False
        self._build_config()
        self._finalize_config()
        self._clean_stale_routes()      # 先清孤儿路由再拉隧道
        self.state = "starting"
        self.on_log(f"[桥接] 拉起隧道 {_flag_of(self.node)} {self.node['ip']}:{self.node['port']} "
                    f"-> socks 127.0.0.1:{self.socks_port}")
        try:
            self._proc = subprocess.Popen(
                [OPENVPN_BIN, "--config", str(self._cfg_path),
                 "--log", str(self._log_path)],
                cwd=str(self.work_dir),
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            self.state = "failed"
            self.detail = f"openvpn 启动失败: {e}"
            return False
        self._gen += 1
        threading.Thread(target=self._wait_ready, args=(self._gen,),
                         daemon=True).start()
        return True

    def _wait_ready(self, gen: int):
        t0 = time.time()
        while time.time() - t0 < WINDOW_GROW_TIMEOUT:
            if gen != self._gen:      # 隧道已被重建/停止: 本线程过期, 立即退出
                return
            if self._proc.poll() is not None:
                self.state = "failed"
                self.detail = f"openvpn 提前退出 (exit={self._proc.returncode})"
                self.on_log(f"[桥接] ✗ {self.node['ip']} {self.detail}")
                return
            try:
                text = self._log_path.read_text(encoding="utf-8", errors="replace")
            except Exception:
                text = ""
            if READY_MARK in text:
                ip = self._parse_tunnel_ip(text)
                if ip:
                    self.tunnel_ip = ip
                    self.ingress.bind_outbound_ip = ip
                    if self.ingress.start():
                        self.state = "up"
                        self.on_log(f"[桥接] ✓ {node_label(self.node)} 隧道 UP "
                                    f"(IP {ip}), socks 127.0.0.1:{self.socks_port}")
                    else:
                        self.state = "failed"
                        self.detail = f"socks 入口 {self.socks_port} 启动失败: {self.ingress.last_error}"
                    return
            if "AUTH_FAILED" in text:
                # 实测根因 (多轮对照): .207 等 VPN Gate 热门节点对源 IP 有概率性
                # 会话限制/满载拒绝 —— 同一出口 1 分钟前能过、下一分钟被拒。
                # 策略: 冷却 + 换出口重建 (最多 4 轮), 让会话表项老化。
                self._auth_retries += 1
                if self._auth_retries > 4:
                    self.state = "failed"
                    self.detail = f"AUTH_FAILED x{self._auth_retries - 1} 轮换后仍被拒, 放弃"
                    self.on_log(f"[桥接] ✗ {self.node['ip']} {self.detail}")
                    return
                self.state = "auth_failed"
                self.detail = (f"AUTH_FAILED (第 {self._auth_retries} 次, "
                               f"冷却 20s 后换出口重建)")
                self.on_log(f"[桥接] ✗ {self.node['ip']} AUTH_FAILED — "
                            f"冷却 20s 后第 {self._auth_retries} 次换出口重建")
                time.sleep(20)
                if gen == self._gen and self._mgr:
                    self._mgr.handle_auth_failure(self)
                return
            time.sleep(0.6)
        self.state = "failed"
        self.detail = f"{WINDOW_GROW_TIMEOUT:.0f}s 内未就绪 (日志尾: {self._last_log_line()})"
        self.on_log(f"[桥接] ✗ {self.node['ip']} {self.detail}")

    def _parse_tunnel_ip(self, text: str) -> Optional[str]:
        """从日志解析隧道 IP: 优先 PUSH_REPLY 里的 ifconfig 行 (verb>=3 可见)。"""
        m = re.search(r"PUSH_REPLY[^']*", text)
        scope = m.group(0) if m else text
        m2 = re.search(r"(?<![\d.])ifconfig\s+([\d.]+)\s+[\d.]+", scope)
        if m2:
            return m2.group(1)
        m3 = re.search(r"(?<![\d.])ifconfig\s+([\d.]+)\s+[\d.]+", text)
        return m3.group(1) if m3 else None

    def _parse_tunnel_gw(self, text: str) -> Optional[str]:
        """PUSH_REPLY 的 route-gateway (隧道对端网关, stop 时删默认路由用)。"""
        m = re.search(r"route-gateway\s+([\d.]+)", text)
        return m.group(1) if m else None

    def _clean_stale_routes(self):
        """删本网卡上残留的默认路由 (强杀 openvpn 会留下孤儿路由, 两条同度量
        默认路由并存时选路不确定, 选中死会话那条 = 全部流量黑洞)。"""
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"Get-NetRoute -DestinationPrefix '0.0.0.0/0' "
                 f"-InterfaceAlias {self.dev_name} -ErrorAction SilentlyContinue | "
                 f"Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue"],
                capture_output=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception as e:
            LOG.warning("清理孤儿默认路由失败 (继续): %s", e)

    def _last_log_line(self) -> str:
        try:
            ls = [l for l in self._log_path.read_text(encoding="utf-8",
                                                      errors="replace").splitlines() if l.strip()]
            return ls[-1][:120] if ls else "(无日志)"
        except Exception:
            return "(无日志)"

    def stop(self):
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.kill()
            except Exception:
                pass
            try:
                # 等进程彻底死透再返回: TAP 句柄释放有延迟, 若紧接着在重建中
                # 拉起新实例, 新 openvpn 会打开一个 media down 的网卡, 卡在
                # "Route: Waiting for TUN/TAP interface to come up" 直到 fatal
                self._proc.wait(timeout=8)
            except Exception:
                pass
            # openvpn 被强杀不会摘自己的路由: 立即删本网卡的默认路由
            try:
                text = self._log_path.read_text(encoding="utf-8", errors="replace")
                gw = self._parse_tunnel_gw(text)
                if gw and self.tunnel_ip:
                    subprocess.run(
                        ["route", "delete", "0.0.0.0", "mask", "0.0.0.0", gw],
                        capture_output=True, timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception:
                pass
            self._clean_stale_routes()
        self.ingress.stop()
        self.state = "stopped"

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None


# ======================================================================
# 订阅 HTTP 服务
# ======================================================================
class SubscriptionServer:
    """127.0.0.1:18169/sub -> base64(socks://... 列表); v2rayN 标准订阅解析路径"""

    def __init__(self, on_log: Optional[Callable[[str], None]] = None):
        self.on_log = on_log or (lambda s: None)
        self._srv: Optional[socket.socket] = None
        self._running = threading.Event()
        self._tunnels: List[BridgeTunnel] = []
        self.hits = 0

    def set_tunnels(self, tunnels: List["BridgeTunnel"]):
        self._tunnels = [t for t in tunnels if t.state == "up"]

    def start(self) -> bool:
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((SUB_HOST, SUB_PORT))
            srv.listen(32)
        except Exception as e:
            LOG.error("订阅服务监听失败: %s", e)
            return False
        self._srv = srv
        self._running.set()
        threading.Thread(target=self._loop, daemon=True, name="sub-http").start()
        self.on_log(f"[订阅] HTTP 服务就绪: http://{SUB_HOST}:{SUB_PORT}/sub")
        return True

    @property
    def running(self) -> bool:
        return self._running.is_set()

    def stop(self):
        self._running.clear()
        if self._srv:
            try:
                self._srv.close()
            except Exception:
                pass

    def _loop(self):
        while self._running.is_set():
            try:
                conn, _ = self._srv.accept()
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket):
        try:
            conn.settimeout(10)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                part = conn.recv(2048)
                if not part:
                    return
                buf += part
            line = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace")
            parts = line.split()
            path = parts[1] if len(parts) >= 2 else "/"
            if path.startswith("/sub"):
                body = self._render()
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                             b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                             b"Connection: close\r\n\r\n" + body.encode("utf-8"))
                self.hits += 1
                self.on_log(f"[订阅] 已响应订阅拉取 (第 {self.hits} 次, "
                            f"{len(self._tunnels)} 节点)")
            else:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
        except Exception as e:
            LOG.debug("订阅服务会话异常: %s", e)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _render(self) -> str:
        lan = primary_lan_ip()   # 链接给局域网其他设备用, 不能写 127.0.0.1
        links = []
        for t in self._tunnels:
            remark = node_label(t.node)
            links.append(f"socks://{lan}:{t.socks_port}#{remark}")
        payload = "\n".join(links).encode("utf-8")
        return base64.b64encode(payload).decode("ascii")


# ======================================================================
# 桥接管理器 (GUI 直接操作的门面)
# ======================================================================
class BridgeManager:
    """管理 N 条隧道 + N 个 socks 入口 + 1 个订阅服务。"""

    def __init__(self, on_log: Optional[Callable[[str], None]] = None):
        self.on_log = on_log or (lambda s: None)
        self.tunnels: List[BridgeTunnel] = []
        self.sub_server = SubscriptionServer(self.on_log)
        self._relay = BridgeRelay(self.on_log)   # 桥接专用中转 (静态选线)
        self._relay_nodes = relay_nodes_snapshot()   # 最近一次启动的中转候选
        self._rebuilding = False
        self._work_root = Path(tempfile.gettempdir()) / "aura_bridge"
        self._lock = threading.Lock()
        self._next_index = 0

    def is_running(self) -> bool:
        return any(t.state in ("starting", "up") and t.alive for t in self.tunnels)

    def ready_tunnels(self) -> List[BridgeTunnel]:
        return [t for t in self.tunnels if t.state == "up"]

    def start(self, nodes: List[Dict[str, Any]],
              relay_socks: Optional[str] = None,
              relay_nodes: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """启动桥接: 为每个节点拉隧道; 返回 {started, failed}。

        relay_socks: 显式中转 (兼容旧调用); relay_nodes: 中转订阅节点列表,
        二者都提供时优先 relay_nodes (专用实例, 不受测活轮换影响)。
        """
        with self._lock:
            self.stop_all(silent=True)
            self._work_root.mkdir(parents=True, exist_ok=True)
            # 全局清场: 孤儿 openvpn + 孤儿默认路由 (ECMP 黑洞预防)
            purge_bridge_state(self.on_log)
            # 网卡预创建 (幂等): openvpn 直连模式不会自建 dev-node 网卡
            if not _ensure_wintun_adapters(8):
                self.on_log("[桥接] ⚠ wintun 网卡预创建失败, 隧道可能起不来")
            # 专用中转: relay_nodes 给了就用专用实例 (静态选线, 稳定管道)
            if relay_nodes:
                relay_socks = self._relay.ensure(relay_nodes)
                self._relay_nodes = list(relay_nodes)
                self.on_log(f"[桥接] 使用专用中转: {relay_socks or '无(直连降级)'}")
            ok, fail, skipped = 0, 0, 0
            self.tunnels = []
            for node in nodes:
                if is_udp_node(node):
                    skipped += 1
                    self.on_log(f"[桥接] 跳过 UDP 节点 {node.get('ip')}:{node.get('port')} "
                                f"(SOCKS 中转只支持 TCP 隧道, UDP 必然握手失败)")
                    continue
                idx = len(self.tunnels) % 8       # 端口/网卡名按有效隧道数分配
                dev = f"tunbr{idx}"
                port = SOCKS_PORT_BASE + idx
                wd = self._work_root / f"t{port}"
                wd.mkdir(parents=True, exist_ok=True)
                tun = BridgeTunnel(node, relay_socks, port, dev, wd, self.on_log)
                tun._mgr = self
                self.tunnels.append(tun)
                if tun.start():
                    ok += 1
                else:
                    fail += 1
            # 订阅服务 (幂等) + 防火墙放行 (LAN 拉取)
            if not self.sub_server.running:
                if self.sub_server.start():
                    _fw_add()
            # 后台线程周期刷新订阅内容 (隧道 up 一个收录一个)
            threading.Thread(target=self._refresh_loop, daemon=True,
                             name="bridge-refresh").start()
            skip_txt = f", 跳过 {skipped} 个 UDP 节点" if skipped else ""
            self.on_log(f"[桥接] 已下发 {ok} 条隧道{skip_txt} (启动中: 失败 {fail}), "
                        f"订阅地址 http://{SUB_HOST}:{SUB_PORT}/sub "
                        f"(隧道就绪一个收录一个)")
            return {"started": ok, "failed": fail, "skipped": skipped}

    def handle_auth_failure(self, tun: "BridgeTunnel"):
        """AUTH_FAILED 处理: 轮换中转出口 -> 重建全部隧道。

        二分实验结论: 同配置同节点, HK 出口 AUTH_FAILED / SG 出口 COMPLETED,
        属节点侧对特定出口 IP 的概率性拒绝。
        出口是全局资源 (rotate 会停掉旧 xray), 其余 in-flight 隧道也挂在旧
        出口上, 必须一并重建; 全部候选耗尽则放弃 AUTH 的发起节点。
        """
        with self._lock:
            if self._rebuilding:
                return
            self._rebuilding = True

        def _task():
            try:
                self.on_log(f"[桥接] AUTH_FAILED 处理: 轮换出口并重建 "
                            f"{len(self.tunnels)} 条隧道...")
                try:
                    tun.stop()
                except Exception:
                    pass
                new_relay = self._relay.rotate(self._relay_nodes or [])
                if not new_relay:
                    tun.state = "failed"
                    tun.detail = "AUTH_FAILED 且无可用中转出口"
                    self.on_log(f"[桥接] ✗ {tun.node.get('ip')} 放弃 (出口轮换耗尽)")
                    return
                with self._lock:
                    # 两阶段重建: 先全部停并等进程死透 (TAP 句柄释放), 再统一
                    # 拉起 —— 逐条 stop→start 会让新旧实例争抢同一 TAP 网卡,
                    # 新实例打开后 media down, openvpn 卡 "Route: Waiting for
                    # TUN/TAP interface to come up" 直到 connect-retry-max 退出。
                    for t in self.tunnels:
                        try:
                            t.stop()
                        except Exception:
                            pass
                    time.sleep(1.5)
                    for t in self.tunnels:
                        t.relay_socks = new_relay
                        t._build_config()
                        t._finalize_config()
                        t.state = "starting"
                        t.tunnel_ip = None
                        t.detail = ""
                        t.start()
                    self.on_log(f"[桥接] ↻ 已用新出口重启全部隧道 "
                                f"({len(self.tunnels)} 条)")
            except Exception as e:
                import traceback
                self.on_log(f"[桥接] AUTH_FAILED 重建线程异常: {e!r}\n"
                            + traceback.format_exc())
            finally:
                self._rebuilding = False

        threading.Thread(target=_task, daemon=True, name="bridge-authfix").start()

    def _refresh_loop(self):
        """隧道建立异步完成, 周期把新就绪隧道同步进订阅; 顺带看门狗。

        收敛后不退出: AUTH_FAILED 轮换重建、看门狗重启都会让状态再次变化,
        循环必须常驻才能把新 up 隧道收录进订阅 (否则重建成功但订阅为空)。
        """
        last_sig = None
        stable = 0
        while True:
            time.sleep(2.0)
            with self._lock:
                # 看门狗: openvpn 进程退出但 state 还是 up -> 自动重启 (最多 3 次)
                for t in self.tunnels:
                    if t.state == "up" and not t.alive:
                        t._restarts = getattr(t, "_restarts", 0) + 1
                        if t._restarts > 3:
                            t.state = "failed"
                            t.detail = "隧道进程反复退出 (>3 次), 放弃"
                            self.on_log(f"[桥接] ✗ {t.node.get('ip')} {t.detail}")
                            continue
                        self.on_log(f"[桥接] ⚠ {t.node.get('ip')} 隧道进程退出, "
                                    f"自动重启 (第 {t._restarts} 次)...")
                        t.state = "starting"
                        t.tunnel_ip = None
                        t.detail = ""
                        t.ingress.stop()
                        t.ingress.bind_outbound_ip = None
                        t.start()
                self.sub_server.set_tunnels(self.tunnels)
                sig = tuple((t.node.get("ip"), t.state) for t in self.tunnels)
                active = [t for t in self.tunnels if t.state == "starting"]
                if sig != last_sig:
                    last_sig = sig
                    stable = 0
                else:
                    stable += 1
                if not active and stable >= 2 and stable % 15 == 0:
                    up = len(self.sub_server._tunnels)
                    self.on_log(f"[桥接] 状态: {up}/{len(self.tunnels)} 条就绪在订阅中")

    def refresh_subscription(self):
        """隧道状态刷新后同步订阅内容。"""
        self.sub_server.set_tunnels(self.tunnels)

    def stop_all(self, silent: bool = False):
        for t in self.tunnels:
            try:
                t.stop()
            except Exception:
                pass
        self.sub_server.stop()
        self._relay.stop()          # 专用中转一并停 (下次启动会重新拉)
        _fw_remove()
        if not silent:
            self.on_log("[桥接] 全部隧道与订阅服务已停止")
        self.tunnels = []

    def status_lines(self) -> List[str]:
        rows = []
        for t in self.tunnels:
            mark = {"up": "✓", "starting": "…", "failed": "✗"}.get(t.state, "·")
            ip = t.tunnel_ip or "-"
            rows.append(f"{mark} {node_label(t.node)}  [{t.state}]  ip={ip}  "
                        f"socks=127.0.0.1:{t.socks_port}")
        return rows
