import asyncio
import time
import os
import sys
import json
import urllib.request
import re

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CACHE_PATH = BASE_DIR / "cached_pool.txt"
TESTED_PATH = BASE_DIR / "tested_pool.txt"
PROGRESS_PATH = BASE_DIR / "tested_progress.json"
TIMEOUT_SEC = 3.5
CONCURRENCY_LIMIT = 80

CHECKPOINT_PATH = BASE_DIR / "tested_checkpoint.json"
LOCK_FILE = BASE_DIR / "test_pool.lock"

def acquire_singleton_lock() -> bool:
    """获取单实例互斥锁，确保全局同一时刻仅能有且仅有一个 test_pool 进程在运行"""
    my_pid = os.getpid()
    if os.path.exists(LOCK_FILE):
        try:
            with open(LOCK_FILE, "r", encoding="utf-8") as f:
                lock_data = json.load(f)
            old_pid = lock_data.get("pid", 0)
            lock_time = lock_data.get("time", 0)
            if old_pid and old_pid != my_pid:
                old_alive = False
                try:
                    os.kill(old_pid, 0)
                    old_alive = True
                except Exception:
                    old_alive = False
                if old_alive and (time.time() - lock_time < 300):
                    print(f"[*] 检测到已有 test_pool 实例 (PID={old_pid}) 正在全力测活中，本实例 (PID={my_pid}) 安全退出，杜绝重复并发！")
                    return False
        except Exception:
            pass

    try:
        with open(LOCK_FILE, "w", encoding="utf-8") as f:
            json.dump({"pid": my_pid, "time": time.time()}, f)
    except Exception:
        pass
    return True

def release_singleton_lock():
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    except Exception:
        pass

def write_tested_progress(done: int, total: int, alive: int, is_running: bool = True, status: str = "testing", error_msg: str = "", stage_text: str = ""):
    try:
        pct = (done * 100 // total) if total > 0 else 0
        if not stage_text:
            if status == "error":
                stage_text = f"测活异常中断: {error_msg}"
            elif not is_running:
                stage_text = f"测速洗池完成，存活优选节点: {alive} / {total}"
            else:
                stage_text = f"测活进度: {done}/{total} ({pct}%), 存活: {alive}"
            
        data = {
            "is_running": is_running,
            "status": status,
            "done": done,
            "total": total,
            "alive": alive,
            "progress_pct": pct,
            "stage_text": stage_text,
            "pid": os.getpid() if is_running else 0,
            "auto_recover": is_running,
            "last_updated": time.time()
        }
        with open(PROGRESS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass

import ipaddress
import ssl

CF_NETWORKS = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20","103.21.244.0/22","103.22.200.0/22","103.31.4.0/22",
    "141.101.64.0/18","108.162.192.0/18","190.93.240.0/20","188.114.96.0/20",
    "197.234.240.0/22","198.41.128.0/17","162.158.0.0/15","104.16.0.0/13",
    "104.24.0.0/14","172.64.0.0/13","131.0.72.0/22",
    "2400:cb00::/32","2606:4700::/32","2803:f800::/32","2405:b500::/32",
    "2405:8100::/32","2a06:98c0::/29","2c0f:f248::/32"
)]

def is_native_cf_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
        return any(ip_obj in net for net in CF_NETWORKS)
    except Exception:
        return False

CONFIG_PATH = BASE_DIR / "prober_config.json"

def get_probe_sni() -> tuple:
    """
    通用测活探针固定使用 Cloudflare 官方测速白名单域名 speed.cloudflare.com。
    这确保所有真正的 Cloudflare Anycast/Clean 节点都能顺利通过 TLS 握手，
    杜绝因个人域名在明文 ClientHello 下被 GFW 针对性 RST 阻断导致的大面积误杀！
    """
    return ("speed.cloudflare.com", False)

def is_strict_mode_enabled() -> bool:
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                return bool(cfg.get("strict_mode", True))
        except Exception:
            pass
    return True

ssl_ctx = ssl.create_default_context()
ssl_ctx.check_hostname = False
ssl_ctx.verify_mode = ssl.CERT_NONE

COLO_TO_COUNTRY = {
    # 亚太近场 (物理延迟极低 20ms~90ms)
    "HKG": ("HK", "香港"), "MFM": ("MO", "澳门"), "TPE": ("TW", "台湾"), "KHH": ("TW", "台湾"),
    "NRT": ("JP", "日本"), "HND": ("JP", "日本"), "KIX": ("JP", "日本"), "FUK": ("JP", "日本"), "OKA": ("JP", "日本"),
    "ICN": ("KR", "韩国"), "SIN": ("SG", "新加坡"), "BKK": ("TH", "泰国"), "KUL": ("MY", "马来西亚"),
    "JHB": ("MY", "马来西亚"), "MNL": ("PH", "菲律宾"), "CEB": ("PH", "菲律宾"), "CGK": ("ID", "印度尼西亚"),
    "DPS": ("ID", "印度尼西亚"), "HAN": ("VN", "越南"), "SGN": ("VN", "越南"), "DAD": ("VN", "越南"),
    "DEL": ("IN", "印度"), "BOM": ("IN", "印度"), "MAA": ("IN", "印度"), "BLR": ("IN", "印度"),
    "HYD": ("IN", "印度"), "CCU": ("IN", "印度"), "SYD": ("AU", "澳大利亚"), "MEL": ("AU", "澳大利亚"),
    "BNE": ("AU", "澳大利亚"), "PER": ("AU", "澳大利亚"), "AKL": ("NZ", "新西兰"),

    # 北美 (加拿大 / 美国 / 墨西哥)
    "YVR": ("CA", "加拿大"), "YYZ": ("CA", "加拿大"), "YUL": ("CA", "加拿大"), "YYC": ("CA", "加拿大"),
    "YOW": ("CA", "加拿大"), "YEG": ("CA", "加拿大"), "YWG": ("CA", "加拿大"), "YHZ": ("CA", "加拿大"),
    "SJC": ("US", "美国"), "LAX": ("US", "美国"), "SEA": ("US", "美国"), "SFO": ("US", "美国"),
    "ORD": ("US", "美国"), "DFW": ("US", "美国"), "ATL": ("US", "美国"), "IAD": ("US", "美国"),
    "EWR": ("US", "美国"), "JFK": ("US", "美国"), "MIA": ("US", "美国"), "DEN": ("US", "美国"),
    "PHX": ("US", "美国"), "IAH": ("US", "美国"), "MSP": ("US", "美国"), "DTW": ("US", "美国"),
    "BOS": ("US", "美国"), "PHL": ("US", "美国"), "PDX": ("US", "美国"), "SLC": ("US", "美国"),
    "LAS": ("US", "美国"), "SAN": ("US", "美国"), "MEX": ("MX", "墨西哥"), "QRO": ("MX", "墨西哥"),

    # 欧洲
    "LHR": ("GB", "英国"), "MAN": ("GB", "英国"), "EDI": ("GB", "英国"),
    "FRA": ("DE", "德国"), "MUC": ("DE", "德国"), "BER": ("DE", "德国"), "DUS": ("DE", "德国"), "HAM": ("DE", "德国"),
    "CDG": ("FR", "法国"), "MRS": ("FR", "法国"), "LYS": ("FR", "法国"), "AMS": ("NL", "荷兰"),
    "ZRH": ("CH", "瑞士"), "GVA": ("CH", "瑞士"), "VIE": ("AT", "奥地利"),
    "MXP": ("IT", "意大利"), "FCO": ("IT", "意大利"), "MAD": ("ES", "西班牙"), "BCN": ("ES", "西班牙"),
    "LIS": ("PT", "葡萄牙"), "ARN": ("SE", "瑞典"), "CPH": ("DK", "丹麦"), "OSL": ("NO", "挪威"), "HEL": ("FI", "芬兰"),
    "WAW": ("PL", "波兰"), "PRG": ("CZ", "捷克"), "BUD": ("HU", "匈牙利"), "BRU": ("BE", "比利时"),
    "DUB": ("IE", "爱尔兰"), "ATH": ("GR", "希腊"), "IST": ("TR", "土耳其"), "DME": ("RU", "俄罗斯"),
    "SVO": ("RU", "俄罗斯"), "LED": ("RU", "俄罗斯"),

    # 中东/南美/非洲
    "DXB": ("AE", "阿联酋"), "DOH": ("QA", "卡塔尔"), "RUH": ("SA", "沙特阿拉伯"), "TLV": ("IL", "以色列"),
    "GRU": ("BR", "巴西"), "GIG": ("BR", "巴西"), "EZE": ("AR", "阿根廷"), "SCL": ("CL", "智利"),
    "BOG": ("CO", "哥伦比亚"), "JNB": ("ZA", "南非"), "CPT": ("ZA", "南非")
}

async def check_tcp_latency(ip_str: str, remark: str, default_port: int,
                             sem: asyncio.Semaphore, strict_mode: bool = True,
                             probe_sni: str = "speed.cloudflare.com") -> tuple:
    async with sem:
        ip = ip_str.strip()
        port = default_port
        if ":" in ip:
            if ip.startswith("[") and "]:" in ip:
                parts = ip.split("]:")
                ip = parts[0][1:]
                port = int(parts[1])
            elif ip.count(":") == 1:
                parts = ip.split(":")
                ip = parts[0]
                port = int(parts[1])

        # 1. 宽容模式 (strict_mode == False)：仅测 TCP 连通性
        if not strict_mode:
            start_time = time.time()
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, port),
                    timeout=TIMEOUT_SEC
                )
                tcp_latency = (time.time() - start_time) * 1000
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=0.3)
                except Exception:
                    pass
                return (True, ip_str, remark, tcp_latency, "tcp_ok", None, None)
            except Exception:
                return (False, ip_str, remark, -1, "tcp_fail", None, None)

        # 2. 严格筛选模式 (strict_mode == True)：
        # 规则 1: 仅限 Cloudflare 官方 6 大 HTTPS 端口，杜绝非标端口
        use_ssl = port in (443, 8443, 2053, 2083, 2087, 2096)
        if not use_ssl:
            return (False, ip_str, remark, -1, "non_cf_tls_port", None, None)

        # 规则 1.1: 拦截 Cloudflare Error 1034 (Edge IP Restricted) 专用网段与被 GFW 阻断的伪冒域名
        host_lower = ip.lower()
        if host_lower.startswith("172.66.") or host_lower.startswith("162.159."):
            return (False, ip_str, remark, -1, "cf_edge_ip_restricted_1034", None, None)
        BLOCKED_HOSTS = {
            "crcldu.com", "baqend.com", "33across.com", "3shape.com",
            "contentstack.io", "fctables.com", "ably.net", "shoplazza.com",
            "cdn.jsdelivr.net", "188.164.248.253"
        }
        if host_lower in BLOCKED_HOSTS:
            return (False, ip_str, remark, -1, "blocked_host_or_imposter", None, None)

        # 规则 2: 单次直接发起真实 TLS 握手与 /cdn-cgi/trace 探针，彻底避免重复连续建连触发对端防刷
        tls_start = time.time()
        try:
            r, w = await asyncio.wait_for(
                asyncio.open_connection(
                    ip, port,
                    ssl=ssl_ctx,
                    server_hostname=probe_sni
                ),
                timeout=TIMEOUT_SEC
            )
            tls_latency = (time.time() - tls_start) * 1000
            req = f"GET /cdn-cgi/trace HTTP/1.1\r\nHost: {probe_sni}\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n".encode()
            w.write(req)
            await w.drain()
            data = await asyncio.wait_for(r.read(1024), timeout=2.5)
            try:
                w.close()
                await asyncio.wait_for(w.wait_closed(), timeout=0.3)
            except Exception:
                pass

            data_str = data.decode("utf-8", errors="ignore")
            # 严格 Cloudflare 官方特征校验：必须为 Cloudflare 边缘节点响应 (杜绝 Fastly / Flywheel / Varnish 等非 CF 站点借 421/404 伪造低延迟霸榜)
            data_lower = data_str.lower()
            is_cf_edge = (
                "colo=" in data_str or
                "server: cloudflare" in data_lower or
                "cf-ray:" in data_lower or
                "visit_scheme=" in data_str or
                "h=speed.cloudflare.com" in data_str
            )

            max_allowed = 1200 if strict_mode else 2000
            if is_cf_edge and len(data) > 0 and tls_latency <= max_allowed:
                colo_cc, colo_cname = None, None
                try:
                    m_colo = re.search(r"colo=([A-Z]{3})", data_str)
                    if m_colo:
                        colo_code = m_colo.group(1).upper()
                        if colo_code in COLO_TO_COUNTRY:
                            colo_cc, colo_cname = COLO_TO_COUNTRY[colo_code]
                except Exception:
                    pass
                return (True, ip_str, remark, tls_latency, "tls_verified", colo_cc, colo_cname)
            else:
                fail_reason = "non_cf_imposter" if not is_cf_edge else f"latency_exceeded_{int(tls_latency)}ms"
                return (False, ip_str, remark, -1, fail_reason, None, None)
        except Exception:
            return (False, ip_str, remark, -1, "tls_fail", None, None)

async def run_test():
    if not acquire_singleton_lock():
        return

    if not os.path.isfile(CACHE_PATH):
        print(f"[错误] {CACHE_PATH} 不存在，请先执行「更新原始池」。")
        write_tested_progress(0, 0, 0, False, "error", f"未找到基础池文件 {CACHE_PATH}")
        release_singleton_lock()
        return

    nodes = []
    with open(CACHE_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or "#" not in line:
                continue
            ip_port, remark = line.split("#", 1)
            ip_only = ip_port.strip().split(":", 1)[0] if not ip_port.strip().startswith("[") else ""
            if ip_only.count(".") == 3 and ip_only.endswith(".0"):
                continue
            nodes.append((ip_port, remark))

    total = len(nodes)

    strict_mode = is_strict_mode_enabled()
    max_latency = 1200 if strict_mode else 2000

    # 检查是否存在未完成的测活断点存档 (1小时内有效)
    checkpoint_results = {}
    if os.path.isfile(CHECKPOINT_PATH):
        try:
            with open(CHECKPOINT_PATH, "r", encoding="utf-8") as f:
                cp = json.load(f)
                if time.time() - cp.get("timestamp", 0) < 3600:
                    checkpoint_results = cp.get("results", {})
                    print(f"[*] 发现断点存档，已载入 {len(checkpoint_results)} 个已测节点结果。")
        except Exception as e:
            print(f"[*] 读取断点存档失败: {e}")

    alive_nodes_data = []
    remaining_nodes = []
    done_count = 0
    alive_count = 0
    non_cf_dropped = 0
    gfw_dropped = 0

    for ip_port, remark in nodes:
        key = f"{ip_port}#{remark}"
        if key in checkpoint_results:
            done_count += 1
            res = checkpoint_results[key]
            if res.get("success") and res.get("latency", 9999) <= max_latency:
                alive_count += 1
                alive_nodes_data.append((ip_port, remark, res["latency"], res.get("colo_cc"), res.get("colo_cname")))
            elif not res.get("success") and res.get("reason") in ("gfw_rst_or_tls_fail", "tls_empty_resp"):
                gfw_dropped += 1
            elif not res.get("success") and res.get("reason") in ("not_cf_edge", "cf_probe_failed"):
                non_cf_dropped += 1
        else:
            remaining_nodes.append((ip_port, remark))

    probe_sni, is_custom = get_probe_sni()
    sni_type_str = "专属业务域名" if is_custom else "通用CF白名单探针"
    mode_label = f"严格筛选 (TLS握手 + SNI: {probe_sni}, 限速≤{max_latency}ms)" if strict_mode else f"常规模式 (放行≤{max_latency}ms, 免TLS检测)"

    if done_count > 0:
        stage_desc = f"断点续测: 已恢复 {done_count}/{total}，正在继续测活 [{mode_label}]..."
    else:
        stage_desc = f"测活进度 [{mode_label}]: 0/{total} (0%), 存活: 0"

    print(f"[*] 开始测活清洗 [{mode_label}]，共 {total} 个节点 (待测: {len(remaining_nodes)}，已恢复: {done_count})，并发上限 {CONCURRENCY_LIMIT}...")
    write_tested_progress(done_count, total, alive_count, True, "testing", stage_text=stage_desc)

    if not remaining_nodes:
        tasks = {}
    else:
        sem = asyncio.Semaphore(CONCURRENCY_LIMIT)
        tasks = {
            asyncio.ensure_future(
                check_tcp_latency(ip_port, remark, 443, sem, strict_mode=strict_mode, probe_sni=probe_sni)
            ): (ip_port, remark)
            for ip_port, remark in remaining_nodes
        }

    last_report_time = time.time()
    last_save_cp = time.time()

    def save_checkpoint():
        try:
            with open(CHECKPOINT_PATH, "w", encoding="utf-8") as f:
                json.dump({"timestamp": time.time(), "results": checkpoint_results}, f)
        except Exception:
            pass

    try:
        if tasks:
            for coro in asyncio.as_completed(tasks.keys()):
                res = await coro
                success, ip_str, remark, latency = res[0], res[1], res[2], res[3]
                reason = res[4] if len(res) > 4 else ""
                colo_cc = res[5] if len(res) > 5 else None
                colo_cname = res[6] if len(res) > 6 else None
                done_count += 1
                checkpoint_results[f"{ip_str}#{remark}"] = {
                    "success": success,
                    "latency": latency,
                    "reason": reason,
                    "colo_cc": colo_cc,
                    "colo_cname": colo_cname
                }
                if success and latency <= max_latency:
                    alive_count += 1
                    alive_nodes_data.append((ip_str, remark, latency, colo_cc, colo_cname))
                elif not success and reason in ("gfw_rst_or_tls_fail", "tls_empty_resp"):
                    gfw_dropped += 1
                elif not success and reason in ("not_cf_edge", "cf_probe_failed"):
                    non_cf_dropped += 1

                now = time.time()
                # 每 1.5 秒平滑刷新一次心跳与进度，绝不发生卡顿或被看门狗误判超时
                if (now - last_report_time >= 1.5) or done_count == total:
                    pct = done_count * 100 // total
                    prefix = "断点续测进度" if checkpoint_results else "测活进度"
                    if strict_mode:
                        text = f"{prefix}: {done_count}/{total} ({pct}%), 存活Clean IP: {alive_count} (已剔除GFW阻断假活节点: {gfw_dropped})"
                    else:
                        text = f"{prefix}: {done_count}/{total} ({pct}%), 存活可用节点: {alive_count}"
                    ts = time.strftime("%H:%M:%S")
                    print(f"[{ts}] [*] {text}")
                    write_tested_progress(done_count, total, alive_count, True, "testing", stage_text=text)
                    last_report_time = now

                if now - last_save_cp > 5:
                    save_checkpoint()
                    last_save_cp = now

    except Exception as e:
        save_checkpoint()
        release_singleton_lock()
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] ❌ [错误] 测活流水线异常中断: {e}", file=sys.stderr)
        write_tested_progress(done_count, total, alive_count, False, "error", str(e))
        for t in tasks:
            if not t.done():
                t.cancel()
        raise

    # 批量校正离岸避税港 (SC/MH/PA等) 与光速延迟异常 (<85ms 却标欧美加) 的节点归属
    def batch_correct_geo(nodes_data):
        TAX_HAVENS = {"SC", "MH", "PA", "BZ", "VG", "KY", "CY", "BS", "MU", "WS", "VU", "BM", "GI", "JE", "GG", "IM"}
        DISTANT_COUNTRIES = {
            "CA", "US", "MX", "BR", "AR", "CL", "CO", "PE",
            "GB", "DE", "FR", "NL", "RU", "IT", "ES", "SE", "PL", "CH", "FI", "NO", "DK",
            "IE", "AT", "BE", "CZ", "RO", "GR", "PT", "HU", "UA", "BG", "SK", "HR",
            "ZA", "EG", "KE", "NG", "SC", "MU", "AU", "NZ"
        }
        COUNTRY_NAMES_ZH = {
            "HK": "香港", "TW": "台湾", "MO": "澳门", "JP": "日本", "SG": "新加坡", "US": "美国",
            "KR": "韩国", "DE": "德国", "GB": "英国", "CA": "加拿大", "FR": "法国",
            "NL": "荷兰", "RU": "俄罗斯", "IN": "印度", "AU": "澳大利亚", "IT": "意大利",
            "ES": "西班牙", "TR": "土耳其", "AE": "阿联酋", "BR": "巴西", "MY": "马来西亚",
            "TH": "泰国", "VN": "越南", "PH": "菲律宾", "ID": "印尼", "SE": "瑞典",
            "PL": "波兰", "CH": "瑞士", "FI": "芬兰", "GR": "希腊", "MX": "墨西哥"
        }

        # 先收集需要在线纠偏的普通非 Anycast IP
        needs_fix = set()
        for item in nodes_data:
            ip_str, remark, latency = item[0], item[1], item[2]
            colo_cc = item[3] if len(item) > 3 else None
            if colo_cc:
                continue
            ip = ip_str.split(":")[0]
            is_th = any(f"[{th} " in remark for th in TAX_HAVENS)
            if is_th:
                needs_fix.add(ip)

        corrected_map = {}
        if needs_fix:
            ips_list = list(needs_fix)
            for i in range(0, len(ips_list), 100):
                batch = ips_list[i:i+100]
                try:
                    req = urllib.request.Request(
                        "http://ip-api.com/batch",
                        data=json.dumps(batch).encode("utf-8"),
                        headers={"Content-Type": "application/json"}
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        for it in data:
                            if it.get("status") == "success":
                                cc = it.get("countryCode")
                                cname = COUNTRY_NAMES_ZH.get(cc, it.get("country", cc))
                                corrected_map[it.get("query")] = (cc, cname)
                except Exception:
                    pass

        new_data = []
        for item in nodes_data:
            ip_str, remark, latency = item[0], item[1], item[2]
            colo_cc = item[3] if len(item) > 3 else None
            colo_cname = item[4] if len(item) > 4 else None
            ip = ip_str.split(":")[0]
            host_lower = ip.lower()

            # 1. 优先法则: Cloudflare 官方 /cdn-cgi/trace 权威物理数据中心
            if colo_cc and colo_cname:
                final_remark = f"[{colo_cc} {colo_cname}]"
            else:
                # 2. 域名国别特征匹配 (sasa.com, tomleemusic.com.hk, crocs.com.vn 等)
                domain_cc = None
                domain_cname = None
                if host_lower.endswith(".hk") or ".com.hk" in host_lower or "sasa.com" in host_lower:
                    domain_cc, domain_cname = "HK", "香港"
                elif host_lower.endswith(".tw") or ".com.tw" in host_lower:
                    domain_cc, domain_cname = "TW", "台湾"
                elif host_lower.endswith(".mo") or ".com.mo" in host_lower:
                    domain_cc, domain_cname = "MO", "澳门"
                elif host_lower.endswith(".jp") or ".co.jp" in host_lower:
                    domain_cc, domain_cname = "JP", "日本"
                elif host_lower.endswith(".sg") or ".com.sg" in host_lower:
                    domain_cc, domain_cname = "SG", "新加坡"
                elif host_lower.endswith(".kr") or ".co.kr" in host_lower:
                    domain_cc, domain_cname = "KR", "韩国"
                elif host_lower.endswith(".vn") or ".com.vn" in host_lower:
                    domain_cc, domain_cname = "VN", "越南"
                elif host_lower.endswith(".th") or ".co.th" in host_lower:
                    domain_cc, domain_cname = "TH", "泰国"
                elif host_lower.endswith(".my") or ".com.my" in host_lower:
                    domain_cc, domain_cname = "MY", "马来西亚"
                elif host_lower.endswith(".ph") or ".com.ph" in host_lower:
                    domain_cc, domain_cname = "PH", "菲律宾"
                elif host_lower.endswith(".id") or ".co.id" in host_lower:
                    domain_cc, domain_cname = "ID", "印度尼西亚"

                if domain_cc:
                    final_remark = f"[{domain_cc} {domain_cname}]"
                elif ip in corrected_map:
                    cc, cname = corrected_map[ip]
                    final_remark = f"[{cc} {cname}]"
                else:
                    final_remark = remark

            # 3. 光速物理铁律 (Physical Light-Speed Constraint):
            # 中国直连实测 RTT < 85ms 的节点，在物理上绝不可能跨洋跨洲直达加拿大、美国或欧洲！
            # 凡是延迟 < 85ms 却标为远距离国家或避税岛的，100% 是亚太近场 Anycast，强制纠正为香港！
            m_cc = re.search(r'\[([A-Z]{2})\b', final_remark)
            curr_cc = m_cc.group(1).upper() if m_cc else ""
            if latency < 85.0 and (curr_cc in DISTANT_COUNTRIES or curr_cc in TAX_HAVENS):
                final_remark = "[HK 香港]"

            new_data.append((ip_str, final_remark, latency))
        return new_data

    alive_nodes_data = batch_correct_geo(alive_nodes_data)
    alive_nodes_data.sort(key=lambda x: x[2])

    alive_nodes_strings = []
    for ip_str, remark, latency in alive_nodes_data:
        clean_remark = remark.rstrip("]")
        formatted = f"{clean_remark} {latency:.2f}ms]"
        alive_nodes_strings.append(f"{ip_str}#{formatted}")

    with open(TESTED_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(alive_nodes_strings))

    if os.path.isfile(CHECKPOINT_PATH):
        try:
            os.remove(CHECKPOINT_PATH)
        except Exception:
            pass

    release_singleton_lock()

    ts = time.strftime("%H:%M:%S")
    if strict_mode:
        summary_msg = f"测活与严格 TLS 校验完成，存活优质 Clean 节点: {len(alive_nodes_strings)} / {total} (已过滤 GFW 阻断假活 IP: {gfw_dropped} 个)"
    else:
        summary_msg = f"测速洗池完成 (常规宽容模式 ≤{max_latency}ms)，存活可用节点: {len(alive_nodes_strings)} / {total}"
    print(f"[{ts}] ✅ {summary_msg}")
    write_tested_progress(total, total, len(alive_nodes_strings), False, "done", stage_text=summary_msg)

    # 自动触发 CFBox / EdgeTunnel 优选节点实时同步
    try:
        from sync_cfbox import sync_to_cfbox
        sync_to_cfbox()
    except Exception as e:
        print(f"[CFBox Sync Error] 自动同步异常: {e}")

if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:
            pass
    try:
        asyncio.run(run_test())
    except (KeyboardInterrupt, SystemExit):
        pass
    except Exception as e:
        print(f"[Fatal Error] 测活主程序异常退出: {e}", file=sys.stderr)
