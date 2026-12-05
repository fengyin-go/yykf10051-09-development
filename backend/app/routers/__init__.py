"""业务路由汇总：覆盖核验的固定路径先注册，其余模块共用一套资源路由。"""
from __future__ import annotations

from app.routers import coverage, resource

ROUTERS = [coverage, resource]
