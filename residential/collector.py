"""
Residential IP Pool Middleware - Collector & Parser
采集与清洗模块：从公开数据源、镜像站抓取节点增量切片，解析 CSV、提取 OpenVPN 配置并归一化
"""

import asyncio
import base64
import re
import time
import urllib.request
from typing import List, Tuple
from .models import ResidentialNode, country_code_to_flag, COUNTRY_CN_NAMES

try:
    import requests
except ImportError:
    requests = None


POISONED_IPS = {
    "54.76.135.1", "77.4.7.92", "118.5.49.6", "188.5.4.96", "197.4.4.12",
    "253.157.14.165", "49.2.123.56", "23.89.5.60", "249.129.46.48",
    "222.110.236.72", "189.163.17.5"
}


class NodeCollector:
    def __init__(self, sources: List[str] = None):
        self.sources = sources or [
            "http://www.vpngate.net/api/iphone/",
            "https://www.vpngate.net/api/iphone/"
        ]

    async def fetch_all(self, custom_sources: List[str] = None, burst_count: int = 3) -> List[ResidentialNode]:
        """
        异步高并发多突发采样拉取所有数据源并进行去重归一化。
        通过时间切片突发参数突破单次采样限制，最大化捕获全网活跃住宅节点与不同国家。
        """
        urls = custom_sources or self.sources
        all_nodes: List[ResidentialNode] = []
        seen_ids = set()

        tasks = []
        for url in urls:
            base_url = url.strip()
            if not base_url:
                continue
            # 对每个数据源发起多批次突发并发请求，携带防缓存时间切片参数
            for b in range(burst_count):
                sep = "&" if "?" in base_url else "?"
                burst_url = f"{base_url}{sep}_burst={b}&_t={int(time.time() * 1000)}"
                tasks.append(asyncio.to_thread(self._fetch_sync, burst_url))

        # 全部突发并发抓取
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, list):
                for n in r:
                    if n.node_id not in seen_ids:
                        seen_ids.add(n.node_id)
                        all_nodes.append(n)
            elif isinstance(r, Exception):
                print(f"[Collector] 突发采样抓取异常: {r}")

        return all_nodes

    def _get_proxy(self):
        try:
            from web.config_mgr import config_mgr
            front_proxy = config_mgr.get_config().get("network", {}).get("front_proxy", "").strip()
            if front_proxy:
                p_url = front_proxy
                if p_url.startswith("socks5://"):
                    p_url = "socks5h://" + p_url[len("socks5://"):]
                elif p_url.startswith("socks4://"):
                    p_url = "socks4a://" + p_url[len("socks4://"):]
                return {"http": p_url, "https": p_url}
        except Exception:
            pass
        return None

    def _fetch_sync(self, url: str) -> List[ResidentialNode]:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        proxies = self._get_proxy()
        if requests is not None:
            try:
                resp = requests.get(url, headers=headers, timeout=15, proxies=proxies)
                if resp.status_code == 200:
                    return self._parse_csv_content(resp.text)
            except Exception as e:
                print(f"[Collector] requests 抓取异常 {url}: {e}")

        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            content = resp.read().decode("utf-8", errors="ignore")
            return self._parse_csv_content(content)

    def _parse_csv_content(self, text: str) -> List[ResidentialNode]:
        nodes: List[ResidentialNode] = []
        lines = text.splitlines()
        now = int(time.time())

        for line in lines:
            line = line.strip()
            if not line or line.startswith("*") or line.startswith("#"):
                continue

            parts = line.split(",")
            if len(parts) >= 15:
                hostname = parts[0].strip()
                ip = parts[1].strip()
                try:
                    score = int(parts[2].strip() or 0)
                except Exception:
                    score = 0
                try:
                    raw_ping = int(parts[3].strip() or 999)
                except Exception:
                    raw_ping = 999
                try:
                    speed_bps = int(parts[4].strip() or 0)
                    speed_mbps = round(speed_bps / 1_000_000, 2)
                except Exception:
                    speed_bps = 0
                    speed_mbps = 0.0

                country_long = parts[5].strip()
                country_code = parts[6].strip().upper()
                try:
                    sessions = int(parts[7].strip() or 0)
                except Exception:
                    sessions = 0
                try:
                    uptime_ms = int(parts[8].strip() or 0)
                    uptime_hours = round(uptime_ms / (1000 * 3600), 1)
                except Exception:
                    uptime_hours = 0.0

                operator = parts[12].strip()
                message = parts[13].strip()
                ovpn_b64 = parts[14].strip()

                # 硬校验：必须具备有效的 OpenVPN Base64 配置，且必须包含有效端口与协议
                if not ovpn_b64 or len(ovpn_b64) < 100:
                    continue

                remote_host, port, proto = self._extract_remote_port_proto(ovpn_b64, default_port=443)
                if not ip or port <= 0 or port > 65535 or not proto:
                    continue

                # 权威 IP 校验：如果配置内的 remote 是具体 IPv4，以配置内真实 IP 为最终准则
                if remote_host and re.match(r"^\d+\.\d+\.\d+\.\d+$", remote_host):
                    ip = remote_host

                # 坚决剔除 GFW 投毒特征虚假 IP
                if ip in POISONED_IPS or remote_host in POISONED_IPS:
                    continue

                country_flag = country_code_to_flag(country_code)
                country_name_cn = COUNTRY_CN_NAMES.get(country_code, country_long)
                ddns_domain = f"{hostname}.opengw.net" if hostname else ""

                # 零信任准入：新抓取节点严禁默认存活，延迟设为 9999，绝不采信 CSV 虚假的 1ms
                node = ResidentialNode(
                    node_id=f"{ip}:{port}",
                    ip=ip,
                    port=port,
                    country_code=country_code,
                    country_name=country_long,
                    country_name_cn=country_name_cn,
                    country_flag=country_flag,
                    protocol=proto,
                    score=score,
                    ping_ms=9999,
                    speed_bps=speed_bps,
                    speed_mbps=speed_mbps,
                    sessions=sessions,
                    uptime_hours=uptime_hours,
                    operator=operator,
                    message=message,
                    ovpn_config_base64=ovpn_b64,
                    is_alive=False,
                    fail_count=0,
                    first_seen=now,
                    last_seen=now,
                    last_probe_time=0,
                    net_type="residential",
                    hostname=hostname,
                    ddns_domain=ddns_domain
                )
                nodes.append(node)

        return nodes

    def _extract_remote_port_proto(self, ovpn_b64: str, default_port: int = 443) -> Tuple[str, int, str]:
        """从 OpenVPN Base64 配置中解析实际远程 IP/主机名、端口与协议"""
        remote_host = ""
        port = default_port
        proto = "tcp"
        if not ovpn_b64:
            return "", 0, ""
        try:
            ovpn_text = base64.b64decode(ovpn_b64).decode("utf-8", errors="ignore")
            m_remote = re.search(r"remote\s+([^\s]+)\s+(\d+)", ovpn_text)
            if m_remote:
                remote_host = m_remote.group(1).strip()
                port = int(m_remote.group(2).strip())
            else:
                return "", 0, ""
            m_proto = re.search(r"proto\s+(udp|tcp)", ovpn_text, re.IGNORECASE)
            if m_proto:
                proto = m_proto.group(1).lower()
        except Exception:
            return "", 0, ""
        return remote_host, port, proto
