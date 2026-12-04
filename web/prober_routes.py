#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FreeSub Prober API & CFBox Integration Module
=============================================
将原 prober_api (端口 8000/8080) 完整合并进 FreeSub 服务 (端口 18168)。
涵盖：
1. Cloudflare Anycast / Clean IP 池查询与测速
2. CFBox 自动同步与一键部署到 Cloudflare Pages
3. 定制区域订阅 (Custom Sub) 与网段扫描
4. 后台定时洗池与测试调度
"""

import os
import sys
import json
import time
import random
import socket
import asyncio
import subprocess
import re
from pathlib import Path
from typing import List, Optional, Dict, Any

from fastapi import APIRouter, HTTPException, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel

router = APIRouter()

# 确定 prober_api 资源路径 (兼容 Docker /app/prober_api 与本地环境)
_DEFAULT_DIR = Path("/app/prober_api")
if _DEFAULT_DIR.exists():
    PROBER_DIR = _DEFAULT_DIR
else:
    PROBER_DIR = Path(__file__).resolve().parent.parent / "prober_api"

# 注入 sys.path 以支持直接引用 prober 脚本内部模块
if str(PROBER_DIR) not in sys.path:
    sys.path.insert(0, str(PROBER_DIR))

CONFIG_PATH = PROBER_DIR / "prober_config.json"
CACHE_PATH = PROBER_DIR / "cached_pool.txt"
TESTED_POOL_PATH = PROBER_DIR / "tested_pool.txt"
CUSTOM_JOBS_FILE = PROBER_DIR / "custom_jobs.json"
UPDATE_SCRIPT = "update_pool.py"

# --- Models ---
class SpeedtestRequest(BaseModel):
    countries: Optional[List[str]] = []
    port: int = 443
    timeout_ms: int = 1500
    limit: int = 1

class SpeedtestResponse(BaseModel):
    country_results: Optional[Dict[str, dict]] = None

class ProberConfigModel(BaseModel):
    subscriptions: List[str]
    cron_raw: str
    cron_tested: str
    cron_raw_enabled: Optional[bool] = True
    cron_tested_enabled: Optional[bool] = True
    watchdog_enabled: Optional[bool] = True
    github_token: str = ""
    probe_sni: Optional[str] = ""
    strict_mode: Optional[bool] = True

class CFBoxInstanceModel(BaseModel):
    id: Optional[str] = None
    name: str = "默认节点"
    channel_type: Optional[str] = "cfbox"
    enabled: bool = True
    push_mode: Optional[str] = "rules"
    selected_nodes: Optional[List[str]] = []
    url: str = ""
    uuid: str = ""
    custom_path: Optional[str] = ""
    admin_password: Optional[str] = ""
    max_nodes: int = 499
    default_per_country: int = 0
    country_rules: Dict[str, int] = {}
    last_sync_time: Optional[str] = ""
    last_sync_status: Optional[str] = "idle"
    last_sync_msg: Optional[str] = ""


class CFBoxSyncModel(BaseModel):
    global_enabled: Optional[bool] = True
    concurrency: Optional[int] = 5
    instances: Optional[List[CFBoxInstanceModel]] = []
    # 兼容旧参数
    enabled: Optional[bool] = None
    url: Optional[str] = None
    uuid: Optional[str] = None
    custom_path: Optional[str] = None
    max_nodes: Optional[int] = None
    default_per_country: Optional[int] = None
    country_rules: Optional[Dict[str, int]] = None


class DeployCFBoxModel(BaseModel):
    account_id: str
    api_token: str
    project_name: str = "cfbox"
    uuid: Optional[str] = ""
    custom_path: Optional[str] = ""

class GithubTokenModel(BaseModel):
    github_token: str

class CustomJobUpdate(BaseModel):
    cron: str
    enabled: bool

class CustomJobCreate(BaseModel):
    country: str
    country_name: str
    cidrs: List[str]
    ports: List[int]
    cron: str = "0 0 * * 0"

class ScanRequest(BaseModel):
    cidrs: List[str]
    ports: List[int]
    country: str
    country_name: str = ""

class CronRequest(BaseModel):
    country: str
    cron: str

# --- Global State ---
IP_POOL: Dict[str, List[str]] = {}
LAST_CACHE_MTIME = 0
is_testing = False

# --- Helpers ---
def load_prober_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                if "cron_expression" in cfg and "cron_raw" not in cfg:
                    cfg["cron_raw"] = "0 0 * * 0"
                    cfg["cron_tested"] = "*/30 * * * *"
                return cfg
        except Exception as e:
            print(f"[Prober] 读取配置异常: {e}")

    default_txt = PROBER_DIR / "default.txt"
    default_subs = []
    if default_txt.exists():
        with open(default_txt, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    default_subs.append(line.strip())

    return {"subscriptions": default_subs, "cron_raw": "0 0 * * 0", "cron_tested": "*/30 * * * *"}

def save_prober_config(new_data: dict) -> dict:
    current = {}
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                current = json.load(f)
        except Exception:
            current = {}

    current.update(new_data)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=4, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    print(f"[Prober] 配置已更新并持久化至 {CONFIG_PATH}")
    return current

def reload_ip_pool():
    global IP_POOL, LAST_CACHE_MTIME
    if not CACHE_PATH.is_file():
        return

    try:
        mtime = os.path.getmtime(CACHE_PATH)
        if mtime == LAST_CACHE_MTIME:
            return

        new_pool = {}
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#" not in line:
                    continue
                ip_port, remark = line.split("#", 1)
                if remark.startswith("[") and remark.endswith("]"):
                    code = remark[1:3].upper()
                    if code not in new_pool:
                        new_pool[code] = []
                    new_pool[code].append(ip_port)

        IP_POOL = new_pool
        LAST_CACHE_MTIME = mtime
        print(f"[Prober] 成功加载 {sum(len(v) for v in IP_POOL.values())} 个 IP，涵盖 {len(IP_POOL)} 个国家/地区")
    except Exception as e:
        print(f"[Prober] 重新加载 IP 池失败: {e}")

def run_update_raw():
    print("[Prober] 触发后台 update_pool.py (Raw)...")
    raw_prog_file = PROBER_DIR / "raw_progress.json"
    try:
        with open(raw_prog_file, "w", encoding="utf-8") as f:
            json.dump({
                "is_running": True,
                "stage": "init",
                "stage_text": "正在初始化基础 GeoIP 池任务...",
                "progress_pct": 1,
                "total_nodes": 0,
                "pid": 0,
                "last_updated": time.time()
            }, f, ensure_ascii=False)
    except Exception:
        pass
    subprocess.Popen([sys.executable, "-u", UPDATE_SCRIPT], cwd=str(PROBER_DIR))

def run_update_tested():
    print("[Prober] 触发后台 test_pool.py (Tested)...")
    tested_prog_file = PROBER_DIR / "tested_progress.json"
    try:
        with open(tested_prog_file, "w", encoding="utf-8") as f:
            json.dump({
                "is_running": True,
                "status": "testing",
                "stage_text": "正在初始化测活与真实 TLS 握手探测...",
                "progress_pct": 1,
                "done": 0,
                "total": 0,
                "alive": 0,
                "pid": 0,
                "last_updated": time.time()
            }, f, ensure_ascii=False)
    except Exception:
        pass
    subprocess.Popen([sys.executable, "-u", "test_pool.py"], cwd=str(PROBER_DIR))

def run_test_pool_sync():
    global is_testing
    is_testing = True
    try:
        subprocess.run([sys.executable, "-u", "test_pool.py"], cwd=str(PROBER_DIR))
    finally:
        is_testing = False

def load_custom_jobs() -> dict:
    if not CUSTOM_JOBS_FILE.exists():
        return {}
    try:
        with open(CUSTOM_JOBS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_custom_jobs(jobs: dict):
    with open(CUSTOM_JOBS_FILE, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=4, ensure_ascii=False)

def run_custom_job(job_id: str):
    print(f"[Prober] 执行定制任务: {job_id}...")
    subprocess.Popen([sys.executable, "-u", "cron_custom_job.py", job_id], cwd=str(PROBER_DIR))

# --- Speedtest Core ---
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

ssl_ctx = ssl.create_default_context()
ssl_ctx.check_hostname = False
ssl_ctx.verify_mode = ssl.CERT_NONE

async def check_tcp_latency(ip_str: str, default_port: int, timeout_sec: float) -> dict:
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

    start_time = time.time()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, port),
            timeout=timeout_sec
        )
        latency = (time.time() - start_time) * 1000
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=0.3)
        except Exception:
            pass
    except Exception as e:
        return {"ip": ip_str, "latency": -1, "error": str(e), "status": "error"}

    # 模式分支判断
    cfg = load_prober_config()
    strict_mode = bool(cfg.get("strict_mode", True))
    if not strict_mode:
        if latency <= 2000:
            return {"ip": ip_str, "latency": latency, "status": "ok"}
        else:
            return {"ip": ip_str, "latency": -1, "error": "latency_exceeded", "status": "error"}

    # 严格筛选模式：仅限 CF 官方 TLS 端口 + 强制基于 Cloudflare 官方测速白名单做深度 TLS 握手，且延迟 <= 1800ms
    use_ssl = port in (443, 8443, 2053, 2083, 2087, 2096)
    if not use_ssl:
        return {"ip": ip_str, "latency": -1, "error": "non_cf_tls_port", "status": "error"}

    probe_sni = "speed.cloudflare.com"
    tls_start = time.time()
    try:
        r, w = await asyncio.wait_for(
            asyncio.open_connection(
                ip, port,
                ssl=ssl_ctx,
                server_hostname=probe_sni
            ),
            timeout=timeout_sec
        )
        tls_latency = (time.time() - tls_start) * 1000
        req = f"GET / HTTP/1.1\r\nHost: {probe_sni}\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n".encode()
        w.write(req)
        await w.drain()
        data = await asyncio.wait_for(r.read(512), timeout=timeout_sec)
        try:
            w.close()
            await asyncio.wait_for(w.wait_closed(), timeout=0.3)
        except Exception:
            pass
        if len(data) > 0 and tls_latency <= 1000:
            return {"ip": ip_str, "latency": tls_latency, "status": "ok"}
        else:
            return {"ip": ip_str, "latency": -1, "error": "tls_empty_resp_or_timeout", "status": "error"}
    except Exception as e:
        return {"ip": ip_str, "latency": -1, "error": f"tls_rst_or_timeout: {e}", "status": "error"}


# --- Routes: Config & Status ---
@router.get("/api/prober/config")
async def api_get_prober_config():
    return load_prober_config()

@router.post("/api/prober/config")
async def api_set_prober_config(config: ProberConfigModel):
    save_prober_config(config.dict(exclude_unset=True))
    sync_prober_scheduler()
    return {"status": "ok"}

@router.get("/api/config/github")
async def api_get_github_config():
    cfg = load_prober_config()
    return {
        "github_token": cfg.get("github_token", ""),
        "last_gist_url": cfg.get("last_gist_url", ""),
        "last_gist_filename": cfg.get("last_gist_filename", "")
    }

@router.post("/api/config/github")
async def api_set_github_config(req: GithubTokenModel):
    save_prober_config({"github_token": req.github_token})
    return {"status": "ok"}

@router.get("/api/prober/status")
async def api_prober_status():
    global is_testing
    # 检查并自动拉起可能异常中断的任务
    ensure_pool_tasks_recovered()

    raw_count = 0
    tested_count = 0

    # 读取基础池更新进度
    raw_progress = {"is_running": False, "stage_text": "", "progress_pct": 0, "total_nodes": 0}
    raw_prog_file = PROBER_DIR / "raw_progress.json"
    if raw_prog_file.exists():
        try:
            with open(raw_prog_file, "r", encoding="utf-8") as f:
                raw_progress = json.load(f)
                pid = raw_progress.get("pid", 0)
                alive = is_pid_alive(pid) if pid else False
                fresh = (time.time() - raw_progress.get("last_updated", 0)) < 25
                raw_progress["is_running"] = bool(raw_progress.get("is_running") and alive and fresh)
        except Exception:
            pass

    # 读取测速洗池进度
    tested_progress = {"is_running": False, "stage_text": "", "progress_pct": 0, "done": 0, "total": 0, "alive": 0}
    tested_prog_file = PROBER_DIR / "tested_progress.json"
    if tested_prog_file.exists():
        try:
            with open(tested_prog_file, "r", encoding="utf-8") as f:
                tested_progress = json.load(f)
                pid = tested_progress.get("pid", 0)
                alive = is_pid_alive(pid) if pid else False
                fresh = (time.time() - tested_progress.get("last_updated", 0)) < 25
                tested_progress["is_running"] = bool((tested_progress.get("is_running") and alive and fresh) or is_testing)
        except Exception:
            pass

    if CACHE_PATH.is_file():
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                raw_count = sum(1 for line in f if line.strip() and "#" in line)
        except Exception:
            pass
    if TESTED_POOL_PATH.is_file():
        try:
            with open(TESTED_POOL_PATH, "r", encoding="utf-8") as f:
                tested_count = sum(1 for line in f if line.strip() and "#" in line)
        except Exception:
            pass

    return {
        "is_testing": tested_progress.get("is_running", False),
        "is_updating_raw": raw_progress.get("is_running", False),
        "raw_progress": raw_progress,
        "tested_progress": tested_progress,
        "raw_count": raw_count,
        "tested_count": tested_count,
        "countries_count": len(IP_POOL)
    }

# --- Routes: CFBox Sync & Deploy ---
@router.get("/api/cfbox/config")
async def api_get_cfbox_config():
    try:
        from sync_cfbox import normalize_cfbox_config
        cfg = load_prober_config()
        return normalize_cfbox_config(cfg)
    except Exception as e:
        cfg = load_prober_config()
        return cfg.get("cfbox_sync", {"global_enabled": True, "concurrency": 5, "instances": []})

@router.post("/api/cfbox/config")
async def api_set_cfbox_config(req: Dict[str, Any]):
    cfg = load_prober_config()
    current_sync = cfg.get("cfbox_sync", {})
    current_sync.update(req)
    save_prober_config({"cfbox_sync": current_sync})
    return {"status": "ok", "config": current_sync}

@router.post("/api/cfbox/sync")
async def api_trigger_cfbox_sync(instance_id: Optional[str] = None, req_body: Optional[Dict[str, Any]] = None):
    target_id = instance_id
    if not target_id and req_body:
        target_id = req_body.get("instance_id")
    try:
        import importlib
        import sync_cfbox
        importlib.reload(sync_cfbox)
        success, msg = sync_cfbox.sync_to_cfbox(instance_id=target_id, force=True)
        return {"status": "ok" if success else "error", "message": msg}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/api/cfbox/instance/save")
async def api_save_cfbox_instance(req: Dict[str, Any]):
    try:
        import uuid as uuid_mod
        from sync_cfbox import normalize_cfbox_config
        cfg = load_prober_config()
        cfbox_cfg = normalize_cfbox_config(cfg)
        instances: List[Dict[str, Any]] = cfbox_cfg.get("instances", [])
        
        inst_id = req.get("id")
        if not inst_id:
            inst_id = f"inst_{uuid_mod.uuid4().hex[:8]}"
            req["id"] = inst_id
            instances.append(req)
        else:
            updated = False
            for idx, item in enumerate(instances):
                if item.get("id") == inst_id:
                    # 保留原有的同步记录（若未提供）
                    if "last_sync_time" not in req:
                        req["last_sync_time"] = item.get("last_sync_time", "")
                    if "last_sync_status" not in req:
                        req["last_sync_status"] = item.get("last_sync_status", "idle")
                    if "last_sync_msg" not in req:
                        req["last_sync_msg"] = item.get("last_sync_msg", "")
                    instances[idx] = req
                    updated = True
                    break
            if not updated:
                instances.append(req)
                
        cfbox_cfg["instances"] = instances
        save_prober_config({"cfbox_sync": cfbox_cfg})
        return {"status": "ok", "instance": req}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/api/cfbox/instance/delete")
async def api_delete_cfbox_instance(req: Dict[str, Any]):
    try:
        from sync_cfbox import normalize_cfbox_config
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_prober_config()
        cfbox_cfg = normalize_cfbox_config(cfg)
        instances = [item for item in cfbox_cfg.get("instances", []) if item.get("id") != inst_id]
        cfbox_cfg["instances"] = instances
        save_prober_config({"cfbox_sync": cfbox_cfg})
        return {"status": "ok", "deleted_id": inst_id}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/api/cfbox/instance/toggle")
async def api_toggle_cfbox_instance(req: Dict[str, Any]):
    try:
        from sync_cfbox import normalize_cfbox_config
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_prober_config()
        cfbox_cfg = normalize_cfbox_config(cfg)
        for item in cfbox_cfg.get("instances", []):
            if item.get("id") == inst_id:
                item["enabled"] = not item.get("enabled", True)
                break
        save_prober_config({"cfbox_sync": cfbox_cfg})
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.get("/api/cfbox/candidates")
async def api_get_cfbox_candidates():
    if not TESTED_POOL_PATH.is_file():
        return {"status": "error", "message": "优选节点池尚未生成，请先执行测速洗池", "items": [], "countries": []}
    try:
        items = []
        countries_set = set()
        with open(TESTED_POOL_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#" not in line:
                    continue
                ip_port, remark = line.split("#", 1)
                port = 443
                if ":" in ip_port:
                    p_str = ip_port.rsplit(":", 1)[1]
                    if p_str.isdigit():
                        port = int(p_str)
                if port not in (443, 8443, 2053, 2083, 2087, 2096):
                    continue

                clean_remark = remark.strip("[]")

                lat_m = re.search(r'(\d+(?:\.\d+)?)\s*ms', clean_remark)
                try:
                    latency = float(lat_m.group(1)) if lat_m else 9999.0
                except Exception:
                    latency = 9999.0

                cc_m = re.search(r'\b([A-Z]{2})\b(?:\s+([\u4e00-\u9fa5A-Za-z]+))?', clean_remark)
                if cc_m:
                    cc = cc_m.group(1).upper()
                    cname = cc_m.group(2) or ""
                else:
                    cc = "XX"
                    cname = "未知"

                country_label = f"{cc} {cname}".strip()
                countries_set.add(country_label)

                items.append({
                    "raw": line,
                    "ip_port": ip_port,
                    "cc": cc,
                    "cname": cname,
                    "country": country_label,
                    "latency": latency,
                    "remark": clean_remark
                })

        items.sort(key=lambda x: x["latency"])
        return {
            "status": "ok",
            "total": len(items),
            "countries": sorted(list(countries_set)),
            "items": items
        }
    except Exception as e:
        return {"status": "error", "message": str(e), "items": [], "countries": []}


@router.post("/api/cfbox/deploy")
async def api_trigger_cfbox_deploy(req: DeployCFBoxModel, background_tasks: BackgroundTasks):
    cmd = [
        sys.executable, "-u", "deploy_cfbox.py",
        "--account-id", req.account_id,
        "--api-token", req.api_token,
        "--project-name", req.project_name
    ]
    if req.uuid:
        cmd.extend(["--uuid", req.uuid])
    if req.custom_path:
        cmd.extend(["--custom-path", req.custom_path])

    def run_deploy():
        subprocess.run(cmd, cwd=str(PROBER_DIR))

    background_tasks.add_task(run_deploy)
    return {"status": "started", "message": "部署任务已在后台启动，脚本正在执行：创建 KV 命名空间 -> 绑定环境变量 -> Wrangler 发布 Pages。"}

# ==============================================================================
# CF Proxy 代理节点管理 API
# ==============================================================================

class CFProxyInstanceModel(BaseModel):
    id: Optional[str] = None
    name: str = "CFProxy 实例"
    channel_type: Optional[str] = "cfbox"
    enabled: bool = True
    push_mode: Optional[str] = "rules"
    selected_nodes: Optional[List[str]] = []
    url: str = ""
    uuid: str = ""
    custom_path: Optional[str] = ""
    admin_password: Optional[str] = ""
    max_nodes: int = 499
    default_per_country: int = 0
    country_rules: Dict[str, int] = {}
    selected_countries: Optional[List[str]] = []
    last_sync_time: Optional[str] = ""
    last_sync_status: Optional[str] = "idle"
    last_sync_msg: Optional[str] = ""
    last_sync_count: int = 0


@router.get("/api/cfproxy/config")
async def api_get_cfproxy_config():
    """获取 CFProxy 配置"""
    try:
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {})
        if not isinstance(cfproxy_cfg, dict):
            cfproxy_cfg = {"global_enabled": True, "concurrency": 5, "instances": []}
        if "instances" not in cfproxy_cfg:
            cfproxy_cfg["instances"] = []
        # 补全默认字段
        for inst in cfproxy_cfg["instances"]:
            if "channel_type" not in inst:
                inst["channel_type"] = "cfbox"
            if "push_mode" not in inst:
                inst["push_mode"] = "rules"
            if "selected_countries" not in inst:
                inst["selected_countries"] = []
        return cfproxy_cfg
    except Exception as e:
        return {"global_enabled": True, "concurrency": 5, "instances": [], "error": str(e)}


@router.post("/api/cfproxy/config")
async def api_set_cfproxy_config(req: Dict[str, Any]):
    """保存 CFProxy 配置 (仅更新全局设置，不覆盖实例)"""
    try:
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {})
        if not isinstance(cfproxy_cfg, dict):
            cfproxy_cfg = {}
        cfproxy_cfg["global_enabled"] = req.get("global_enabled", True)
        cfproxy_cfg["concurrency"] = int(req.get("concurrency", 5))
        # 仅当请求体显式包含 instances 时才更新，避免前端误覆盖
        if "instances" in req:
            cfproxy_cfg["instances"] = req["instances"]
        cfg["cfproxy_sync"] = cfproxy_cfg
        save_prober_config(cfg)
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/api/cfproxy/sync")
async def api_trigger_cfproxy_sync(instance_id: Optional[str] = None, req_body: Optional[Dict[str, Any]] = None):
    """触发 CFProxy 节点同步推送"""
    target_id = instance_id
    if not target_id and req_body:
        target_id = req_body.get("instance_id")
    try:
        import importlib
        import sync_cfbox
        importlib.reload(sync_cfbox)
        # 更新 sync_cfbox 以使用 cfproxy_sync 配置
        cfg = load_prober_config()
        if "cfproxy_sync" in cfg:
            cfg["cfbox_sync"] = cfg["cfproxy_sync"]
            save_prober_config(cfg)
        success, msg = sync_cfbox.sync_to_cfbox(instance_id=target_id, force=True)
        return {"status": "ok" if success else "error", "message": msg}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/api/cfproxy/instance/save")
async def api_save_cfproxy_instance(req: Dict[str, Any]):
    """保存/创建 CFProxy 实例"""
    try:
        import uuid as uuid_mod
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {"global_enabled": True, "concurrency": 5, "instances": []})
        if not isinstance(cfproxy_cfg, dict):
            cfproxy_cfg = {"global_enabled": True, "concurrency": 5, "instances": []}
        instances = cfproxy_cfg.get("instances", [])

        inst_id = req.get("id")
        if not inst_id:
            inst_id = f"cfpx_{uuid_mod.uuid4().hex[:8]}"
            req["id"] = inst_id
            instances.append(req)
        else:
            updated = False
            for idx, item in enumerate(instances):
                if item.get("id") == inst_id:
                    if "last_sync_time" not in req:
                        req["last_sync_time"] = item.get("last_sync_time", "")
                    if "last_sync_status" not in req:
                        req["last_sync_status"] = item.get("last_sync_status", "idle")
                    if "last_sync_msg" not in req:
                        req["last_sync_msg"] = item.get("last_sync_msg", "")
                    instances[idx] = req
                    updated = True
                    break
            if not updated:
                instances.append(req)

        cfproxy_cfg["instances"] = instances
        cfg["cfproxy_sync"] = cfproxy_cfg
        save_prober_config(cfg)
        return {"status": "ok", "instance": req}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/api/cfproxy/instance/delete")
async def api_delete_cfproxy_instance(req: Dict[str, Any]):
    """删除 CFProxy 实例"""
    try:
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {"instances": []})
        instances = [item for item in cfproxy_cfg.get("instances", []) if item.get("id") != inst_id]
        cfproxy_cfg["instances"] = instances
        cfg["cfproxy_sync"] = cfproxy_cfg
        save_prober_config(cfg)
        return {"status": "ok", "deleted_id": inst_id}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.post("/api/cfproxy/instance/toggle")
async def api_toggle_cfproxy_instance(req: Dict[str, Any]):
    """切换 CFProxy 实例启用状态"""
    try:
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {"instances": []})
        for item in cfproxy_cfg.get("instances", []):
            if item.get("id") == inst_id:
                item["enabled"] = not item.get("enabled", True)
                break
        cfg["cfproxy_sync"] = cfproxy_cfg
        save_prober_config(cfg)
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/api/cfproxy/countries")
async def api_get_cfproxy_countries():
    """从 tested_pool.txt 提取所有可用国家列表"""
    if not TESTED_POOL_PATH.is_file():
        return {"status": "error", "message": "优选节点池尚未生成，请先执行测速洗池", "countries": []}
    try:
        countries = {}
        with open(TESTED_POOL_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#" not in line:
                    continue
                ip_port, remark = line.split("#", 1)
                port = 443
                if ":" in ip_port:
                    p_str = ip_port.rsplit(":", 1)[1]
                    if p_str.isdigit():
                        port = int(p_str)
                if port not in (443, 8443, 2053, 2083, 2087, 2096):
                    continue

                clean_remark = remark.strip("[]")
                lat_m = re.search(r'(\d+(?:\.\d+)?)\s*ms', clean_remark)
                try:
                    latency = float(lat_m.group(1)) if lat_m else 9999.0
                except Exception:
                    latency = 9999.0

                cc_m = re.search(r'\b([A-Z]{2})\b(?:\s+([一-龥A-Za-z]+))?', clean_remark)
                if cc_m:
                    cc = cc_m.group(1).upper()
                    cname = cc_m.group(2) or ""
                else:
                    cc = "XX"
                    cname = "未知"

                if cc not in countries:
                    countries[cc] = {"code": cc, "name": cname, "count": 0, "total_latency": 0.0}
                countries[cc]["count"] += 1
                countries[cc]["total_latency"] += latency

        # 计算平均延迟并排序
        result = []
        for cc, data in countries.items():
            avg_lat = data["total_latency"] / data["count"] if data["count"] > 0 else 0
            result.append({
                "code": data["code"],
                "name": data["name"],
                "count": data["count"],
                "avg_latency": round(avg_lat, 1)
            })
        result.sort(key=lambda x: x["count"], reverse=True)
        return {"status": "ok", "countries": result}
    except Exception as e:
        return {"status": "error", "message": str(e), "countries": []}


@router.get("/api/cfproxy/sync_status")
async def api_get_cfproxy_sync_status():
    """获取 CFProxy 同步状态"""
    try:
        cfg = load_prober_config()
        cfproxy_cfg = cfg.get("cfproxy_sync", {"global_enabled": True, "instances": []})
        if not isinstance(cfproxy_cfg, dict):
            cfproxy_cfg = {"global_enabled": True, "instances": []}
        # 从 cfbox_sync 读取最新同步结果
        cfbox_cfg = cfg.get("cfbox_sync", {})
        instances = cfproxy_cfg.get("instances", [])
        for inst in instances:
            inst_id = inst.get("id")
            for cf_inst in cfbox_cfg.get("instances", []):
                if cf_inst.get("id") == inst_id:
                    inst["last_sync_time"] = cf_inst.get("last_sync_time", "")
                    inst["last_sync_status"] = cf_inst.get("last_sync_status", "idle")
                    inst["last_sync_msg"] = cf_inst.get("last_sync_msg", "")
        return {"status": "ok", "config": cfproxy_cfg}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# --- Routes: Pool Triggers & Inspection ---
@router.post("/api/trigger_update_raw")
async def api_trigger_update_raw():
    global is_testing
    if is_testing:
        return {"status": "busy", "message": "测速洗池正在进行中，请等待其完成后再更新基础池"}
    tested_prog_file = PROBER_DIR / "tested_progress.json"
    if tested_prog_file.exists():
        try:
            with open(tested_prog_file, "r", encoding="utf-8") as f:
                p = json.load(f)
                if p.get("is_running") and (time.time() - p.get("last_updated", 0) < 30):
                    return {"status": "busy", "message": "测速洗池正在进行中，请等待其完成后再更新基础池"}
        except Exception:
            pass

    raw_prog_file = PROBER_DIR / "raw_progress.json"
    if raw_prog_file.exists():
        try:
            with open(raw_prog_file, "r", encoding="utf-8") as f:
                p = json.load(f)
                if p.get("is_running") and (time.time() - p.get("last_updated", 0) < 180):
                    return {"status": "busy", "message": "基础池更新已在进行中"}
        except Exception:
            pass
    run_update_raw()
    return {"status": "ok"}

@router.post("/api/trigger_update_tested")
async def api_trigger_update_tested(background_tasks: BackgroundTasks):
    global is_testing
    if is_testing:
        return {"status": "busy", "message": "测速洗池已在进行中"}
    tested_prog_file = PROBER_DIR / "tested_progress.json"
    if tested_prog_file.exists():
        try:
            with open(tested_prog_file, "r", encoding="utf-8") as f:
                p = json.load(f)
                if p.get("is_running") and (time.time() - p.get("last_updated", 0) < 30):
                    return {"status": "busy", "message": "测速洗池已在进行中"}
        except Exception:
            pass

    raw_prog_file = PROBER_DIR / "raw_progress.json"
    if raw_prog_file.exists():
        try:
            with open(raw_prog_file, "r", encoding="utf-8") as f:
                p = json.load(f)
                if p.get("is_running") and (time.time() - p.get("last_updated", 0) < 180):
                    return {"status": "busy", "message": "基础池更新正在进行中，请等待其完成后再进行测速"}
        except Exception:
            pass

    background_tasks.add_task(run_test_pool_sync)
    return {"status": "ok"}

@router.post("/api/update_mmdb")
async def api_update_mmdb():
    subprocess.Popen([sys.executable, "-u", "update_mmdb.py"], cwd=str(PROBER_DIR))
    return {"status": "ok"}

def _extract_ip_from_line(line: str) -> str:
    ip_part = line.split("#", 1)[0].strip()
    if ip_part.startswith("[") and "]:" in ip_part:
        return ip_part[1:ip_part.index("]:")]
    if ip_part.count(":") == 1:
        return ip_part.split(":", 1)[0]
    return ip_part.strip("[]")


def _get_mmdb_reader():
    import geoip2.database
    for name in ("GeoLite2-Country.mmdb", "GeoLite2-Country-local.mmdb"):
        p = PROBER_DIR / name
        if p.is_file():
            return geoip2.database.Reader(str(p))
    return None


@router.get("/api/pool/{pool_type}")
async def api_get_pool(pool_type: str, native_only: bool = False):
    path = TESTED_POOL_PATH if pool_type == "tested" else CACHE_PATH
    if not path.is_file():
        return {"status": "error", "message": "节点池暂未生成，请触发更新或等待后台测试完毕"}
    reader = None
    try:
        if native_only and pool_type == "tested":
            try:
                reader = _get_mmdb_reader()
            except Exception:
                reader = None
        data = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#" not in line:
                    continue
                _, remark = line.split("#", 1)
                country_key = remark.strip("[]")
                if country_key.endswith("ms"):
                    if " " in country_key:
                        country_key = country_key.rsplit(" ", 1)[0]

                if country_key not in data:
                    data[country_key] = []

                ip = _extract_ip_from_line(line)
                if pool_type == "tested" and ip.count(".") == 3 and ip.endswith(".0"):
                    continue

                if native_only and pool_type == "tested":
                    if reader is None:
                        continue
                    target_cc = country_key.split(" ", 1)[0].strip().upper()
                    try:
                        resp = reader.country(ip)
                        reg_cc = (resp.registered_country.iso_code or "").upper()
                        if not target_cc or reg_cc != target_cc:
                            continue
                    except Exception:
                        continue

                data[country_key].append(line)
        return {"status": "ok", "data": data, "native_only": bool(native_only and pool_type == "tested")}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass

@router.post("/api/speedtest", response_model=SpeedtestResponse)
async def api_speedtest(req: SpeedtestRequest):
    reload_ip_pool()
    country_results = {}
    timeout_sec = req.timeout_ms / 1000.0

    for country in req.countries:
        country_code = country.upper()
        pool = IP_POOL.get(country_code, [])
        if not pool:
            continue

        candidates = pool[:20] + random.sample(pool[20:], min(30, len(pool)-20)) if len(pool) > 20 else pool
        tasks = [check_tcp_latency(ip, req.port, timeout_sec) for ip in candidates]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        valid_results = [r for r in results if isinstance(r, dict) and r.get("status") == "ok"]
        if valid_results:
            valid_results.sort(key=lambda x: x["latency"])
            best_nodes = valid_results[:req.limit]
            country_results[country_code] = {
                "best_ip": best_nodes[0]["ip"],
                "latency": best_nodes[0]["latency"],
                "status": "ok",
                "ips": [{"ip": n["ip"], "latency": n["latency"]} for n in best_nodes]
            }

    return SpeedtestResponse(country_results=country_results)

# --- Routes: Custom Subscriptions ---
@router.get("/api/custom_sub/zones")
async def api_custom_sub_zones():
    zones = []
    countries_dir = PROBER_DIR / "countries"
    if countries_dir.exists():
        for f in os.listdir(countries_dir):
            if f.endswith(".zone"):
                zones.append(f.replace(".zone", ""))
    return {"zones": sorted(zones)}

@router.get("/api/custom_sub/zone/{country}")
async def api_custom_sub_zone(country: str):
    cidrs = []
    countries_dir = PROBER_DIR / "countries"
    if country == "ALL":
        if countries_dir.exists():
            for f in os.listdir(countries_dir):
                if f.endswith(".zone"):
                    with open(countries_dir / f, "r") as zf:
                        cidrs.extend(zf.read().splitlines())
    else:
        path = countries_dir / f"{country.lower()}.zone"
        if path.exists():
            with open(path, "r") as zf:
                cidrs = zf.read().splitlines()
    return {"cidrs": cidrs}

@router.get("/api/custom_sub/jobs")
async def api_get_custom_jobs():
    return load_custom_jobs()

@router.post("/api/custom_sub/jobs")
async def api_create_custom_job(req: CustomJobCreate):
    jobs = load_custom_jobs()
    job_id = f"{req.country.upper()}.JOB"
    jobs[job_id] = {
        "job_id": job_id,
        "country": req.country,
        "country_name": req.country_name,
        "cidrs": req.cidrs,
        "ports": req.ports,
        "cron": req.cron,
        "enabled": True,
        "status": "idle",
        "run_count": 0,
        "fail_count": 0,
        "gist_url": ""
    }
    save_custom_jobs(jobs)
    sync_prober_scheduler()
    return {"status": "ok", "job_id": job_id}

@router.put("/api/custom_sub/jobs/{job_id}")
async def api_update_custom_job(job_id: str, req: CustomJobUpdate):
    jobs = load_custom_jobs()
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    jobs[job_id]["cron"] = req.cron
    jobs[job_id]["enabled"] = req.enabled
    save_custom_jobs(jobs)
    sync_prober_scheduler()
    return {"status": "ok"}

@router.delete("/api/custom_sub/jobs/{job_id}")
async def api_delete_custom_job(job_id: str):
    jobs = load_custom_jobs()
    if job_id in jobs:
        del jobs[job_id]
        save_custom_jobs(jobs)
        sync_prober_scheduler()
    return {"status": "ok"}

@router.post("/api/custom_sub/jobs/{job_id}/execute")
async def api_execute_custom_job(job_id: str):
    jobs = load_custom_jobs()
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    run_custom_job(job_id)
    return {"status": "started"}

@router.get("/api/custom_sub/jobs/{job_id}/download")
async def api_download_custom_job(job_id: str):
    path = PROBER_DIR / f"job_results_{job_id}.txt"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Result file not found")
    return FileResponse(str(path), media_type="text/plain", filename=f"best_cf_{job_id}_ips.txt")

SCAN_TASK_FILE = PROBER_DIR / "scan_task.json"
SCAN_PROGRESS_FILE = PROBER_DIR / "scan_progress.json"

def is_pid_alive(pid: int) -> bool:
    """检查操作系统进程是否存在且非僵尸/死亡进程"""
    if not pid or pid <= 0:
        return False
    # 尝试回收可能已退出的子进程
    try:
        os.waitpid(pid, os.WNOHANG)
    except Exception:
        pass

    try:
        stat_file = Path(f"/proc/{pid}/status")
        if stat_file.exists():
            try:
                with open(stat_file, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("State:"):
                            state_val = line.split("State:")[1].strip()
                            # 过滤僵尸 (Z) 或死亡 (X) 进程
                            if state_val.startswith("Z") or state_val.startswith("X"):
                                return False
                            break
            except Exception:
                pass
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False

def get_scanner_state() -> dict:
    """综合读取任务配置、心跳与操作系统 PID 真实状态"""
    state = {
        "is_active": False,
        "is_interrupted": False,
        "pid": 0,
        "status": "idle",
        "scanned": 0,
        "total": 0,
        "auto_recover": False,
        "task_data": {}
    }

    task_file = SCAN_TASK_FILE
    prog_file = SCAN_PROGRESS_FILE

    task = {}
    if task_file.exists():
        try:
            with open(task_file, "r", encoding="utf-8") as f:
                task = json.load(f)
        except Exception:
            pass

    prog = {}
    if prog_file.exists():
        try:
            with open(prog_file, "r", encoding="utf-8") as f:
                prog = json.load(f)
        except Exception:
            pass

    state["task_data"] = task
    state["scanned"] = prog.get("scanned", task.get("scanned_tasks", 0))
    state["total"] = prog.get("total", task.get("total_tasks", 0))
    state["auto_recover"] = task.get("auto_recover", prog.get("is_running", False))
    
    pid = prog.get("pid") or task.get("pid", 0)
    state["pid"] = pid
    
    alive = is_pid_alive(pid)
    heartbeat = prog.get("last_heartbeat") or task.get("last_heartbeat", 0)
    # 心跳每2秒刷新，若超过10秒未心跳则判定进程已卡死或死亡
    fresh = (time.time() - heartbeat) < 10 if heartbeat else False
    
    status = task.get("status", prog.get("status", "idle"))
    is_running_flag = prog.get("is_running") or task.get("is_running", False)

    if is_running_flag or status == "running":
        if alive and fresh:
            state["is_active"] = True
            state["status"] = "running"
        else:
            state["is_interrupted"] = True
            state["status"] = "interrupted"
    else:
        state["status"] = status

    return state

def ensure_scanner_recovered() -> bool:
    """非正常中断自动拉起看门狗"""
    state = get_scanner_state()
    if state["is_active"]:
        return False

    # 若状态为中断，或仍要求 auto_recover 且任务未最终完成/主动停止
    should_recover = (
        state["is_interrupted"] or 
        (state["auto_recover"] and state["status"] not in ("completed", "stopped"))
    )
    if should_recover:
        # 确保未扫满
        if state["total"] == 0 or state["scanned"] < state["total"]:
            print(f"[Prober Auto-Recovery] ⚠️ 检测到扫描任务中断 (PID={state['pid']} 已死亡)，正在自动从断点拉起续扫 (已扫: {state['scanned']}/{state['total']})...")
            try:
                proc = subprocess.Popen([sys.executable, "-u", "scanner.py", "--resume"], cwd=str(PROBER_DIR))
                print(f"[Prober Auto-Recovery] ✅ 断点续扫进程已成功拉起，新 PID={proc.pid}")
                return True
            except Exception as e:
                print(f"[Prober Auto-Recovery] ❌ 拉起断点续扫失败: {e}")
    return False

def ensure_pool_tasks_recovered() -> bool:
    """非正常中断自动恢复看门狗 (基础池更新与测速洗池)"""
    global is_testing
    raw_prog_file = PROBER_DIR / "raw_progress.json"
    tested_prog_file = PROBER_DIR / "tested_progress.json"

    # 全局看门狗自动恢复冷却时间 (至少间隔 90 秒才允许触发一次自动恢复，杜绝死循环重启)
    global _LAST_RECOVERY_TRY
    if "_LAST_RECOVERY_TRY" not in globals():
        _LAST_RECOVERY_TRY = 0
    now_ts = time.time()
    if now_ts - _LAST_RECOVERY_TRY < 90:
        return False

    raw_active = False
    raw_interrupted = False
    raw_data = {}
    if raw_prog_file.exists():
        try:
            with open(raw_prog_file, "r", encoding="utf-8") as f:
                raw_data = json.load(f)
            pid = raw_data.get("pid", 0)
            alive = is_pid_alive(pid) if pid else False
            fresh = (now_ts - raw_data.get("last_updated", 0)) < 120
            if raw_data.get("is_running") or raw_data.get("auto_recover"):
                if alive and fresh:
                    raw_active = True
                elif not fresh and not alive:
                    raw_interrupted = True
        except Exception:
            pass

    tested_active = False
    tested_interrupted = False
    tested_data = {}
    if tested_prog_file.exists():
        try:
            with open(tested_prog_file, "r", encoding="utf-8") as f:
                tested_data = json.load(f)
            pid = tested_data.get("pid", 0)
            alive = is_pid_alive(pid) if pid else False
            fresh = (now_ts - tested_data.get("last_updated", 0)) < 120
            if tested_data.get("is_running") or tested_data.get("auto_recover"):
                if (alive and fresh) or is_testing or (alive and not fresh):
                    # 只要进程依然存活，绝不能判定为中断！
                    tested_active = True
                elif not alive and not fresh:
                    tested_interrupted = True
        except Exception:
            pass

    # 1. 优先恢复基础池更新
    if raw_interrupted and not raw_active and not tested_active:
        _LAST_RECOVERY_TRY = now_ts
        print(f"[Prober Auto-Recovery] ⚠️ 检测到基础池更新任务中断 (PID={raw_data.get('pid')})，正在自动重启执行...")
        try:
            run_update_raw()
            return True
        except Exception as e:
            print(f"[Prober Auto-Recovery] ❌ 自动重启基础池更新失败: {e}")

    # 2. 若基础池未在执行，恢复测速洗池
    if tested_interrupted and not tested_active and not raw_active and not raw_interrupted:
        _LAST_RECOVERY_TRY = now_ts
        print(f"[Prober Auto-Recovery] ⚠️ 检测到测速洗池任务中断 (PID={tested_data.get('pid')}，已测: {tested_data.get('done', 0)}/{tested_data.get('total', 0)})，正在自动拉起断点续测...")
        try:
            run_update_tested()
            return True
        except Exception as e:
            print(f"[Prober Auto-Recovery] ❌ 自动恢复测速洗池失败: {e}")

    return False

def stop_scanner():
    """主动停止扫描任务"""
    state = get_scanner_state()
    pid = state["pid"]
    if pid and is_pid_alive(pid):
        try:
            os.kill(pid, 15)
            time.sleep(0.5)
            if is_pid_alive(pid):
                os.kill(pid, 9)
        except Exception:
            pass

    now = time.time()
    if SCAN_TASK_FILE.exists():
        try:
            with open(SCAN_TASK_FILE, "r", encoding="utf-8") as f:
                task = json.load(f)
            task["is_running"] = False
            task["status"] = "stopped"
            task["auto_recover"] = False
            task["last_heartbeat"] = now
            with open(SCAN_TASK_FILE, "w", encoding="utf-8") as f:
                json.dump(task, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    if SCAN_PROGRESS_FILE.exists():
        try:
            with open(SCAN_PROGRESS_FILE, "r", encoding="utf-8") as f:
                prog = json.load(f)
            prog["is_running"] = False
            prog["status"] = "stopped"
            prog["last_heartbeat"] = now
            with open(SCAN_PROGRESS_FILE, "w", encoding="utf-8") as f:
                json.dump(prog, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

@router.post("/api/custom_sub/scan")
async def api_custom_sub_scan(req: ScanRequest):
    state = get_scanner_state()
    if state["is_active"]:
        return {"status": "busy", "message": "已有扫描任务正在执行中"}

    # 清理旧残留进程
    if state["pid"] and is_pid_alive(state["pid"]):
        stop_scanner()

    with open(PROBER_DIR / "temp_scan_req.json", "w", encoding="utf-8") as f:
        json.dump({"cidrs": req.cidrs}, f)

    ports_str = ",".join(map(str, req.ports))
    proc = subprocess.Popen([sys.executable, "-u", "scanner.py", req.country, ports_str, req.country_name], cwd=str(PROBER_DIR))
    return {"status": "started", "pid": proc.pid}

@router.get("/api/custom_sub/progress")
async def api_custom_sub_progress():
    # 轮询时自检并触发自动恢复
    ensure_scanner_recovered()

    progress = {
        "scanned": 0,
        "total": 0,
        "is_running": False,
        "status": "idle",
        "results": [],
        "resumed": False,
        "resume_count": 0
    }

    if SCAN_PROGRESS_FILE.exists():
        try:
            with open(SCAN_PROGRESS_FILE, "r", encoding="utf-8") as f:
                progress.update(json.load(f))
        except Exception:
            pass

    # 结合最新进程状态纠偏
    state = get_scanner_state()
    progress["is_running"] = state["is_active"]
    progress["status"] = state["status"]
    if state["is_interrupted"]:
        progress["status"] = "recovering"
        progress["is_running"] = True

    local_pool = PROBER_DIR / "local_custom_pool.txt"
    if local_pool.exists():
        try:
            with open(local_pool, "r", encoding="utf-8") as f:
                progress["results"] = f.read().splitlines()
        except Exception:
            pass

    return progress

@router.post("/api/custom_sub/stop")
async def api_custom_sub_stop():
    stop_scanner()
    return {"status": "stopped"}

@router.post("/api/custom_sub/cron")
async def api_custom_sub_cron(req: CronRequest):
    return {"status": "ok"}

@router.get("/api/local_sub")
async def api_local_sub():
    local_pool = PROBER_DIR / "local_custom_pool.txt"
    if local_pool.exists():
        try:
            with open(local_pool, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read(), media_type="text/plain")
        except Exception:
            pass
    return HTMLResponse(content="", media_type="text/plain")

class PushGithubRequest(BaseModel):
    country: Optional[str] = "custom"
    content: Optional[str] = None

@router.post("/api/custom_sub/push_github")
async def api_push_custom_sub_to_github(req: PushGithubRequest = None):
    cfg = load_prober_config()
    token = cfg.get("github_token", "").strip()
    if not token:
        return {"status": "error", "message": "未配置 GITHUB_TOKEN，请先点击「🔑 设置 GITHUB_TOKEN」保存拥有 gist 权限的访问令牌"}

    country = (req.country if req and req.country else "custom").lower()
    gist_filename = f"best_cf_{country}_ips.txt"

    content = req.content if req and req.content else ""
    if not content:
        local_pool = PROBER_DIR / "local_custom_pool.txt"
        if local_pool.exists():
            try:
                with open(local_pool, "r", encoding="utf-8") as f:
                    content = f.read().strip()
            except Exception:
                content = ""

    if not content.strip():
        return {"status": "error", "message": "CF IP 优选列表为空，请先执行寻找或等待扫描结果"}

    try:
        from gist_uploader import upload_to_gist
        gist_url = upload_to_gist(token, gist_filename, content)
        if gist_url:
            save_prober_config({"last_gist_url": gist_url, "last_gist_filename": gist_filename})
            return {
                "status": "ok",
                "gist_url": gist_url,
                "filename": gist_filename,
                "message": f"成功推送到 GitHub Gist！文件名为 {gist_filename}"
            }
        else:
            return {"status": "error", "message": "推送到 GitHub Gist 失败，请检查 Token 权限 (需勾选 gist 权限)"}
    except Exception as e:
        return {"status": "error", "message": f"推送异常: {str(e)}"}

# --- Standalone UI Pages ---
@router.get("/custom_sub", response_class=HTMLResponse)
async def serve_custom_sub_page():
    custom_sub_file = PROBER_DIR / "custom_sub.html"
    if custom_sub_file.exists():
        with open(custom_sub_file, "r", encoding="utf-8") as f:
            return f.read()
    return "<h3>custom_sub.html not found</h3>"

@router.get("/prober", response_class=HTMLResponse)
async def serve_prober_page():
    prober_main = PROBER_DIR / "main.py"
    if prober_main.exists():
        try:
            with open(prober_main, "r", encoding="utf-8") as f:
                content = f.read()
            start_marker = 'html_content = """'
            end_marker = '"""\n    return html_content'
            if start_marker in content and end_marker in content:
                raw_html = content.split(start_marker, 1)[1].split(end_marker, 1)[0]
                raw_html = raw_html.replace("`/api/config", "`/api/prober/config")
                raw_html = raw_html.replace("'/api/config'", "'/api/prober/config'")
                raw_html = raw_html.replace("'/api/config?", "'/api/prober/config?")
                raw_html = raw_html.replace('"/api/config"', '"/api/prober/config"')
                raw_html = raw_html.replace('"/api/config?', '"/api/prober/config?')
                raw_html = raw_html.replace("`/api/status", "`/api/prober/status")
                raw_html = raw_html.replace("'/api/status'", "'/api/prober/status'")
                raw_html = raw_html.replace("'/api/status?", "'/api/prober/status?")
                raw_html = raw_html.replace('"/api/status"', '"/api/prober/status"')
                raw_html = raw_html.replace('"/api/status?', '"/api/prober/status?')
                return raw_html
        except Exception as e:
            return f"<h3>加载 Prober 控制台异常: {e}</h3>"
    return "<h3>Prober 控制台主文件未找到</h3>"

# --- 统一调度器对接 ---
def sync_prober_scheduler():
    """将 Prober 的定时任务同步注册到 FreeSub 主调度器中"""
    try:
        from web.scheduler import scheduler as freesub_sched
        apsched = freesub_sched.get_apscheduler()
        if not apsched:
            return

        from apscheduler.triggers.cron import CronTrigger

        cfg = load_prober_config()
        cron_raw = cfg.get("cron_raw", "0 0 * * 0")
        cron_tested = cfg.get("cron_tested", "*/30 * * * *")
        cron_raw_enabled = cfg.get("cron_raw_enabled", True)
        cron_tested_enabled = cfg.get("cron_tested_enabled", True)
        watchdog_enabled = cfg.get("watchdog_enabled", True)

        def _add_or_replace(job_id: str, expr: str, func, args=None, enabled: bool = True):
            if apsched.get_job(job_id):
                apsched.remove_job(job_id)
            if not enabled:
                return
            if not expr or not expr.strip():
                return
            try:
                parts = expr.strip().split()
                if len(parts) == 6:
                    trigger = CronTrigger(second=parts[0], minute=parts[1], hour=parts[2], day=parts[3], month=parts[4], day_of_week=parts[5])
                elif len(parts) == 5:
                    trigger = CronTrigger.from_crontab(expr)
                else:
                    return
                if args:
                    apsched.add_job(func, trigger, id=job_id, args=args)
                else:
                    apsched.add_job(func, trigger, id=job_id)
            except Exception as e:
                print(f"[Prober Scheduler] 注册任务 {job_id} 失败: {e}")

        _add_or_replace("prober_update_job_raw", cron_raw, run_update_raw, enabled=cron_raw_enabled)
        _add_or_replace("prober_update_job_tested", cron_tested, run_update_tested, enabled=cron_tested_enabled)

        jobs = load_custom_jobs()
        for j in apsched.get_jobs():
            if j.id.startswith("prober_custom_"):
                apsched.remove_job(j.id)

        for job_id, job in jobs.items():
            if job.get("enabled", True):
                _add_or_replace(f"prober_custom_{job_id}", job.get("cron", "0 0 * * 0"), run_custom_job, args=[job_id], enabled=True)

        from apscheduler.triggers.interval import IntervalTrigger
        if apsched.get_job("prober_scanner_watchdog"):
            apsched.remove_job("prober_scanner_watchdog")
        if apsched.get_job("prober_unified_watchdog"):
            apsched.remove_job("prober_unified_watchdog")

        if watchdog_enabled:
            def prober_unified_watchdog():
                try:
                    ensure_scanner_recovered()
                except Exception as e:
                    print(f"[Watchdog] 自建扫描看门狗异常: {e}")
                try:
                    ensure_pool_tasks_recovered()
                except Exception as e:
                    print(f"[Watchdog] 节点池自动恢复看门狗异常: {e}")

            apsched.add_job(prober_unified_watchdog, IntervalTrigger(seconds=10), id="prober_unified_watchdog")

        print("[Prober Scheduler] Prober 定时任务与统一容错自动恢复看门狗已成功同步注册至主调度引擎")
    except Exception as e:
        print(f"[Prober Scheduler] 同步调度异常: {e}")
