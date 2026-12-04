"""
Residential IP Pool Middleware - API Gateway Routes
对外提供标准 RESTful API，包括客户端分发网关与前端管理交互接口
"""

import asyncio
from fastapi import APIRouter, Query, HTTPException, Response
from fastapi.responses import PlainTextResponse
from typing import Optional, Dict, Any
from .pool_manager import ResidentialPoolManager

router = APIRouter(tags=["Residential IP Pool"])
pool = ResidentialPoolManager.get_instance()


# ---------------- 客户端标准分发网关 (Client Distribution Gateway) ----------------

@router.get("/api/countries")
async def client_get_countries():
    """客户端进入国家选择页面时调用，返回所有在线国家及存活数量"""
    return {
        "code": 0,
        "message": "success",
        "data": pool.get_countries()
    }


@router.get("/api/nodes")
async def client_get_nodes(
    country: Optional[str] = Query(None, description="国家代码，如 US / JP / ALL"),
    limit: int = Query(20, ge=1, le=500, description="返回节点数限制"),
    alive_only: bool = Query(True, description="仅返回存活节点")
):
    """客户端点击具体国家时，按需获取该国的低延迟优质节点"""
    res = pool.get_nodes(
        country=country,
        alive_only=alive_only,
        sort_by="ping",
        limit=limit,
        offset=0
    )
    return {
        "code": 0,
        "country": country.upper() if country else "ALL",
        "total": res["total"],
        "nodes": res["nodes"]
    }


# ---------------- 控制台专属 API (Residential Admin API) ----------------

@router.get("/api/residential/stats")
async def get_residential_stats():
    """获取住宅节点池概览统计与探活状态"""
    return {
        "code": 0,
        "data": pool.get_stats()
    }


@router.get("/api/residential/countries")
async def get_residential_countries():
    """获取所有国家分桶统计"""
    return {
        "code": 0,
        "data": pool.get_countries()
    }


@router.get("/api/residential/nodes")
async def get_residential_nodes(
    country: Optional[str] = Query(None),
    alive_only: bool = Query(False),
    search: Optional[str] = Query(None),
    sort_by: str = Query("ping"),
    limit: int = Query(30, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    include_config: bool = Query(False),
    status: str = Query("active")
):
    """控制台分页查询节点列表 (默认仅返回活跃热节点轻量元数据，极速响应)"""
    data = pool.get_nodes(
        country=country,
        alive_only=alive_only,
        search=search,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        include_config=include_config,
        status=status
    )
    return {
        "code": 0,
        "data": data
    }


@router.get("/api/residential/node/{node_id:path}/ovpn")
async def get_node_ovpn_config(node_id: str, use_ddns: bool = False):
    """获取特定节点的 OpenVPN 明文配置文件"""
    config_text = pool.get_ovpn_plaintext(node_id, use_ddns=use_ddns)
    if not config_text:
        raise HTTPException(status_code=404, detail="未找到该节点的 OpenVPN 配置")
    node = pool.nodes.get(node_id)
    return {
        "code": 0,
        "node_id": node_id,
        "hostname": node.hostname if node else "",
        "ddns_domain": node.ddns_domain if node else "",
        "use_ddns": use_ddns,
        "config": config_text
    }


@router.get("/api/residential/node/{node_id:path}/download")
async def download_node_ovpn(node_id: str, use_ddns: bool = False):
    """直接以 .ovpn 文件格式下载配置文件"""
    config_text = pool.get_ovpn_plaintext(node_id, use_ddns=use_ddns)
    if not config_text:
        raise HTTPException(status_code=404, detail="未找到该节点的 OpenVPN 配置")
    node = pool.nodes.get(node_id)
    suffix = "_ddns" if (use_ddns and node and node.ddns_domain) else ""
    filename = f"vpngate_{node_id.replace(':', '_')}{suffix}.ovpn"
    return Response(
        content=config_text,
        media_type="application/x-openvpn-profile",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/api/residential/nodes.json")
@router.get("/api/residential/export")
async def get_residential_nodes_json():
    """获取全量活跃住宅节点的自包含 JSON 文件 (包含各节点完整 ovpn_config)"""
    return pool.export_residential_json()


@router.post("/api/residential/collect")
async def trigger_collect():
    """手动触发从数据源抓取节点增量切片"""
    if pool._global_probe_lock.locked() or pool.stats.is_collecting or pool.stats.is_probing or pool.stats.is_probing_archived:
        return {"code": 1, "message": "已有网络测活或拉取任务正在运行中，已自动避让以防止网络拥塞"}
    count = await pool.collect_and_sync()
    return {"code": 0, "message": f"成功同步拉取 {count} 个候选节点", "count": count}


@router.post("/api/residential/probe")
async def trigger_probe():
    """手动触发批量异步高并发探活"""
    if pool._global_probe_lock.locked() or pool.stats.is_probing or pool.stats.is_probing_archived or pool.stats.is_collecting:
        return {"code": 1, "message": "已有网络测活或拉取任务正在工作中，已自动避让以防误测"}
    asyncio.create_task(pool.probe_all())
    return {"code": 0, "message": "全量批量探活任务已在后台启动 (防干扰平滑起振中)"}


@router.post("/api/residential/probe_single")
async def trigger_single_probe(payload: Dict[str, str]):
    """手动探活单个节点"""
    node_id = payload.get("node_id")
    if not node_id:
        raise HTTPException(status_code=400, detail="缺少 node_id")
    res = await pool.probe_single(node_id)
    if not res:
        raise HTTPException(status_code=404, detail="未找到该节点")
    return {"code": 0, "data": res}


@router.post("/api/residential/purge")
async def trigger_purge(max_fails: Optional[int] = Query(None)):
    """软淘汰连续超限的死节点转入冷休眠归档池"""
    purged = pool.purge_dead_nodes(max_fails)
    return {"code": 0, "message": f"已成功将 {purged} 个失效节点转入冷休眠归档池", "purged": purged}


@router.post("/api/residential/probe_archived")
async def trigger_probe_archived():
    """手动触发对冷归档休眠池执行复活探活"""
    if pool._global_probe_lock.locked() or pool.stats.is_probing_archived or pool.stats.is_probing or pool.stats.is_collecting:
        return {"code": 1, "message": "已有网络测活或拉取任务正在后台执行中，已自动避让"}
    asyncio.create_task(pool.probe_archived_nodes())
    return {"code": 0, "message": "归档池低负载复活探活任务已在后台启动 (温和错峰探测中)"}


@router.get("/api/residential/config")
async def get_residential_config():
    """获取当前住宅池系统设置"""
    return {
        "code": 0,
        "data": pool.config.model_dump()
    }


@router.post("/api/residential/config")
async def update_residential_config(payload: Dict[str, Any]):
    """更新住宅池设置"""
    cfg = pool.update_config(payload)
    return {
        "code": 0,
        "message": "设置已保存",
        "data": cfg.model_dump()
    }


@router.get("/api/residential/history")
async def get_residential_pull_history(limit: int = Query(50, ge=1, le=200)):
    """获取节点拉取历史记录"""
    records = pool.storage.get_pull_history(limit=limit)
    return {
        "code": 0,
        "total": len(records),
        "data": records
    }


@router.post("/api/residential/history/clear")
async def clear_residential_pull_history():
    """清空拉取历史记录"""
    pool.storage.clear_pull_history()
    return {
        "code": 0,
        "message": "历史记录已清空"
    }
