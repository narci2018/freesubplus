import os
from pathlib import Path
from contextlib import asynccontextmanager

def raise_file_descriptor_limit(target: int = 65535):
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        new_soft = min(target, hard) if hard > 0 else target
        if new_soft > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
            return new_soft
        return soft
    except Exception:
        return None

raise_file_descriptor_limit()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from web.api_routes import router as api_router
from web.prober_routes import router as prober_router
from residential.routes import router as residential_router, pool as residential_pool
from web.scheduler import scheduler
from web.config_mgr import config_mgr

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动定时任务调度器
    scheduler.start()
    try:
        from web.prober_routes import sync_prober_scheduler, ensure_scanner_recovered, ensure_pool_tasks_recovered
        sync_prober_scheduler()
        ensure_scanner_recovered()
        ensure_pool_tasks_recovered()
    except Exception as e:
        print(f"[Main] 初始化 Prober 调度与扫描看门狗异常: {e}")
    try:
        residential_pool.start_scheduler()
    except Exception as e:
        print(f"[Main] 启动住宅IP节点池切片轮询调度器异常: {e}")
    yield
    # 关闭时清理
    scheduler.shutdown()


app = FastAPI(
    title="FreeSub Node Hub & Prober",
    description="高端自动化节点测活、优选IP注入与订阅分发中心",
    version="2.0.0",
    lifespan=lifespan
)

# 允许跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 挂载 API、Prober 与 住宅IP 路由
app.include_router(api_router)
app.include_router(prober_router)
app.include_router(residential_router)

# 挂载静态文件
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=FileResponse)
async def serve_index():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return {"message": "FreeSub WebUI is running. (static/index.html not found)"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 18168))
    uvicorn.run("web.main:app", host="0.0.0.0", port=port, reload=False)
