"""农田托管调度台 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.patrol.service import PatrolNotFound, PatrolRuleRejected
from app.patrol.store import store as patrol_store
from app.routers import ROUTERS
from app.store import store

app = FastAPI(title="农田托管调度台", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(PatrolNotFound)
async def patrol_not_found_handler(_request: Request, exc: PatrolNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"ok": False, "message": str(exc)})


@app.exception_handler(PatrolRuleRejected)
async def patrol_rule_handler(_request: Request, exc: PatrolRuleRejected) -> JSONResponse:
    # 业务规则失败沿用工作台统一信封：HTTP 200 + ok=false，便于脚本按体断言。
    return JSONResponse(
        status_code=200,
        content={"ok": False, "code": exc.code, "message": exc.message, **(exc.extra or {})},
    )


@app.on_event("startup")
def _sync_patrol_scenario_rows() -> None:
    """通用模块种子就绪后，把巡水场景的进度/灌溉行补齐（幂等，只增不改）。"""
    patrol_store.sync_legacy_rows()


@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 路由顺序在 app.routers.ROUTERS 中固定为：巡水专用 → 跨模块业务 → 通用资源，
# 避免 /api/business/... 单段路径被 /api/{module}/{entry_id} 抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
