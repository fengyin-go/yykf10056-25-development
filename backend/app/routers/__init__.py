"""业务路由汇总。

注册顺序即匹配顺序：巡水专用路由与跨模块业务路由都带固定前缀/多段路径，
必须放在通用资源路由 ``/api/{module}/{entry_id}`` 之前，否则
``/api/business/xxx`` 这类单段业务路径会被通用路由按整数 id 抢先匹配成 422。
"""
from __future__ import annotations

from app.routers import business, patrol, resource

ROUTERS = [patrol, business, resource]
