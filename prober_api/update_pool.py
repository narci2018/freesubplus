import asyncio
import base64
import urllib.parse
import json
import os
import socket
import sys
import tarfile
import zipfile
import shutil
import time

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

try:
    import httpx
    HAS_HTTPX = True
except ImportError:
    HAS_HTTPX = False
    import urllib.request

try:
    import geoip2.database
    HAS_GEOIP2 = True
except ImportError:
    HAS_GEOIP2 = False
    try:
        import maxminddb
        HAS_MAXMINDDB = True
    except ImportError:
        HAS_MAXMINDDB = False
        print("Please install geoip2 or maxminddb: pip install geoip2 maxminddb")
        sys.exit(1)

MMDB_PATH = BASE_DIR / "GeoLite2-Country.mmdb"
CONFIG_PATH = BASE_DIR / "prober_config.json"
CACHE_PATH = BASE_DIR / "cached_pool.txt"
PROGRESS_PATH = BASE_DIR / "raw_progress.json"
CHECKPOINT_PATH = BASE_DIR / "tested_checkpoint.json"

def write_raw_progress(stage: str, stage_text: str, progress_pct: int, is_running: bool = True, total_nodes: int = 0):
    try:
        data = {
            "is_running": is_running,
            "stage": stage,
            "stage_text": stage_text,
            "progress_pct": progress_pct,
            "total_nodes": total_nodes,
            "pid": os.getpid() if is_running else 0,
            "auto_recover": is_running,
            "last_updated": time.time()
        }
        with open(PROGRESS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass

async def download_mmdb():
    if MMDB_PATH.exists() and MMDB_PATH.stat().st_size > 1024:
        return
    local_mmdb = BASE_DIR / "GeoLite2-Country-local.mmdb"
    if local_mmdb.exists():
        shutil.copy2(local_mmdb, MMDB_PATH)
        print(f"Using local {local_mmdb} for MMDB.")
        return
    runtime_mmdb = Path("/app/runtime/GeoLite2-Country.mmdb")
    if runtime_mmdb.exists():
        shutil.copy2(runtime_mmdb, MMDB_PATH)
        return
    print(f"Local fallback {local_mmdb} not found. Please click 'Update GeoLite2' or provide the file manually.")
    write_raw_progress("error", "GeoLite2 数据库缺失，请先更新数据库", 0, False)
    sys.exit(1)

async def resolve_domain(domain):
    try:
        loop = asyncio.get_running_loop()
        ip = await loop.run_in_executor(None, socket.gethostbyname, domain)
        return ip
    except Exception:
        return None

async def process_subscriptions():
    write_raw_progress("init", "正在初始化基础 GeoIP 池任务...", 5, True)
    await download_mmdb()
    
    sub_urls = []
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                sub_urls = cfg.get("subscriptions", [])
        except Exception as e:
            print(f"Failed to load config: {e}")
            
    active_urls = [u.strip() for u in sub_urls if u.strip()]
    if not active_urls:
        print("No subscriptions found in config.")
        write_raw_progress("error", "未配置任何有效订阅源链接", 0, False)
        return

    if HAS_GEOIP2:
        reader = geoip2.database.Reader(str(MMDB_PATH))
    else:
        reader = maxminddb.open_database(str(MMDB_PATH))
    total_subs = len(active_urls)
    completed_subs = 0
    raw_nodes = set()
    
    write_raw_progress("fetching", f"正在并发抓取订阅源 (0/{total_subs})...", 10, True)

    async def fetch_url(client, url):
        nonlocal completed_subs
        nodes = set()
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            text = resp.text
            try:
                if not ("#" in text or "." in text):
                    text = base64.b64decode(text).decode('utf-8')
            except Exception:
                pass
            
            for line in text.splitlines():
                line = line.strip()
                if not line: continue
                ip_port = line
                if "://" in line:
                    try:
                        scheme, rest = line.split("://", 1)
                        host_port_path = rest.split("@", 1)[-1]
                        host_port = host_port_path.split("?")[0].split("/")[0]
                        ip_port = host_port
                    except Exception:
                        continue
                else:
                    if "#" in line:
                        ip_port = line.split("#", 1)[0]
                        
                ip_port = ip_port.strip()
                if ":" in ip_port and ip_port.count(":") == 1:
                    nodes.add(ip_port)
                elif ":" not in ip_port:
                    nodes.add(f"{ip_port}:443")
        except Exception as e:
            print(f"Error fetching {url}: {e}")
        finally:
            completed_subs += 1
            pct = 10 + int(45 * completed_subs / total_subs)
            write_raw_progress("fetching", f"正在并发抓取订阅源 ({completed_subs}/{total_subs})... 已提取 {len(raw_nodes) + len(nodes)} 个节点", pct, True, len(raw_nodes) + len(nodes))
        return nodes

    async with httpx.AsyncClient(timeout=15.0, verify=False) as client:
        tasks = [fetch_url(client, url) for url in active_urls]
        results_set = await asyncio.gather(*tasks, return_exceptions=True)
        for res in results_set:
            if isinstance(res, set):
                raw_nodes.update(res)

    print(f"Found {len(raw_nodes)} raw nodes. Resolving and locating...")
    write_raw_progress("resolving", f"已提取 {len(raw_nodes)} 个节点，正在并发解析域名...", 60, True, len(raw_nodes))
    
    results = []
    for node in raw_nodes:
        host, port = node, "443"
        if node.count(":") == 1:
            host, port = node.split(":")
        elif node.startswith("[") and "]:" in node:
            parts = node.split("]:")
            host = parts[0][1:]
            port = parts[1]
            
        ip = host
        is_ip = False
        try:
            socket.inet_pton(socket.AF_INET, host)
            is_ip = True
        except socket.error:
            try:
                socket.inet_pton(socket.AF_INET6, host)
                is_ip = True
            except socket.error:
                pass
                
        results.append({"original": node, "host": host, "port": port, "is_ip": is_ip, "ip": ip if is_ip else None})

    domains_to_resolve = [r for r in results if not r["is_ip"]]
    if domains_to_resolve:
        tasks = [resolve_domain(r["host"]) for r in domains_to_resolve]
        resolved_ips = await asyncio.gather(*tasks)
        for r, ip in zip(domains_to_resolve, resolved_ips):
            r["ip"] = ip
        
    write_raw_progress("geoip", f"域名解析完成，正在通过 GeoIP 匹配国家归属...", 75, True, len(raw_nodes))
    output_lines = []
    country_counts = {}
    total_parsed = len(results)
    
    for idx, r in enumerate(results, 1):
        ip = r["ip"]
        if not ip: continue
        try:
            # 优先从域名识别权威真实落地国别 (针对 CDN / Anycast 泛域名如 sasa.com, tomleemusic.com.hk, crocs.com.vn 等)
            host_lower = str(r.get("host") or "").lower()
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
                iso_code, name = domain_cc, domain_cname
            else:
                if HAS_GEOIP2:
                    response = reader.country(ip)
                    iso_code = response.country.iso_code
                    if not iso_code: continue
                    name = response.country.names.get('zh-CN', response.country.name) or iso_code
                else:
                    rec = reader.get(ip) or {}
                    country = rec.get("country", {})
                    iso_code = country.get("iso_code")
                    if not iso_code: continue
                    names = country.get("names", {})
                    name = names.get("zh-CN", names.get("en", iso_code))

            formatted = f"{r['original']}#[{iso_code} {name}]"
            output_lines.append(formatted)
            country_counts[iso_code] = country_counts.get(iso_code, 0) + 1
        except Exception:
            pass

        if idx % 200 == 0 or idx == total_parsed:
            pct = 75 + int(20 * idx / max(1, total_parsed))
            write_raw_progress("geoip", f"正在匹配国家地域 ({idx}/{total_parsed})... 已归属 {len(output_lines)} 个有效节点", pct, True, len(output_lines))

    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(output_lines))
        
    print(f"Update complete. {len(output_lines)} valid nodes cached.")
    if os.path.exists("tested_checkpoint.json"):
        try:
            os.remove("tested_checkpoint.json")
        except Exception:
            pass
    write_raw_progress("done", f"基础池更新完成（共 {len(output_lines)} 个地理节点），正在自动启动测速洗池...", 100, False, len(output_lines))
    
    # 基础池更新完成后，自动无缝启动测速洗池流水线
    try:
        import subprocess
        prober_dir = os.path.dirname(os.path.abspath(__file__))
        test_script = os.path.join(prober_dir, "test_pool.py")
        print(f"[Auto Pipeline] 基础池更新完成，正在自动拉起测速洗池: {test_script}")
        subprocess.Popen([sys.executable, "-u", test_script], cwd=prober_dir)
    except Exception as ex:
        print(f"[Auto Pipeline] 自动触发测速洗池失败: {ex}")

if __name__ == "__main__":
    write_raw_progress("init", "正在启动基础 GeoIP 池任务...", 2, True)
    try:
        asyncio.run(process_subscriptions())
    except Exception as e:
        write_raw_progress("error", f"执行异常: {e}", 0, False)
        raise
    sys.exit(0)
