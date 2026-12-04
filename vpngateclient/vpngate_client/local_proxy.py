"""
vpngate_client.local_proxy — 本地 HTTP 代理网关 (系统代理模式核心)

两种出站模式:
  1. upstream_socks=(host, port): 经本地 SOCKS5 代理 (xray) 转发 —— 系统代理模式
     默认形态, 纯用户态, 不需要虚拟网卡/路由/管理员。DNS 由 SOCKS5h 在远端解析,
     天然避免本地 DNS 污染。
  2. bind_outbound_ip: 上游 socket 绑定指定源 IP (TUN 模式下绑定 TAP 网卡 IP)。

支持的请求形态:
  - HTTP 绝对 URI  (GET http://example.com/ HTTP/1.1) —— 转发前改写为 origin-form
  - CONNECT 隧道   (CONNECT example.com:443 HTTP/1.1)

设计: 每连接独立线程; SOCKS 握手保留超时, 隧道建立后改为阻塞; 半关闭语义正确
(shutdown SHUT_WR), 双向 EOF 才回收; daemon 线程, shutdown 可随时停止。
"""

import ipaddress
import select
import socket
import struct
import threading
from typing import Optional, Tuple

from .logging_util import get_logger

logger = get_logger("local_proxy")

UPSTREAM_TCP_TIMEOUT = 15
CHUNK = 65536


class SocksUpstreamError(Exception):
    """SOCKS5 上游握手失败"""

    def __init__(self, rep: Optional[int] = None, msg: str = ""):
        self.rep = rep
        super().__init__(msg or f"SOCKS5 REP={rep}")


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """循环读满 n 字节; 对端关闭时抛 ConnectionError"""
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("SOCKS 上游提前关闭连接")
        buf += chunk
    return buf


_DNS_CACHE: dict = {}  # host -> (ip, expire_time)
_DNS_LOCK = threading.Lock()


def _resolve_via_tunnel(host: str, bind_ip: Optional[str], timeout: float = 2.5) -> str:
    """经 TAP 网卡向 8.8.8.8 发起非污染 DNS 查询 (纯 Python 标准库实现, 零外部依赖)"""
    try:
        ipaddress.ip_address(host)
        return host  # 已经是合法 IP
    except ValueError:
        pass

    import time
    now = time.time()
    with _DNS_LOCK:
        cached = _DNS_CACHE.get(host)
        if cached and cached[1] > now:
            return cached[0]

    # RFC 1035 A 记录 DNS 查询报文
    header = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    question = b""
    for part in host.split("."):
        b_part = part.encode("latin-1", "replace")
        question += bytes([len(b_part)]) + b_part
    question += b"\x00" + struct.pack("!HH", 1, 1)
    packet = header + question

    resolved_ip = None
    for dns_ip in ("8.8.8.8", "1.1.1.1"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            if bind_ip:
                s.bind((bind_ip, 0))
            s.sendto(packet, (dns_ip, 53))
            resp, _ = s.recvfrom(2048)
            if len(resp) > 12:
                offset = 12 + len(question)
                ancount = struct.unpack("!H", resp[6:8])[0]
                for _ in range(ancount):
                    if offset >= len(resp):
                        break
                    if (resp[offset] & 0xC0) == 0xC0:
                        offset += 2
                    else:
                        while offset < len(resp) and resp[offset] != 0:
                            offset += 1 + resp[offset]
                        offset += 1
                    if offset + 10 > len(resp):
                        break
                    rtype, rclass, ttl, rdlength = struct.unpack("!HHIH", resp[offset:offset+10])
                    offset += 10
                    if rtype == 1 and rdlength == 4 and offset + 4 <= len(resp):
                        resolved_ip = socket.inet_ntoa(resp[offset:offset+4])
                        break
                    offset += rdlength
            if resolved_ip:
                break
        except Exception:
            continue
        finally:
            try:
                s.close()
            except Exception:
                pass

    if resolved_ip:
        with _DNS_LOCK:
            _DNS_CACHE[host] = (resolved_ip, now + 300)
        return resolved_ip

    # 兜底
    try:
        return socket.gethostbyname(host)
    except Exception:
        return host


class LocalHTTPProxy:
    def __init__(self, listen_host: str = "127.0.0.1", listen_port: int = 18119,
                 bind_outbound_ip: Optional[str] = None,
                 upstream_socks: Optional[Tuple[str, int]] = None):
        """
        upstream_socks: (host, port) 本地 SOCKS5 代理 (xray)。设置后所有上游
                        连接经 SOCKS5h (域名远端解析) 转发。与 bind_outbound_ip
                        互斥 (强主机模型下 bind TAP 源地址再连 loopback 必失败)。
        bind_outbound_ip: 上游连接源 IP 绑定 (TUN 模式绑定 TAP 网卡 IP)。
        两者都不设置: 走系统默认路由直连。
        """
        if upstream_socks and bind_outbound_ip:
            raise ValueError("upstream_socks 与 bind_outbound_ip 不能同时设置")
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.bind_outbound_ip = bind_outbound_ip
        self.upstream_socks = upstream_socks
        self._server_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._running = threading.Event()
        self.serve_count = 0

    # ------------------------------------------------------------------
    def start(self) -> bool:
        if self._running.is_set():
            return True
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.listen_host, self.listen_port))
            srv.listen(128)
        except Exception as e:
            logger.error("本地代理监听失败 %s:%s: %s", self.listen_host, self.listen_port, e)
            return False

        self._server_sock = srv
        self._running.set()
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True,
                                               name="proxy-accept")
        self._accept_thread.start()
        logger.info("本地 HTTP 代理已启动: %s:%s (上游=%s)",
                    self.listen_host, self.listen_port,
                    f"socks5://{self.upstream_socks[0]}:{self.upstream_socks[1]}"
                    if self.upstream_socks else
                    (f"bind:{self.bind_outbound_ip}" if self.bind_outbound_ip else "direct"))
        return True

    def stop(self):
        self._running.clear()
        if self._server_sock:
            try:
                self._server_sock.close()
            except Exception:
                pass
            self._server_sock = None
        logger.info("本地 HTTP 代理已停止")

    @property
    def running(self) -> bool:
        return self._running.is_set()

    # ------------------------------------------------------------------
    def _accept_loop(self):
        while self._running.is_set():
            try:
                client, addr = self._server_sock.accept()
            except OSError:
                break
            self.serve_count += 1
            t = threading.Thread(target=self._handle, args=(client,), daemon=True)
            t.start()

    def _handle(self, client: socket.socket):
        try:
            client.settimeout(30)
            req = b""
            while b"\r\n\r\n" not in req and len(req) < 65536:
                try:
                    part = client.recv(CHUNK)
                except socket.timeout:
                    return
                if not part:
                    return
                req += part

            head_end = req.index(b"\r\n\r\n") + 4
            head = req[:head_end - 4].decode("latin-1", "replace")
            initial_data = req[head_end:]  # TCP coalescing: CONNECT 后可能已带着 ClientHello
            request_line = head.split("\r\n")[0]
            parts = request_line.split()
            if len(parts) < 3:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            method, target = parts[0].upper(), parts[1]

            if method == "CONNECT":
                self._handle_connect(client, target, initial_data)
            elif method in ("GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS", "PATCH"):
                self._handle_http(client, req)
            else:
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
        except Exception as e:
            logger.debug("处理请求异常: %s", e)
        finally:
            try:
                client.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    @staticmethod
    def _split_hostport(hostport: str) -> Tuple[str, int]:
        """解析 host:port, 支持 IPv6 方括号 [::1]:443"""
        hostport = hostport.strip()
        if hostport.startswith("["):
            rest = hostport[1:]
            host, _, tail = rest.partition("]")
            port_s = tail.lstrip(":")
            return host, int(port_s) if port_s.isdigit() else 443
        if ":" in hostport:
            host, port_s = hostport.rsplit(":", 1)
            return host, int(port_s) if port_s.isdigit() else 443
        return hostport, 443

    def _open_upstream(self, host: str, port: int,
                       timeout: float = UPSTREAM_TCP_TIMEOUT) -> socket.socket:
        """建立到目标 host:port 的上游连接 (经 SOCKS5h 或直连/绑定源 IP)"""
        if self.upstream_socks:
            return self._open_via_socks(host, port, timeout)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        target_addr = host
        if self.bind_outbound_ip:
            try:
                sock.bind((self.bind_outbound_ip, 0))
            except Exception as e:
                logger.warning("绑定出口 IP %s 失败 (改用默认路由): %s",
                               self.bind_outbound_ip, e)
            # 防污染 DNS 解析: 避免境内系统 DNS 污染境外域名 (如 google.com)
            target_addr = _resolve_via_tunnel(host, self.bind_outbound_ip)

        sock.connect((target_addr, port))
        return sock

    def _open_via_socks(self, host: str, port: int,
                        timeout: float) -> socket.socket:
        """连本地 SOCKS5 代理并 CONNECT 目标; 域名走 ATYP=3 (远端解析 DNS)"""
        px_host, px_port = self.upstream_socks
        sock = socket.create_connection((px_host, px_port), timeout=timeout)
        try:
            sock.settimeout(timeout)
            # 方法协商: no-auth
            sock.sendall(b"\x05\x01\x00")
            method_resp = _recv_exact(sock, 2)
            if method_resp[0] != 0x05:
                raise SocksUpstreamError(msg="非 SOCKS5 上游")
            if method_resp[1] == 0xFF:
                raise SocksUpstreamError(msg="SOCKS5 上游要求认证 (xray 应为 no-auth)")
            # CONNECT, 地址类型: IPv4/IPv6 字面量走数字地址, 其余域名远端解析
            try:
                ip = ipaddress.ip_address(host)
                if ip.version == 4:
                    addr = b"\x01" + socket.inet_pton(socket.AF_INET, host)
                else:
                    addr = b"\x04" + socket.inet_pton(socket.AF_INET6, host)
            except ValueError:
                host_bytes = host.encode("idna")
                addr = b"\x03" + bytes([len(host_bytes)]) + host_bytes
            sock.sendall(b"\x05\x01\x00" + addr + struct.pack("!H", port))
            # 应答: VER REP RSV ATYP BND.ADDR BND.PORT
            head = _recv_exact(sock, 4)
            if head[0] != 0x05:
                raise SocksUpstreamError(msg="SOCKS5 应答版本错误")
            rep = head[1]
            atyp = head[3]
            if atyp == 0x01:
                _recv_exact(sock, 4)
            elif atyp == 0x04:
                _recv_exact(sock, 16)
            elif atyp == 0x03:
                ln = _recv_exact(sock, 1)[0]
                if ln:
                    _recv_exact(sock, ln)
            _recv_exact(sock, 2)  # BND.PORT
            if rep != 0x00:
                raise SocksUpstreamError(rep=rep)
            return sock
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise

    # ------------------------------------------------------------------
    def _handle_connect(self, client: socket.socket, hostport: str,
                        initial_data: bytes = b""):
        """HTTPS CONNECT 隧道: 与远端建联后双向搬运字节"""
        host, port = self._split_hostport(hostport)

        try:
            remote = self._open_upstream(host, port)
        except SocksUpstreamError as e:
            rep_msgs = {
                1: "一般失败", 2: "规则不允许", 3: "网络不可达", 4: "主机不可达",
                5: "连接被拒绝", 6: "TTL 过期", 7: "不支持的命令", 8: "地址类型不支持",
            }
            detail = rep_msgs.get(e.rep, "上游拒绝") if e.rep is not None else str(e)
            logger.warning("CONNECT %s 经 SOCKS 上游失败: %s", hostport, detail)
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        except OSError as e:
            logger.warning("CONNECT %s 上游连接失败: %s", hostport, e)
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass
            return

        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if initial_data:
                # TCP coalescing: 浏览器把 CONNECT 和 ClientHello 一个段发来了
                remote.sendall(initial_data)
            client.settimeout(None)
            self._pipe_bidir(client, remote)
        finally:
            try:
                remote.close()
            except OSError:
                pass

    def _handle_http(self, client: socket.socket, first_req: bytes):
        """明文 HTTP (绝对 URI): 经上游建联后, 改写为 origin-form 转发到源站"""
        head_blob, sep, body_prefix = first_req.partition(b"\r\n\r\n")
        lines = head_blob.split(b"\r\n")
        request_line = lines[0].decode("latin-1", "replace")
        parts = request_line.split()
        if len(parts) < 3 or not parts[1].lower().startswith("http://"):
            client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
            return

        rest = parts[1][len("http://"):]
        slash = rest.find("/")
        authority = rest[:slash] if slash >= 0 else rest
        path = rest[slash:] if slash >= 0 else "/"
        # 显式端口按显式值; 无端口的明文 HTTP 默认 80
        if authority.startswith("["):
            host, _, tail = authority[1:].partition("]")
            port = int(tail.lstrip(":")) if tail.lstrip(":").isdigit() else 80
        elif ":" in authority:
            host, port_s = authority.rsplit(":", 1)
            port = int(port_s) if port_s.isdigit() else 80
        else:
            host, port = authority, 80

        try:
            remote = self._open_upstream(host, port)
        except (SocksUpstreamError, OSError) as e:
            logger.debug("HTTP 上游失败 %s: %s", authority, e)
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass
            return

        try:
            # 绝对 URI -> origin-form; 删除逐跳 Proxy-Connection
            new_lines = [f"{parts[0]} {path} {parts[2]}".encode("latin-1")]
            for line in lines[1:]:
                if line.lower().startswith(b"proxy-connection:"):
                    continue
                new_lines.append(line)
            rebuilt = b"\r\n".join(new_lines) + b"\r\n\r\n" + body_prefix
            remote.sendall(rebuilt)
            client.settimeout(None)
            remote.settimeout(None)
            self._pipe_bidir(client, remote)
        finally:
            try:
                remote.close()
            except OSError:
                pass

    # ------------------------------------------------------------------
    @staticmethod
    def _pipe_bidir(a: socket.socket, b: socket.socket):
        """双向搬运, 正确处理半关闭: 单方向 EOF 只 shutdown 对端写侧"""
        def _relay(src: socket.socket, dst: socket.socket):
            try:
                while True:
                    data = src.recv(CHUNK)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t1 = threading.Thread(target=_relay, args=(a, b), daemon=True)
        t2 = threading.Thread(target=_relay, args=(b, a), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        for s in (a, b):
            try:
                s.close()
            except OSError:
                pass


def wait_port_open(port: int, host: str = "127.0.0.1", timeout: float = 3.0) -> bool:
    """等待本地端口可用 (启动自检)"""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except Exception:
            time.sleep(0.1)
    return False
