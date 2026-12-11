"""巡水路径视图与巡水开闸链路 HTTP 接口。

所有业务规则都在 ``app.patrol.service`` 中；路由只做参数接收与错误映射。
业务校验失败沿用工作台契约：HTTP 200 + ``{ok: false, message, ...}``；
实体不存在返回 404。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from app.patrol.service import PatrolNotFound, PatrolRuleRejected, patrol_service

router = APIRouter(prefix="/api/patrol", tags=["巡水路径"])


def _rule_error(exc: PatrolRuleRejected) -> JSONResponse:
    return JSONResponse(
        status_code=200,
        content={"ok": False, "code": exc.code, "message": exc.message, **(exc.extra or {})},
    )


@router.get("")
def patrol_overview(canal_id: str | None = None) -> dict[str, Any]:
    """巡水路径视图：已核路段、受阻点、可办理渠口及完整链路数据。"""
    return patrol_service.view(canal_id=canal_id)


@router.get("/view")
def patrol_view(canal_id: str | None = None) -> dict[str, Any]:
    """显式的巡水路径视图接口。"""
    return patrol_service.view(canal_id=canal_id)


@router.get("/dashboard")
def patrol_dashboard() -> dict[str, Any]:
    """田管进度口径的巡水待办看板（未完成巡点 + 欠复勘账）。"""
    return patrol_service.dashboard()


@router.get("/canals")
def list_canals() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.canals()}


@router.get("/gates")
def list_gates(canal_id: str | None = None) -> dict[str, Any]:
    canals = {c["id"]: c for c in patrol_service.canals()}
    items = []
    for gate in patrol_service.gates():
        if canal_id and gate["canal_id"] != canal_id:
            continue
        items.append({
            **gate,
            "canal_name": canals.get(gate["canal_id"], {}).get("name", gate["canal_id"]),
            "qualification": patrol_service.evaluate_gate(gate),
        })
    return {"ok": True, "items": items}


@router.get("/gates/{gate_id}/qualification")
def gate_qualification(gate_id: str, canal: str | None = None) -> dict[str, Any]:
    return {"ok": True, "qualification": patrol_service.qualification(gate_id, canal=canal)}


@router.get("/segments")
def list_segments() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.segments()}


@router.get("/blockages")
def list_blockages() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.blockages()}


@router.get("/valves")
def list_valves() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.valves()}


@router.get("/dispatches")
def list_dispatches() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.dispatches()}


@router.get("/dispatches/{dispatch_ref}")
def get_dispatch(dispatch_ref: str) -> dict[str, Any]:
    """重新打开原派单：返回派单、资格、关联水单的原实际时刻与实放量。"""
    return patrol_service.dispatch_detail(dispatch_ref)


@router.get("/reports")
def list_reports() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.reports()}


@router.post("/reports")
def create_report(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """巡查补报 / 观察重报：只追加，不改写已发生放水。"""
    try:
        return patrol_service.create_report(payload)
    except PatrolRuleRejected as exc:
        return _rule_error(exc)


@router.get("/inspections")
def list_inspections() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.inspections()}


@router.post("/inspections")
def create_inspection(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """现场独立核验：安全通行 + 阀门隔离。"""
    try:
        return patrol_service.create_inspection(payload, kind="inspection")
    except PatrolRuleRejected as exc:
        return _rule_error(exc)


@router.post("/rechecks")
def create_recheck(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """T2 复勘登记：路段复勘通过并核实两段隔离。"""
    try:
        return patrol_service.create_inspection(payload, kind="recheck")
    except PatrolRuleRejected as exc:
        return _rule_error(exc)


@router.get("/applications")
def list_applications() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.applications()}


@router.post("/gate-applications")
def create_application(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """保留开闸申请：等待复勘 / 统一安排，不产生水单、不记放水。"""
    try:
        return patrol_service.create_application(payload)
    except PatrolRuleRejected as exc:
        return _rule_error(exc)


@router.get("/orders")
def list_orders() -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.orders()}


@router.get("/orders/by-dispatch/{dispatch_ref}")
def order_by_dispatch(dispatch_ref: str) -> dict[str, Any]:
    """按原派单反查唯一实办水单（应答中断恢复入口）。"""
    return patrol_service.order_by_dispatch(dispatch_ref)


@router.get("/orders/{order_id}")
def get_order(order_id: str) -> dict[str, Any]:
    return patrol_service.order_detail(order_id)


@router.post("/gate-openings")
def open_gate(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """从灌溉安排凭渠口巡水原派单提交开闸（幂等，结果回写田管进度）。"""
    try:
        return patrol_service.open_gate(payload)
    except PatrolRuleRejected as exc:
        return _rule_error(exc)


@router.get("/events")
def list_events(limit: int = 200) -> dict[str, Any]:
    return {"ok": True, "items": patrol_service.events(limit)}
