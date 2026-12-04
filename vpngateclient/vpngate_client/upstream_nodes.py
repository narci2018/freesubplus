"""
vpngate_client.upstream_nodes — 中转订阅 (VLESS 等) 自动选优与本地 xray 内核管理

职责:
  1. 拉取机场订阅 (base64 分享链接列表, 主支持 vless://, 兼容 vmess/ss/trojan);
  2. 对全部节点做高并发 TCP 延迟测试;
  3. 对延迟最低的若干候选节点, 依次启动本地 xray 内核做真实带宽测速;
  4. 综合延迟与带宽选出最优节点, 由 xray 在本地暴露 SOCKS5 (10808) / HTTP (10809),
     作为拉取 VPN Gate 官方节点与 OpenVPN 拨号的"上游代理"。

替代旧版用户手工填写 127.0.0.1:10808 上游代理地址的设计: 内核生命周期全自动。
"""

import os
import sys
import re
import json
import time
import socket
import base64
import struct
import subprocess
import threading
import concurrent.futures
from pathlib import Path
from typing import Any, Dict, List, Optional, Callable
from urllib.parse import urlparse, parse_qs, unquote

import requests

from .constants import (
    DATA_DIR, RESOURCE_DIR, APP_DIR, HTTP_TIMEOUT, VPNGATE_OFFICIAL_API_URLS,
    RELAY_CACHE_FILE,
)
from .logging_util import get_logger
from .texts import t

logger = get_logger("upstream")

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000

# 本地 xray 监听端口 (采用 28080 专用端口, 彻底避免与用户已有的 v2rayN 10808 / WSL 10809 冲突)
LOCAL_SOCKS_HOST = "127.0.0.1"
LOCAL_SOCKS_PORT = 28080

# 自动选优参数
PING_TIMEOUT = 2.0
PING_WORKERS = 64
SPEED_CANDIDATES = 6          # 延迟最优的前 N 个进入真实带宽测速
SPEED_TEST_SECS = 4           # 单候选带宽采样时长
SWEEP_TEST_SECS = 3           # 后台全量测速单节点采样时长 (追求总吞吐)
SWEEP_WORKERS = 2             # 后台测速并发探测 xray 实例数
QUICK_PING_HK_LIMIT = 100     # 快速选线: 香港节点延迟门槛 (ms)
SPEED_MIN_USEFUL = 262144     # 256KB, 低于该采样量视为无效
GOOD_ENOUGH_MBPS = 50.0       # 带宽足够好时提前结束候选测试
GOOD_ENOUGH_PING = 120        # 配合提前结束的延迟门槛 (ms)

# 中转节点带宽测速源 (机场对 cloudflare/cachefly 常有限制, 按可达性排序)
UPSTREAM_SPEED_URLS = (
    "https://proof.ovh.net/files/10Mb.dat",
    "http://speedtest.tele2.net/10MB.zip",
    "https://cachefly.cachefly.net/10mb.test",
)


def _kill_orphan_xray():
    """清理本应用遗留的 xray 进程 (按命令行中的 xray_config.json 匹配, 不碰用户自己的代理)"""
    if not IS_WINDOWS:
        return
    try:
        ps = ("$ErrorActionPreference='SilentlyContinue';"
              "Get-CimInstance Win32_Process -Filter \"Name='xray.exe'\" | "
              "Where-Object { $_.CommandLine -like '*xray_config*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass


def _is_port_free(host: str, port: int) -> bool:
    """真实测试该端口是否能被本程序 bind 监听"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        s.bind((host, port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _pick_free_port(preferred: int) -> int:
    """优先用首选端口; 被占用则让系统分配空闲端口"""
    if _is_port_free(LOCAL_SOCKS_HOST, preferred):
        return preferred
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((LOCAL_SOCKS_HOST, 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ----------------------------------------------------------------------
# 订阅拉取与解析
# ----------------------------------------------------------------------
def fetch_subscription(url: str, timeout: float = HTTP_TIMEOUT) -> List[Dict[str, Any]]:
    """拉取中转订阅并解析为节点字典列表。直连与系统代理环境自动兼容。"""
    last_err: Optional[Exception] = None
    for trust_env in (False, True):
        try:
            s = requests.Session()
            s.trust_env = trust_env
            r = s.get(url, timeout=timeout,
                      headers={"User-Agent": "Aura/1.0"})
            if r.status_code == 200 and r.content:
                body = r.content
                # 订阅通常是整体 base64; 解码失败则按明文处理 (Clash 等格式不支持)
                text = _try_b64_decode(body)
                nodes = parse_share_links(text)
                if nodes:
                    return nodes
                last_err = RuntimeError("订阅内容解析出 0 个节点")
        except Exception as e:
            last_err = e
    raise RuntimeError(f"中转订阅拉取失败: {last_err}")


def _try_b64_decode(body: bytes) -> str:
    text = body.decode("utf-8", "ignore").strip()
    if "://" in text:
        return text  # 已是明文链接
    try:
        compact = "".join(text.split())
        decoded = base64.b64decode(compact + "=" * (-len(compact) % 4))
        out = decoded.decode("utf-8", "ignore").strip()
        if "://" in out:
            return out
    except Exception:
        pass
    return text


def parse_share_links(text: str) -> List[Dict[str, Any]]:
    """解析 v2ray 系分享链接 (vless / trojan / ss / vmess)"""
    nodes: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or "://" not in line:
            continue
        try:
            if line.startswith("vless://"):
                nodes.append(_parse_vless_like(line, "vless"))
            elif line.startswith("trojan://"):
                nodes.append(_parse_vless_like(line, "trojan"))
            elif line.startswith("vmess://"):
                n = _parse_vmess(line)
                if n:
                    nodes.append(n)
            elif line.startswith("ss://"):
                n = _parse_ss(line)
                if n:
                    nodes.append(n)
        except Exception as e:
            logger.debug("跳过无法解析的链接 %s: %s", line[:40], e)
    return nodes


def _qs(query: str) -> Dict[str, str]:
    return {k: v[0] for k, v in parse_qs(query, keep_blank_values=True).items()}


def _parse_vless_like(link: str, protocol: str) -> Dict[str, Any]:
    u = urlparse(link)
    q = _qs(u.query)
    node = {
        "protocol": protocol,
        "uuid": unquote(u.username or ""),
        "password": unquote(u.password or ""),
        "address": u.hostname or "",
        "port": u.port or 443,
        "name": unquote(u.fragment) or f"{u.hostname}:{u.port}",
        # 传输层
        "net": q.get("type", "tcp"),
        "ws_path": unquote(q.get("path", "/")),
        "ws_host": q.get("host", ""),
        "grpc_service": q.get("serviceName", ""),
        "flow": q.get("flow", ""),
        "encryption": q.get("encryption", "none"),
        # TLS
        "security": q.get("security", "none"),
        "sni": q.get("sni", q.get("peer", "")),
        "fp": q.get("fp", ""),
        "alpn": q.get("alpn", ""),
        "allow_insecure": q.get("allowInsecure", "0") in ("1", "true"),
        "pbk": q.get("pbk", ""),
        "sid": q.get("sid", ""),
    }
    if not node["sni"] and node["security"] in ("tls", "reality"):
        node["sni"] = node["address"]
    return node


def _parse_vmess(link: str) -> Optional[Dict[str, Any]]:
    try:
        b64 = link[len("vmess://"):]
        j = json.loads(base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8", "ignore"))
        return {
            "protocol": "vmess",
            "uuid": j.get("id", ""),
            "password": "",
            "address": j.get("add", ""),
            "port": int(j.get("port", 443)),
            "name": j.get("ps", f"{j.get('add')}:{j.get('port')}"),
            "net": j.get("net", "tcp"),
            "ws_path": j.get("path", "/"),
            "ws_host": j.get("host", ""),
            "grpc_service": j.get("path", "") if j.get("net") == "grpc" else "",
            "flow": "",
            "encryption": "none",
            "security": "tls" if str(j.get("tls", "")).lower() in ("tls", "true") else "none",
            "sni": j.get("host", "") if str(j.get("tls", "")).lower() in ("tls", "true") else "",
            "fp": j.get("fp", ""),
            "alpn": j.get("alpn", ""),
            "allow_insecure": str(j.get("verify_cert", "false")).lower() == "false" and False,
            "pbk": "", "sid": "",
        }
    except Exception:
        return None


def _parse_ss(link: str) -> Optional[Dict[str, Any]]:
    try:
        u = urlparse(link)
        method, password = "", ""
        if u.username:
            method = unquote(u.username or "")
            password = unquote(u.password or "")
        else:
            raw = base64.b64decode(u.netloc + "=" * (-len(u.netloc) % 4)).decode("utf-8", "ignore")
            method, _, password = raw.partition(":")
        return {
            "protocol": "shadowsocks",
            "uuid": "", "password": password,
            "address": u.hostname or "", "port": u.port or 8388,
            "name": unquote(u.fragment) or f"{u.hostname}:{u.port}",
            "ss_method": method,
            "net": "tcp", "ws_path": "/", "ws_host": "", "grpc_service": "",
            "flow": "", "encryption": "none", "security": "none",
            "sni": "", "fp": "", "alpn": "", "allow_insecure": False, "pbk": "", "sid": "",
        }
    except Exception:
        return None


# ----------------------------------------------------------------------
# TCP 延迟测试
# ----------------------------------------------------------------------
def tcp_ping(address: str, port: int, timeout: float = PING_TIMEOUT) -> int:
    """TCP 握手延迟 (毫秒); SO_LINGER 发 RST 快速释放; 失败返回 9999"""
    start = time.perf_counter()
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        sock.connect((address, int(port)))
        sock.close()
        ms = int((time.perf_counter() - start) * 1000)
        return max(ms, 1)
    except Exception:
        return 9999


def ping_all(nodes: List[Dict[str, Any]],
             progress_cb: Optional[Callable[[int, int], None]] = None) -> List[Dict[str, Any]]:
    """并发测全部节点 TCP 延迟, 原地写入 ping_ms 并返回可达节点 (按延迟升序)"""
    completed = 0
    total = len(nodes)

    def _task(n):
        nonlocal completed
        n["ping_ms"] = tcp_ping(n["address"], n["port"])
        completed += 1
        if progress_cb and completed % 10 == 0:
            progress_cb(completed, total)
        return n

    with concurrent.futures.ThreadPoolExecutor(max_workers=PING_WORKERS) as ex:
        list(ex.map(_task, nodes))
    if progress_cb:
        progress_cb(total, total)
    alive = [n for n in nodes if n["ping_ms"] < 9999]
    alive.sort(key=lambda n: n["ping_ms"])
    return alive


# ----------------------------------------------------------------------
# xray 内核管理
# ----------------------------------------------------------------------
class XrayManager:
    """本地 xray-core 进程生命周期管理, 把选中的远端节点转成本地 SOCKS5/HTTP 代理"""

    def __init__(self, tag: str = ""):
        # tag="" 为正式中转实例; tag 非空 (如 probe1) 为后台测速探测实例,
        # 使用独立配置/日志/端口, 测速期间绝不影响正在服务的正式链路
        self.tag = tag
        suffix = f"_{tag}" if tag else ""
        self.proc: Optional[subprocess.Popen] = None
        self.active_node: Optional[Dict[str, Any]] = None
        self.socks_port = LOCAL_SOCKS_PORT
        self._cfg_path = DATA_DIR / f"xray_config{suffix}.json"
        self._log_path = DATA_DIR / "logs" / f"xray{suffix}.log"
        self._workdir = DATA_DIR / "xray"
        try:
            self._workdir.mkdir(parents=True, exist_ok=True)
        except Exception:
            self._workdir = DATA_DIR

    @staticmethod
    def find_binary() -> Optional[Path]:
        """查找 xray.exe: 打包资源 -> EXE 同级 tools/bundle -> 项目源码目录"""
        candidates = [
            RESOURCE_DIR / "resources" / "xray" / ("xray.exe" if IS_WINDOWS else "xray"),
            APP_DIR / "tools" / "bundle" / "xray" / ("xray.exe" if IS_WINDOWS else "xray"),
            APP_DIR / "xray" / ("xray.exe" if IS_WINDOWS else "xray"),
        ]
        for p in candidates:
            if p.exists():
                return p
        # PATH 兜底
        from shutil import which
        found = which("xray.exe" if IS_WINDOWS else "xray")
        return Path(found) if found else None

    def build_config(self, node: Dict[str, Any]) -> Dict[str, Any]:
        """由分享链接节点字典生成 xray JSON 配置 (当前主用 vless+ws+tls)"""
        proto = node["protocol"]
        if proto == "vless":
            user: Dict[str, Any] = {"id": node["uuid"], "encryption": node.get("encryption") or "none"}
            if node.get("flow"):
                user["flow"] = node["flow"]
            outbound = {
                "protocol": "vless",
                "settings": {"vnext": [{"address": node["address"],
                                        "port": int(node["port"]),
                                        "users": [user]}]},
                "streamSettings": _stream_settings(node),
            }
        elif proto == "trojan":
            outbound = {
                "protocol": "trojan",
                "settings": {"servers": [{"address": node["address"],
                                          "port": int(node["port"]),
                                          "password": node["password"]}]},
                "streamSettings": _stream_settings(node),
            }
        elif proto == "shadowsocks":
            outbound = {
                "protocol": "shadowsocks",
                "settings": {"servers": [{"address": node["address"],
                                          "port": int(node["port"]),
                                          "method": node.get("ss_method", "aes-256-gcm"),
                                          "password": node["password"]}]},
            }
        else:  # vmess
            outbound = {
                "protocol": "vmess",
                "settings": {"vnext": [{"address": node["address"],
                                        "port": int(node["port"]),
                                        "users": [{"id": node["uuid"],
                                                   "security": "auto",
                                                   "alterId": 0}]}]},
                "streamSettings": _stream_settings(node),
            }
        outbound["tag"] = "proxy"

        return {
            "log": {"loglevel": "warning",
                    "access": "",
                    "error": str(self_log_path())},
            "inbounds": [
                {"tag": "socks-in", "listen": LOCAL_SOCKS_HOST, "port": self.socks_port,
                 "protocol": "socks",
                 "settings": {"auth": "noauth", "udp": True},
                 "sniffing": {"enabled": True, "destOverride": ["http", "tls"]}},
            ],
            "outbounds": [outbound, {"protocol": "freedom", "tag": "direct"}],
        }

    def start(self, node: Dict[str, Any], base_port: Optional[int] = None) -> bool:
        """用指定节点启动 xray; 已在运行则先停止。成功后本地端口就绪。
        """
        self.stop()
        binary = self.find_binary()
        if not binary:
            logger.error("未找到 xray 内核, 无法启动本地中转")
            return False

        preferred_port = base_port or (28100 if self.tag.startswith("probe") else LOCAL_SOCKS_PORT)
        for attempt in (1, 2):
            self.socks_port = _pick_free_port(preferred_port)
            cfg = self.build_config(node)
            try:
                self._cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
            except Exception as e:
                logger.error("写入 xray 配置失败: %s", e)
                return False

            try:
                self._log_path.parent.mkdir(parents=True, exist_ok=True)
                log_fp = open(self._log_path, "ab")
            except Exception:
                log_fp = None

            try:
                kwargs: Dict[str, Any] = {"cwd": str(self._workdir), "stdout": log_fp,
                                         "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
                if IS_WINDOWS:
                    kwargs["creationflags"] = CREATE_NO_WINDOW
                self.proc = subprocess.Popen([str(binary), "run", "-c", str(self._cfg_path)], **kwargs)
                # 父进程侧持有 fp 引用, 统一在 stop() 中关闭, 杜绝每次启停泄漏一个文件句柄
                self._log_fp = log_fp
            except Exception as e:
                logger.error("启动 xray 失败: %s", e)
                if log_fp:
                    try:
                        log_fp.close()
                    except Exception:
                        pass
                return False

            if _wait_port_open(LOCAL_SOCKS_HOST, self.socks_port, timeout=8) and self.is_running():
                self.active_node = node
                logger.info("xray 已启动 (第%d次尝试): %s -> %s:%s (%s)",
                            attempt, node.get("name", ""), node["address"], node["port"],
                            f"{LOCAL_SOCKS_HOST}:{self.socks_port}")
                return True

            logger.warning("xray 第%d次启动未就绪, %s", attempt,
                           "将重试" if attempt == 1 else f"见日志: {self._log_path}")
            self.stop()

        return False

    def stop(self):
        proc = self.proc
        if proc:
            try:
                if IS_WINDOWS:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=6, creationflags=CREATE_NO_WINDOW)
                else:
                    proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        self.proc = None
        self.active_node = None
        # 关闭随 start() 打开的日志文件句柄 (修复句柄泄漏)
        fp = getattr(self, "_log_fp", None)
        if fp:
            try:
                fp.close()
            except Exception:
                pass
        self._log_fp = None

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def local_socks(self) -> str:
        return f"{LOCAL_SOCKS_HOST}:{self.socks_port}"


def self_log_path() -> Path:
    p = DATA_DIR / "logs" / "xray.log"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return p


def _stream_settings(node: Dict[str, Any]) -> Dict[str, Any]:
    ss: Dict[str, Any] = {"network": node.get("net", "tcp")}
    security = node.get("security", "none")
    server_name = node.get("sni") or node.get("ws_host") or node.get("address", "")
    if security == "reality":
        reality: Dict[str, Any] = {
            "serverName": server_name,
            "show": False,
        }
        if node.get("fp"):
            reality["fingerprint"] = node["fp"]
        if node.get("pbk"):
            reality["publicKey"] = node["pbk"]
        if node.get("sid"):
            reality["shortId"] = node["sid"]
        ss["security"] = "reality"
        ss["realitySettings"] = reality
    elif security == "tls":
        tls: Dict[str, Any] = {
            "serverName": server_name,
        }
        if node.get("fp"):
            tls["fingerprint"] = node["fp"]
        if node.get("alpn"):
            tls["alpn"] = [a for a in node["alpn"].split(",") if a]
        ss["security"] = "tls"
        ss["tlsSettings"] = tls
    net = node.get("net", "tcp")
    if net == "ws":
        ws: Dict[str, Any] = {"path": node.get("ws_path", "/")}
        if node.get("ws_host"):
            ws["headers"] = {"Host": node["ws_host"]}
        ss["wsSettings"] = ws
    elif net == "grpc":
        ss["grpcSettings"] = {"serviceName": node.get("grpc_service", "")}
    return ss


def _wait_port_open(host: str, port: int, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except Exception:
            time.sleep(0.3)
    return False


# ----------------------------------------------------------------------
# 真实带宽测速 (经本地 xray SOCKS5)
# ----------------------------------------------------------------------
def speed_test_via_local(port: int, duration_secs: float = SPEED_TEST_SECS) -> float:
    """经本地 SOCKS5 端口做 HTTP 下载采样, 返回 Mbps; 失败/无效返回 0"""
    proxies = {"http": f"socks5h://{LOCAL_SOCKS_HOST}:{port}",
               "https": f"socks5h://{LOCAL_SOCKS_HOST}:{port}"}
    total = 0
    window_start: Optional[float] = None
    deadline = time.time() + duration_secs + 3
    for url in UPSTREAM_SPEED_URLS:
        if time.time() > deadline:
            break
        try:
            with requests.get(url, stream=True, proxies=proxies, timeout=(6, 10),
                              headers={"User-Agent": "Aura-SpeedTest/1.0"}) as r:
                if r.status_code != 200:
                    continue
                for chunk in r.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    now = time.time()
                    if now > deadline:
                        break
                    if window_start is None:
                        window_start = now
                    total += len(chunk)
                    if total >= SPEED_MIN_USEFUL and now - window_start >= duration_secs:
                        break
            if total >= SPEED_MIN_USEFUL:
                break
        except Exception:
            continue
    if total < SPEED_MIN_USEFUL or window_start is None:
        return 0.0
    secs = max(time.time() - window_start, 0.5)
    return round(total * 8 / secs / 1_000_000, 2)


def probe_alive_via_local(port: int, timeout: float = 8.0) -> bool:
    """链路级活性探测: 经本地 SOCKS5 真实拉一次外网 HTTP 204。

    TCP ping 能通不代表链路可用 (大量订阅节点 TLS/SNI 失效 = 出口黑洞),
    启动后必须经 xray 真实走一次流量才能确认"就绪"。
    """
    proxies = {"http": f"socks5h://{LOCAL_SOCKS_HOST}:{port}",
               "https": f"socks5h://{LOCAL_SOCKS_HOST}:{port}"}
    for url in ("http://www.gstatic.com/generate_204",
                "http://cp.cloudflare.com/generate_204"):
        try:
            r = requests.get(url, proxies=proxies, timeout=timeout,
                             headers={"User-Agent": "Aura/1.0"})
            if r.status_code < 500:
                return True
        except Exception:
            continue
    return False


def check_vpngate_via_local(port: int, timeout: float = 8.0) -> bool:
    """校验经本地 SOCKS5 能否真正拿到 VPN Gate CSV (机场部分出口会返回拦截页)。

    全部官方端点并发竞速, 流式读前 8KB 判断表头, 任一成功即返回, 总耗时约一次 timeout。
    """
    import concurrent.futures

    def _one(url: str) -> bool:
        proxies = {"http": f"socks5h://{LOCAL_SOCKS_HOST}:{port}",
                   "https": f"socks5h://{LOCAL_SOCKS_HOST}:{port}"}
        try:
            with requests.get(url, stream=True, proxies=proxies, timeout=timeout,
                              headers={"User-Agent": "Aura/1.0", "Accept": "text/csv,*/*"}) as r:
                if r.status_code != 200:
                    return False
                buf = b""
                for chunk in r.iter_content(4096):
                    buf += chunk
                    if len(buf) >= 8192 or b"HostName" in buf:
                        break
                return b"HostName" in buf
        except Exception:
            return False

    ex = concurrent.futures.ThreadPoolExecutor(max_workers=len(VPNGATE_OFFICIAL_API_URLS))
    futs = [ex.submit(_one, u) for u in VPNGATE_OFFICIAL_API_URLS]
    ok = False
    try:
        for fut in concurrent.futures.as_completed(futs):
            if fut.result():
                ok = True
                break
    finally:
        # 不等待其他仍在超时的请求 (它们持有独立连接, 直接放弃)
        for f in futs:
            f.cancel()
        ex.shutdown(wait=False)
    return ok


def check_vpngate_tls_via_local(port: int, target_ip: str = "219.100.37.109",
                                target_port: int = 443,
                                timeout: float = 6.0) -> bool:
    """经本地 SOCKS5 对 VPN Gate 节点做【真实】TLS 握手探测。

    用 PySocks + 标准库 ssl 完成完整合法的 TLS 握手 (不要手工拼 ClientHello,
    长度字段错误会导致对端死等并误报"超时")。握手成功即说明该机场出口可真实
    承载 OpenVPN 控制通道。
    """
    import socks as pysocks
    import ssl
    raw = None
    try:
        raw = pysocks.socksocket()
        raw.set_proxy(pysocks.SOCKS5, LOCAL_SOCKS_HOST, port)
        raw.settimeout(timeout)
        raw.connect((target_ip, target_port))
        ctx = ssl._create_unverified_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except Exception:
            pass
        tls = ctx.wrap_socket(raw, server_hostname=None)
        tls.close()
        return True
    except Exception:
        return False
    finally:
        try:
            if raw is not None:
                raw.close()
        except Exception:
            pass


# ----------------------------------------------------------------------
# 自动选优总流程
# ----------------------------------------------------------------------
def auto_select_and_start(url: str,
                          log_cb: Optional[Callable[[str], None]] = None,
                          progress_cb: Optional[Callable[[str], None]] = None
                          ) -> Optional[Dict[str, Any]]:
    """拉取订阅 → 并发测延迟 → 前 N 名真实带宽验证 → 综合选优 → 启动 xray。

    返回选中节点信息 (含 ping_ms / speed_mbps), 全流程失败返回 None。
    在后台线程中调用 (会启停多次 xray 进程, 耗时约 10~60 秒)。
    """
    def log(msg: str):
        logger.info(msg)
        if log_cb:
            log_cb(msg)

    def progress(msg: str):
        if progress_cb:
            progress_cb(msg)

    progress("正在拉取中转订阅...")
    nodes = fetch_subscription(url)
    log(f"[中转] 订阅解析到 {len(nodes)} 个节点, 开始并发延迟测试...")
    progress("并发延迟测试中...")

    alive = ping_all(nodes, progress_cb=lambda d, t: progress(f"延迟测试 {d}/{t}"))
    if not alive:
        log("[中转] 所有节点 TCP 均不可达")
        return None
    log(f"[中转] {len(alive)} 个节点可达, 最优延迟 {alive[0]['ping_ms']}ms")

    manager = XrayManager()
    # 延迟最优的若干候选逐一真实验证; 若都无法穿透到 vpngate 官方源则继续扩大候选
    candidates = alive[:SPEED_CANDIDATES * 2]
    best: Optional[Dict[str, Any]] = None        # 既能测速又能拉官方源的最优
    best_score = -1.0
    fallback: Optional[Dict[str, Any]] = None    # 带宽可用但拉不到官方源的兜底
    fallback_score = -1.0
    gate_ok: Optional[bool] = None  # 订阅内节点共用二跳出口, 穿透性只需检测一次
    tested = 0
    for i, node in enumerate(candidates):
        if best and best["speed_mbps"] >= GOOD_ENOUGH_MBPS and best["ping_ms"] <= GOOD_ENOUGH_PING:
            break
        progress(f"带宽验证 {i+1}/{len(candidates)}: {node['name'][:24]}")
        log(f"[中转] 带宽验证 ({i+1}/{len(candidates)}) {node['name'][:40]} "
            f"@ {node['address']}:{node['port']} ({node['ping_ms']}ms)")
        if not manager.start(node):
            node["speed_mbps"] = 0.0
            continue
        tested += 1
        mbps = speed_test_via_local(manager.socks_port)
        node["speed_mbps"] = mbps
        if mbps <= 0:
            log("[中转]   -> 0.00 Mbps, 跳过")
            if tested >= SPEED_CANDIDATES and not best and fallback:
                break
            continue
        # 机场所有节点共用同一二跳出口, vpngate 可达性整站一致 → 仅在首个有效候选时检测
        if gate_ok is None:
            gate_ok = check_vpngate_via_local(manager.socks_port)
            tls_ok = check_vpngate_tls_via_local(manager.socks_port)
            if gate_ok and tls_ok:
                log("[中转] vpngate HTTP/TLS 双层验证通过 ✓ (该机场可真实连 VPN Gate)")
            elif gate_ok and not tls_ok:
                log("[中转] vpngate HTTP 可穿透但 TLS 握手失败 ⚠️ "
                    "(机场出口被 VPN Gate TLS 层阻断, 建议换中转)")
            elif not gate_ok:
                log("[中转] vpngate HTTP 官方源当前对该中转出口限流/拦截, "
                    "本次仅按带宽选线")
            # 只有 HTTP 和 TLS 双通时才作为 gate_ok=True 加权
            gate_ok = bool(gate_ok and tls_ok)
        node["vg_ok"] = gate_ok
        # 综合分: 带宽为主, 延迟做惩罚
        score = mbps - node["ping_ms"] / 100.0
        log(f"[中转]   -> {mbps:.2f} Mbps, 综合分 {score:.2f}")
        if gate_ok:
            if score > best_score:
                best_score, best = score, dict(node)
        elif score > fallback_score:
            fallback_score, fallback = score, dict(node)
        if tested >= SPEED_CANDIDATES and (best or (gate_ok is False and fallback)):
            break  # 已测满常规候选数, 不再扩大验证

    if not best:
        best = fallback
        if best:
            log("[中转] 官方源暂不可穿透, 已按延迟+带宽选出最优中转节点 (刷新时会自动重试官方源)")
    if not best or best.get("speed_mbps", 0) <= 0:
        manager.stop()
        log("[中转] 候选节点带宽验证均失败, 请检查订阅或网络")
        return None

    # 最终以选中节点重启 (测速循环结束时 xray 可能正跑在非最优候选上)
    if manager.active_node and manager.active_node.get("name") != best.get("name"):
        manager.start(best)
    elif not manager.is_running():
        manager.start(best)

    best["_manager"] = manager
    log(f"[中转] 已自动选择: {best['name']} ({best['ping_ms']}ms / "
        f"{best['speed_mbps']:.2f} Mbps), 本地代理 {manager.local_socks()}")
    return best


# ----------------------------------------------------------------------
# 订阅本地缓存 + RelayManager (快速选线 / 后台全量测速 / 静默切换 / 手选)
# ----------------------------------------------------------------------
import queue

_HK_RE = re.compile(
    r"(?i)香港|🇭🇰|Hong\s*Kong|深港|广港|沪港|京港|(?:^|[\s\-_\[\]\(\)])HK(?:[\s\-_\[\]\(\)]|\d|$)"
)


def is_hk_node(node: Dict[str, Any]) -> bool:
    return bool(_HK_RE.search(node.get("name", "") or ""))


def node_key(node: Dict[str, Any]) -> str:
    return f"{node.get('address', '')}:{node.get('port', '')}"


def node_score(node: Dict[str, Any]) -> float:
    mbps = float(node.get("speed_mbps", 0) or 0)
    ping = int(node.get("ping_ms", 9999))
    if mbps <= 0:
        return -9999.0
    # 香港节点享有额外加权 (+50)，优先选择对日韩/国际出口极其稳定低延迟的香港中转链路
    hk_bonus = 50.0 if is_hk_node(node) else 0.0
    return hk_bonus + mbps - min(ping, 9999) / 100.0


def save_relay_cache(url: str, nodes: List[Dict[str, Any]],
                     selected_key: Optional[str], mode: str):
    """结构化落盘: 订阅地址 / 拉取时间 / 全节点含 ping 与带宽结果 / 当前选择"""
    try:
        RELAY_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = RELAY_CACHE_FILE.with_suffix(".tmp")
        payload = {
            "url": url,
            "fetched_at": int(time.time()),
            "mode": mode,
            "selected_key": selected_key,
            "nodes": nodes,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(RELAY_CACHE_FILE)
    except Exception as e:
        logger.warning("中转订阅缓存写入失败: %s", e)


def load_relay_cache(url: str) -> Optional[Dict[str, Any]]:
    try:
        if not RELAY_CACHE_FILE.exists():
            return None
        data = json.loads(RELAY_CACHE_FILE.read_text(encoding="utf-8"))
        if data.get("url") != url or not data.get("nodes"):
            return None
        return data
    except Exception as e:
        logger.warning("中转订阅缓存读取失败: %s", e)
        return None


class RelayManager:
    """中转节点调度中枢。

    - 启动: 有缓存直接用缓存节点 0 等待拉起 xray, 后台再复测;
      无缓存则拉订阅 → 并发 ping → 优先选香港 <100ms 节点秒级启用。
    - 后台: 单飞 sweep 线程对全部节点重新 ping + 逐节点真实带宽测速
      (独立探测 xray 实例, 不动正式链路), 完成后自动模式下静默切换最优。
    - 手动: 用户在下拉框选节点即进入手动模式, sweep 仍更新数据但不自动切换。
    """

    def __init__(self):
        self.active = XrayManager()          # 正式中转实例
        self.nodes: List[Dict[str, Any]] = []
        self.url: str = ""
        self.mode: str = "auto"              # auto | manual
        self.selected_key: Optional[str] = None

        self._sweep_thread: Optional[threading.Thread] = None
        self._sweeping = False
        self._paused = False                  # connect 期间暂停 sweep, 防止 socks 端口被换
        self._cancel = threading.Event()
        self._lock = threading.RLock()
        self._last_ping_at = 0.0          # 最近一次全量 ping 完成时间 (避免短时间重复测)

        # GUI 回调 (均在后台线程触发, 由 GUI 自行 marshal 回主线程)
        self.on_log: Optional[Callable[[str], None]] = None
        self.on_progress: Optional[Callable[[str], None]] = None
        self.on_nodes_changed: Optional[Callable[[], None]] = None
        self.on_relay_changed: Optional[Callable[[Dict[str, Any]], None]] = None

    # ---------------- 事件 ----------------
    def _log(self, msg: str):
        logger.info(msg)
        try:
            if self.on_log:
                self.on_log(msg)
        except Exception:
            pass

    def _progress(self, msg: str):
        try:
            if self.on_progress:
                self.on_progress(msg)
        except Exception:
            pass

    def _nodes_event(self):
        try:
            if self.on_nodes_changed:
                self.on_nodes_changed()
        except Exception:
            pass

    def _relay_event(self, node: Dict[str, Any]):
        try:
            if self.on_relay_changed:
                self.on_relay_changed(node)
        except Exception:
            pass

    # ---------------- 状态查询 ----------------
    @property
    def is_ready(self) -> bool:
        return self.active.is_running() and self.selected_key is not None

    @property
    def is_healthy(self) -> bool:
        """链路级健康: xray 在跑 + 选中节点延迟探活通过 (ping<9999)。

        缓存热启动可能恢复一个已失效的选中节点 —— xray 本地端口活着但出口是
        黑洞 (实测: is_ready=True 而流量全部超时), UI 必须按 is_healthy 判定
        '中转未就绪', 并自动切到可达节点。
        """
        if not self.is_ready:
            return False
        node = self.selected_node()
        return bool(node) and int(node.get("ping_ms", 9999)) < 9999

    def ensure_healthy(self) -> bool:
        """选中节点不可达时自动切换到已知最优可达节点 (手动模式也强制切换,
        死节点锁定毫无意义)。优先用真实测速验证过的节点 (_best_known)。
        返回最终是否健康。"""
        if self.is_healthy:
            return True
        node = self.selected_node()
        if node and int(node.get("ping_ms", 9999)) >= 9999:
            self._log(t("relay.log.auto_switch_dead", name=node.get("name", "")))
        for pick in (self._best_known(), self.quick_pick()):
            if pick and self._switch_active(pick):
                if self.is_healthy or self.active.is_running():
                    return self.is_healthy or self.active.is_running()
        return self.is_ready  # 退而求其次: 至少进程在跑

    def socks(self) -> Optional[str]:
        return self.active.local_socks() if self.is_ready else None

    def get_node(self, key: Optional[str]) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        return next((n for n in self.nodes if node_key(n) == key), None)

    def selected_node(self) -> Optional[Dict[str, Any]]:
        return self.get_node(self.selected_key)

    def nodes_sorted(self) -> List[Dict[str, Any]]:
        """可达节点按 (香港优先 -> 延迟升序 -> 带宽高者优先并列), 超时节点沉底"""
        alive = [n for n in self.nodes if int(n.get("ping_ms", 9999)) < 9999]
        dead = [n for n in self.nodes if int(n.get("ping_ms", 9999)) >= 9999]
        # 0 表示 HK, 1 表示其他地区; 延迟升序; 带宽降序
        alive.sort(key=lambda n: (0 if is_hk_node(n) else 1, int(n["ping_ms"]), -float(n.get("speed_mbps", 0) or 0)))
        dead.sort(key=lambda n: n.get("name", ""))
        return alive + dead

    def quick_pick(self) -> Optional[Dict[str, Any]]:
        """快速选线: 优先真实测速验证过的节点 (香港节点优先加权);
        无验证数据时优先香港低延迟节点。
        """
        alive = [n for n in self.nodes if int(n.get("ping_ms", 9999)) < 9999]
        if not alive:
            return None
        rated = [n for n in alive if float(n.get("speed_mbps", 0) or 0) > 0]
        if rated:
            rated_hk = [n for n in rated if is_hk_node(n)]
            if rated_hk:
                return max(rated_hk, key=node_score)
            return max(rated, key=node_score)
        alive.sort(key=lambda n: int(n["ping_ms"]))
        hk = next((n for n in alive if is_hk_node(n)
                   and int(n["ping_ms"]) <= QUICK_PING_HK_LIMIT), None)
        if hk:
            return hk
        return alive[0]

    # ---------------- 正式链路切换 ----------------
    def _switch_active(self, node: Dict[str, Any]) -> bool:
        # 任何路径调用 _switch_active 都要尊重 pause: connect_node 期间绝对不能换 socks 端口。
        if self._paused:
            logger.info("relay paused (tunnel active), _switch_active blocked for %s",
                        node_key(node))
            return False
        ok = self.active.start(node)
        if not ok:
            return False
        self.selected_key = node_key(node)
        save_relay_cache(self.url, self.nodes, self.selected_key, self.mode)
        self._relay_event(node)
        return True

    def select_manual(self, key: str) -> bool:
        """用户手动选择节点 → 进入手动模式 (后台测速不再自动切换)"""
        if self._paused:
            self._log("[中转] 当前连接进行中, 暂时跳过手动选线")
            return False
        node = self.get_node(key)
        if not node:
            return False
        self.mode = "manual"
        self._log(t("relay.log.manual", name=node.get("name", "")))
        if not self._switch_active(node):
            self._log(t("relay.start_failed"))
            return False
        return True

    def set_auto_mode(self):
        """恢复自动模式: 立即按当前已知指标切到最优 (若更优)"""
        self.mode = "auto"
        best = self._best_known()
        cur = self.selected_node()
        if not self._paused and best and (not cur or node_score(best) > node_score(cur) + 1.0):
            self._switch_active(best)
        else:
            if self._paused:
                logger.info("set_auto_mode: relay paused, skip switch")
            self._relay_event(cur or {})

    def _best_known(self) -> Optional[Dict[str, Any]]:
        rated = [n for n in self.nodes if float(n.get("speed_mbps", 0) or 0) > 0]
        if rated:
            return max(rated, key=node_score)
        return self.quick_pick()

    # ---------------- 启动: 缓存优先 ----------------
    def start_from_cache(self, url: str) -> bool:
        """热启动: 用本地缓存 0 等待恢复正式链路; 随后后台复测。返回是否成功。"""
        data = load_relay_cache(url)
        if not data:
            return False
        self.url = url
        self.nodes = data.get("nodes", [])
        self.mode = data.get("mode", "auto")
        _kill_orphan_xray()
        node = self.get_node(data.get("selected_key")) or self._best_known()
        # 缓存恢复的选中节点可能早已失效 (ping=9999 出口黑洞): 直接跳到已知最优,
        # 避免热启动后 is_ready=True 但链路不通的"假就绪"状态。
        if node and int(node.get("ping_ms", 9999)) >= 9999:
            better = self._best_known()
            if better and int(better.get("ping_ms", 9999)) < 9999:
                self._log(t("relay.log.cache_node_dead", name=node.get("name", "")))
                node = better
        if not node or not self._switch_active(node):
            # 首选节点拉起失败 (xray 未就绪等): 换已知最优再试一次, 不直接放弃
            alt = self._best_known()
            if not alt or alt is node or not self._switch_active(alt):
                return False
            node = alt
        # 链路级活性验证: TCP ping 通 ≠ 出口可用 (TLS/SNI 失效的节点是黑洞)。
        # 经 xray 真实拉一次 HTTP 204; 失败则逐个尝试候选, 最多 3 个。
        socks = self.active.local_socks()
        if not probe_alive_via_local(int(socks.split(":")[1])):
            self._log(t("relay.log.probe_fail", name=node.get("name", "")))
            tried = {node_key(node)}
            candidates = [n for n in self.nodes_sorted()
                          if int(n.get("ping_ms", 9999)) < 9999
                          and node_key(n) not in tried][:3]
            for cand in candidates:
                if self._switch_active(cand):
                    socks = self.active.local_socks()
                    if probe_alive_via_local(int(socks.split(":")[1])):
                        node = cand
                        self._log(t("relay.log.probe_ok", name=cand.get("name", "")))
                        break
                    tried.add(node_key(cand))
            else:
                # 全部候选都黑洞: 保底恢复第一个节点 (xray 进程至少在跑,
                # sweep 后台测速完成后会自动切到真实可用节点)
                self._switch_active(node)
        ping = node.get("ping_ms", 0)
        self._log(t("relay.cache_restored", name=node.get("name", ""), ping=ping))
        # 缓存已有完整 ping/测速数据: 启动只跑一轮后台测速补充新数据,
        # 不重复全量 ping (reping=False); 用户手动『更新中转订阅』才全量重测。
        self.start_sweep(reping=False)
        return True

    def refresh(self, url: str) -> bool:
        """冷启动 / 手动『更新中转订阅』: 重新拉订阅 → ping → 快速选线 → 后台测速。"""
        # 终止旧 sweep, 避免它操作即将被替换的节点列表
        self._cancel.set()
        self._join_sweep(timeout=15)

        self.url = url
        self._progress(t("relay.fetching"))
        try:
            nodes = fetch_subscription(url)
        except Exception as e:
            self._log(f"[中转] 订阅拉取失败: {e}")
            return False
        for n in nodes:
            n.setdefault("ping_ms", 9999)
            n.setdefault("speed_mbps", 0.0)
        self.nodes = nodes
        save_relay_cache(url, nodes, None, self.mode)

        self._log(t("relay.log.parsed", n=len(nodes)))
        self._ping_with_progress()
        alive = [n for n in nodes if n["ping_ms"] < 9999]
        if not alive:
            self._log(t("relay.log.all_dead"))
            return False
        self._log(t("relay.log.alive", alive=len(alive), total=len(nodes),
                    ping=alive[0]["ping_ms"]))

        _kill_orphan_xray()
        pick = self.quick_pick()
        if not pick or not self._switch_active(pick):
            self._log(t("relay.start_failed"))
            return False
        if is_hk_node(pick) and pick["ping_ms"] <= QUICK_PING_HK_LIMIT:
            self._log(t("relay.log.quick_pick", name=pick["name"], ping=pick["ping_ms"]))
        else:
            self._log(t("relay.log.quick_fallback", name=pick["name"]))
        # 本轮订阅刚做完全量 ping, sweep 直接进入测速阶段, 不再重复测延迟
        self.start_sweep(reping=False)
        return True

    def ensure_boot(self, url: str) -> bool:
        """GUI 启动入口: 先尝试缓存秒启, 无缓存则完整拉取。"""
        if self.start_from_cache(url):
            return True
        self._log(t("relay.no_cache"))
        return self.refresh(url)

    # ---------------- 后台全量测速 (单飞 + 可取消) ----------------
    PING_FRESH_SECS = 120  # 全量 ping 结果在此时长内视为新鲜, sweep 不再重复 ping

    def start_sweep(self, reping: Optional[bool] = None) -> bool:
        """启动一轮后台巡检 (单次: ping -> 全量测速 -> 选优切换, 跑完即止)。

        reping: 是否在测速前重新全量 ping。
                None = 仅当上一次全量 ping 超过 PING_FRESH_SECS 才重测;
                True/False = 强制重测/跳过。
        单飞: 已有一轮在跑时直接返回 False。
        暂停: 若 relay 当前正在被 OpenVPN 隧道使用 (pause_sweep 标记),
              则放弃这轮巡检 (返回 False), 等隧道释放后 refresh() 会重新触发。
        """
        with self._lock:
            if getattr(self, "_paused", False):
                logger.info("relay sweep paused (active tunnel), skipping")
                return False
            if self._sweeping and self._sweep_thread and self._sweep_thread.is_alive():
                return False
            if reping is None:
                reping = (time.time() - self._last_ping_at) > self.PING_FRESH_SECS
            self._cancel = threading.Event()
            th = threading.Thread(target=self._sweep_worker, args=(bool(reping),),
                                  daemon=True, name="relay-sweep")
            self._sweep_thread = th
            self._sweeping = True
            th.start()
            return True

    def _join_sweep(self, timeout: float = 2.0):
        th = self._sweep_thread
        if th and th.is_alive():
            th.join(timeout=timeout)

    def shutdown(self):
        self._cancel.set()
        try:
            self.active.stop()
        except Exception:
            pass

    def _ping_with_progress(self):
        def _cb(done, total):
            if done % 16 == 0 or done == total:
                self._progress(t("relay.pinging", done=done, total=total))
                self._nodes_event()

        ping_all(self.nodes, progress_cb=_cb)
        self._last_ping_at = time.time()
        self._nodes_event()

    def _sweep_worker(self, reping: bool = True):
        """一轮完整后台巡检 (仅执行一次, 不会循环): ping 全量 -> 并发探测测速
        -> 自动模式静默切换最优。

        任何退出路径 (完成/失败/取消) 都会复位 _sweeping, 不会永久占锁。
        """
        try:
            # 1) 必要时重新测延迟 (冷启动用缓存时数据可能已过期;
            #    refresh() 刚测完则跳过, 避免同一批节点短时间内重复测延迟)
            if reping:
                self._ping_with_progress()
            else:
                self._log(t("relay.log.speed_only"))
            if self._cancel.is_set():
                return

            # 2) 正式链路挂了 / 选中节点已不可达 → 自动模式立即换一个
            #    但若 connect_node 已标记 pause (relay 正在被隧道使用), 放弃切换。
            cur = self.selected_node()
            if self.mode == "auto":
                cur_dead = (cur is None or cur.get("ping_ms", 9999) >= 9999
                            or not self.active.is_running())
                if cur_dead and not self._paused:
                    pick = self.quick_pick()
                    if pick and (not cur or node_key(pick) != node_key(cur)):
                        self._switch_active(pick)

            # 3) 全量真实带宽测速 (独立探测实例, 不碰正式链路)
            # 严格优先测试香港节点: 香港节点排在队列最前端优先测试，让最优中转秒级就绪
            targets = [n for n in self.nodes if n.get("ping_ms", 9999) < 9999]
            targets.sort(key=lambda n: (0 if is_hk_node(n) else 1, int(n.get("ping_ms", 9999))))
            total = len(targets)
            tasks: "queue.Queue[Dict[str, Any]]" = queue.Queue()
            for n in targets:
                tasks.put(n)
            done_box = {"n": 0}

            def _probe_worker(wid: int):
                probe = XrayManager(tag=f"probe{wid}")
                while not self._cancel.is_set():
                    if self._paused:
                        time.sleep(0.5)
                        continue
                    try:
                        node = tasks.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        if probe.start(node, base_port=28100 + wid * 10):
                            mbps = speed_test_via_local(probe.socks_port, SWEEP_TEST_SECS)
                            node["speed_mbps"] = mbps
                            probe.stop()
                            logger.debug("中转后台测速: %s -> %.2f Mbps", node.get("name", "")[:36], mbps)
                    except Exception:
                        pass
                    finally:
                        done_box["n"] += 1
                        d = done_box["n"]
                        # 节流: 每 4 个节点才推送一次进度/刷新事件, 大幅减少跨线程 UI 调度
                        if d % 4 == 0 or d == total:
                            self._progress(t("relay.sweeping", done=d, total=total,
                                             name=node.get("name", "")[:18]))
                            self._nodes_event()
                        if d % 8 == 0:
                            save_relay_cache(self.url, self.nodes,
                                             self.selected_key, self.mode)
                try:
                    probe.stop()
                except Exception:
                    pass

            with concurrent.futures.ThreadPoolExecutor(max_workers=SWEEP_WORKERS) as ex:
                futs = [ex.submit(_probe_worker, i + 1) for i in range(SWEEP_WORKERS)]
                concurrent.futures.wait(futs)
            save_relay_cache(self.url, self.nodes, self.selected_key, self.mode)
            self._log(t("relay.log.cache_save"))
            if self._cancel.is_set() or self._paused:
                return

            # 4) 自动模式: 综合选优, 对前 3 名做 vpngate 穿透校验后静默切换
            if self.mode != "auto":
                self._log(t("relay.log.sweep_complete"))
                self._nodes_event()
                return
            rated = sorted((n for n in self.nodes if float(n.get("speed_mbps", 0) or 0) > 0),
                           key=node_score, reverse=True)
            if not rated or self._paused:
                self._log(t("relay.log.sweep_complete"))
                self._nodes_event()
                return
            chosen = rated[0]
            gate = XrayManager(tag="gate")
            gate_ok = False
            for cand in rated[:3]:
                if self._cancel.is_set() or self._paused:
                    return
                if (gate.start(cand, base_port=28190)
                        and check_vpngate_via_local(gate.socks_port)
                        and check_vpngate_tls_via_local(gate.socks_port)):
                    chosen = cand
                    gate_ok = True
                    break
            gate.stop()
            if not gate_ok:
                self._log(t("relay.log.gate_fail"))

            cur = self.selected_node()
            # 若 connect_node 已标记 pause (relay 正在被隧道使用), 放弃本次静默切换,
            # 避免把 OpenVPN 正在使用的 socks 端口背后 kill 掉导致链路卡死。
            if not self._paused and (not cur or node_key(chosen) != node_key(cur)):
                cur_score = node_score(cur) if cur else -1e9
                if node_score(chosen) > cur_score + 1.0 and self._switch_active(chosen):
                    self._log(t("relay.log.switch", name=chosen.get("name", ""),
                                ping=chosen.get("ping_ms", 0),
                                mbps=chosen.get("speed_mbps", 0)))
                else:
                    self._progress(t("relay.sweep_done_keep"))
            else:
                self._progress(t("relay.sweep_done_keep"))
            self._log(t("relay.log.sweep_complete"))
            self._nodes_event()
        except Exception as e:
            logger.exception("后台测速线程异常: %s", e)
        finally:
            with self._lock:
                self._sweeping = False

    # ---- 连接期间暂停后台巡检 (避免 race: connect_node 读到 socks 端口后 sweep 换节点) ----
    def pause_sweep(self):
        """标记当前 socks 端口为 '使用中', 后续 start_sweep 会先等待它释放"""
        with self._lock:
            self._paused = True

    def resume_sweep(self):
        """连接结束后释放 pause, 允许后续 sweep 正常开始"""
        with self._lock:
            self._paused = False
