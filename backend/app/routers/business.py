"""跨模块业务链路 API：串联多个农事领域服务。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query

from app.patrol.service import PatrolNotFound, PatrolRuleRejected, patrol_service
from app.services import SERVICES

router = APIRouter(prefix="/api/business", tags=["跨模块业务"])


def _patrol_rule_error(exc: PatrolRuleRejected) -> dict[str, Any]:
    return {"ok": False, "code": exc.code, "message": exc.message, **(exc.extra or {})}


@router.get("/field-soil/{field_id}")
def field_to_soil(field_id: int):
    """地块登记 → 土壤检测匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_soil_data(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/field-water/{field_id}")
def field_water_sources(field_id: int):
    """地块 → 灌溉水源匹配"""
    svc = SERVICES.get("field")
    if not svc:
        raise HTTPException(500, "field 服务未就绪")
    result = svc.match_water_sources(field_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/seed-seaplan/{seed_id}")
def seed_to_seasonplan(seed_id: int):
    """种子选型 → 种植计划关联"""
    svc = SERVICES.get("seed")
    if not svc:
        raise HTTPException(500, "seed 服务未就绪")
    result = svc.relate_seasonplan(seed_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "关联失败"))
    return result


@router.get("/fertilize-quality/{fertilize_id}")
def fertilize_to_quality(fertilize_id: int):
    """施肥执行 → 质检建议"""
    svc = SERVICES.get("fertilize")
    if not svc:
        raise HTTPException(500, "fertilize 服务未就绪")
    result = svc.suggest_quality_check(fertilize_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/pesticide-quality/{pesticide_id}")
def pesticide_to_quality(pesticide_id: int):
    """农药喷洒 → 药残检测建议"""
    svc = SERVICES.get("pesticide")
    if not svc:
        raise HTTPException(500, "pesticide 服务未就绪")
    result = svc.suggest_residue_check(pesticide_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/harvest-storage/{harvest_id}")
def harvest_to_storage(harvest_id: int):
    """收割完成 → 仓储入库建议"""
    svc = SERVICES.get("harvest")
    if not svc:
        raise HTTPException(500, "harvest 服务未就绪")
    result = svc.to_storage_entry(harvest_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/drying-quality/{batch_id}")
def drying_to_quality(batch_id: int):
    """烘干完成 → 水分质检建议"""
    svc = SERVICES.get("drying")
    if not svc:
        raise HTTPException(500, "drying 服务未就绪")
    result = svc.suggest_moisture_check(batch_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "生成失败"))
    return result


@router.get("/task-machine/{task_id}")
def task_to_machine(task_id: int):
    """任务调度 → 农机调配"""
    svc = SERVICES.get("task")
    if not svc:
        raise HTTPException(500, "task 服务未就绪")
    result = svc.match_machine(task_id)
    if not result.get("ok"):
        raise HTTPException(404, result.get("error", "匹配失败"))
    return result


@router.get("/change-hold-plan")
def change_hold_plan():
    """变更签收 → 种植计划 action_hold 阻塞检查"""
    svc = SERVICES.get("change")
    if not svc:
        raise HTTPException(500, "change 服务未就绪")
    return svc.check_hold_plan()


@router.get("/progress-dashboard")
def progress_dashboard():
    """进度看板 → 汇总所有模块状态"""
    svc = SERVICES.get("progress")
    if not svc:
        raise HTTPException(500, "progress 服务未就绪")
    return svc.aggregate_all_modules()


@router.get("/handover-freeze")
def handover_freeze():
    """农事交接 → 冻结未完成项"""
    svc = SERVICES.get("handover")
    if not svc:
        raise HTTPException(500, "handover 服务未就绪")
    return svc.freeze_incomplete()


# ---------------------------------------------------------------------------
# 巡水路径链路（与 /api/patrol/* 同一领域服务，提供跨模块风格别名）
# ---------------------------------------------------------------------------
@router.get("/patrol-route")
def patrol_route(canal_id: str | None = Query(default=None)):
    """巡水路径视图：已核路段、受阻点、可办理渠口。"""
    return patrol_service.view(canal_id=canal_id)


@router.get("/patrol-dashboard")
def patrol_dashboard():
    """田管进度 → 巡水待办看板（未完成巡点、欠复勘账、水单实际值）。"""
    return patrol_service.dashboard()


@router.get("/patrol-dispatches/{dispatch_ref}")
def patrol_dispatch_detail(dispatch_ref: str):
    """重新打开原派单：查原实际时刻与实放量。"""
    try:
        return patrol_service.dispatch_detail(dispatch_ref)
    except PatrolNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/patrol-orders/by-dispatch/{dispatch_ref}")
def patrol_order_by_dispatch(dispatch_ref: str):
    """按原派单反查实办水单。"""
    try:
        return patrol_service.order_by_dispatch(dispatch_ref)
    except PatrolNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/patrol-reports")
def patrol_create_report(payload: dict[str, Any] = Body(...)):
    """巡查补报 / 旧班观察重报（只追加，不改写放水）。"""
    try:
        return patrol_service.create_report(payload)
    except PatrolRuleRejected as exc:
        return _patrol_rule_error(exc)


@router.post("/patrol-inspections")
def patrol_create_inspection(payload: dict[str, Any] = Body(...)):
    """独立核验：安全通行 + 阀门隔离。"""
    try:
        return patrol_service.create_inspection(payload, kind="inspection")
    except PatrolRuleRejected as exc:
        return _patrol_rule_error(exc)


@router.post("/patrol-rechecks")
def patrol_create_recheck(payload: dict[str, Any] = Body(...)):
    """T2 复勘登记。"""
    try:
        return patrol_service.create_inspection(payload, kind="recheck")
    except PatrolRuleRejected as exc:
        return _patrol_rule_error(exc)


@router.post("/patrol-gate-applications")
def patrol_create_application(payload: dict[str, Any] = Body(...)):
    """保留开闸申请（等待复勘统一安排）。"""
    try:
        return patrol_service.create_application(payload)
    except PatrolRuleRejected as exc:
        return _patrol_rule_error(exc)


@router.post("/gate-openings")
def patrol_open_gate(payload: dict[str, Any] = Body(...)):
    """灌溉安排凭渠口巡水原派单提交开闸（幂等，回写田管进度）。"""
    try:
        return patrol_service.open_gate(payload)
    except PatrolRuleRejected as exc:
        return _patrol_rule_error(exc)