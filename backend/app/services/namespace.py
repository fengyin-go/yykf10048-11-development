"""命名空间领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class NamespaceService(BaseModuleService):
    MODULE = "namespace"
    ENTITY = "命名空间"
    OPERATION_TERM = "空间确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["空间编号", "空间名称", "隔离级别", "资源限制", "关联端点", "负责人", "额度管理权限", "附注"]
    REQUIRED_FIELDS = ["空间编号", "空间名称", "隔离级别", "资源限制"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"空间确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
