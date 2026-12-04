"""
Residential IP Pool Middleware - High-Concurrency Health Prober
异步高并发探活引擎：支持 DDNS 域名优先探活、直连与前置代理穿透、IP 漂移实时捕获与自愈
"""

import asyncio
import os
import time
import struct
import socket
from urllib.parse import urlparse
from typing import List, Dict, Any, Callable, Optional, Tuple
from .models import ResidentialNode


def get_front_proxy() -> Optional[str]:
    """获取系统统一配置的'上游拉取前置代理 (可选)'，自动兼容 Docker 容器网络"""
    try:
        import os
        from web.config_mgr import config_mgr
        front_proxy = config_mgr.get_config().get("network", {}).get("front_proxy", "").strip()
        if not front_proxy:
            front_proxy = os.environ.get("FRONT_PROXY", "").strip()
        if front_proxy:
            try:
                from web.engine_runner import check_and_normalize_proxy
                ok, usable_url, _ = check_and_normalize_proxy(front_proxy)
                if ok:
                    return usable_url
            except Exception:
                pass
            return front_proxy
        return None
    except Exception:
        return None


def resolve_ddns_ip(domain: str, proxy_url: Optional[str] = None, timeout: float = 3.0) -> Optional[str]:
    """
    通过前置代理(海外DNS 8.8.8.8)或本地DNS无污染解析 DDNS 域名背后的最新真实公网 IP。
    用于在节点换 IP 之后自动侦测最新 IP 并实现自动漂移重连。
    """
    if not domain:
        return None

    if proxy_url:
        try:
            import socks
            p = urlparse(proxy_url)
            ptype = socks.SOCKS5
            if p.scheme.startswith("socks4"):
                ptype = socks.SOCKS4
            elif p.scheme.startswith("http"):
                ptype = socks.HTTP

            # 构造标准的 DNS A 记录查询报文 (RFC 1035, TCP 格式带 2 字节长度前缀)
            tid = 0x2468
            flags = 0x0100  # 标准查询，递归期望
            header = struct.pack("!HHHHHH", tid, flags, 1, 0, 0, 0)
            qname = b"".join(bytes([len(part)]) + part.encode("ascii") for part in domain.split(".")) + b"\x00"
            payload = header + qname + struct.pack("!HH", 1, 1)  # Type A (1), Class IN (1)
            length_prefix = struct.pack("!H", len(payload))

            s = socks.socksocket()
            s.set_proxy(ptype, p.hostname, p.port, username=p.username, password=p.password)
            s.settimeout(timeout)
            s.connect(("8.8.8.8", 53))
            s.sendall(length_prefix + payload)

            raw_len = s.recv(2)
            if len(raw_len) == 2:
                resp_len = struct.unpack("!H", raw_len)[0]
                resp = b""
                while len(resp) < resp_len:
                    chunk = s.recv(resp_len - len(resp))
                    if not chunk:
                        break
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                except Exception:
                    pass
                s.close()

                # 解析 Answer Section
                offset = 12 + len(qname) + 4
                ancount = struct.unpack("!H", resp[6:8])[0]
                if ancount > 0 and len(resp) >= offset + 10:
                    if resp[offset] >= 192:  # 压缩指针 (0xc0)
                        offset += 2
                    else:
                        while offset < len(resp) and resp[offset] != 0:
                            offset += resp[offset] + 1
                        offset += 1
                    if len(resp) >= offset + 10:
                        rtype, rclass, ttl, rdlen = struct.unpack("!HHIH", resp[offset:offset+10])
                        offset += 10
                        if rtype == 1 and rdlen == 4 and len(resp) >= offset + 4:
                            return ".".join(str(b) for b in resp[offset:offset+4])
        except Exception:
            pass

    # 直连回退解析
    try:
        return socket.gethostbyname(domain)
    except Exception:
        return None


def check_proxy_alive(proxy_url: Optional[str], timeout: float = 2.5) -> Tuple[bool, str]:
    """金丝雀探针：验证前置代理自身是否正常工作，防止代理下线导致几千个节点被误淘误测"""
    if not proxy_url:
        return True, "直连模式"
    try:
        p = urlparse(proxy_url)
        if not p.hostname or not p.port:
            return False, "前置代理配置格式错误"
        # 1. 宿主机/局域网代理端口可达性探测
        with socket.create_connection((p.hostname, p.port), timeout=timeout):
            pass
    except Exception as e:
        return False, f"无法连接到前置代理服务 ({p.hostname}:{p.port}): {e}"

    # 2. 远端穿透金丝雀探测 (快速测试代理转发能力)
    canary_targets = [("1.1.1.1", 53), ("8.8.8.8", 53), ("1.0.0.1", 53)]
    for host, port in canary_targets:
        ok, _ = _probe_socket_sync(host, port, timeout=timeout, proxy_url=proxy_url)
        if ok:
            return True, "前置代理转发正常"

    return False, "前置代理端口可达但远端握手超时"


def _probe_socket_sync(
    target_host: str,
    port: int,
    timeout: float = 3.0,
    proxy_url: Optional[str] = None,
    proto: str = "tcp"
) -> Tuple[bool, int]:
    """
    协议感知的高效探活实现：
    - TCP: 建立真实 TCP 握手并配置 SO_LINGER 发送 RST 快速释放避免 TIME_WAIT 端口耗尽，支持前置代理与直连。
    - UDP: 发送标准 OpenVPN P_CONTROL_HARD_RESET_CLIENT_V2 协议握手探测包并等待 Server 应答，
           支持 SOCKS5 UDP 穿透与直连双通道，若超时无回包严格判定为下线/被阻断。
    """
    proto = (proto or "tcp").lower()
    start = time.perf_counter()

    if proto == "udp":
        # 构造标准 OpenVPN UDP 初始握手包 (P_CONTROL_HARD_RESET_CLIENT_V2, 14字节)
        # 0x38 (opcode 7) + 8字节 Session ID + 0x00 + 4字节 Packet ID 0
        pkt = bytes([0x38]) + os.urandom(8) + bytes([0x00, 0x00, 0x00, 0x00, 0x00])

        # 1. 若配置了前置代理且代理为 SOCKS5，优先尝试通过代理穿透 UDP
        if proxy_url:
            try:
                import socks
                p = urlparse(proxy_url)
                if p.scheme.startswith("socks5"):
                    s = socks.socksocket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.set_proxy(socks.SOCKS5, p.hostname, p.port, rdns=True, username=p.username, password=p.password)
                    s.settimeout(timeout)
                    s.sendto(pkt, (target_host, port))
                    resp, _ = s.recvfrom(512)
                    s.close()
                    if resp and len(resp) >= 9:
                        latency = max(1, int((time.perf_counter() - start) * 1000))
                        return True, latency
            except Exception:
                pass

        # 2. 直连 UDP 握手探测通道 (检验其真实端到端通畅度，若受防火墙丢包阻断则严格判死)
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(timeout)
            s.sendto(pkt, (target_host, port))
            resp, _ = s.recvfrom(512)
            s.close()
            if resp and len(resp) >= 9:
                latency = max(1, int((time.perf_counter() - start) * 1000))
                return True, latency
        except Exception:
            if s:
                try:
                    s.close()
                except Exception:
                    pass
        return False, 9999

    # TCP 模式
    s = None
    try:
        if proxy_url:
            import socks
            p = urlparse(proxy_url)
            ptype = socks.SOCKS5
            if p.scheme.startswith("socks4"):
                ptype = socks.SOCKS4
            elif p.scheme.startswith("http"):
                ptype = socks.HTTP

            s = socks.socksocket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.set_proxy(ptype, p.hostname, p.port, rdns=True, username=p.username, password=p.password)
            s.settimeout(timeout)
            s.connect((target_host, port))
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
            except Exception:
                pass
            s.close()
            s = None
            latency = max(1, int((time.perf_counter() - start) * 1000))
            return True, latency
        else:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.settimeout(timeout)
            s.connect((target_host, port))
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
            except Exception:
                pass
            s.close()
            s = None
            latency = max(1, int((time.perf_counter() - start) * 1000))
            return True, latency
    except Exception:
        if s:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                s.close()
            except Exception:
                pass
        return False, 9999


async def probe_single_node(
    node: ResidentialNode,
    timeout: float = 3.0,
    proxy_url: Optional[str] = None,
    check_ddns_drift: bool = False
) -> bool:
    """
    测量节点可用性与连通延迟 (毫秒)。
    直接以官方/配置内权威物理 IP 进行高精度握手探活，绝不允许本地不可信 DNS 篡改权威物理 IP。
    """
    is_alive, latency = await asyncio.to_thread(
        _probe_socket_sync, node.ip, node.port, timeout, proxy_url, node.protocol
    )

    if is_alive:
        node.is_alive = True
        node.ping_ms = latency
        node.fail_count = 0
        node.last_probe_time = int(time.time())
        return True
    else:
        node.is_alive = False
        node.fail_count = node.fail_count + 1
        node.last_probe_time = int(time.time())
        return False


class HealthProber:
    def __init__(self, concurrency: int = 100, timeout: float = 3.0, use_proxy: bool = True):
        self.concurrency = concurrency
        self.timeout = timeout
        self.use_proxy = use_proxy

    async def batch_probe(
        self,
        nodes: List[ResidentialNode],
        progress_callback: Optional[Callable[[int, int, str], None]] = None
    ) -> List[Dict[str, Any]]:
        """
        防干扰平滑起振探活引擎：
        1. 采用固定 Worker 队列模型，根除瞬间数千协程并发争抢
        2. 错峰起振 (Connection Pacing)，避免瞬时 SYN 洪峰压垮 NAT 表与代理
        3. 前置金丝雀预检 + 连续代理故障熔断，杜绝代理雪崩导致全部节点被误判误淘
        """
        if not nodes:
            return []

        proxy_url = get_front_proxy() if self.use_proxy else None

        # 1. 前置金丝雀预检：若配置了代理但代理完全无法连通，立刻中止探活，保护现有节点池状态不受误伤
        if proxy_url:
            canary_ok, canary_msg = await asyncio.to_thread(check_proxy_alive, proxy_url, 2.5)
            if not canary_ok:
                print(f"[ResidentialProber] [警告] 前置代理金丝雀预检失败: {canary_msg}！已安全中止本次探活，保护节点存活状态不受误伤。")
                return []

        # 走前置代理时自动限制安全并发上限 (最高 45)，直连时最高 80，避免本地套接字风暴与代理堵塞
        eff_concurrency = min(self.concurrency, 45 if proxy_url else 80)
        total = len(nodes)
        worker_count = min(eff_concurrency, total)

        queue: asyncio.Queue[ResidentialNode] = asyncio.Queue()
        for n in nodes:
            queue.put_nowait(n)

        results: List[Dict[str, Any]] = []
        lock = asyncio.Lock()
        completed = 0
        circuit_tripped = False
        consecutive_proxy_fails = 0
        CIRCUIT_BREAKER_THRESHOLD = 15  # 连续 15 次代理故障即熔断

        async def worker(worker_id: int):
            nonlocal completed, circuit_tripped, consecutive_proxy_fails
            # 错峰起振：各 Worker 启动时错开 15ms，避免 t=0 洪峰
            await asyncio.sleep(worker_id * 0.015)

            while not queue.empty() and not circuit_tripped:
                try:
                    node = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

                # 节奏控制：单连接发起微延迟 (pacing 5ms)，平滑带宽与系统套接字
                await asyncio.sleep(0.005)

                if circuit_tripped:
                    queue.task_done()
                    break

                # 探活单个节点
                is_alive = await probe_single_node(node, timeout=self.timeout, proxy_url=proxy_url)

                # 熔断器监控：仅在走代理时，监控连续全量失效异常
                if proxy_url:
                    if not is_alive:
                        async with lock:
                            consecutive_proxy_fails += 1
                            if consecutive_proxy_fails >= CIRCUIT_BREAKER_THRESHOLD:
                                circuit_tripped = True
                                print(f"[ResidentialProber] 🚨 触发前置代理连续失效熔断器 (连续 {consecutive_proxy_fails} 次失败)！已中止后续测活，防止误判节点存活。")
                    else:
                        async with lock:
                            consecutive_proxy_fails = 0

                async with lock:
                    completed += 1
                    current = completed
                    results.append({
                        "node_id": node.node_id,
                        "old_node_id": node.old_node_id,
                        "is_alive": 1 if node.is_alive else 0,
                        "ping_ms": node.ping_ms,
                        "fail_count": node.fail_count,
                        "last_probe_time": node.last_probe_time
                    })
                    target_label = node.ddns_domain if (node.ddns_domain and self.use_proxy) else f"{node.ip}:{node.port}"
                    if progress_callback:
                        progress_callback(current, total, target_label)

                queue.task_done()

        # 启动固定数量的 worker 协程
        workers = [asyncio.create_task(worker(i)) for i in range(worker_count)]
        await asyncio.gather(*workers, return_exceptions=True)
        return results
