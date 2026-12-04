import os
import json
import asyncio
from typing import Optional, Dict, List, Any
from datetime import datetime
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from web.config_mgr import config_mgr
from web.engine_runner import engine_runner, log_buffer
from web.cf_optimizer import cf_optimizer
from web.scheduler import scheduler

router = APIRouter()


class ConfigUpdateRequest(BaseModel):
    naming_rule: dict = None
    scheduler: dict = None
    cf_clean_ip: dict = None
    network: dict = None
    github_sync: dict = None


class AddSourceRequest(BaseModel):
    name: str
    url: str


class BatchAddSourceRequest(BaseModel):
    urls: list
    prefix: str = ""


class BatchDeleteSourcesRequest(BaseModel):
    ids: list


class UpdateSourceRequest(BaseModel):
    name: str = None
    url: str = None
    enabled: bool = None


class TestSourceRequest(BaseModel):
    url: str


class GitHubConfigRequest(BaseModel):
    token: str = None
    repo: str = None
    branch: str = "main"
    target_dir: str = "output"
    enabled: bool = None


@router.get("/api/status")
async def get_status():
    status = engine_runner.get_status()
    out_dir = config_mgr.get_output_dir()
    
    # 获取产物文件列表
    sub_files = []
    if out_dir.exists():
        for f in out_dir.iterdir():
            if f.is_file() and f.suffix in (".txt", ".yaml", ".json"):
                sub_files.append({
                    "name": f.name,
                    "size_kb": round(f.stat().st_size / 1024, 1),
                    "modified": f.stat().st_mtime
                })
    status["output_files"] = sub_files
    return status


@router.get("/api/stats")
async def get_stats():
    out_dir = config_mgr.get_output_dir()
    sb_file = out_dir / "singbox.json"
    by_country = {}
    by_proto = {}
    total_nodes = 0
    res_nodes = 0

    if sb_file.exists():
        try:
            with open(sb_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            outbounds = data.get("outbounds", [])
            for ob in outbounds:
                proto = ob.get("type", "other")
                tag = ob.get("tag", "")
                if proto in ("direct", "block", "dns"):
                    continue
                total_nodes += 1
                by_proto[proto] = by_proto.get(proto, 0) + 1
                if "家宽" in tag:
                    res_nodes += 1
                # 尝试从 tag 解析国家 emoji / 名称
                parts = tag.split()
                if len(parts) >= 2:
                    cname = parts[1]
                    by_country[cname] = by_country.get(cname, 0) + 1
        except Exception as e:
            print(f"[!] 读取统计数据异常: {e}")

    top_countries = sorted(by_country.items(), key=lambda x: -x[1])[:8]
    return {
        "total_nodes": total_nodes,
        "residential_nodes": res_nodes,
        "by_proto": by_proto,
        "top_countries": dict(top_countries)
    }


@router.get("/api/config")
async def get_config():
    return config_mgr.get_config()


@router.post("/api/config")
async def update_config(req: ConfigUpdateRequest):
    updates = {}
    if req.naming_rule is not None:
        updates["naming_rule"] = req.naming_rule
    if req.scheduler is not None:
        updates["scheduler"] = req.scheduler
    if req.cf_clean_ip is not None:
        updates["cf_clean_ip"] = req.cf_clean_ip
    if req.network is not None:
        updates["network"] = req.network
    if req.github_sync is not None:
        updates["github_sync"] = req.github_sync

    config_mgr.save_config(updates)
    if req.scheduler is not None:
        scheduler.reschedule()
    return {"status": "ok", "config": config_mgr.get_config()}


@router.get("/api/nodes")
async def get_nodes(filter: str = "all", country: Optional[str] = None, limit: int = 20, alive_only: bool = True):
    """返回节点列表 (支持客户端分发网关按国家获取住宅节点: ?country=US；或传统订阅节点: filter='all'/'residential')"""
    if country is not None:
        try:
            from residential.routes import pool as res_pool
            res = res_pool.get_nodes(country=country, alive_only=alive_only, sort_by="ping", limit=limit, offset=0)
            return {
                "code": 0,
                "country": country.upper(),
                "total": res["total"],
                "nodes": res["nodes"]
            }
        except Exception as e:
            pass

    out_dir = config_mgr.get_output_dir()
    sb_file = out_dir / "singbox.json"
    if not sb_file.exists():
        alt = (Path(out_dir.parent.parent / "output") / "singbox.json").resolve()
        if alt.exists():
            sb_file = alt

    # 尝试从 v2ray.txt / residential.txt 读取原始 URI 方便复制
    uri_filename = "residential.txt" if filter == "residential" else "v2ray.txt"
    uri_file = out_dir / uri_filename
    if not uri_file.exists():
        alt_uri = (Path(out_dir.parent.parent / "output") / uri_filename).resolve()
        if alt_uri.exists():
            uri_file = alt_uri

    uris = []
    if uri_file.exists():
        try:
            with open(uri_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
            import base64
            try:
                decoded = base64.b64decode(content + "==").decode("utf-8", errors="ignore")
                uris = [line.strip() for line in decoded.splitlines() if line.strip()]
            except Exception:
                uris = [line.strip() for line in content.splitlines() if line.strip()]
        except Exception:
            pass

    nodes = []
    if sb_file.exists():
        try:
            with open(sb_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            outbounds = data.get("outbounds", [])
            for ob in outbounds:
                proto = ob.get("type", "other")
                tag = ob.get("tag", "")
                if proto in ("direct", "block", "dns"):
                    continue
                is_res = "家宽" in tag or "移动" in tag
                if filter == "residential" and not is_res:
                    continue

                server = ob.get("server", "")
                port = ob.get("server_port", 0)

                # 从 tag 提取延迟和速度，如 "... - 93ms-45Mbps"
                lat_str = ""
                spd_str = ""
                if " - " in tag:
                    perf_part = tag.split(" - ")[-1]
                    parts = perf_part.split("-")
                    if len(parts) >= 2:
                        lat_str = parts[0]
                        spd_str = parts[1]

                nodes.append({
                    "tag": tag,
                    "proto": proto.upper(),
                    "server": server,
                    "port": port,
                    "is_residential": is_res,
                    "latency": lat_str,
                    "speed": spd_str,
                    "raw_uri": ""
                })
        except Exception as e:
            print(f"[!] 读取节点列表异常: {e}")

    # 映射 URI
    if uris:
        for i, node in enumerate(nodes):
            if i < len(uris):
                node["raw_uri"] = uris[i]

    return {
        "status": "ok",
        "total": len(nodes),
        "filter": filter,
        "nodes": nodes
    }


@router.get("/api/sources")
async def get_sources():
    # 成功次数降序排列，失败次数升序排列
    return config_mgr.get_sources_sorted()


@router.post("/api/sources")
async def add_source(req: AddSourceRequest):
    if not req.url or not req.url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="订阅源必须是合法的 HTTP/HTTPS 链接")
    new_src = config_mgr.add_source(req.name, req.url)
    return {"status": "ok", "source": new_src}


@router.post("/api/sources/batch")
async def batch_add_sources(req: BatchAddSourceRequest):
    if not req.urls:
        raise HTTPException(status_code=400, detail="请提供至少一个订阅源 URL")
    res = config_mgr.add_sources_batch(req.urls, req.prefix)
    return {
        "status": "ok",
        "added_count": res["added_count"],
        "skipped_count": res["skipped_count"],
        "sources": config_mgr.get_sources_sorted()
    }


@router.put("/api/sources/{source_id}")
async def update_source(source_id: str, req: UpdateSourceRequest):
    updates = {k: v for k, v in req.dict().items() if v is not None}
    ok = config_mgr.update_source(source_id, updates)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到指定的订阅源")
    return {"status": "ok"}


@router.delete("/api/sources/{source_id}")
async def delete_source(source_id: str):
    ok = config_mgr.delete_source(source_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到指定的订阅源")
    return {"status": "ok"}


@router.post("/api/sources/batch-delete")
async def batch_delete_sources(req: BatchDeleteSourcesRequest):
    if not req.ids:
        raise HTTPException(status_code=400, detail="请至少选择一个订阅源")
    deleted_count = config_mgr.delete_sources_batch(req.ids)
    return {
        "status": "ok",
        "deleted_count": deleted_count,
        "sources": config_mgr.get_sources_sorted()
    }


@router.post("/api/sources/{source_id}/toggle")
async def toggle_source(source_id: str):
    sources = config_mgr.get_config().get("sources", [])
    for s in sources:
        if s["id"] == source_id:
            new_state = not s.get("enabled", True)
            config_mgr.update_source(source_id, {"enabled": new_state})
            return {"status": "ok", "enabled": new_state}
    raise HTTPException(status_code=404, detail="未找到指定的订阅源")


@router.post("/api/sources/test")
async def test_source(req: TestSourceRequest):
    import requests
    import main_v2 as mv
    from web.engine_runner import check_and_normalize_proxy

    cfg = config_mgr.get_config()
    raw_front_proxy = cfg.get("network", {}).get("front_proxy", "").strip()

    res_text = None
    via = "直连"
    err_msg = ""

    # 1. 尝试直连
    try:
        r = requests.get(req.url, timeout=15)
        if r.status_code == 200:
            res_text = r.text
        else:
            err_msg = f"直连 HTTP {r.status_code}"
    except Exception as e:
        err_msg = f"直连异常: {str(e)[:60]}"

    # 2. 直连失败，若配置了代理则进行探测并使用代理重试
    if res_text is None and raw_front_proxy:
        proxy_ok, real_proxy, p_msg = check_and_normalize_proxy(raw_front_proxy)
        if proxy_ok:
            if real_proxy.startswith("socks5://"):
                real_proxy = "socks5h://" + real_proxy[len("socks5://"):]
            elif real_proxy.startswith("socks4://"):
                real_proxy = "socks4a://" + real_proxy[len("socks4://"):]
            try:
                proxies = {"http": real_proxy, "https": real_proxy}
                r = requests.get(req.url, proxies=proxies, timeout=20)
                if r.status_code == 200:
                    res_text = r.text
                    via = "前置代理"
                else:
                    err_msg = f"{err_msg} & 代理 HTTP {r.status_code}"
            except Exception as e:
                err_msg = f"{err_msg} & 代理异常: {str(e)[:60]}"
        else:
            err_msg = f"{err_msg} & 代理不可达({p_msg})"

    # 3. 若均失败且为 GitHub 链接，尝试国内加速镜像
    if res_text is None and ("github.com" in req.url or "raw.githubusercontent.com" in req.url):
        for m_prefix in ("https://ghfast.top/", "https://ghproxy.net/"):
            try:
                m_url = f"{m_prefix}{req.url}"
                r = requests.get(m_url, timeout=15)
                if r.status_code == 200:
                    res_text = r.text
                    via = "国内加速镜像"
                    err_msg = ""
                    break
            except Exception:
                pass

    if res_text is None:
        config_mgr.record_source_fetch_result(req.url, False, 0, err_msg)
        return {"status": "error", "message": err_msg}

    nodes = mv.extract_nodes_from_text(res_text)

    if nodes:
        msg = f"[{via}] 成功提取到 {len(nodes)} 个代理节点"
        config_mgr.record_source_fetch_result(req.url, True, len(nodes), msg)
        return {
            "status": "ok",
            "type": "nodes",
            "node_count": len(nodes),
            "message": msg,
            "sample": list(nodes)[:3]
        }
    else:
        msg = f"[{via}] 成功响应，但未识别到有效的代理节点 (vless/vmess/ss/trojan/hy2 等)"
        config_mgr.record_source_fetch_result(req.url, False, 0, msg)
        return {"status": "error", "message": msg}


@router.post("/api/run")
async def trigger_run():
    ok, msg = engine_runner.run_pipeline_async()
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"status": "ok", "message": msg}


@router.get("/api/logs")
async def get_logs(count: int = 200):
    return {"logs": log_buffer.get_recent(count)}


@router.get("/api/logs/stream")
async def stream_logs():
    async def log_generator():
        q = log_buffer.subscribe()
        try:
            # 先发已有历史
            for line in log_buffer.get_recent(50):
                yield f"data: {line}\n\n"
            while True:
                try:
                    # 轮询队列
                    line = q.get_nowait()
                    yield f"data: {line}\n\n"
                except Exception:
                    await asyncio.sleep(0.5)
                    # 保活心跳
                    yield ": heartbeat\n\n"
        finally:
            log_buffer.unsubscribe(q)

    return StreamingResponse(log_generator(), media_type="text/event-stream")


@router.get("/api/cf-clean-ips")
async def get_cf_clean_ips():
    ips = cf_optimizer.get_optimal_clean_ips(force_refresh=False)
    return {"clean_ips": ips}


@router.get("/api/github-sync")
async def get_github_sync():
    import web.github_sync as gh
    cfg = config_mgr.get_config().get("github_sync", {})
    repo = cfg.get("repo", "")
    branch = cfg.get("branch", "main")
    target_dir = cfg.get("target_dir", "output")
    cdn_links = gh.generate_cdn_links(repo, branch, target_dir)
    out_dir = config_mgr.get_output_dir()
    node_counts = gh.count_output_nodes(out_dir)
    history = gh.load_sync_history(limit=50)
    return {
        "config": cfg,
        "cdn_links": cdn_links,
        "node_counts": node_counts,
        "history": history
    }


@router.get("/api/github-sync/history")
async def get_github_sync_history(limit: int = 50):
    import web.github_sync as gh
    history = gh.load_sync_history(limit=limit)
    return {
        "status": "ok",
        "history": history,
        "total": len(history)
    }


@router.delete("/api/github-sync/history")
async def delete_github_sync_history():
    import web.github_sync as gh
    success = gh.clear_sync_history()
    return {
        "status": "ok" if success else "error",
        "message": "更新历史记录已清空" if success else "清空历史记录失败"
    }


@router.post("/api/github-sync")
async def update_github_sync(req: GitHubConfigRequest):
    import web.github_sync as gh
    gh_cfg = config_mgr.get_config().get("github_sync", {})
    if req.token is not None:
        gh_cfg["token"] = req.token.strip()
    if req.repo is not None:
        gh_cfg["repo"] = req.repo.strip()
    if req.branch is not None:
        gh_cfg["branch"] = req.branch.strip()
    if req.target_dir is not None:
        gh_cfg["target_dir"] = req.target_dir.strip()
    if req.enabled is not None:
        gh_cfg["enabled"] = req.enabled

    cdn_links = gh.generate_cdn_links(
        gh_cfg.get("repo", ""),
        gh_cfg.get("branch", "main"),
        gh_cfg.get("target_dir", "output")
    )
    gh_cfg["cdn_links"] = cdn_links
    config_mgr.save_config({"github_sync": gh_cfg})
    return {"status": "ok", "config": gh_cfg, "cdn_links": cdn_links}


@router.post("/api/github-sync/test")
async def test_github_sync(req: GitHubConfigRequest):
    import web.github_sync as gh
    token = req.token if req.token is not None else config_mgr.get_config().get("github_sync", {}).get("token", "")
    repo = req.repo if req.repo is not None else config_mgr.get_config().get("github_sync", {}).get("repo", "")
    res = gh.test_github_connection(token, repo)
    return res


@router.post("/api/github-sync/now")
async def sync_github_now():
    import web.github_sync as gh
    cfg = config_mgr.get_config().get("github_sync", {})
    token = cfg.get("token", "")
    repo = cfg.get("repo", "")
    branch = cfg.get("branch", "main")
    target_dir = cfg.get("target_dir", "output")
    if not token or not repo:
        raise HTTPException(status_code=400, detail="请先在设置中配置 GitHub Token 与仓库名称")

    out_dir = config_mgr.get_output_dir()
    res = gh.sync_files_to_github(
        token=token,
        repo=repo,
        branch=branch,
        target_dir=target_dir,
        local_dir=out_dir,
        log_cb=log_buffer.write,
        trigger="manual"
    )
    cdn_links = gh.generate_cdn_links(repo, branch, target_dir)
    config_mgr.save_config({
        "github_sync": {
            "last_sync_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "last_sync_status": res.get("message", "已同步"),
            "cdn_links": cdn_links
        }
    })
    return res


# ═════════════════════════════════════════════════════════════════════
# 客户端直链订阅分发服务
# ═════════════════════════════════════════════════════════════════════

@router.get("/sub/{file_path:path}")
async def serve_subscription(file_path: str):
    out_dir = config_mgr.get_output_dir()
    target = (out_dir / file_path).resolve()

    # 安全路径检查
    if not str(target).startswith(str(out_dir.resolve())):
        raise HTTPException(status_code=403, detail="非法访问路径")

    if not target.exists() or not target.is_file():
        # 如果 output 目录下没有，去根目录 output 找一找兜底
        alt = (Path(out_dir.parent.parent / "output") / file_path).resolve()
        if alt.exists() and alt.is_file():
            target = alt
        else:
            raise HTTPException(status_code=404, detail=f"订阅文件未生成或不存在: {file_path}")

    media_type = "text/plain; charset=utf-8"
    if target.suffix == ".yaml" or target.suffix == ".yml":
        media_type = "application/x-yaml; charset=utf-8"
    elif target.suffix == ".json":
        media_type = "application/json; charset=utf-8"

    return FileResponse(
        path=str(target),
        media_type=media_type,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Content-Disposition": f'inline; filename="{target.name}"'
        }
    )


# ═════════════════════════════════════════════════════════════════════
# 统一定时任务管理 API
# ═════════════════════════════════════════════════════════════════════

class TaskToggleRequest(BaseModel):
    enabled: bool

class TaskUpdateRequest(BaseModel):
    rule_value: Any


@router.get("/api/tasks")
async def get_all_scheduled_tasks():
    """获取全系统统一管理的全部定时任务列表"""
    try:
        tasks = scheduler.get_all_tasks()
        return {"status": "ok", "total": len(tasks), "tasks": tasks}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取定时任务列表失败: {e}")


@router.post("/api/tasks/{task_id}/toggle")
async def toggle_scheduled_task(task_id: str, req: TaskToggleRequest):
    """启用或停用指定的定时任务"""
    success = scheduler.toggle_task(task_id, req.enabled)
    if not success:
        raise HTTPException(status_code=400, detail=f"无法更新任务状态或未知任务 ID: {task_id}")
    return {"status": "ok", "task_id": task_id, "enabled": req.enabled}


@router.post("/api/tasks/{task_id}/update")
async def update_scheduled_task_rule(task_id: str, req: TaskUpdateRequest):
    """更新指定定时任务的调度规则"""
    success = scheduler.update_task_rule(task_id, req.rule_value)
    if not success:
        raise HTTPException(status_code=400, detail=f"无效的调度规则表达式或任务 ID: {task_id}")
    return {"status": "ok", "task_id": task_id, "rule_value": req.rule_value}


@router.post("/api/tasks/{task_id}/run")
async def trigger_scheduled_task_now(task_id: str):
    """立即手动触发执行一次指定的定时任务"""
    res = scheduler.trigger_task(task_id)
    if res.get("status") != "ok":
        raise HTTPException(status_code=400, detail=res.get("message", "任务执行失败"))
    return res

