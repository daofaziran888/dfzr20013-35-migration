"""业务路由汇总：迁移核对专用路由先注册，通用资源路由兜底。

路由匹配按注册顺序进行；迁移路由里有 ``/api/migration/...``、
``/api/reconciliation/...`` 等两段路径，若先注册通用资源路由，
``/api/{module}/{entry_id}``（entry_id 为 int）会抢先匹配并返回 422，
因此专用路由必须放在 ``resource`` 之前。
"""
from __future__ import annotations

from app.routers import migration, resource

ROUTERS = [migration, resource]
