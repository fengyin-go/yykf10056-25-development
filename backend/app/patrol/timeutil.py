"""时间与宽松布尔/数值解析工具。"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any

CST = timezone(timedelta(hours=8))


def now_cst_iso() -> str:
    """服务器当前时刻（东八区，秒级 ISO），作为水单的原实际时刻。"""
    return datetime.now(CST).isoformat(timespec="seconds")


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "ok", "是", "已核", "安全", "通行", "合格", "真"}:
        return True
    if text in {"0", "false", "no", "n", "否", "未核", "不安全", "不合格", "假", ""}:
        return False
    return default


def as_float(value: Any, default: float | None = None) -> float | None:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace("方", "").replace("立方米", "").strip())
    except (TypeError, ValueError):
        return default


def pick(payload: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按候选键名取第一个非空值（同时兼容英文契约与中文口径）。"""
    for key in keys:
        if key in payload and payload[key] is not None and str(payload[key]).strip() != "":
            return payload[key]
    return default
