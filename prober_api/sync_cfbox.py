import json
import os
import re
import time
import hashlib
import urllib.parse
import socket
import ssl
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, Tuple, List, Optional
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "prober_config.json"
TESTED_POOL_PATH = BASE_DIR / "tested_pool.txt"

ssl_ctx = ssl.create_default_context()
ssl_ctx.check_hostname = False
ssl_ctx.verify_mode = ssl.CERT_NONE

CF_TLS_PORTS = {443, 8443, 2053, 2083, 2087, 2096}


def get_sync_proxies() -> Optional[Dict[str, str]]:
    """获取同步所需的前置代理配置，自动兼容宿主机与容器网络"""
    try:
        from web.github_sync import get_proxy
        p = get_proxy()
        if p:
            return p
    except Exception:
        pass
    try:
        from residential.prober import get_front_proxy
        fp = get_front_proxy()
        if fp:
            if fp.startswith("socks5://"):
                fp = "socks5h://" + fp[len("socks5://"):]
            elif fp.startswith("socks4://"):
                fp = "socks4a://" + fp[len("socks4://"):]
            return {"http": fp, "https": fp}
    except Exception:
        pass
    try:
        for cfg_p in [
            Path("data/config.json"),
            Path("/app/data/config.json"),
            Path(r"C:\Tools2\freesub\data\config.json")
        ]:
            if cfg_p.exists():
                with open(cfg_p, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    p_url = cfg.get("network", {}).get("front_proxy", "").strip()
                    if p_url:
                        if p_url.startswith("socks5://"):
                            p_url = "socks5h://" + p_url[len("socks5://"):]
                        elif p_url.startswith("socks4://"):
                            p_url = "socks4a://" + p_url[len("socks4://"):]
                        return {"http": p_url, "https": p_url}
    except Exception:
        pass
    return None


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Any] = None,
    timeout: float = 20.0
) -> Tuple[int, str, Dict[str, str]]:
    """
    统一 HTTP 请求客户端，支持 GET / POST / DELETE / PUT，
    自动支持 JSON、字符串或表单，返回 (status_code, response_text, response_headers)。
    自动挂载前置代理并伪装标准浏览器 User-Agent，确保穿透 GFW 与 Cloudflare WAF。
    """
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    if headers:
        req_headers.update(headers)

    method = method.upper()
    proxies = get_sync_proxies()

    # 优先使用 requests
    try:
        import requests
        req_data = None
        req_json = None
        if isinstance(payload, (dict, list)):
            req_json = payload
        elif isinstance(payload, str):
            req_data = payload.encode("utf-8")
        elif isinstance(payload, bytes):
            req_data = payload

        resp = requests.request(
            method,
            url,
            headers=req_headers,
            data=req_data,
            json=req_json,
            proxies=proxies,
            timeout=timeout,
            allow_redirects=True
        )
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        if "auth" in resp.cookies and "set-cookie" not in resp_headers:
            resp_headers["set-cookie"] = f"auth={resp.cookies['auth']}"
        elif "auth" in resp.cookies and "auth=" not in resp_headers.get("set-cookie", ""):
            resp_headers["set-cookie"] = f"auth={resp.cookies['auth']}; " + resp_headers.get("set-cookie", "")
        return resp.status_code, resp.text, resp_headers
    except ImportError:
        pass
    except Exception as req_err:
        pass

    # 降级使用 httpx
    try:
        import httpx
        httpx_proxy = None
        if proxies:
            httpx_proxy = proxies.get("https") or proxies.get("http")
        with httpx.Client(timeout=timeout, follow_redirects=True, proxy=httpx_proxy) as client:
            if isinstance(payload, (dict, list)):
                resp = client.request(method, url, json=payload, headers=req_headers)
            elif isinstance(payload, str):
                resp = client.request(method, url, content=payload.encode("utf-8"), headers=req_headers)
            elif isinstance(payload, bytes):
                resp = client.request(method, url, content=payload, headers=req_headers)
            else:
                resp = client.request(method, url, headers=req_headers)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status_code, resp.text, resp_headers
    except (ImportError, Exception):
        pass

    # 降级使用 urllib
    try:
        import urllib.request
        import urllib.error

        handlers = []
        if proxies and ("http" in proxies or "https" in proxies):
            p_url = proxies.get("https") or proxies.get("http")
            handlers.append(urllib.request.ProxyHandler({"http": p_url, "https": p_url}))
        opener = urllib.request.build_opener(*handlers)

        req_data = None
        if isinstance(payload, (dict, list)):
            req_data = json.dumps(payload).encode("utf-8")
            if "content-type" not in [k.lower() for k in req_headers]:
                req_headers["Content-Type"] = "application/json"
        elif isinstance(payload, str):
            req_data = payload.encode("utf-8")
        elif isinstance(payload, bytes):
            req_data = payload

        req = urllib.request.Request(
            url,
            data=req_data,
            headers=req_headers,
            method=method
        )
        try:
            with opener.open(req, timeout=timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                return response.status, body, resp_headers
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            resp_headers = {k.lower(): v for k, v in e.headers.items()}
            return e.code, body, resp_headers
        except Exception as e:
            return 500, str(e), {}
    except Exception as e:
        return 500, str(e), {}


def http_post_json(url: str, payload: Any, timeout: float = 15.0) -> Tuple[int, str]:
    """向后兼容旧接口"""
    status, text, _ = http_request("POST", url, headers={"Content-Type": "application/json"}, payload=payload, timeout=timeout)
    return status, text


def load_prober_config() -> Dict[str, Any]:
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[Channel Sync] 加载配置文件失败: {e}")
    return {}


def save_prober_config(data: Dict[str, Any]) -> bool:
    try:
        cfg = load_prober_config()
        cfg.update(data)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=4)
        return True
    except Exception as e:
        print(f"[Channel Sync] 保存配置文件失败: {e}")
        return False


def normalize_cfbox_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """
    检查并规范化多实例结构（兼容单实例与多实例配置）。
    保证每个实例都包含 channel_type（默认 cfbox）。
    """
    cfbox_sync = cfg.get("cfbox_sync", {})
    if not isinstance(cfbox_sync, dict):
        cfbox_sync = {}

    if "instances" in cfbox_sync and isinstance(cfbox_sync["instances"], list):
        if "global_enabled" not in cfbox_sync:
            cfbox_sync["global_enabled"] = cfbox_sync.get("enabled", True)
        if "concurrency" not in cfbox_sync:
            cfbox_sync["concurrency"] = 5
        # 补全 channel_type 默认值
        for item in cfbox_sync["instances"]:
            if "channel_type" not in item or not item["channel_type"]:
                item["channel_type"] = "cfbox"
        return cfbox_sync

    instances = []
    old_url = cfbox_sync.get("url", "").strip()
    old_uuid = cfbox_sync.get("uuid", "").strip()
    if old_url or old_uuid:
        instances.append({
            "id": "cfbox_default",
            "name": "主力 CFBox 节点",
            "channel_type": "cfbox",
            "enabled": cfbox_sync.get("enabled", True),
            "url": old_url,
            "uuid": old_uuid,
            "custom_path": cfbox_sync.get("custom_path", "").strip(),
            "admin_password": "",
            "max_nodes": cfbox_sync.get("max_nodes", 499),
            "default_per_country": int(cfbox_sync.get("default_per_country", 0)),
            "country_rules": cfbox_sync.get("country_rules", {}),
            "last_sync_time": "",
            "last_sync_status": "idle",
            "last_sync_msg": ""
        })

    new_cfbox_sync = {
        "global_enabled": cfbox_sync.get("enabled", True),
        "concurrency": 5,
        "instances": instances
    }
    cfg["cfbox_sync"] = new_cfbox_sync
    save_prober_config(cfg)
    return new_cfbox_sync


def parse_country_code(node_line: str) -> str:
    """
    从节点备注中提取国家代码。
    节点格式示例：
        104.16.1.1:443#[HK 香港 13.5ms]
        1.2.3.4:443#[US 美国 20ms]
    """
    m = re.search(r'#\[([A-Z]{2})\b', node_line)
    if m:
        return m.group(1)
    m2 = re.search(r'#([A-Z]{2})\b', node_line)
    if m2:
        return m2.group(1)
    return "XX"


def parse_node_info(node_line: str) -> Dict[str, Any]:
    """
    解析类似 "104.16.1.1:443#[HK 香港 13.5ms]" 的节点行为结构化数据。
    返回: {"ip": "104.16.1.1", "port": 443, "name": "HK 香港 13.5ms", "raw": node_line}
    """
    parts = node_line.split("#", 1)
    addr = parts[0].strip()
    tag = parts[1].strip() if len(parts) > 1 else ""
    if tag.startswith("[") and tag.endswith("]"):
        tag = tag[1:-1].strip()

    port = 443
    ip = addr
    if ":" in addr:
        ip_part, port_part = addr.rsplit(":", 1)
        if port_part.isdigit():
            port = int(port_part)
            ip = ip_part.strip("[]")

    return {
        "ip": ip,
        "port": port,
        "name": tag or f"{ip}:{port}",
        "raw": node_line
    }


def apply_country_rules(
    nodes: List[str],
    default_per_country: int = 0,
    country_rules: Dict[str, int] = None,
    max_nodes: int = 0,
    selected_countries: List[str] = None
) -> List[str]:
    """对已按延迟正序排列的节点列表，按国家配额规则筛选。
    selected_countries: 国家白名单 (ISO-2 大写)。若非空，只有列表内的国家才会被推送，
    未列入的国家一律视为 cap=-1 被排除（优先级高于 default_per_country）。
    """
    if country_rules is None:
        country_rules = {}

    rules = {k.upper(): v for k, v in country_rules.items()}

    # 国家白名单：非空时收窄到白名单，不在白名单的国家直接排除
    # 兼容旧数据: 提取 ISO-2 代码 ("US 美国" → "US", "US" → "US")
    whitelist: Optional[set] = None
    if selected_countries:
        whitelist = set()
        for c in selected_countries:
            c = c.strip().upper()
            m = re.match(r'^([A-Z]{2})\b', c)
            whitelist.add(m.group(1) if m else c)

    if default_per_country == 0 and not rules and whitelist is None:
        return nodes[:max_nodes] if max_nodes > 0 else nodes

    country_count: Dict[str, int] = defaultdict(int)
    result: List[str] = []

    for node in nodes:
        cc = parse_country_code(node)

        # 白名单过滤（优先）
        if whitelist is not None and cc not in whitelist:
            continue

        cap = rules[cc] if cc in rules else default_per_country

        if cap == -1:
            continue
        if cap > 0 and country_count[cc] >= cap:
            continue

        result.append(node)
        country_count[cc] += 1

        if max_nodes > 0 and len(result) >= max_nodes:
            break

    return result


def get_target_sni_for_instance(inst: Dict[str, Any], global_cfg: Optional[Dict[str, Any]] = None) -> str:
    """获取实例推送时所绑定的目标 SNI / Host"""
    if global_cfg is None:
        global_cfg = load_prober_config()
    custom_sni = (global_cfg.get("probe_sni") or "").strip()
    if custom_sni:
        return custom_sni
    url = inst.get("url", "").strip()
    if url:
        domain = url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0]
        if domain and not domain.endswith(".workers.dev") and not domain.endswith(".pages.dev"):
            return domain
    return "cloudflare.com"


def verify_single_candidate(node_line: str, sni: str = "speed.cloudflare.com", timeout: float = 1.5, max_latency: float = 1200.0) -> Tuple[bool, str, float]:
    """
    针对目标 SNI 发起真实 TLS 握手与 HTTP 探针，
    必须校验为真正的 Cloudflare 边缘节点 (含 colo= / cf-ray / server: cloudflare) 且延迟 <= max_latency，
    有效过滤 GFW RST (WinError 10054)、超时、非 CF 网站服务器以及晚高峰延迟超标节点。
    返回 (is_ok, node_line, latency_ms)
    """
    info = parse_node_info(node_line)
    ip = info["ip"]
    port = info["port"]
    if port not in CF_TLS_PORTS:
        return False, node_line, -1.0

    t0 = time.time()
    try:
        s = socket.create_connection((ip, port), timeout=timeout)
        ss = ssl_ctx.wrap_socket(s, server_hostname=sni)
        ss.settimeout(timeout)
        req = f"GET /cdn-cgi/trace HTTP/1.1\r\nHost: {sni}\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n".encode()
        ss.sendall(req)
        resp = ss.recv(1024)
        lat = (time.time() - t0) * 1000
        try:
            ss.close()
        except Exception:
            pass
        data_lower = resp.lower()
        is_cf = (b"colo=" in resp or b"server: cloudflare" in data_lower or b"cf-ray:" in data_lower)
        if is_cf and lat <= max_latency:
            return True, node_line, lat
        return False, node_line, -1.0
    except Exception:
        return False, node_line, -1.0

def sanitize_node_line(node_line: str) -> str:
    """
    在同步推送前对节点执行物理法规与域名特征终审纠正：
    1. 域名顶级国别识别：.com.hk, sasa.com -> HK, .tw -> TW, .vn -> VN, .jp -> JP, .sg -> SG 等
    2. 光速物理铁律：中国直连实测 RTT < 85ms 绝对不可能跨洋至加拿大/美国/欧洲等远距离国家，强制归正为 [HK 香港]
    """
    if not node_line or "#" not in node_line:
        return node_line
    addr, tag = node_line.split("#", 1)
    host = addr.split(":")[0].strip().lower()

    # 严格过滤已知非 Cloudflare 伪造域名与被 GFW 深度 RST 污染的公共 CDN 域名 (如 cdn.jsdelivr.net)
    BLOCKED_DOMAINS = {
        "crcldu.com", "baqend.com", "33across.com", "3shape.com",
        "contentstack.io", "fctables.com", "ably.net", "shoplazza.com",
        "cdn.jsdelivr.net"
    }
    if host in BLOCKED_DOMAINS:
        return ""

    # 严格过滤触发 Cloudflare Error 1034 (Edge IP Restricted 限制自定域名反代) 的受限网段
    if host.startswith("172.66.") or host.startswith("162.159."):
        return ""

    # 提取延迟
    m_lat = re.search(r'(\d+(?:\.\d+)?)\s*ms', tag)
    lat = float(m_lat.group(1)) if m_lat else 9999.0
    lat_suffix = f" {lat:.2f}ms]" if m_lat else "]"

    # 域名特征优先
    domain_cc, domain_cname = None, None
    if host.endswith(".hk") or ".com.hk" in host or "sasa.com" in host:
        domain_cc, domain_cname = "HK", "香港"
    elif host.endswith(".tw") or ".com.tw" in host:
        domain_cc, domain_cname = "TW", "台湾"
    elif host.endswith(".mo") or ".com.mo" in host:
        domain_cc, domain_cname = "MO", "澳门"
    elif host.endswith(".jp") or ".co.jp" in host:
        domain_cc, domain_cname = "JP", "日本"
    elif host.endswith(".sg") or ".com.sg" in host:
        domain_cc, domain_cname = "SG", "新加坡"
    elif host.endswith(".kr") or ".co.kr" in host:
        domain_cc, domain_cname = "KR", "韩国"
    elif host.endswith(".vn") or ".com.vn" in host:
        domain_cc, domain_cname = "VN", "越南"
    elif host.endswith(".th") or ".co.th" in host:
        domain_cc, domain_cname = "TH", "泰国"
    elif host.endswith(".my") or ".com.my" in host:
        domain_cc, domain_cname = "MY", "马来西亚"

    if domain_cc:
        return f"{addr}#[{domain_cc} {domain_cname}{lat_suffix}"

    # 光速物理铁律
    DISTANT = {
        "CA", "US", "MX", "BR", "AR", "CL", "CO", "PE",
        "GB", "DE", "FR", "NL", "RU", "IT", "ES", "SE", "PL", "CH", "FI", "NO", "DK",
        "IE", "AT", "BE", "CZ", "RO", "GR", "PT", "HU", "UA", "BG", "SK", "HR",
        "ZA", "EG", "KE", "NG", "SC", "MU", "AU", "NZ"
    }
    TAX_HAVENS = {"SC", "MH", "PA", "BZ", "VG", "KY", "CY", "BS", "MU", "WS", "VU", "BM", "GI", "JE", "GG", "IM"}

    m_cc = re.search(r'\[([A-Z]{2})\b', tag)
    curr_cc = m_cc.group(1).upper() if m_cc else ""
    if lat < 85.0 and (curr_cc in DISTANT or curr_cc in TAX_HAVENS):
        return f"{addr}#[HK 香港{lat_suffix}"

    return node_line


def select_and_verify_nodes(
    inst: Dict[str, Any],
    all_nodes: List[str],
    global_cfg: Optional[Dict[str, Any]] = None
) -> List[str]:
    """
    极简高效推送策略 (已测优选池已默认启用严格筛选模式完成深层 TLS 握手与 CF 特征校验):
    1. 确保仅放行 Cloudflare TLS 官方端口 (443, 8443, 2053, 2083, 2087, 2096)；
    2. 无需在推送时重复进行高并发二次 TLS 探活，极大简化流程并杜绝并发网络抖动与超时错误；
    3. 按节点自身测活记录的真实 TLS 延迟正序排列，挑选最优质的活节点；
    4. 支持规则配额模式 (rules) 与手动自选模式 (manual)；
    5. 控制最终推送节点总数不超过 max_nodes。
    """
    if global_cfg is None:
        global_cfg = load_prober_config()

    push_mode = inst.get("push_mode", "rules")
    default_per_country = int(inst.get("default_per_country", 0))
    country_rules = inst.get("country_rules", {})
    raw_max = inst.get("max_nodes", 499)
    try:
        max_nodes = int(raw_max) if raw_max else 499
    except Exception:
        max_nodes = 499
    if max_nodes <= 0 or max_nodes > 499:
        max_nodes = 499

    # 1. 严格过滤仅允许 CF TLS 端口，并自动执行光速物理法则与域名特征纠偏
    valid_nodes = []
    for line in all_nodes:
        if not line or "#" not in line:
            continue
        line_clean = sanitize_node_line(line.strip())
        if not line_clean:
            continue
        info = parse_node_info(line_clean)
        if info["port"] in CF_TLS_PORTS:
            valid_nodes.append(line_clean)

    if not valid_nodes:
        return []

    # 提取延迟按真实测活耗时正序排序 (严格数字匹配与防御性转换，杜绝域名后缀如 .ms 误匹配单个点号抛出异常)
    def extract_lat(n_str: str) -> float:
        try:
            m = re.search(r'(\d+(?:\.\d+)?)\s*ms', n_str)
            if m:
                return float(m.group(1))
        except Exception:
            pass
        return 9999.0

    valid_nodes.sort(key=extract_lat)

    # 自选模式 (manual)
    if push_mode == "manual":
        selected = inst.get("selected_nodes", [])
        candidates = [sanitize_node_line(n) for n in selected if parse_node_info(n)["port"] in CF_TLS_PORTS]
        candidates.sort(key=extract_lat)
        return candidates[:max_nodes] if max_nodes > 0 else candidates

    # 规则配额模式 (rules)
    # 洗池阶段 (test_pool.py) 已确保 tested_pool.txt 中 100% 为合规纯正低延迟 CF 节点，此处直接极速配额挑选并秒级推送
    selected_countries = inst.get("selected_countries") or []
    final_nodes = apply_country_rules(valid_nodes, default_per_country, country_rules, max_nodes, selected_countries)
    sc_info = f"，仅限国家: {','.join(selected_countries)}" if selected_countries else ""
    print(f"[Smart Push] 从已测严格优选池直接按配额精选出 {len(final_nodes)} 个优质节点{sc_info}，免去重复测活，准备极速推送。")
    return final_nodes


# ==============================================================================
# 渠道专属同步协议适配实现
# ==============================================================================

def _sync_cfbox(base_url: str, uuid: str, custom_path: str, nodes: List[str]) -> Tuple[bool, str]:
    """CFBox 推送：POST /{path_prefix}/api/config"""
    path_prefix = custom_path if custom_path else uuid
    api_endpoint = f"{base_url}/{path_prefix}/api/config"
    payload = {
        "yx": ",".join(nodes),
        "subCustomIPs": "\n".join(nodes)
    }
    status, resp_text, _ = http_request("POST", api_endpoint, headers={"Content-Type": "application/json"}, payload=payload)
    if status == 200:
        try:
            data = json.loads(resp_text)
            if data.get("success", False) or "config" in data:
                return True, f"成功推送 {len(nodes)} 个节点"
            return False, f"CFBox 返回错误: {data.get('message', resp_text)}"
        except Exception:
            return True, f"成功推送 {len(nodes)} 个节点"
    return False, f"HTTP {status}: {resp_text[:120]}"


def _sync_cfnew(base_url: str, uuid: str, custom_path: str, nodes: List[str]) -> Tuple[bool, str]:
    """
    CFNew 推送：
    1. 优先使用 RESTful API: DELETE /{prefix}/api/preferred-ips + POST /{prefix}/api/preferred-ips
    2. 若 REST API 返回 404/禁用，自动降级为 POST /{prefix}/api/config 写入 yx
    """
    path_prefix = custom_path if custom_path else uuid
    api_ips_endpoint = f"{base_url}/{path_prefix}/api/preferred-ips"

    parsed_list = []
    for n in nodes:
        p = parse_node_info(n)
        parsed_list.append({"ip": p["ip"], "port": p["port"], "name": p["name"]})

    # 先尝试清空历史优选 IP
    http_request("DELETE", api_ips_endpoint, headers={"Content-Type": "application/json"}, payload={"all": True})

    # 批量添加最新优选节点
    status, resp_text, _ = http_request("POST", api_ips_endpoint, headers={"Content-Type": "application/json"}, payload=parsed_list)
    if status in (200, 201):
        return True, f"成功通过 Preferred-IPs API 推送 {len(nodes)} 个节点"

    # 若 preferred-ips 未开启(如 ae=no)或返回错误，自动降级为 /api/config
    api_cfg_endpoint = f"{base_url}/{path_prefix}/api/config"
    status_cfg, resp_cfg, _ = http_request(
        "POST",
        api_cfg_endpoint,
        headers={"Content-Type": "application/json"},
        payload={"yx": ",".join(nodes)}
    )
    if status_cfg == 200:
        return True, f"成功通过配置接口写入 yx 优选列表 ({len(nodes)} 个节点)"

    return False, f"CFNew 推送失败: preferred-ips (HTTP {status}), config (HTTP {status_cfg}: {resp_cfg[:100]})"


def _sync_cfnext(base_url: str, uuid: str, custom_path: str, admin_password: str, nodes: List[str]) -> Tuple[bool, str]:
    """
    CFNext 推送：POST /{path_prefix}/api/config
    载荷: {"preferredIPs": [{"ip":"...", "port": 443, "name":"..."}]}
    若设置了 ADMIN 密码，携带 Cookie: luma_auth=MD5(ADMIN)
    """
    path_prefix = custom_path if custom_path else uuid
    api_endpoint = f"{base_url}/{path_prefix}/api/config"

    headers = {"Content-Type": "application/json"}
    if admin_password and admin_password.strip():
        auth_hash = hashlib.md5(admin_password.strip().encode("utf-8")).hexdigest()
        headers["Cookie"] = f"luma_auth={auth_hash}"

    preferred_ips = []
    for n in nodes:
        p = parse_node_info(n)
        preferred_ips.append({"ip": p["ip"], "port": p["port"], "name": p["name"]})

    payload = {"preferredIPs": preferred_ips}
    status, resp_text, _ = http_request("POST", api_endpoint, headers=headers, payload=payload)
    if status == 200:
        try:
            data = json.loads(resp_text)
            if data.get("ok", False):
                return True, f"成功推送 {len(nodes)} 个节点至 CFNext"
            return False, f"CFNext 返回错误: {data.get('msg', resp_text)}"
        except Exception:
            return True, f"成功推送 {len(nodes)} 个节点至 CFNext"
    elif status == 403:
        return False, f"CFNext 鉴权失败 (HTTP 403)，请检查是否配置了正确的管理密码"
    return False, f"HTTP {status}: {resp_text[:120]}"


def _sync_edgetunnel(base_url: str, uuid: str, admin_password: str, nodes: List[str]) -> Tuple[bool, str]:
    """
    EdgeTunnel 推送：
    1. POST /login 登录获取 auth Cookie (基于管理密码)
    2. GET /admin/config.json 并更新 优选订阅生成.本地IP库.随机IP = false
    3. POST /admin/ADD.txt 写入优选节点纯文本
    """
    if not admin_password or not admin_password.strip():
        return False, "未配置管理密码 (ADMIN)，EdgeTunnel 必须密码方可操作后台"

    login_url = f"{base_url}/login"
    login_body = f"password={urllib.parse.quote(admin_password.strip())}"
    status, resp_text, resp_headers = http_request(
        "POST",
        login_url,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        payload=login_body
    )

    auth_cookie = None
    set_cookie_str = resp_headers.get("set-cookie", "")
    for segment in set_cookie_str.split(";"):
        seg = segment.strip()
        if seg.startswith("auth="):
            auth_cookie = seg
            break

    if not auth_cookie:
        return False, f"EdgeTunnel 登录失败 (HTTP {status}): 未能获取登录凭据 Cookie"

    headers = {"Cookie": auth_cookie}

    # 确保本地优选随机开关关闭（以便订阅直取 ADD.txt）
    try:
        cfg_status, cfg_text, _ = http_request("GET", f"{base_url}/admin/config.json", headers=headers)
        if cfg_status == 200:
            cfg_data = json.loads(cfg_text)
            if "优选订阅生成" in cfg_data and "本地IP库" in cfg_data["优选订阅生成"]:
                if cfg_data["优选订阅生成"]["本地IP库"].get("随机IP", True):
                    cfg_data["优选订阅生成"]["本地IP库"]["随机IP"] = False
                    http_request(
                        "POST",
                        f"{base_url}/admin/config.json",
                        headers={**headers, "Content-Type": "application/json"},
                        payload=cfg_data
                    )
    except Exception as e:
        print(f"[EdgeTunnel Sync] 尝试调优本地IP库模式时提示: {e}")

    # 写入 ADD.txt
    add_url = f"{base_url}/admin/ADD.txt"
    text_content = "\n".join(nodes)
    add_status, add_text, _ = http_request(
        "POST",
        add_url,
        headers={**headers, "Content-Type": "text/plain; charset=utf-8"},
        payload=text_content
    )

    if add_status == 200:
        return True, f"成功精选并推送 {len(nodes)} 个真实可用低延迟节点至 EdgeTunnel ADD.txt (已通过 TLS 握手校验)"
    return False, f"EdgeTunnel 写入 ADD.txt 失败 (HTTP {add_status}): {add_text[:120]}"


# ==============================================================================
# 单实例与多实例分发主方法
# ==============================================================================

def sync_single_instance(inst: Dict[str, Any], all_nodes: List[str]) -> Tuple[bool, str, int]:
    """向单个实例推送符合其国家配额与上限的优选节点 (支持多渠道路由)"""
    name = inst.get("name", "未命名实例")
    channel_type = inst.get("channel_type", "cfbox").lower().strip()
    base_url = inst.get("url", "").strip().rstrip("/")
    uuid = inst.get("uuid", "").strip()
    custom_path = inst.get("custom_path", "").strip().lstrip("/")
    admin_password = inst.get("admin_password", "").strip()
    limit = inst.get("max_nodes", 499)
    default_per_country = int(inst.get("default_per_country", 0))
    country_rules = inst.get("country_rules", {})

    if not base_url:
        return False, "未配置服务域名", 0

    if channel_type != "edgetunnel" and not uuid:
        return False, "未配置节点 UUID", 0

    cfg = load_prober_config()
    nodes = select_and_verify_nodes(inst, all_nodes, cfg)

    if not nodes:
        return False, "经筛选后无可用节点", 0

    try:
        if channel_type in ("cfbox", "box"):
            ok, msg = _sync_cfbox(base_url, uuid, custom_path, nodes)
        elif channel_type in ("cfnew", "new"):
            ok, msg = _sync_cfnew(base_url, uuid, custom_path, nodes)
        elif channel_type in ("cfnext", "next"):
            ok, msg = _sync_cfnext(base_url, uuid, custom_path, admin_password, nodes)
        elif channel_type in ("edgetunnel", "edt"):
            ok, msg = _sync_edgetunnel(base_url, uuid, admin_password, nodes)
        else:
            ok, msg = False, f"未知的渠道类型: {channel_type}"
        return ok, msg, len(nodes)
    except Exception as e:
        return False, f"网络异常: {str(e)}", len(nodes)


def sync_to_cfbox(instance_id: Optional[str] = None, force: bool = False) -> Tuple[bool, str]:
    """
    将 tested_pool.txt 中优选出的低延迟 IP 实时同步推送至全渠道实例。
    兼容原有方法名 sync_to_cfbox。
    """
    cfg = load_prober_config()
    cfbox_cfg = normalize_cfbox_config(cfg)
    global_enabled = cfbox_cfg.get("global_enabled", True)
    instances: List[Dict[str, Any]] = cfbox_cfg.get("instances", [])
    concurrency = int(cfbox_cfg.get("concurrency", 5))

    if not force and not global_enabled:
        msg = "节点自动同步全局总开关未开启 (global_enabled=false)，跳过同步。"
        print(f"[Channel Sync] {msg}")
        return False, msg

    if not instances:
        msg = "尚未添加任何节点实例，请先在控制台配置。"
        print(f"[Channel Sync] {msg}")
        return False, msg

    if not os.path.exists(TESTED_POOL_PATH):
        msg = f"未找到优选节点文件 {TESTED_POOL_PATH}，请先执行测速洗池。"
        print(f"[Channel Sync] {msg}")
        return False, msg

    all_nodes: List[str] = []
    with open(TESTED_POOL_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and "#" in line:
                ip_part = line.split("#", 1)[0].strip()
                ip_only = ip_part.split(":", 1)[0] if not ip_part.startswith("[") else ""
                if ip_only.count(".") == 3 and ip_only.endswith(".0"):
                    continue
                all_nodes.append(line)

    if not all_nodes:
        msg = "优选节点池为空，无可用节点进行同步。"
        print(f"[Channel Sync] {msg}")
        return False, msg

    targets: List[Dict[str, Any]] = []
    for inst in instances:
        if instance_id:
            if inst.get("id") == instance_id:
                targets.append(inst)
                break
        else:
            if force or inst.get("enabled", True):
                targets.append(inst)

    if not targets:
        if instance_id:
            msg = f"未找到 ID 为 [{instance_id}] 的节点实例。"
        else:
            msg = "没有处于启用状态的节点实例，跳过同步。"
        print(f"[Channel Sync] {msg}")
        return False, msg

    print(f"[Channel Sync] 开始向 {len(targets)} 个节点实例推送优质节点 (待选池 {len(all_nodes)} 个)...")

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    results = {}

    with ThreadPoolExecutor(max_workers=min(concurrency, max(1, len(targets)))) as executor:
        future_to_inst = {
            executor.submit(sync_single_instance, inst, all_nodes): inst
            for inst in targets
        }
        for future in as_completed(future_to_inst):
            inst = future_to_inst[future]
            inst_id = inst.get("id")
            inst_name = inst.get("name", inst_id)
            try:
                ok, message, count = future.result()
            except Exception as e:
                ok, message, count = False, str(e), 0

            inst["last_sync_time"] = now_str
            inst["last_sync_status"] = "success" if ok else "error"
            inst["last_sync_msg"] = message

            results[inst_id] = {
                "name": inst_name,
                "success": ok,
                "message": message,
                "count": count
            }
            log_tag = "SUCCESS" if ok else "FAILED"
            print(f"[Channel Sync] [{log_tag}] [{inst_name}]: {message}")

    cfg["cfbox_sync"]["instances"] = instances
    save_prober_config(cfg)

    success_count = sum(1 for r in results.values() if r["success"])
    fail_count = len(results) - success_count

    if len(targets) == 1:
        single_res = list(results.values())[0]
        summary_msg = f"[{single_res['name']}] {single_res['message']}"
        return single_res["success"], summary_msg
    else:
        summary_msg = f"同步完成：成功 {success_count} 个，失败 {fail_count} 个"
        return (success_count > 0), summary_msg


sync_all_channels = sync_to_cfbox


if __name__ == "__main__":
    success, message = sync_to_cfbox(force=True)
    print(f"执行结果: success={success}, msg={message}")
