import asyncio
import time
import os
import json
import subprocess
import re
import sys
from typing import List, Optional, Dict
from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

app = FastAPI()

CONFIG_PATH = "prober_config.json"
CACHE_PATH = "cached_pool.txt"
UPDATE_SCRIPT = "update_pool.py"

# --- Models ---
class SpeedtestRequest(BaseModel):
    countries: Optional[List[str]] = []
    port: int = 443
    timeout_ms: int = 1500
    limit: int = 1

class SpeedtestResponse(BaseModel):
    country_results: Optional[Dict[str, dict]] = None

class ConfigModel(BaseModel):
    subscriptions: List[str]
    cron_raw: str
    cron_tested: str
    github_token: str = ""
    probe_sni: Optional[str] = ""
    strict_mode: Optional[bool] = True

class CFBoxInstanceModel(BaseModel):
    id: Optional[str] = None
    name: str = "默认节点"
    enabled: bool = True
    push_mode: Optional[str] = "rules"
    selected_nodes: Optional[List[str]] = []
    url: str = ""
    uuid: str = ""
    custom_path: Optional[str] = ""
    max_nodes: int = 499
    default_per_country: int = 0
    country_rules: Dict[str, int] = {}
    selected_countries: Optional[List[str]] = []
    last_sync_time: Optional[str] = ""
    last_sync_status: Optional[str] = "idle"
    last_sync_msg: Optional[str] = ""


class CFBoxSyncModel(BaseModel):
    global_enabled: Optional[bool] = True
    concurrency: Optional[int] = 5
    instances: Optional[List[CFBoxInstanceModel]] = []
    # 兼容旧字段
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

# --- Global State ---
IP_POOL: Dict[str, List[str]] = {}
LAST_CACHE_MTIME = 0
scheduler = AsyncIOScheduler()

# --- Helpers ---
def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            # migration from old `cron_expression` if exists
            if "cron_expression" in cfg and "cron_raw" not in cfg:
                cfg["cron_raw"] = "0 0 * * 0"
                cfg["cron_tested"] = "*/30 * * * *"
            return cfg
            
    # Fallback to default.txt
    default_subs = []
    if os.path.exists("default.txt"):
        with open("default.txt", "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    default_subs.append(line.strip())
                    
    return {"subscriptions": default_subs, "cron_raw": "0 0 * * 0", "cron_tested": "*/30 * * * *"}

def save_config(new_data: dict):
    current = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                current = json.load(f)
        except Exception as e:
            print(f"Error reading {CONFIG_PATH}: {e}")
            current = {}
            
    # 增量安全合并，确保 cfbox_sync、github_token 等所有字段绝不丢失
    current.update(new_data)
    
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=4, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    print(f"[Config Saved] 已成功持久化配置至 {CONFIG_PATH}")
    return current
        
def reload_ip_pool():
    global IP_POOL, LAST_CACHE_MTIME
    if not os.path.isfile(CACHE_PATH):
        return
        
    mtime = os.path.getmtime(CACHE_PATH)
    if mtime == LAST_CACHE_MTIME:
        return
        
    new_pool = {}
    with open(CACHE_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or "#" not in line: continue
            ip_port, remark = line.split("#", 1)
            # remark format: [US 美国]
            if remark.startswith("[") and remark.endswith("]"):
                code = remark[1:3].upper() # extract US
                if code not in new_pool:
                    new_pool[code] = []
                new_pool[code].append(ip_port)
                
    IP_POOL = new_pool
    LAST_CACHE_MTIME = mtime
    print(f"Loaded {sum(len(v) for v in IP_POOL.values())} IPs from cache across {len(IP_POOL)} countries.")

def run_update_raw():
    print("Running background update_pool.py (Raw)...")
    subprocess.Popen([sys.executable, "-u", UPDATE_SCRIPT])
    
def run_update_tested():
    print("Running background test_pool.py (Tested)...")
    subprocess.Popen([sys.executable, "-u", "test_pool.py"])

# --- Custom Jobs Management ---
CUSTOM_JOBS_FILE = "custom_jobs.json"

class CustomJobUpdate(BaseModel):
    cron: str
    enabled: bool

class CustomJobCreate(BaseModel):
    country: str
    country_name: str
    cidrs: List[str]
    ports: List[int]
    cron: str = "0 0 * * 0"

def load_custom_jobs():
    if not os.path.exists(CUSTOM_JOBS_FILE):
        return {}
    try:
        with open(CUSTOM_JOBS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_custom_jobs(jobs):
    with open(CUSTOM_JOBS_FILE, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=4)

def run_custom_job(job_id: str):
    print(f"Running background cron_custom_job.py for {job_id}...")
    subprocess.Popen([sys.executable, "-u", "cron_custom_job.py", job_id])

def _parse_and_add_job(cron_expr: str, func, job_id: str, args=None):
    if not cron_expr or cron_expr.strip() == "":
        return
    try:
        parts = cron_expr.strip().split()
        if len(parts) == 6:
            from apscheduler.triggers.cron import CronTrigger
            trigger = CronTrigger(second=parts[0], minute=parts[1], hour=parts[2], day=parts[3], month=parts[4], day_of_week=parts[5])
        elif len(parts) == 5:
            from apscheduler.triggers.cron import CronTrigger
            trigger = CronTrigger.from_crontab(cron_expr)
        else:
            raise ValueError(f"Cron expression must have 5 or 6 fields, got: {cron_expr}")
            
        if args:
            scheduler.add_job(func, trigger, id=job_id, args=args)
        else:
            scheduler.add_job(func, trigger, id=job_id)
    except Exception as e:
        print(f"Failed to schedule job {job_id} with cron '{cron_expr}': {e}")

def update_scheduler():
    config = load_config()
    cron_raw = config.get("cron_raw", "0 0 * * 0")
    cron_tested = config.get("cron_tested", "*/30 * * * *")
    
    # Remove old main jobs
    if scheduler.get_job("update_job_raw"):
        scheduler.remove_job("update_job_raw")
    if scheduler.get_job("update_job_tested"):
        scheduler.remove_job("update_job_tested")
        
    _parse_and_add_job(cron_raw, run_update_raw, "update_job_raw")
    _parse_and_add_job(cron_tested, run_update_tested, "update_job_tested")
    
    # Reload custom jobs
    jobs = load_custom_jobs()
    
    # Remove existing custom jobs from scheduler
    for j in scheduler.get_jobs():
        if j.id.endswith(".JOB"):
            scheduler.remove_job(j.id)
            
    for job_id, job in jobs.items():
        if job.get("enabled", True):
            _parse_and_add_job(job.get("cron", "0 0 * * 0"), run_custom_job, job_id, args=[job_id])

@app.on_event("startup")
async def startup_event():
    update_scheduler()
    scheduler.start()
    reload_ip_pool()
    # Trigger first run on startup (run both)
    subprocess.Popen([sys.executable, "-u", UPDATE_SCRIPT])
    subprocess.Popen([sys.executable, "-u", "test_pool.py"])

# --- Web UI ---
@app.get("/", response_class=HTMLResponse)
async def get_ui():
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>EdgeTunnel Prober 控制台</title>
        <meta charset="utf-8">
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; background: #f8fafc; margin: 0; padding: 20px; color: #334155; }
            .container { max-width: 800px; margin: 0 auto; background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 6px -1px rgb(0 0 0 / 0.1); }
            h1 { margin-top: 0; color: #0f172a; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px; }
            .form-group { margin-bottom: 20px; }
            label { display: block; font-weight: 600; margin-bottom: 8px; }
            textarea { width: 100%; height: 150px; padding: 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-family: monospace; resize: vertical; box-sizing: border-box;}
            input[type="text"] { width: 100%; padding: 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-family: monospace; box-sizing: border-box;}
            .btn { padding: 10px 20px; border: none; border-radius: 6px; font-weight: 600; cursor: pointer; transition: all 0.2s; }
            .btn:disabled { opacity: 0.55; cursor: not-allowed !important; filter: grayscale(30%); box-shadow: none; }
            .btn-primary { background: #3b82f6; color: white; }
            .btn-primary:hover:not(:disabled) { background: #2563eb; }
            .btn-success { background: #10b981; color: white; }
            .btn-success:hover:not(:disabled) { background: #059669; }
            .header-flex { display: flex; justify-content: space-between; align-items: center; }
            .toast { position: fixed; top: 30px; left: 50%; transform: translateX(-50%); padding: 14px 28px; background: #0f172a; color: white; border-radius: 8px; display: none; z-index: 99999; box-shadow: 0 10px 25px rgba(0,0,0,0.35); font-weight: 500; font-size: 14px; border: 1px solid #334155; }
            .help-text { font-size: 13px; color: #64748b; margin-top: 5px; }
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header-flex">
                <h1>🚀 Prober API 控制台</h1>
                <div style="display: flex; gap: 10px;">
                    <button class="btn btn-secondary" onclick="updateMMDB()">🌐 更新GeoLite2库</button>
                    <button id="btnUpdateRaw" class="btn btn-primary" onclick="triggerUpdateRaw()">📥 立即更新基础池</button>
                    <button id="btnUpdateTested" class="btn btn-success" onclick="triggerUpdateTested()">⚡ 立即测速洗池</button>
                </div>
            </div>
            
            <div class="form-group">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                    <label style="margin: 0;">订阅源列表 (一行一个)</label>
                    <a href="/custom_sub" class="btn btn-success" style="padding: 5px 10px; font-size: 13px;" target="_blank">🛠️ 自建订阅源</a>
                </div>
                <textarea id="subscriptions"></textarea>
            </div>
            
            <div class="form-group" style="display: flex; gap: 20px;">
                <div style="flex: 1;">
                    <label>基础 GeoIP 池定时更新规则 (Cron 表达式)</label>
                    <input type="text" id="cron_raw" placeholder="0 0 * * 0">
                    <div class="help-text">
                        默认: <code>0 0 * * 0</code> (每周日凌晨 0 点)<br>
                        用途: 定期从订阅源抓取最新原始节点。
                    </div>
                </div>
                <div style="flex: 1;">
                    <label>优选池定时测速规则 (Cron 表达式)</label>
                    <input type="text" id="cron_tested" placeholder="*/30 * * * *">
                    <div class="help-text">
                        默认: <code>*/30 * * * *</code> (每 30 分钟一次)<br>
                        用途: 对基础池进行实时延迟检测并过滤。
                    </div>
                </div>
            </div>
            
            <div class="form-group">
                <label>🌐 TLS 测活探测域名 (Probe SNI)</label>
                <input type="text" id="probe_sni" placeholder="例如: forfreesub.tclucky.eu.cc (留空则自动使用通用 CF 白名单)">
                <div class="help-text">
                    <strong>作用说明：</strong>用于在测活时向 Cloudflare 节点发起真正的 TLS ClientHello 握手，严密过滤 GFW 的 SNI-RST 假活阻断。<br>
                    • <strong>已在 CF 绑定域名：</strong>请填写你的自定义域名（如 <code>forfreesub.tclucky.eu.cc</code>），测活将以此域名探测，确保推送到客户端的节点 100% 具备真连接能力；<br>
                    • <strong>未搭建或需通用测速：</strong>可直接<strong>留空</strong>，系统将自动回退为 Cloudflare 全球通用白名单探针（<code>cloudflare.com</code>）进行基础存活预选。
                </div>
            </div>
            
            <button id="saveConfigBtn" class="btn btn-primary" onclick="saveConfig()">💾 保存配置</button>

            <!-- CF 代理多渠道管理与自动联动模块 -->
            <div class="form-group" style="margin-top: 25px; border: 1px solid #cbd5e1; border-radius: 8px; padding: 20px; background: #f8fafc;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 10px;">
                    <h3 style="margin: 0; color: #0f172a; font-size: 1.15rem; display: flex; align-items: center; gap: 8px;">
                        <span>☁️</span> Cloudflare 代理节点联动 (CFBox / CFNew / CFNext / EdgeTunnel)
                    </h3>
                    <div style="display: flex; align-items: center; gap: 15px;">
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; margin: 0; font-size: 13.5px; font-weight: 600; color: #1e293b;">
                            <input type="checkbox" id="cfbox_global_enabled" onchange="toggleGlobalSync()" style="width: auto; cursor: pointer;">
                            每次测速后自动同步至已启用节点
                        </label>
                    </div>
                </div>
                <div class="help-text" style="margin-bottom: 16px; line-height: 1.6;">
                    支持纳管多个独立的 Cloudflare 节点，完美兼容 <strong>CFBox</strong>、<strong>CFNew</strong>、<strong>CFNext</strong> 与 <strong>EdgeTunnel</strong> 四大主流代理与订阅系统。每个节点可独立配置渠道类型、推流配额、国家规则与自动同步开关。测速洗池完成后，系统将自动并发推送到所有已启用的实例。
                </div>

                <!-- 顶层操作按钮条 -->
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 10px;">
                    <div style="display: flex; gap: 10px; flex-wrap: wrap;">
                        <button class="btn btn-primary" onclick="openInstanceModal()" style="font-size: 13px; padding: 8px 16px;">
                            ＋ 添加代理节点
                        </button>
                        <button class="btn btn-success" id="batchSyncBtn" onclick="triggerBatchSync()" style="font-size: 13px; padding: 8px 16px;">
                            ⚡ 一键同步全部节点
                        </button>
                        <button class="btn btn-secondary" onclick="openDeployModal()" style="font-size: 13px; padding: 8px 16px;">
                            🚀 一键部署新实例到 Pages
                        </button>
                    </div>
                    <div id="cfboxSummaryText" style="font-size: 13px; color: #64748b; font-weight: 500;">
                        加载中...
                    </div>
                </div>

                <!-- 实例列表容器 -->
                <div id="cfboxInstancesContainer" style="display: flex; flex-direction: column; gap: 12px;">
                    <!-- 由 JS 动态渲染各实例卡片 -->
                </div>
            </div>



            <div class="form-group" style="margin-top: 40px; border-top: 2px solid #e2e8f0; padding-top: 20px;">
                <div class="header-flex" style="border-bottom: none; padding-bottom: 0;">
                    <h2 style="margin: 0; color: #0f172a; font-size: 1.25rem;">📝 节点池双层过滤状态 (预览)</h2>
                    <button class="btn btn-primary" style="background: #64748b;" onclick="loadPool()">🔄 刷新预览</button>
                </div>
                
                <div style="display: flex; gap: 20px;">
                    <!-- Raw Pool -->
                    <div style="flex: 1; border: 1px solid #e2e8f0; border-radius: 8px; padding: 15px; background: #fff;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px;">
                            <h3 style="margin: 0; color: #3b82f6; font-size: 1rem;">1. 基础 GeoIP 池 (cached_pool)</h3>
                            <span id="totalCountRaw" style="font-size: 0.85rem; color: #3b82f6; font-weight: bold;"></span>
                        </div>
                        <div class="help-text" style="margin-bottom: 10px;">未经测速的所有原始节点 (不推荐直连)</div>

                        <!-- 基础池实时更新进度条 -->
                        <div id="rawProgressBox" style="display: none; margin-bottom: 12px; background: #eff6ff; border: 1px solid #bfdbfe; border-radius: 8px; padding: 10px 12px;">
                            <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; color: #1d4ed8; margin-bottom: 5px;">
                                <span id="rawProgressTitle">⏳ 基础池更新中...</span>
                                <span id="rawProgressPct">0%</span>
                            </div>
                            <div style="height: 6px; background: #dbeafe; border-radius: 3px; overflow: hidden; margin-bottom: 4px;">
                                <div id="rawProgressBar" style="height: 100%; background: #2563eb; width: 0%; transition: width 0.3s;"></div>
                            </div>
                            <div id="rawProgressDesc" style="font-size: 11px; color: #64748b;">准备抓取中...</div>
                        </div>

                        <div style="display: flex; gap: 10px; margin-bottom: 15px;">
                            <select id="countrySelectRaw" style="flex: 1; padding: 8px; border-radius: 6px; border: 1px solid #cbd5e1;" onchange="changeCountry('raw')"></select>
                        </div>
                        <textarea id="ipListRaw" style="height: 250px; background: #f8fafc; font-size: 13px;" readonly placeholder="Loading..."></textarea>
                        <div id="pageInfoRaw" style="font-size: 13px; color: #64748b; margin-top: 10px;"></div>
                    </div>
                    
                    <!-- Tested Pool -->
                    <div style="flex: 1; border: 1px solid #e2e8f0; border-radius: 8px; padding: 15px; background: #fff;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 5px;">
                            <h3 style="margin: 0; color: #10b981; font-size: 1rem;">2. 已测优选池 (tested_pool)</h3>
                            <span id="totalCountTested" style="font-size: 0.85rem; color: #10b981; font-weight: bold;"></span>
                        </div>
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                            <div class="help-text" id="tested_pool_desc" style="margin-bottom: 0;"><span style="color:#059669; font-weight:600;">[严格模式]</span> 强制真实 TLS 握手 & GFW 阻断过滤，延迟 &le; 1200ms</div>
                            <label style="font-size: 12px; display: flex; align-items: center; gap: 5px; cursor: pointer; color: #334155; font-weight: 500; background: #f8fafc; padding: 4px 8px; border-radius: 6px; border: 1px solid #cbd5e1;" title="勾选后仅限 CF 官方 6 个 HTTPS 端口，并对业务 SNI 发起深层真实 TLS 握手及 HTTP 校验，过滤 GFW 假活阻断，并将延迟阈值收紧至 1200ms">
                                <input type="checkbox" id="strict_mode" checked onchange="toggleStrictMode()" style="cursor: pointer; width: 15px; height: 15px;"> 🛡️ 启用严格筛选策略
                            </label>
                        </div>

                        <!-- 测速洗池实时更新进度条 -->
                        <div id="testedProgressBox" style="display: none; margin-bottom: 12px; background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 8px; padding: 10px 12px;">
                            <div style="display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; color: #047857; margin-bottom: 5px;">
                                <span id="testedProgressTitle">⚡ 测速洗池进行中...</span>
                                <span id="testedProgressPct">0%</span>
                            </div>
                            <div style="height: 6px; background: #d1fae5; border-radius: 3px; overflow: hidden; margin-bottom: 4px;">
                                <div id="testedProgressBar" style="height: 100%; background: #059669; width: 0%; transition: width 0.3s;"></div>
                            </div>
                            <div id="testedProgressDesc" style="font-size: 11px; color: #64748b;">测活准备中...</div>
                        </div>

                        <div style="display: flex; gap: 10px; margin-bottom: 15px; align-items: center;">
                            <select id="countrySelectTested" style="flex: 1; padding: 8px; border-radius: 6px; border: 1px solid #cbd5e1;" onchange="changeCountry('tested')"></select>
                            <label style="font-size: 13px; display: flex; align-items: center; gap: 5px; cursor: pointer; color: #0f172a; font-weight: 500; background: #f8fafc; padding: 6px 10px; border-radius: 6px; border: 1px solid #cbd5e1; white-space: nowrap;" title="仅显示 IP 注册出生地与当前国家一致的原生 IP，过滤其他广播 IP">
                                <input type="checkbox" id="native_ip_only" onchange="toggleNativeIpFilter()" style="cursor: pointer; width: 15px; height: 15px;"> 原生IP
                            </label>
                        </div>
                        <textarea id="ipListTested" style="height: 250px; background: #f8fafc; font-size: 13px;" readonly placeholder="Loading..."></textarea>
                        <div id="pageInfoTested" style="font-size: 13px; color: #64748b; margin-top: 10px;"></div>
                    </div>
                </div>
            </div>
        </div>
        <div id="toast" class="toast"></div>

        <script>
            const state = {
                raw: { poolData: {}, currentCountry: "", currentPage: 1 },
                tested: { poolData: {}, currentCountry: "", currentPage: 1 }
            };
            const pageSize = 20;

            function showToast(msg) {
                const toast = document.getElementById('toast');
                toast.innerText = msg;
                toast.style.display = 'block';
                setTimeout(() => toast.style.display = 'none', 3000);
            }

            function updateStrictModeUI(enabled) {
                const desc = document.getElementById('tested_pool_desc');
                if (desc) {
                    if (enabled) {
                        desc.innerHTML = '<span style="color:#059669; font-weight:600;">[严格模式]</span> 强制真实 TLS 握手 & GFW 阻断过滤，延迟 &le; 1200ms';
                    } else {
                        desc.innerHTML = '<span style="color:#64748b;">[常规模式]</span> 宽容策略，延迟 &le; 2000ms，免 TLS 握手检测快速放行';
                    }
                }
            }

            async function toggleStrictMode() {
                const checkbox = document.getElementById('strict_mode');
                const checked = checkbox ? checkbox.checked : true;
                updateStrictModeUI(checked);
                try {
                    const cfgRes = await fetch(`/api/config?t=${Date.now()}`);
                    const cfg = await cfgRes.json();
                    cfg.strict_mode = checked;
                    const res = await fetch('/api/config', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify(cfg)
                    });
                    if (res.ok) {
                        showToast(checked ? '🛡️ 已启用严格筛选策略（强制TLS真实握手与GFW过滤，限速≤1200ms）' : '⚡ 已恢复常规宽容策略（免TLS握手检测快速放行，限速≤2000ms）');
                    } else {
                        showToast('❌ 保存策略失败');
                    }
                } catch (e) {
                    console.error("保存严格筛选策略失败:", e);
                }
            }
            
            async function loadConfig() {
                try {
                    const res = await fetch(`/api/config?t=${new Date().getTime()}`);
                    const data = await res.json();
                    const subs = Array.isArray(data.subscriptions) ? data.subscriptions : [];
                    document.getElementById('subscriptions').value = subs.join(String.fromCharCode(10));
                    document.getElementById('cron_raw').value = data.cron_raw || '0 0 * * 0';
                    document.getElementById('cron_tested').value = data.cron_tested || '*/30 * * * *';
                    document.getElementById('probe_sni').value = data.probe_sni || '';
                    const isStrict = (data.strict_mode !== undefined && data.strict_mode !== null) ? !!data.strict_mode : true;
                    const strictEl = document.getElementById('strict_mode');
                    if (strictEl) strictEl.checked = isStrict;
                    updateStrictModeUI(isStrict);
                } catch (e) {
                    console.error("加载 Prober 配置失败:", e);
                }
            }
            
            async function saveConfig() {
                const btn = document.getElementById('saveConfigBtn');
                if (btn) { btn.disabled = true; btn.innerText = '⏳ 保存中...'; }
                try {
                    const subs = document.getElementById('subscriptions').value.split(String.fromCharCode(10)).map(s => s.trim()).filter(s => s);
                    const cron_raw = document.getElementById('cron_raw').value.trim();
                    const cron_tested = document.getElementById('cron_tested').value.trim();
                    const probe_sni = document.getElementById('probe_sni').value.trim();
                    const strict_mode = document.getElementById('strict_mode') ? document.getElementById('strict_mode').checked : true;
                    
                    const res = await fetch('/api/config', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({
                            subscriptions: subs,
                            cron_raw: cron_raw,
                            cron_tested: cron_tested,
                            probe_sni: probe_sni,
                            strict_mode: strict_mode
                        })
                    });
                    
                    if (res.ok) {
                        showToast('✅ 基础配置保存成功，定时任务已重载！');
                    } else {
                        const err = await res.text();
                        alert('保存失败: ' + err);
                    }
                } catch (e) {
                    alert('网络或请求异常: ' + e);
                } finally {
                    if (btn) { btn.disabled = false; btn.innerText = '💾 保存配置'; }
                }
            }
            
            let proberStatusTimer = null;
            let lastRawRunning = false;
            let lastTestedRunning = false;

            async function checkProberStatus() {
                try {
                    const res = await fetch(`/api/status?t=${Date.now()}`);
                    const data = await res.json();
                    
                    // 1. 基础 GeoIP 池更新进度
                    const rawProg = data.raw_progress || {};
                    const isRawRunning = !!data.is_updating_raw || !!rawProg.is_running;
                    const rawBox = document.getElementById('rawProgressBox');
                    
                    if (isRawRunning) {
                        if (rawBox) rawBox.style.display = 'block';
                        document.getElementById('rawProgressBar').style.background = '#2563eb';
                        const pct = rawProg.progress_pct || 10;
                        document.getElementById('rawProgressBar').style.width = pct + '%';
                        document.getElementById('rawProgressPct').innerText = pct + '%';
                        document.getElementById('rawProgressDesc').innerText = rawProg.stage_text || '正在抓取订阅源并解析地理节点...';
                    } else {
                        if (rawProg.stage === 'error') {
                            if (rawBox) rawBox.style.display = 'block';
                            document.getElementById('rawProgressBar').style.width = '100%';
                            document.getElementById('rawProgressBar').style.background = '#ef4444';
                            document.getElementById('rawProgressPct').innerText = '异常';
                            document.getElementById('rawProgressDesc').innerText = '❌ ' + (rawProg.stage_text || '更新异常中断');
                        } else if (lastRawRunning) {
                            document.getElementById('rawProgressBar').style.width = '100%';
                            document.getElementById('rawProgressBar').style.background = '#2563eb';
                            document.getElementById('rawProgressPct').innerText = '100%';
                            document.getElementById('rawProgressDesc').innerText = rawProg.stage_text || '✅ 基础池更新完成！';
                            showToast('✅ 基础 GeoIP 池更新完成！已自动刷新列表。');
                            setTimeout(() => { if (rawBox) rawBox.style.display = 'none'; }, 4000);
                            await fetchPool('raw');
                        } else {
                            if (rawBox && rawBox.style.display !== 'none' && rawProg.stage !== 'error') {
                                rawBox.style.display = 'none';
                            }
                        }
                    }
                    lastRawRunning = isRawRunning;

                    // 2. 测速洗池进度
                    const testedProg = data.tested_progress || {};
                    const isTestedRunning = !!data.is_testing || !!testedProg.is_running;
                    const testedBox = document.getElementById('testedProgressBox');

                    if (isTestedRunning) {
                        if (testedBox) testedBox.style.display = 'block';
                        document.getElementById('testedProgressBar').style.background = '#059669';
                        const pct = testedProg.progress_pct || 0;
                        document.getElementById('testedProgressBar').style.width = pct + '%';
                        document.getElementById('testedProgressPct').innerText = pct + '%';
                        document.getElementById('testedProgressDesc').innerText = testedProg.stage_text || `已完成: ${testedProg.done || 0}/${testedProg.total || 0}, 存活: ${testedProg.alive || 0}`;
                    } else {
                        if (testedProg.status === 'error') {
                            if (testedBox) testedBox.style.display = 'block';
                            document.getElementById('testedProgressBar').style.width = '100%';
                            document.getElementById('testedProgressBar').style.background = '#ef4444';
                            document.getElementById('testedProgressPct').innerText = '异常';
                            document.getElementById('testedProgressDesc').innerText = '❌ ' + (testedProg.stage_text || '测活异常中断');
                        } else if (lastTestedRunning) {
                            document.getElementById('testedProgressBar').style.width = '100%';
                            document.getElementById('testedProgressBar').style.background = '#059669';
                            document.getElementById('testedProgressPct').innerText = '100%';
                            document.getElementById('testedProgressDesc').innerText = testedProg.stage_text || '✅ 测速洗池完成！';
                            showToast('✅ 优选池测速洗池完成！已自动刷新列表。');
                            setTimeout(() => { if (testedBox) testedBox.style.display = 'none'; }, 4000);
                            await fetchPool('tested');
                        } else {
                            if (testedBox && testedBox.style.display !== 'none' && testedProg.status !== 'error') {
                                testedBox.style.display = 'none';
                            }
                        }
                    }
                    lastTestedRunning = isTestedRunning;

                    // 3. 按钮联动互斥与状态控制 (任一任务进行中，两按钮均不可点击)
                    const btnRaw = document.getElementById('btnUpdateRaw');
                    const btnTested = document.getElementById('btnUpdateTested');
                    if (isRawRunning) {
                        if (btnRaw) { btnRaw.disabled = true; btnRaw.innerText = '⏳ 基础池更新中...'; }
                        if (btnTested) { btnTested.disabled = true; btnTested.innerText = '⚡ 等待基础池完成...'; }
                    } else if (isTestedRunning) {
                        if (btnRaw) { btnRaw.disabled = true; btnRaw.innerText = '📥 等待测速完成...'; }
                        if (btnTested) { btnTested.disabled = true; btnTested.innerText = '⚡ 测速洗池中...'; }
                    } else {
                        if (btnRaw) { btnRaw.disabled = false; btnRaw.innerText = '📥 立即更新基础池'; }
                        if (btnTested) { btnTested.disabled = false; btnTested.innerText = '⚡ 立即测速洗池'; }
                    }

                } catch (e) {
                    console.error('检查 Prober 状态异常:', e);
                }
            }

            function startProberStatusPolling() {
                if (proberStatusTimer) clearInterval(proberStatusTimer);
                checkProberStatus();
                proberStatusTimer = setInterval(checkProberStatus, 2000);
            }

            async function triggerUpdateRaw() {
                const btnRaw = document.getElementById('btnUpdateRaw');
                const btnTested = document.getElementById('btnUpdateTested');
                if (btnRaw) { btnRaw.disabled = true; btnRaw.innerText = '⏳ 正在启动基础池更新...'; }
                if (btnTested) { btnTested.disabled = true; btnTested.innerText = '⚡ 等待任务就绪...'; }
                try {
                    const res = await fetch('/api/trigger_update_raw', { method: 'POST' });
                    const data = await res.json();
                    if (data.status === 'busy') {
                        showToast('⚠️ ' + (data.message || '任务正在进行中，请查看下方进度条。'));
                        checkProberStatus();
                        return;
                    } else {
                        showToast('📥 已启动基础池更新！下方已展示实时进度。');
                    }
                    const rawBox = document.getElementById('rawProgressBox');
                    if (rawBox) rawBox.style.display = 'block';
                    document.getElementById('rawProgressBar').style.background = '#2563eb';
                    document.getElementById('rawProgressBar').style.width = '5%';
                    document.getElementById('rawProgressPct').innerText = '5%';
                    document.getElementById('rawProgressDesc').innerText = '任务已启动，正在准备连接订阅源...';
                    setTimeout(checkProberStatus, 500);
                } catch(e) {
                    showToast('请求失败: ' + e);
                    checkProberStatus();
                }
            }
            
            async function updateMMDB() {
                const res = await fetch('/api/update_mmdb', { method: 'POST' });
                if (res.ok) {
                    showToast('已在后台开始下载更新 GeoLite2 库！这可能需要一两分钟。');
                }
            }

            async function triggerUpdateTested() {
                const btnRaw = document.getElementById('btnUpdateRaw');
                const btnTested = document.getElementById('btnUpdateTested');
                if (btnRaw) { btnRaw.disabled = true; btnRaw.innerText = '📥 等待任务就绪...'; }
                if (btnTested) { btnTested.disabled = true; btnTested.innerText = '⚡ 正在启动测速洗池...'; }
                try {
                    const res = await fetch('/api/trigger_update_tested', { method: 'POST' });
                    const data = await res.json();
                    if (data.status === 'busy') {
                        showToast('⚠️ ' + (data.message || '任务正在进行中，请查看下方进度条。'));
                        checkProberStatus();
                        return;
                    } else {
                        showToast('⚡ 已启动测速洗池！下方已展示实时测活进度。');
                    }
                    const testedBox = document.getElementById('testedProgressBox');
                    if (testedBox) testedBox.style.display = 'block';
                    document.getElementById('testedProgressBar').style.background = '#059669';
                    document.getElementById('testedProgressBar').style.width = '2%';
                    document.getElementById('testedProgressPct').innerText = '0%';
                    document.getElementById('testedProgressDesc').innerText = '任务已启动，正在派发并发测活任务...';
                    setTimeout(checkProberStatus, 500);
                } catch(e) {
                    showToast('请求失败: ' + e);
                    checkProberStatus();
                }
            }
            
            async function toggleNativeIpFilter() {
                const nativeEl = document.getElementById('native_ip_only');
                const enabled = nativeEl ? nativeEl.checked : false;
                await fetchPool('tested');
                const curCountry = state.tested.currentCountry;
                const count = (state.tested.poolData[curCountry] || []).length;
                if (enabled) {
                    showToast(`🔍 已过滤原生IP：${curCountry || '当前列表'} 共 ${count} 个原生节点`);
                } else {
                    showToast(`📋 已恢复全部节点：${curCountry || '当前列表'} 共 ${count} 个节点`);
                }
            }

            async function fetchPool(type) {
                try {
                    const prevCountry = state[type].currentCountry;
                    const nativeOnly = (type === 'tested' && document.getElementById('native_ip_only')?.checked);
                    const res = await fetch(`/api/pool/${type}?t=${new Date().getTime()}${nativeOnly ? '&native_only=true' : ''}`);
                    const data = await res.json();
                    if (data.status === 'ok') {
                        state[type].poolData = data.data;
                        const select = document.getElementById(`countrySelect${type === 'raw' ? 'Raw' : 'Tested'}`);
                        select.innerHTML = '';
                        let totalCount = 0;
                        
                        const sortedCountries = Object.keys(state[type].poolData).sort();
                        for (const country of sortedCountries) {
                            const count = state[type].poolData[country].length;
                            totalCount += count;
                            const option = document.createElement('option');
                            option.value = country;
                            option.text = `${country} (${count} 个节点)`;
                            select.appendChild(option);
                        }
                        
                        document.getElementById(`totalCount${type === 'raw' ? 'Raw' : 'Tested'}`).innerText = `总计: ${totalCount} IP`;
                        
                        if (sortedCountries.length > 0) {
                            const targetCountry = (prevCountry && state[type].poolData[prevCountry] !== undefined)
                                ? prevCountry
                                : sortedCountries[0];
                            state[type].currentCountry = targetCountry;
                            select.value = targetCountry;
                            state[type].currentPage = 1;
                            renderPool(type);
                        } else {
                            document.getElementById(`ipList${type === 'raw' ? 'Raw' : 'Tested'}`).innerHTML = "池子为空";
                        }
                        return totalCount;
                    } else {
                        document.getElementById(`ipList${type === 'raw' ? 'Raw' : 'Tested'}`).innerHTML = '获取失败: ' + data.message;
                        return 0;
                    }
                } catch (e) {
                    document.getElementById(`ipList${type === 'raw' ? 'Raw' : 'Tested'}`).innerHTML = '加载错误';
                    return 0;
                }
            }
            
            async function loadPool() {
                document.getElementById('ipListRaw').innerHTML = 'Loading...';
                document.getElementById('ipListTested').innerHTML = 'Loading...';
                
                fetchPool('raw').then(rawCount => {
                    if (rawCount > 0) {
                        showToast(`基础池加载完成: ${rawCount} 个`);
                    }
                });
                
                fetchPool('tested').then(testedCount => {
                    if (testedCount > 0) {
                        showToast(`优选池加载完成: ${testedCount} 个`);
                    }
                });
            }
            
            function changeCountry(type) {
                state[type].currentCountry = document.getElementById(`countrySelect${type === 'raw' ? 'Raw' : 'Tested'}`).value;
                state[type].currentPage = 1;
                renderPool(type);
            }
            
            function renderPool(type) {
                const ips = state[type].poolData[state[type].currentCountry] || [];
                const textarea = document.getElementById(`ipList${type === 'raw' ? 'Raw' : 'Tested'}`);
                
                if (ips.length === 0) {
                    textarea.value = "无数据";
                } else {
                    textarea.value = ips.join(String.fromCharCode(10));
                }
                
                document.getElementById(`pageInfo${type === 'raw' ? 'Raw' : 'Tested'}`).innerText = `共 ${ips.length} 条节点 (可直接复制)`;
            }

            // --- CFBox Multi-Instance & Manual Candidate Selection Controller ---
            let cfboxCache = { global_enabled: true, concurrency: 5, instances: [] };
            let allCandidates = [];
            let selectedCandidateRaws = new Set();
            let currentPushMode = 'rules';

            async function loadCFBoxConfig() {
                try {
                    const res = await fetch(`/api/cfbox/config?t=${new Date().getTime()}`);
                    if (!res.ok) return;
                    cfboxCache = await res.json();
                    document.getElementById('cfbox_global_enabled').checked = !!cfboxCache.global_enabled;
                    renderCFBoxInstances();
                } catch (e) {
                    console.error("加载 CFBox 配置失败:", e);
                }
            }

            async function toggleGlobalSync() {
                const enabled = document.getElementById('cfbox_global_enabled').checked;
                cfboxCache.global_enabled = enabled;
                try {
                    await fetch('/api/cfbox/config', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ global_enabled: enabled })
                    });
                    showToast(enabled ? '✅ 已开启测速后自动同步' : '⏸️ 已暂停自动同步');
                } catch (e) {
                    showToast('保存全局开关失败: ' + e);
                }
            }

            function copySubUrl(url) {
                if (!url || url === '#' || url === 'javascript:;') {
                    alert('该节点尚未配置有效的域名或订阅路径');
                    return;
                }
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(url).then(() => showToast('✅ 订阅链接已复制到剪贴板！'));
                } else {
                    const ta = document.createElement('textarea');
                    ta.value = url;
                    document.body.appendChild(ta);
                    ta.select();
                    document.execCommand('copy');
                    document.body.removeChild(ta);
                    showToast('✅ 订阅链接已复制到剪贴板！');
                }
            }

            function onChannelTypeChange() {
                const ch = document.getElementById('modal_inst_channel_type').value;
                const passGroup = document.getElementById('modal_admin_pass_group');
                const hintBox = document.getElementById('modal_channel_hint');
                const passInput = document.getElementById('modal_inst_admin_password');

                if (ch === 'edgetunnel') {
                    if (passGroup) passGroup.style.display = 'block';
                    if (passInput) passInput.placeholder = '必填：后台管理员密码 ADMIN';
                    if (hintBox) hintBox.innerHTML = '🛡️ <strong>EdgeTunnel</strong>：同步引擎将自动通过管理员密码登录后台，关闭本地随机模式并直接向 <code>ADD.txt</code> 写入最新优选节点。';
                } else if (ch === 'cfnext') {
                    if (passGroup) passGroup.style.display = 'block';
                    if (passInput) passInput.placeholder = '若设置了 ADMIN 密码则填写，否则留空';
                    if (hintBox) hintBox.innerHTML = '⚡ <strong>CFNext</strong>：同步引擎将通过 <code>/api/config</code> 动态更新 <code>preferredIPs</code> 优选池，并支持密码鉴权与滑动轮询下发。';
                } else if (ch === 'cfnew') {
                    if (passGroup) passGroup.style.display = 'none';
                    if (hintBox) hintBox.innerHTML = '🚀 <strong>CFNew</strong>：同步引擎将优先使用 <code>/api/preferred-ips</code> 批量添加优选节点（若未开启 API 则自动降级写入 yx 配置）。';
                } else {
                    if (passGroup) passGroup.style.display = 'none';
                    if (hintBox) hintBox.innerHTML = '📦 <strong>CFBox</strong>：同步引擎将向 <code>/api/config</code> 推送 <code>yx</code> 优选与 <code>subCustomIPs</code> 节点列表。';
                }
            }

            function renderCFBoxInstances() {
                const container = document.getElementById('cfboxInstancesContainer');
                const summaryText = document.getElementById('cfboxSummaryText');
                const instances = cfboxCache.instances || [];

                const enabledCount = instances.filter(i => i.enabled !== false).length;
                summaryText.innerText = `共配置 ${instances.length} 个节点，${enabledCount} 个已启用`;

                if (instances.length === 0) {
                    container.innerHTML = `
                        <div style="text-align: center; padding: 30px; border: 2px dashed #cbd5e1; border-radius: 8px; color: #64748b; background: #fff;">
                            <div style="font-size: 28px; margin-bottom: 8px;">📦</div>
                            <div style="font-weight: 600; font-size: 14px; margin-bottom: 4px;">暂未添加任何代理节点</div>
                            <div style="font-size: 12px; color: #94a3b8; margin-bottom: 12px;">支持纳管 CFBox、CFNew、CFNext 或 EdgeTunnel 节点，点击上方“＋ 添加代理节点”手动添加。</div>
                            <button class="btn btn-primary" style="font-size: 12px; padding: 6px 14px;" onclick="openInstanceModal()">立即添加节点</button>
                        </div>
                    `;
                    return;
                }

                container.innerHTML = instances.map(inst => {
                    const isEnabled = inst.enabled !== false;
                    const isManual = inst.push_mode === 'manual';
                    const statusDot = inst.last_sync_status === 'success' ? '🟢' : (inst.last_sync_status === 'error' ? '🔴' : '⚪');
                    const statusText = inst.last_sync_msg || (inst.last_sync_time ? '等待同步' : '从未同步');
                    const timeText = inst.last_sync_time ? ` (${inst.last_sync_time})` : '';

                    // 渠道类型识别与徽章
                    const ch = (inst.channel_type || 'cfbox').toLowerCase();
                    let channelBadge = '';
                    let panelUrl = '#';
                    let subUrl = '#';
                    const cleanUrl = (inst.url || '').replace(/\/$/, '');
                    const pathPrefix = inst.custom_path ? inst.custom_path.replace(/^\//, '') : inst.uuid;

                    if (ch === 'cfnew') {
                        channelBadge = `<span style="background: #f3e8ff; color: #7e22ce; border: 1px solid #d8b4fe; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 11px;">🚀 CFNew</span>`;
                        panelUrl = cleanUrl ? `${cleanUrl}/${pathPrefix}` : '#';
                        subUrl = panelUrl;
                    } else if (ch === 'cfnext') {
                        channelBadge = `<span style="background: #e0f2fe; color: #0284c7; border: 1px solid #bae6fd; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 11px;">⚡ CFNext</span>`;
                        panelUrl = cleanUrl ? `${cleanUrl}/${pathPrefix}` : '#';
                        subUrl = cleanUrl ? `${cleanUrl}/${pathPrefix}/sub` : '#';
                    } else if (ch === 'edgetunnel') {
                        channelBadge = `<span style="background: #ffedd5; color: #c2410c; border: 1px solid #fed7aa; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 11px;">🛡️ EdgeTunnel</span>`;
                        panelUrl = cleanUrl ? `${cleanUrl}/admin` : '#';
                        subUrl = cleanUrl ? `${cleanUrl}/${inst.uuid || ''}` : '#';
                    } else {
                        channelBadge = `<span style="background: #dcfce7; color: #15803d; border: 1px solid #bbf7d0; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 11px;">📦 CFBox</span>`;
                        panelUrl = cleanUrl ? `${cleanUrl}/${pathPrefix}` : '#';
                        subUrl = cleanUrl ? `${cleanUrl}/${pathPrefix}/sub?name=${encodeURIComponent(inst.name || 'CFBox')}` : '#';
                    }

                    // 模式徽章
                    let modeBadge = '';
                    if (isManual) {
                        const selCount = (inst.selected_nodes || []).length;
                        modeBadge = `<span style="background: #e0e7ff; color: #3730a3; padding: 2px 8px; border-radius: 4px; font-weight: 600; font-size: 11.5px;">📋 手工自选 (${selCount} 个节点)</span>`;
                    } else {
                        const cr = inst.country_rules || {};
                        const crKeys = Object.keys(cr);
                        let rulesDesc = '';
                        if (crKeys.length > 0) {
                            rulesDesc = crKeys.slice(0, 3).map(k => `${k}:${cr[k] === -1 ? '排' : cr[k]}`).join(',') + (crKeys.length > 3 ? '...' : '');
                        } else {
                            rulesDesc = inst.default_per_country > 0 ? `每国${inst.default_per_country}` : '不限';
                        }
                        modeBadge = `<span style="background: #f1f5f9; color: #334155; padding: 2px 8px; border-radius: 4px; font-weight: 600; font-size: 11.5px;">🎯 规则过滤 (限${inst.max_nodes || 499}，${rulesDesc})</span>`;
                    }

                    const uuidMask = inst.uuid && inst.uuid.length > 12 ? `${inst.uuid.substring(0, 8)}...${inst.uuid.substring(inst.uuid.length - 4)}` : (inst.uuid || (ch === 'edgetunnel' ? '(密码管理)' : '未设置'));

                    return `
                        <div style="border: 1px solid ${isEnabled ? '#bfdbfe' : '#e2e8f0'}; border-radius: 8px; padding: 14px 16px; background: ${isEnabled ? '#ffffff' : '#f8fafc'}; box-shadow: 0 1px 3px rgba(0,0,0,0.05); display: flex; flex-direction: column; gap: 8px;">
                            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;">
                                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                                    <span style="font-size: 14px;">${statusDot}</span>
                                    ${channelBadge}
                                    <span style="font-weight: 700; font-size: 14px; color: ${isEnabled ? '#0f172a' : '#64748b'};">${inst.name || '未命名节点'}</span>
                                    ${modeBadge}
                                    <a href="${panelUrl}" target="_blank" style="font-size: 12px; color: #2563eb; text-decoration: none; display: flex; align-items: center; gap: 3px;" title="在新标签页打开控制面板">
                                        🔗 面板 ↗
                                    </a>
                                    <a href="javascript:void(0)" onclick="copySubUrl('${subUrl}')" style="font-size: 12px; color: #059669; text-decoration: none; display: flex; align-items: center; gap: 3px;" title="复制客户端专属订阅地址">
                                        📋 复制订阅
                                    </a>
                                </div>
                                <div style="display: flex; align-items: center; gap: 8px;">
                                    <label style="display: flex; align-items: center; gap: 5px; font-size: 12.5px; cursor: pointer; color: ${isEnabled ? '#16a34a' : '#94a3b8'}; font-weight: 600;">
                                        <input type="checkbox" ${isEnabled ? 'checked' : ''} onchange="toggleInstance('${inst.id}')" style="width: auto; cursor: pointer;">
                                        ${isEnabled ? '已启用' : '已停用'}
                                    </label>
                                    <button class="btn btn-success" style="font-size: 12px; padding: 4px 10px;" onclick="triggerSingleSync('${inst.id}')" id="syncBtn_${inst.id}">
                                        ⚡ 立即推送
                                    </button>
                                    <button class="btn btn-secondary" style="font-size: 12px; padding: 4px 10px; background: #e0e7ff; color: #3730a3; border-color: #c7d2fe;" onclick="openInstanceModal('${inst.id}', 'manual')">
                                        🎯 手动选点
                                    </button>
                                    <button class="btn btn-secondary" style="font-size: 12px; padding: 4px 10px;" onclick="openInstanceModal('${inst.id}')">
                                        ✏️ 编辑
                                    </button>
                                    <button class="btn btn-secondary" style="font-size: 12px; padding: 4px 8px; background: #fee2e2; color: #dc2626; border: none;" onclick="deleteInstance('${inst.id}')">
                                        🗑️
                                    </button>
                                </div>
                            </div>
                            <div style="display: flex; gap: 20px; font-size: 12px; color: #64748b; flex-wrap: wrap;">
                                <span><strong>服务域名:</strong> <code>${inst.url || '未配置'}</code></span>
                                <span><strong>UUID:</strong> <code>${uuidMask}</code></span>
                                ${inst.custom_path ? `<span><strong>自定义路径:</strong> <code>/${inst.custom_path.replace(/^\//,'')}</code></span>` : ''}
                                ${inst.admin_password ? `<span><strong>管理密码:</strong> <code>******</code></span>` : ''}
                            </div>
                            <div style="font-size: 11.5px; color: #475569; background: #f1f5f9; padding: 4px 8px; border-radius: 4px; display: flex; justify-content: space-between;">
                                <span><strong>最近同步状态:</strong> ${statusText}${timeText}</span>
                                <span id="statusNote_${inst.id}" style="font-weight: 600;"></span>
                            </div>
                        </div>
                    `;
                }).join('');
            }

            // --- 候选节点拉取与挑选 ---
            async function fetchCandidates() {
                try {
                    const res = await fetch(`/api/cfbox/candidates?t=${Date.now()}`);
                    const data = await res.json();
                    if (data.status === 'ok') {
                        allCandidates = data.items || [];
                        const select = document.getElementById('candFilterCountry');
                        select.innerHTML = '<option value="">🌍 全部国家地区</option>';
                        (data.countries || []).forEach(c => {
                            const opt = document.createElement('option');
                            opt.value = c;
                            opt.textContent = c;
                            select.appendChild(opt);
                        });
                        filterCandidates();

                        // 更新国家白名单面板（保留已有选中）
                        // ★ 使用 item.cc (ISO-2 代码) 而非 item.country (完整标签)，确保保存的值与同步逻辑的 parse_country_code 匹配
                        const countryCount = {};
                        allCandidates.forEach(item => {
                            const cc = item.cc || 'XX';
                            countryCount[cc] = (countryCount[cc] || 0) + 1;
                        });
                        // 国家中文名映射（直接使用 API 返回的 cname 字段）
                        const countryNameMap = {};
                        allCandidates.forEach(item => {
                            if (item.cc && item.cname && !countryNameMap[item.cc]) {
                                countryNameMap[item.cc] = item.cname;
                            }
                        });
                        const availableCountries = Object.keys(countryCount).sort().map(cc => ({
                            cc,
                            name: countryNameMap[cc] || '',
                            count: countryCount[cc]
                        }));
                        // 保留已有白名单选中状态（模态框首次打开时 DOM 还没有勾选，回退到已保存的选中列表）
                        let currentSelected = collectSelectedCountries();
                        if (currentSelected.length === 0) {
                            currentSelected = pendingSelectedCountries;
                        }
                        renderCountryWhitelist(availableCountries, currentSelected);
                    } else {
                        document.getElementById('candidateTableBody').innerHTML = `
                            <tr><td colspan="5" style="text-align:center; padding: 20px; color:#ef4444;">❌ ${data.message || '加载候选列表失败'}</td></tr>
                        `;
                    }
                } catch (e) {
                    document.getElementById('candidateTableBody').innerHTML = `
                        <tr><td colspan="5" style="text-align:center; padding: 20px; color:#ef4444;">❌ 请求异常: ${e}</td></tr>
                    `;
                }
            }

            function filterCandidates() {
                const country = (document.getElementById('candFilterCountry').value || '').trim();
                const maxLat = parseFloat(document.getElementById('candFilterLatency').value) || 99999;
                const kw = (document.getElementById('candFilterSearch').value || '').trim().toLowerCase();

                const filtered = allCandidates.filter(item => {
                    if (country && item.country !== country) return false;
                    if (item.latency > maxLat) return false;
                    if (kw && !item.raw.toLowerCase().includes(kw)) return false;
                    return true;
                });

                renderCandidateTable(filtered);
            }

            function renderCandidateTable(filteredItems) {
                const tbody = document.getElementById('candidateTableBody');
                updateCandidateBadges();

                if (!filteredItems || filteredItems.length === 0) {
                    tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding: 20px; color:#94a3b8;">未找到符合筛选条件的候选节点</td></tr>`;
                    return;
                }

                tbody.innerHTML = filteredItems.map(item => {
                    const isChecked = selectedCandidateRaws.has(item.raw);
                    let latColor = '#16a34a';
                    let latBadge = '🟢 极佳';
                    if (item.latency > 250) {
                        latColor = '#dc2626';
                        latBadge = '🔴 较高';
                    } else if (item.latency > 120) {
                        latColor = '#ca8a04';
                        latBadge = '🟡 良好';
                    }

                    return `
                        <tr style="border-bottom: 1px solid #f1f5f9; background: ${isChecked ? '#f0fdf4' : 'transparent'};">
                            <td style="padding: 6px 8px; text-align: center;">
                                <input type="checkbox" value="${encodeURIComponent(item.raw)}" ${isChecked ? 'checked' : ''} onchange="toggleCandidate(decodeURIComponent(this.value), this.checked)" class="cand-checkbox" style="cursor:pointer;">
                            </td>
                            <td style="padding: 6px 10px; font-family: monospace; font-size: 12px; font-weight: 600; color: #0f172a;">
                                ${item.ip_port}
                            </td>
                            <td style="padding: 6px 10px;">
                                <span style="font-weight: 500;">${item.country}</span>
                            </td>
                            <td style="padding: 6px 10px;">
                                <span style="font-weight: 700; color: ${latColor};">${item.latency.toFixed(1)} ms</span>
                                <span style="font-size: 11px; color: #64748b; margin-left: 4px;">${latBadge}</span>
                            </td>
                            <td style="padding: 6px 10px; font-size: 11.5px; color: #64748b;">
                                ${item.remark || ''}
                            </td>
                        </tr>
                    `;
                }).join('');
            }

            function toggleCandidate(raw, checked) {
                if (checked) {
                    selectedCandidateRaws.add(raw);
                } else {
                    selectedCandidateRaws.delete(raw);
                }
                updateCandidateBadges();
            }

            function toggleMasterCandidates(checked) {
                const checkboxes = document.querySelectorAll('.cand-checkbox');
                checkboxes.forEach(cb => {
                    cb.checked = checked;
                    const raw = decodeURIComponent(cb.value);
                    if (checked) {
                        selectedCandidateRaws.add(raw);
                    } else {
                        selectedCandidateRaws.delete(raw);
                    }
                });
                updateCandidateBadges();
            }

            function selectAllFiltered(selectAll) {
                const checkboxes = document.querySelectorAll('.cand-checkbox');
                checkboxes.forEach(cb => {
                    cb.checked = selectAll;
                    const raw = decodeURIComponent(cb.value);
                    if (selectAll) {
                        selectedCandidateRaws.add(raw);
                    } else {
                        selectedCandidateRaws.delete(raw);
                    }
                });
                updateCandidateBadges();
                filterCandidates();
            }

            function clearAllSelectedCandidates() {
                selectedCandidateRaws.clear();
                updateCandidateBadges();
                filterCandidates();
            }

            function selectTopPerCountry(n) {
                const countryCount = {};
                let added = 0;
                allCandidates.forEach(item => {
                    const c = item.country;
                    countryCount[c] = (countryCount[c] || 0);
                    if (countryCount[c] < n) {
                        if (!selectedCandidateRaws.has(item.raw)) {
                            selectedCandidateRaws.add(item.raw);
                            added++;
                        }
                        countryCount[c]++;
                    }
                });
                showToast(`已按各国家自动勾选前 ${n} 名延迟最优节点 (新增勾选 ${added} 个)`);
                updateCandidateBadges();
                filterCandidates();
            }

            function updateCandidateBadges() {
                const count = selectedCandidateRaws.size;
                const badge1 = document.getElementById('modalSelectedCountBadge');
                const badge2 = document.getElementById('candSelectedCount');
                if (badge1) badge1.innerText = count;
                if (badge2) badge2.innerText = count;
            }

            function switchPushMode(mode) {
                currentPushMode = mode;
                const btnRules = document.getElementById('tabModeRules');
                const btnManual = document.getElementById('tabModeManual');
                const secRules = document.getElementById('secModeRules');
                const secManual = document.getElementById('secModeManual');
                const modeIndicator = document.getElementById('modalModeIndicator');

                if (mode === 'manual') {
                    btnRules.className = 'btn btn-secondary';
                    btnManual.className = 'btn btn-primary';
                    secRules.style.display = 'none';
                    secManual.style.display = 'block';
                    if (modeIndicator) modeIndicator.innerText = `💡 当前为【手工自选模式】：将精确推送下方勾选的节点`;
                } else {
                    btnRules.className = 'btn btn-primary';
                    btnManual.className = 'btn btn-secondary';
                    secRules.style.display = 'block';
                    secManual.style.display = 'none';
                    if (modeIndicator) modeIndicator.innerText = `💡 当前为【规则自动模式】：每次按配额规则从低延迟排序截取推送`;
                }
            }

            async function openInstanceModal(instId = null, initialTab = null) {
                const modal = document.getElementById('cfboxInstanceModal');
                const title = document.getElementById('modalInstanceTitle');
                const idInput = document.getElementById('modal_inst_id');
                const nameInput = document.getElementById('modal_inst_name');
                const enabledInput = document.getElementById('modal_inst_enabled');
                const channelInput = document.getElementById('modal_inst_channel_type');
                const urlInput = document.getElementById('modal_inst_url');
                const uuidInput = document.getElementById('modal_inst_uuid');
                const pathInput = document.getElementById('modal_inst_custom_path');
                const passInput = document.getElementById('modal_inst_admin_password');
                const maxNodesInput = document.getElementById('modal_inst_max_nodes');
                const defaultPerCountryInput = document.getElementById('modal_inst_default_per_country');

                selectedCandidateRaws = new Set();
                pendingSelectedCountries = [];

                if (instId) {
                    const inst = (cfboxCache.instances || []).find(i => i.id === instId);
                    if (!inst) return;
                    title.innerText = `✏️ 配置节点 - ${inst.name || ''}`;
                    idInput.value = inst.id || '';
                    nameInput.value = inst.name || '';
                    enabledInput.checked = inst.enabled !== false;
                    channelInput.value = inst.channel_type || 'cfbox';
                    urlInput.value = inst.url || '';
                    uuidInput.value = inst.uuid || '';
                    pathInput.value = inst.custom_path || '';
                    passInput.value = inst.admin_password || '';
                    maxNodesInput.value = inst.max_nodes || 499;
                    defaultPerCountryInput.value = inst.default_per_country || 0;
                    renderModalCountryRules(inst.country_rules || {});
                    pendingSelectedCountries = inst.selected_countries || [];

                    (inst.selected_nodes || []).forEach(r => selectedCandidateRaws.add(r));
                    currentPushMode = initialTab || inst.push_mode || 'rules';
                } else {
                    title.innerText = '＋ 添加 Cloudflare 代理节点';
                    idInput.value = '';
                    nameInput.value = `代理节点 #${(cfboxCache.instances || []).length + 1}`;
                    enabledInput.checked = true;
                    channelInput.value = 'cfbox';
                    urlInput.value = '';
                    uuidInput.value = '';
                    pathInput.value = '';
                    passInput.value = '';
                    maxNodesInput.value = 600000;
                    defaultPerCountryInput.value = 0;
                    renderModalCountryRules({});
                    pendingSelectedCountries = [];
                    currentPushMode = initialTab || 'rules';
                }

                modal.style.display = 'block';
                onChannelTypeChange();
                switchPushMode(currentPushMode);
                await fetchCandidates();
            }

            function closeInstanceModal() {
                document.getElementById('cfboxInstanceModal').style.display = 'none';
            }

            function renderModalCountryRules(rules) {
                const tbody = document.getElementById('modalCountryRulesBody');
                tbody.innerHTML = '';
                Object.entries(rules).forEach(([cc, limit]) => {
                    addModalCountryRuleRow(cc.toUpperCase(), limit);
                });
            }

            // 渲染国家白名单勾选面板
            // availableCountries: [{cc, name, count}] — 当前节点池中存在的国家列表
            // selectedCountries: string[] — 已选中的国家代码列表
            function renderCountryWhitelist(availableCountries, selectedCountries) {
                const panel = document.getElementById('countryWhitelistPanel');
                if (!panel) return;
                const selSet = new Set((selectedCountries || []).map(c => c.toUpperCase()));
                if (!availableCountries || availableCountries.length === 0) {
                    panel.innerHTML = '<span style="color:#94a3b8;font-size:12px;font-style:italic;">节点池暂无数据，国家列表不可用</span>';
                    return;
                }
                panel.innerHTML = availableCountries.map(({cc, name, count}) => {
                    const checked = selSet.has(cc) ? 'checked' : '';
                    const label = name ? `${cc} ${name}` : cc;
                    return `<label class="cw-tag" data-cc="${cc}" style="display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:14px;border:1px solid ${checked ? '#86efac' : '#cbd5e1'};background:${checked ? '#dcfce7' : '#f8fafc'};font-size:12px;cursor:pointer;user-select:none;transition:all .15s;">
                        <input type="checkbox" class="cw-checkbox" value="${cc}" ${checked} style="width:auto;margin:0;cursor:pointer;" onchange="onCountryWhitelistChange(this)">
                        ${label}<span style="color:#94a3b8;font-size:11px;">(${count})</span>
                    </label>`;
                }).join('');
            }

            function onCountryWhitelistChange(checkbox) {
                const label = checkbox.closest('label.cw-tag');
                if (!label) return;
                if (checkbox.checked) {
                    label.style.borderColor = '#86efac';
                    label.style.background = '#dcfce7';
                } else {
                    label.style.borderColor = '#cbd5e1';
                    label.style.background = '#f8fafc';
                }
            }

            function toggleAllCountryWhitelist(selectAll) {
                const checkboxes = document.querySelectorAll('#countryWhitelistPanel .cw-checkbox');
                checkboxes.forEach(cb => {
                    if (cb.closest('label') && cb.closest('label').style.display !== 'none') {
                        cb.checked = selectAll;
                        onCountryWhitelistChange(cb);
                    }
                });
            }

            function filterCountryWhitelist() {
                const q = (document.getElementById('countryWhitelistSearch')?.value || '').trim().toUpperCase();
                const tags = document.querySelectorAll('#countryWhitelistPanel .cw-tag');
                tags.forEach(tag => {
                    const cc = tag.getAttribute('data-cc') || '';
                    tag.style.display = (!q || cc.includes(q) || tag.innerText.toUpperCase().includes(q)) ? '' : 'none';
                });
            }

            function collectSelectedCountries() {
                const checkboxes = document.querySelectorAll('#countryWhitelistPanel .cw-checkbox:checked');
                return Array.from(checkboxes).map(cb => cb.value.toUpperCase());
            }

            function addModalCountryRuleRow(cc = '', limit = 5) {
                const tbody = document.getElementById('modalCountryRulesBody');
                const tr = document.createElement('tr');
                tr.style.borderBottom = '1px solid #e2e8f0';
                tr.innerHTML = `
                    <td style="padding: 4px 6px;">
                        <input type="text" maxlength="3" placeholder="HK"
                            style="width:65px; padding:3px 5px; border:1px solid #cbd5e1; border-radius:4px; font-size:12px; text-transform:uppercase;"
                            value="${cc}" class="m-cr-code">
                    </td>
                    <td style="padding: 4px 6px;">
                        <input type="number" min="-1" placeholder="5"
                            style="width:80px; padding:3px 5px; border:1px solid #cbd5e1; border-radius:4px; font-size:12px;"
                            value="${limit !== undefined ? limit : 5}" class="m-cr-limit">
                    </td>
                    <td style="padding: 4px 6px; text-align:center;">
                        <button type="button" class="btn btn-secondary"
                            style="padding:2px 6px; font-size:11px; background:#fee2e2; color:#dc2626; border:none;"
                            onclick="this.closest('tr').remove()">✕</button>
                    </td>`;
                tbody.appendChild(tr);
            }

            function addModalCountryRule() {
                addModalCountryRuleRow('', 5);
            }

            function collectModalCountryRules() {
                const rows = document.querySelectorAll('#modalCountryRulesBody tr');
                const rules = {};
                rows.forEach(tr => {
                    const cc = tr.querySelector('.m-cr-code')?.value?.trim().toUpperCase();
                    const limit = parseInt(tr.querySelector('.m-cr-limit')?.value);
                    if (cc && !isNaN(limit)) {
                        rules[cc] = limit;
                    }
                });
                return rules;
            }

            async function saveModalInstance(andPush = false) {
                const id = document.getElementById('modal_inst_id').value.trim();
                const name = document.getElementById('modal_inst_name').value.trim();
                const enabled = document.getElementById('modal_inst_enabled').checked;
                const channel_type = document.getElementById('modal_inst_channel_type').value;
                const url = document.getElementById('modal_inst_url').value.trim();
                const uuid = document.getElementById('modal_inst_uuid').value.trim();
                const custom_path = document.getElementById('modal_inst_custom_path').value.trim();
                const admin_password = document.getElementById('modal_inst_admin_password').value.trim();
                const max_nodes = parseInt(document.getElementById('modal_inst_max_nodes').value) || 499;
                const default_per_country = parseInt(document.getElementById('modal_inst_default_per_country').value) || 0;
                const country_rules = collectModalCountryRules();

                if (!url) { alert('请填写服务域名'); return; }
                if (channel_type !== 'edgetunnel' && !uuid) { alert('请填写管理 UUID'); return; }
                if (channel_type === 'edgetunnel' && !admin_password) { alert('EdgeTunnel 必须填写后台管理密码'); return; }

                if (currentPushMode === 'manual' && selectedCandidateRaws.size === 0) {
                    if (!confirm('提示：当前处于【手工自选模式】，但您尚未勾选任何候选节点。确定要保存空列表吗？')) {
                        return;
                    }
                }

                const payload = {
                    id: id || undefined,
                    name: name || '未命名节点',
                    enabled: enabled,
                    channel_type: channel_type,
                    push_mode: currentPushMode,
                    selected_nodes: Array.from(selectedCandidateRaws),
                    selected_countries: collectSelectedCountries(),
                    url: url,
                    uuid: uuid,
                    custom_path: custom_path,
                    admin_password: admin_password,
                    max_nodes: max_nodes,
                    default_per_country: default_per_country,
                    country_rules: country_rules
                };

                const saveBtn = document.getElementById(andPush ? 'saveAndPushModalInstBtn' : 'saveModalInstBtn');
                saveBtn.disabled = true;
                saveBtn.innerText = andPush ? '正在推送...' : '保存中...';

                try {
                    const res = await fetch('/api/cfbox/instance/save', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify(payload)
                    });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        const targetId = data.instance?.id || id;
                        if (andPush && targetId) {
                            showToast('✅ 节点配置已保存，正在推送节点...');
                            const syncRes = await fetch(`/api/cfbox/sync?instance_id=${encodeURIComponent(targetId)}`, { method: 'POST' });
                            const syncData = await syncRes.json();
                            if (syncData.status === 'ok') {
                                showToast('🎉 ' + syncData.message);
                            } else {
                                showToast('❌ 推送失败: ' + syncData.message);
                            }
                        } else {
                            showToast('✅ 节点配置已成功保存！');
                        }
                        closeInstanceModal();
                        await loadCFBoxConfig();
                    } else {
                        alert('保存失败: ' + (data.message || JSON.stringify(data)));
                    }
                } catch (e) {
                    alert('网络异常: ' + e);
                } finally {
                    saveBtn.disabled = false;
                    saveBtn.innerText = andPush ? '⚡ 保存并立即推送' : '💾 保存节点配置';
                }
            }


            async function deleteInstance(instId) {
                const inst = (cfboxCache.instances || []).find(i => i.id === instId);
                const name = inst ? inst.name : instId;
                if (!confirm(`确定要移除节点 [${name}] 吗？`)) return;

                try {
                    const res = await fetch('/api/cfbox/instance/delete', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ id: instId })
                    });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        showToast('✅ 已成功移除节点');
                        await loadCFBoxConfig();
                    } else {
                        alert('删除失败: ' + data.message);
                    }
                } catch (e) {
                    alert('网络异常: ' + e);
                }
            }

            async function toggleInstance(instId) {
                try {
                    const res = await fetch('/api/cfbox/instance/toggle', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({ id: instId })
                    });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        await loadCFBoxConfig();
                    }
                } catch (e) {
                    showToast('切换节点状态异常: ' + e);
                }
            }

            async function triggerSingleSync(instId) {
                const btn = document.getElementById(`syncBtn_${instId}`);
                const note = document.getElementById(`statusNote_${instId}`);
                if (btn) { btn.disabled = true; btn.innerText = '推送中...'; }
                if (note) { note.innerText = '⏳ 正在推送...'; note.style.color = '#2563eb'; }

                try {
                    const res = await fetch(`/api/cfbox/sync?instance_id=${encodeURIComponent(instId)}`, { method: 'POST' });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        showToast('✅ ' + data.message);
                    } else {
                        showToast('❌ 同步失败: ' + data.message);
                    }
                    await loadCFBoxConfig();
                } catch (e) {
                    showToast('请求异常: ' + e);
                } finally {
                    if (btn) { btn.disabled = false; btn.innerText = '⚡ 立即推送'; }
                }
            }

            async function triggerBatchSync() {
                const btn = document.getElementById('batchSyncBtn');
                if (btn) { btn.disabled = true; btn.innerText = '⏳ 批量同步中...'; }

                try {
                    const res = await fetch('/api/cfbox/sync', { method: 'POST' });
                    const data = await res.json();
                    if (data.status === 'ok') {
                        showToast('✅ ' + data.message);
                    } else {
                        showToast('❌ ' + data.message);
                    }
                    await loadCFBoxConfig();
                } catch (e) {
                    showToast('请求异常: ' + e);
                } finally {
                    if (btn) { btn.disabled = false; btn.innerText = '⚡ 一键同步全部节点'; }
                }
            }


            function openDeployModal() {
                document.getElementById('deployModal').style.display = 'block';
            }

            function closeDeployModal() {
                document.getElementById('deployModal').style.display = 'none';
            }

            async function submitDeployCFBox() {
                const account_id = document.getElementById('deploy_account_id').value.trim();
                const api_token = document.getElementById('deploy_api_token').value.trim();
                const project_name = document.getElementById('deploy_project_name').value.trim() || 'cfbox';
                const uuid = document.getElementById('deploy_uuid').value.trim();
                const custom_path = document.getElementById('deploy_custom_path').value.trim();

                if (!account_id || !api_token) {
                    alert('请填写 Account ID 和 API Token！');
                    return;
                }

                document.getElementById('deployBtn').disabled = true;
                document.getElementById('deployBtn').innerText = '正在提交部署...';

                try {
                    const res = await fetch('/api/cfbox/deploy', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({
                            account_id: account_id,
                            api_token: api_token,
                            project_name: project_name,
                            uuid: uuid,
                            custom_path: custom_path
                        })
                    });
                    const data = await res.json();
                    if (res.ok) {
                        alert('🚀 部署任务已在后台启动！脚本正在执行：创建 KV -> 绑定环境变量 -> Wrangler 发布 Pages。大约需要 1~2 分钟，部署完成后刷新本页面即可。');
                        closeDeployModal();
                    } else {
                        alert('触发部署失败: ' + JSON.stringify(data));
                    }
                } catch (e) {
                    alert('请求失败: ' + e);
                } finally {
                    document.getElementById('deployBtn').disabled = false;
                    document.getElementById('deployBtn').innerText = '🚀 开始全自动部署';
                }
            }
            
            window.addEventListener('DOMContentLoaded', async () => {
                await loadConfig();
                await loadCFBoxConfig();
                await loadPool();
                startProberStatusPolling();
            });
        </script>

        <!-- CFBox Instance Add/Edit Modal (支持规则自动与手工自选双模式) -->
        <div id="cfboxInstanceModal" style="display: none; position: fixed; z-index: 1000; left: 0; top: 0; width: 100%; height: 100%; overflow: auto; background-color: rgba(0,0,0,0.5);">
            <div style="background-color: #fff; margin: 3% auto; padding: 25px; border-radius: 10px; width: 92%; max-width: 820px; box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.25);">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; border-bottom: 1px solid #e2e8f0; padding-bottom: 10px;">
                    <h2 id="modalInstanceTitle" style="margin: 0; font-size: 1.2rem; color: #0f172a;">配置 CFBox 节点</h2>
                    <span style="font-size: 24px; cursor: pointer; color: #94a3b8;" onclick="closeInstanceModal()">&times;</span>
                </div>
                <input type="hidden" id="modal_inst_id">

                <!-- 渠道类型与基础信息 -->
                <div style="display: flex; gap: 15px; margin-bottom: 12px; flex-wrap: wrap;">
                    <div style="flex: 1.2; min-width: 180px;">
                        <label style="font-size: 13px; font-weight: 600; color: #1e40af;">渠道系统类型</label>
                        <select id="modal_inst_channel_type" onchange="onChannelTypeChange()" style="width: 100%; padding: 10px; border: 1px solid #93c5fd; border-radius: 6px; box-sizing: border-box; font-size: 13px; font-weight: 600; background: #eff6ff;">
                            <option value="cfbox">📦 CFBox (经典优选订阅)</option>
                            <option value="cfnew">🚀 CFNew (v3.0 终端多协议)</option>
                            <option value="cfnext">⚡ CFNext (v1.0.3 代理面板)</option>
                            <option value="edgetunnel">🛡️ EdgeTunnel (v2.1 边缘隧道)</option>
                        </select>
                    </div>
                    <div style="flex: 2; min-width: 220px;">
                        <label style="font-size: 13px; font-weight: 600;">节点备注名称</label>
                        <input type="text" id="modal_inst_name" placeholder="如：主力-亚太低延迟 / 欧美大流量备用">
                    </div>
                    <div style="flex: 1; min-width: 140px; display: flex; align-items: flex-end; padding-bottom: 8px;">
                        <label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 13px; font-weight: 600;">
                            <input type="checkbox" id="modal_inst_enabled" checked style="width: auto; cursor: pointer;">
                            启用此节点自动同步
                        </label>
                    </div>
                </div>

                <div id="modal_channel_hint" style="background: #f0fdf4; border: 1px solid #bbf7d0; border-radius: 6px; padding: 8px 12px; font-size: 12px; color: #166534; margin-bottom: 12px;">
                    💡 渠道联动提示
                </div>

                <div style="display: flex; gap: 15px; margin-bottom: 12px; flex-wrap: wrap;">
                    <div style="flex: 1.5; min-width: 220px;">
                        <label style="font-size: 13px; font-weight: 600;">服务域名 (必需)</label>
                        <input type="text" id="modal_inst_url" placeholder="https://your-app.workers.dev 或 pages.dev">
                    </div>
                    <div style="flex: 1.5; min-width: 220px;" id="modal_uuid_group">
                        <label style="font-size: 13px; font-weight: 600;">节点 UUID</label>
                        <input type="text" id="modal_inst_uuid" placeholder="如 07d2aca9-c060-4039-b265-454fc8510d4c">
                    </div>
                    <div style="flex: 1; min-width: 140px;" id="modal_custom_path_group">
                        <label style="font-size: 13px;">自定义路径 (可选)</label>
                        <input type="text" id="modal_inst_custom_path" placeholder="默认留空">
                    </div>
                    <div style="flex: 1.2; min-width: 150px; display: none;" id="modal_admin_pass_group">
                        <label style="font-size: 13px; font-weight: 600; color: #c2410c;">管理员密码</label>
                        <input type="text" id="modal_inst_admin_password" placeholder="后台管理密码">
                    </div>
                </div>

                <!-- 模式切换选项卡 -->
                <div style="display: flex; gap: 10px; margin: 18px 0 14px 0; border-bottom: 2px solid #e2e8f0; padding-bottom: 10px;">
                    <button type="button" id="tabModeRules" class="btn btn-primary" onclick="switchPushMode('rules')" style="font-size: 13px; padding: 7px 16px;">
                        🎯 模式一：规则自动筛选 (按配额与延迟优先)
                    </button>
                    <button type="button" id="tabModeManual" class="btn btn-secondary" onclick="switchPushMode('manual')" style="font-size: 13px; padding: 7px 16px;">
                        📋 模式二：手工挑选候选节点 (<span id="modalSelectedCountBadge" style="font-weight: bold; color: #2563eb;">0</span> 已选)
                    </button>
                </div>

                <!-- 模式一：规则自动筛选界面 -->
                <div id="secModeRules">
                    <div style="display: flex; gap: 15px; margin-bottom: 14px;">
                        <div style="flex: 1;">
                            <label style="font-size: 13px;">最大推送节点总数</label>
                            <input type="number" id="modal_inst_max_nodes" value="499" style="width: 100%; padding: 10px; border: 1px solid #cbd5e1; border-radius: 6px; box-sizing: border-box;">
                        </div>
                        <div style="flex: 1;">
                            <label style="font-size: 13px;">每国默认上限 (0 = 不限)</label>
                            <input type="number" id="modal_inst_default_per_country" value="0" min="0" style="width: 100%; padding: 10px; border: 1px solid #cbd5e1; border-radius: 6px; box-sizing: border-box;">
                        </div>
                    </div>

                    <!-- 国家白名单选择面板 -->
                    <div style="border: 1px solid #86efac; border-radius: 8px; padding: 12px 15px; margin-bottom: 14px; background: #f0fdf4;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; flex-wrap: wrap; gap: 8px;">
                            <label style="font-size: 13px; font-weight: 700; color: #15803d;">
                                ✅ 国家白名单 <span style="font-weight: 400; color: #64748b; font-size: 12px;">（勾选后只推送这些国家；留空 = 推送全部国家）</span>
                            </label>
                            <div style="display: flex; gap: 6px; flex-wrap: wrap; align-items: center;">
                                <button type="button" class="btn btn-secondary" style="padding: 3px 8px; font-size: 12px; background:#dcfce7; color:#15803d; border-color:#86efac;" onclick="toggleAllCountryWhitelist(true)">✅ 全选</button>
                                <button type="button" class="btn btn-secondary" style="padding: 3px 8px; font-size: 12px; background:#fee2e2; color:#dc2626; border-color:#fca5a5;" onclick="toggleAllCountryWhitelist(false)">⬜ 清空</button>
                                <input type="text" id="countryWhitelistSearch" placeholder="🔍 搜索国家..." oninput="filterCountryWhitelist()" style="padding: 3px 8px; border-radius: 5px; border: 1px solid #86efac; font-size: 12px; width: 130px;">
                            </div>
                        </div>
                        <div id="countryWhitelistPanel" style="display: flex; flex-wrap: wrap; gap: 5px; max-height: 180px; overflow-y: auto; padding: 4px 0;">
                            <span style="color: #94a3b8; font-size: 12px; font-style: italic;">正在加载候选节点国家列表...</span>
                        </div>
                    </div>

                    <div style="border: 1px dashed #94a3b8; border-radius: 8px; padding: 12px 15px; margin-bottom: 18px; background: #f0f6ff;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                            <label style="font-size: 13px; font-weight: 600; color: #1e40af;">🌍 特殊国家覆盖规则 (-1=排除，0=不限，正整数=专属上限)</label>
                            <button type="button" class="btn btn-secondary" style="padding: 3px 8px; font-size: 12px;" onclick="addModalCountryRule()">＋ 添加特殊国家</button>
                        </div>
                        <table style="width: 100%; border-collapse: collapse; font-size: 12.5px;" id="modalCountryRulesTable">
                            <thead>
                                <tr style="background: #dbeafe;">
                                    <th style="padding: 5px 8px; text-align: left;">国家代码 (如 HK / US)</th>
                                    <th style="padding: 5px 8px; text-align: left;">上限数量 (-1=排除，0=不限)</th>
                                    <th style="padding: 5px 8px; text-align: center;">操作</th>
                                </tr>
                            </thead>
                            <tbody id="modalCountryRulesBody"></tbody>
                        </table>
                    </div>
                </div>

                <!-- 模式二：手工挑选候选节点界面 -->
                <div id="secModeManual" style="display: none;">
                    <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px; margin-bottom: 12px;">
                        <div style="display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px;">
                            <!-- 筛选过滤器 -->
                            <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                                <select id="candFilterCountry" onchange="filterCandidates()" style="padding: 5px 8px; border-radius: 5px; border: 1px solid #cbd5e1; font-size: 12px;">
                                    <option value="">🌍 全部国家地区</option>
                                </select>
                                <select id="candFilterLatency" onchange="filterCandidates()" style="padding: 5px 8px; border-radius: 5px; border: 1px solid #cbd5e1; font-size: 12px;">
                                    <option value="99999">⚡ 全部延迟</option>
                                    <option value="100">🟢 ≤ 100ms (极佳)</option>
                                    <option value="200">🟡 ≤ 200ms (良好)</option>
                                    <option value="300">🟠 ≤ 300ms (一般)</option>
                                </select>
                                <input type="text" id="candFilterSearch" oninput="filterCandidates()" placeholder="🔍 搜索 IP、端口或备注..." style="padding: 5px 8px; border-radius: 5px; border: 1px solid #cbd5e1; font-size: 12px; width: 180px;">
                            </div>
                            <!-- 统计状态 -->
                            <div style="font-size: 13px; font-weight: 600; color: #1e293b;">
                                已勾选: <span id="candSelectedCount" style="color: #2563eb; font-size: 15px;">0</span> 个节点
                            </div>
                        </div>

                        <!-- 快捷全选/反选与按国家预选 -->
                        <div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap;">
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px;" onclick="selectAllFiltered(true)">全选当前</button>
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px;" onclick="selectAllFiltered(false)">取消当前</button>
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px;" onclick="clearAllSelectedCandidates()">清空全部</button>
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px; background: #e0f2fe; color: #0369a1; border-color: #bae6fd;" onclick="selectTopPerCountry(3)">各国家取前 3 名</button>
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px; background: #e0f2fe; color: #0369a1; border-color: #bae6fd;" onclick="selectTopPerCountry(5)">各国家取前 5 名</button>
                            <button type="button" class="btn btn-secondary" style="font-size: 11.5px; padding: 3px 8px; background: #e0f2fe; color: #0369a1; border-color: #bae6fd;" onclick="selectTopPerCountry(10)">各国家取前 10 名</button>
                        </div>
                    </div>

                    <!-- 候选列表数据表格 -->
                    <div style="max-height: 280px; overflow-y: auto; border: 1px solid #cbd5e1; border-radius: 6px; background: #fff;">
                        <table style="width: 100%; border-collapse: collapse; font-size: 12.5px;">
                            <thead style="position: sticky; top: 0; background: #f1f5f9; z-index: 1;">
                                <tr style="border-bottom: 2px solid #cbd5e1;">
                                    <th style="padding: 6px 8px; text-align: center; width: 40px;">
                                        <input type="checkbox" id="candMasterCheckbox" onchange="toggleMasterCandidates(this.checked)" style="cursor: pointer;">
                                    </th>
                                    <th style="padding: 6px 10px; text-align: left;">IP 地址 : 端口</th>
                                    <th style="padding: 6px 10px; text-align: left;">国家 / 地区</th>
                                    <th style="padding: 6px 10px; text-align: left;">实测延迟</th>
                                    <th style="padding: 6px 10px; text-align: left;">节点备注</th>
                                </tr>
                            </thead>
                            <tbody id="candidateTableBody">
                                <tr><td colspan="5" style="text-align: center; padding: 20px; color: #94a3b8;">正在加载测速优选池...</td></tr>
                            </tbody>
                        </table>
                    </div>
                </div>

                <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 18px; padding-top: 12px; border-top: 1px solid #e2e8f0; flex-wrap: wrap; gap: 10px;">
                    <div>
                        <span id="modalModeIndicator" style="font-size: 12.5px; color: #64748b; font-weight: 500;"></span>
                    </div>
                    <div style="display: flex; gap: 10px;">
                        <button type="button" class="btn btn-secondary" onclick="closeInstanceModal()">取消</button>
                        <button type="button" class="btn btn-primary" id="saveModalInstBtn" onclick="saveModalInstance(false)">💾 保存节点配置</button>
                        <button type="button" class="btn btn-success" id="saveAndPushModalInstBtn" onclick="saveModalInstance(true)">⚡ 保存并立即推送到 CFBox</button>
                    </div>
                </div>
            </div>
        </div>


        <!-- Deploy Modal -->
        <div id="deployModal" style="display: none; position: fixed; z-index: 1000; left: 0; top: 0; width: 100%; height: 100%; overflow: auto; background-color: rgba(0,0,0,0.5);">

            <div style="background-color: #fff; margin: 8% auto; padding: 25px; border-radius: 10px; width: 90%; max-width: 550px; box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.2);">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; border-bottom: 1px solid #e2e8f0; padding-bottom: 10px;">
                    <h2 style="margin: 0; font-size: 1.25rem; color: #0f172a;">🚀 一键部署 CFBox 到 Cloudflare Pages</h2>
                    <span style="font-size: 24px; cursor: pointer; color: #94a3b8;" onclick="closeDeployModal()">&times;</span>
                </div>
                <div class="help-text" style="margin-bottom: 15px;">
                    脚本将自动将 <code>CFBox混淆版.js</code> 复制为 <code>_worker.js</code>，并在 Cloudflare 创建并绑定 KV 命名空间 <code>CFBOX_KV</code>、设置 UUID 并发布至 Pages。
                </div>
                <div class="form-group" style="margin-bottom: 12px;">
                    <label style="font-size: 13px;">Cloudflare Account ID (必需)</label>
                    <input type="text" id="deploy_account_id" placeholder="32位十六进制字符串，可在 CF 面板右下角找到">
                </div>
                <div class="form-group" style="margin-bottom: 12px;">
                    <label style="font-size: 13px;">Cloudflare API Token (必需，需包含 Pages:Edit 与 KV:Edit 权限)</label>
                    <input type="password" id="deploy_api_token" placeholder="CF API Token">
                </div>
                <div class="form-group" style="margin-bottom: 12px;">
                    <label style="font-size: 13px;">Pages 项目名称</label>
                    <input type="text" id="deploy_project_name" value="cfbox" placeholder="cfbox">
                </div>
                <div class="form-group" style="margin-bottom: 12px;">
                    <label style="font-size: 13px;">管理 UUID (留空则自动生成)</label>
                    <input type="text" id="deploy_uuid" placeholder="留空自动生成标准 UUIDv4">
                </div>
                <div class="form-group" style="margin-bottom: 20px;">
                    <label style="font-size: 13px;">自定义访问路径 d (可选，留空使用 UUID)</label>
                    <input type="text" id="deploy_custom_path" placeholder="例如 myvipsub">
                </div>
                <div style="display: flex; justify-content: flex-end; gap: 10px;">
                    <button class="btn btn-secondary" onclick="closeDeployModal()">取消</button>
                    <button class="btn btn-primary" id="deployBtn" onclick="submitDeployCFBox()">🚀 开始全自动部署</button>
                </div>
            </div>
        </div>
    </body>
    </html>
    """
    return html_content

@app.get("/api/config")
async def api_get_config():
    return load_config()

@app.post("/api/config")
async def api_set_config(config: ConfigModel):
    save_config(config.dict(exclude_unset=True))
    update_scheduler()
    return {"status": "ok"}

class GithubTokenModel(BaseModel):
    github_token: str

@app.get("/api/config/github")
async def api_get_github_config():
    cfg = load_config()
    return {"github_token": cfg.get("github_token", "")}

@app.post("/api/config/github")
async def api_set_github_config(req: GithubTokenModel):
    save_config({"github_token": req.github_token})
    return {"status": "ok"}

# --- CFBox Sync & Deploy APIs ---
@app.get("/api/cfbox/config")
async def api_get_cfbox_config():
    try:
        from sync_cfbox import normalize_cfbox_config
        cfg = load_config()
        return normalize_cfbox_config(cfg)
    except Exception as e:
        cfg = load_config()
        return cfg.get("cfbox_sync", {"global_enabled": True, "concurrency": 5, "instances": []})

@app.post("/api/cfbox/config")
async def api_set_cfbox_config(req: Dict[str, Any]):
    cfg = load_config()
    current_sync = cfg.get("cfbox_sync", {})
    current_sync.update(req)
    save_config({"cfbox_sync": current_sync})
    return {"status": "ok", "config": current_sync}

@app.post("/api/cfbox/sync")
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

@app.post("/api/cfbox/instance/save")
async def api_save_cfbox_instance(req: Dict[str, Any]):
    try:
        import uuid as uuid_mod
        from sync_cfbox import normalize_cfbox_config
        cfg = load_config()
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
        save_config({"cfbox_sync": cfbox_cfg})
        return {"status": "ok", "instance": req}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/cfbox/instance/delete")
async def api_delete_cfbox_instance(req: Dict[str, Any]):
    try:
        from sync_cfbox import normalize_cfbox_config
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_config()
        cfbox_cfg = normalize_cfbox_config(cfg)
        instances = [item for item in cfbox_cfg.get("instances", []) if item.get("id") != inst_id]
        cfbox_cfg["instances"] = instances
        save_config({"cfbox_sync": cfbox_cfg})
        return {"status": "ok", "deleted_id": inst_id}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.post("/api/cfbox/instance/toggle")
async def api_toggle_cfbox_instance(req: Dict[str, Any]):
    try:
        from sync_cfbox import normalize_cfbox_config
        inst_id = req.get("id")
        if not inst_id:
            return {"status": "error", "message": "缺少实例 ID"}
        cfg = load_config()
        cfbox_cfg = normalize_cfbox_config(cfg)
        for item in cfbox_cfg.get("instances", []):
            if item.get("id") == inst_id:
                item["enabled"] = not item.get("enabled", True)
                break
        save_config({"cfbox_sync": cfbox_cfg})
    except Exception as e:
        return {"status": "error", "message": str(e)}

@app.get("/api/cfbox/candidates")
async def api_get_cfbox_candidates():
    pool_path = Path(__file__).resolve().parent / "tested_pool.txt"
    if not pool_path.is_file():
        return {"status": "error", "message": "优选节点池尚未生成，请先执行测速洗池", "items": [], "countries": []}
    try:
        items = []
        countries_set = set()
        with open(pool_path, "r", encoding="utf-8") as f:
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


@app.post("/api/cfbox/deploy")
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
        subprocess.run(cmd)
        
    background_tasks.add_task(run_deploy)
    return {"status": "started", "message": "部署任务已在后台启动，请查看后台终端日志或等待几分钟后刷新页面。"}

# --- State for Polling ---
is_testing = False

def run_test_pool_sync():
    global is_testing
    is_testing = True
    try:
        # Run test_pool.py synchronously in background thread
        subprocess.run([sys.executable, "-u", "test_pool.py"])
    finally:
        is_testing = False

@app.post("/api/trigger_update_raw")
async def api_trigger_update_raw():
    subprocess.Popen([sys.executable, "-u", UPDATE_SCRIPT])
    return {"status": "ok"}

@app.post("/api/trigger_update_tested")
async def api_trigger_update_tested(background_tasks: BackgroundTasks):
    global is_testing
    if is_testing:
        return {"status": "busy"}
    background_tasks.add_task(run_test_pool_sync)
    return {"status": "ok"}

@app.post("/api/update_mmdb")
async def api_update_mmdb():
    subprocess.Popen([sys.executable, "-u", "update_mmdb.py"])
    return {"status": "ok"}

@app.get("/api/status")
async def api_status():
    global is_testing
    return {"is_testing": is_testing}

@app.get("/api/pool/{pool_type}")
async def api_get_pool(pool_type: str, native_only: bool = False):
    path = "tested_pool.txt" if pool_type == "tested" else CACHE_PATH
    if not os.path.isfile(path):
        return {"status": "error", "message": "节点池暂未生成，请触发更新或等待后台测试完毕"}
    reader = None
    try:
        if native_only and pool_type == "tested":
            try:
                import geoip2.database
                base_dir = Path(__file__).resolve().parent
                for mmdb_name in ("GeoLite2-Country.mmdb", "GeoLite2-Country-local.mmdb"):
                    mmdb_p = base_dir / mmdb_name
                    if mmdb_p.is_file():
                        reader = geoip2.database.Reader(str(mmdb_p))
                        break
            except Exception:
                reader = None
        data = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or "#" not in line: continue
                ip_part, remark = line.split("#", 1)
                
                # Extract Country (e.g. "US 美国")
                country_key = remark.strip("[]")
                if country_key.endswith("ms"):
                    # Strip the latency part if it exists (e.g. "US 美国 123.45ms" -> "US 美国")
                    if " " in country_key:
                        country_key = country_key.rsplit(" ", 1)[0]
                
                if country_key not in data:
                    data[country_key] = []

                ip_clean = ip_part.strip()
                if ip_clean.startswith("[") and "]:" in ip_clean:
                    ip_clean = ip_clean[1:ip_clean.index("]:")]
                elif ip_clean.count(":") == 1:
                    ip_clean = ip_clean.split(":", 1)[0]
                else:
                    ip_clean = ip_clean.strip("[]")

                if pool_type == "tested" and ip_clean.count(".") == 3 and ip_clean.endswith(".0"):
                    continue

                if native_only and pool_type == "tested":
                    if reader is None:
                        continue
                    target_cc = country_key.split(" ", 1)[0].strip().upper()
                    try:
                        resp = reader.country(ip_clean)
                        reg_cc = (resp.registered_country.iso_code or "").upper()
                        if not target_cc or reg_cc != target_cc:
                            continue
                    except Exception:
                        continue

                data[country_key].append(line) # append the full line exactly as the user wants
        return {"status": "ok", "data": data, "native_only": bool(native_only and pool_type == "tested")}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass

# --- Speedtest Core ---
import socket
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

    # 校验是否为真正 CF 边缘节点
    if is_native_cf_ip(ip):
        return {"ip": ip_str, "latency": latency, "status": "ok"}

    try:
        use_ssl = port in (443, 8443, 2053, 2083, 2087, 2096)
        r, w = await asyncio.wait_for(
            asyncio.open_connection(
                ip, port,
                ssl=ssl_ctx if use_ssl else None,
                server_hostname="cp.cloudflare.com" if use_ssl else None
            ),
            timeout=timeout_sec
        )
        req = b"GET /generate_204 HTTP/1.1\r\nHost: cp.cloudflare.com\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n"
        w.write(req)
        await w.drain()
        data = await asyncio.wait_for(r.read(1500), timeout=timeout_sec)
        try:
            w.close()
            await asyncio.wait_for(w.wait_closed(), timeout=0.3)
        except Exception:
            pass

        data_lower = data.lower()
        if (b"server: cloudflare" in data_lower or 
            b"cf-ray:" in data_lower or 
            b"__cf_bm=" in data_lower or 
            b".cloudflare.com" in data_lower):
            return {"ip": ip_str, "latency": latency, "status": "ok"}
        else:
            return {"ip": ip_str, "latency": -1, "error": "not_cf_edge", "status": "error"}
    except Exception as e:
        return {"ip": ip_str, "latency": -1, "error": "cf_probe_failed", "status": "error"}


import random

@app.post("/api/speedtest", response_model=SpeedtestResponse)
async def speedtest(req: SpeedtestRequest):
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

@app.get("/custom_sub", response_class=HTMLResponse)
async def custom_sub_page():
    if os.path.exists("custom_sub.html"):
        with open("custom_sub.html", "r", encoding="utf-8") as f:
            return f.read()
    return "custom_sub.html not found"

@app.get("/api/custom_sub/zones")
async def api_custom_sub_zones():
    zones = []
    if os.path.exists("countries"):
        for f in os.listdir("countries"):
            if f.endswith(".zone"):
                zones.append(f.replace(".zone", ""))
    return {"zones": sorted(zones)}

@app.get("/api/custom_sub/zone/{country}")
async def api_custom_sub_zone(country: str):
    cidrs = []
    if country == "ALL":
        if os.path.exists("countries"):
            for f in os.listdir("countries"):
                if f.endswith(".zone"):
                    with open(os.path.join("countries", f), "r") as zf:
                        cidrs.extend(zf.read().splitlines())
    else:
        path = f"countries/{country.lower()}.zone"
        if os.path.exists(path):
            with open(path, "r") as zf:
                cidrs = zf.read().splitlines()
    return {"cidrs": cidrs}

@app.get("/api/custom_sub/jobs")
async def api_get_custom_jobs():
    return load_custom_jobs()

@app.post("/api/custom_sub/jobs")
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
    update_scheduler()
    return {"status": "ok", "job_id": job_id}

@app.put("/api/custom_sub/jobs/{job_id}")
async def api_update_custom_job(job_id: str, req: CustomJobUpdate):
    jobs = load_custom_jobs()
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="Job not found")
        
    jobs[job_id]["cron"] = req.cron
    jobs[job_id]["enabled"] = req.enabled
    save_custom_jobs(jobs)
    update_scheduler()
    return {"status": "ok"}

@app.delete("/api/custom_sub/jobs/{job_id}")
async def api_delete_custom_job(job_id: str):
    jobs = load_custom_jobs()
    if job_id in jobs:
        del jobs[job_id]
        save_custom_jobs(jobs)
        update_scheduler()
    return {"status": "ok"}

@app.post("/api/custom_sub/jobs/{job_id}/execute")
async def api_execute_custom_job(job_id: str):
    jobs = load_custom_jobs()
    if job_id not in jobs:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Job not found")
    run_custom_job(job_id)
    return {"status": "started"}

@app.get("/api/custom_sub/jobs/{job_id}/download")
async def api_download_custom_job(job_id: str):
    from fastapi.responses import FileResponse
    path = f"job_results_{job_id}.txt"
    if not os.path.exists(path):
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Result file not found")
    return FileResponse(path, media_type="text/plain", filename=f"best_cf_{job_id}_ips.txt")

class ScanRequest(BaseModel):
    cidrs: List[str]
    ports: List[int]
    country: str
    country_name: str = ""

@app.post("/api/custom_sub/scan")
async def api_custom_sub_scan(req: ScanRequest):
    # Check if currently running
    if os.path.exists("scan_progress.json"):
        with open("scan_progress.json", "r") as f:
            try:
                prog = json.load(f)
                if prog.get("is_running"):
                    return {"status": "busy"}
            except Exception:
                pass
                
    with open("temp_scan_req.json", "w") as f:
        json.dump({"cidrs": req.cidrs}, f)
        
    ports_str = ",".join(map(str, req.ports))
    subprocess.Popen([sys.executable, "-u", "scanner.py", req.country, ports_str, req.country_name])
    return {"status": "started"}

@app.get("/api/custom_sub/progress")
async def api_custom_sub_progress():
    progress = {"scanned": 0, "total": 0, "is_running": False, "results": []}
    if os.path.exists("scan_progress.json"):
        with open("scan_progress.json", "r") as f:
            try:
                progress.update(json.load(f))
            except Exception:
                pass
                
    if os.path.exists("local_custom_pool.txt"):
        with open("local_custom_pool.txt", "r") as f:
            progress["results"] = f.read().splitlines()
            
    return progress

class CronRequest(BaseModel):
    country: str
    cron: str

@app.post("/api/custom_sub/cron")
async def api_custom_sub_cron(req: CronRequest):
    # This is a placeholder for actual cron persistence of custom_sub.
    # In a full app, this would be saved to config and loaded in scheduler.
    return {"status": "ok"}

@app.get("/api/local_sub")
async def api_local_sub():
    if os.path.exists("local_custom_pool.txt"):
        with open("local_custom_pool.txt", "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), media_type="text/plain")
    return HTMLResponse(content="", media_type="text/plain")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
