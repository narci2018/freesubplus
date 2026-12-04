# -*- coding: utf-8 -*-
"""打包后还原运行时状态: cache 目录 + 中转订阅缓存 + 最新节点缓存 (刷新 fetched_at)"""
import io, sys, json, time, shutil
from pathlib import Path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DIST = Path(r"C:\Tools2\freesub\vpngateclient\dist\AuraApp")
CACHE = DIST / "cache"
BACKUP = Path(r"C:\Tools2\freesub\vpngateclient\_dist_backup\AuraApp\cache")

# 1. 重建 cache 目录
CACHE.mkdir(parents=True, exist_ok=True)

# 2. 中转订阅缓存原样还原 (RelayManager 首启免拉取)
relay_src = BACKUP / "relay_subscription.json"
if relay_src.exists():
    shutil.copy2(relay_src, CACHE / "relay_subscription.json")
    print(f"[OK] relay_subscription.json 还原 ({relay_src.stat().st_size} bytes)")

# 2.5 探测快照还原 (过 TTL 的条目加载时自动失效, 但保留判活历史证据)
snap_src = BACKUP / "probe_snapshot.json"
if snap_src.exists():
    shutil.copy2(snap_src, CACHE / "probe_snapshot.json")
    n = len(json.loads(snap_src.read_text(encoding="utf-8")))
    print(f"[OK] probe_snapshot.json 还原 ({n} 条判活记录, TTL 过期自动失效)")

# 3. 节点缓存: 选节点数最多的源并刷新 fetched_at。
# 根 cache 会被运行中的 app 清空成 0 节点 —— 不能再无条件优先它, 否则打包后
# dist 的真机节点缓存被冲成 0, 用户打开 app 订阅列表直接空 (实测踩坑)。
candidates = [
    Path(r"C:\Tools2\freesub\vpngateclient\cache\residential_nodes.json"),
    BACKUP / "residential_nodes.json",
]
best, best_n = None, -1
for p in candidates:
    if not p.exists():
        continue
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        n = len((d.get("data") or {}).get("nodes") or [])
    except Exception:
        continue
    if n > best_n:
        best, best_n = p, n
if best is not None and best_n > 0:
    data = json.loads(best.read_text(encoding="utf-8"))
    data["fetched_at"] = int(time.time())
    out = CACHE / "residential_nodes.json"
    out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] residential_nodes.json 还原: {best_n} 节点 (源 {best}), "
          "fetched_at 已刷新为当前时间")
else:
    print("[WARN] 未找到含节点的 residential_nodes.json 源文件")

# 4. config.json 检查 (新打包产物自带出厂默认, 检查 proxy_mode 等关键项是否需要还原)
cfg_new = DIST / "config.json"
if cfg_new.exists():
    cfg = json.loads(cfg_new.read_text(encoding="utf-8"))
    print(f"[INFO] 新 config.json: proxy_mode={cfg.get('proxy_mode')}, "
          f"upstream_sub_url={'有' if cfg.get('upstream_sub_url') else '无'}")

print("\n还原完成。启动 AuraApp 验证。")
