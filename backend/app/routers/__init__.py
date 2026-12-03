"""业务路由汇总：固定路径的台账接口先注册，通用资源路由随后按模块分派。"""
from __future__ import annotations

from app.routers import deviation, resource

ROUTERS = [deviation, resource]
