"""业务路由汇总：专用委派流程路由优先于通用资源动态路由注册。"""
from app.routers import delegation, resource

ROUTERS = [delegation, resource]
