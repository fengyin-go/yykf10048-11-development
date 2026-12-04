"""配额配置领域服务：普通登记走共享骨架，「配额确认」进入限额委派核对流程。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class QuotaService(BaseModuleService):
    MODULE = "quota"
    ENTITY = "配额"
    OPERATION_TERM = "配额确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "空间编号",
        "配额编号",
        "配额名称",
        "周期类型",
        "最大调用",
        "剩余额度",
        "已分配额度",
        "租约占用额度",
        "可用额度",
        "负责人",
        "原审批编号",
        "当前审批编号",
        "当前委派单号",
        "附注",
    ]
    REQUIRED_FIELDS = ["空间编号", "配额名称", "周期类型", "最大调用"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"配额确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "配额确认":
            # 延迟导入，避免服务注册表循环依赖。
            from app.services.delegation import workflow

            return workflow.confirm_quota_config(entry_id, context or {})
        return super().run_action(entry_id, action, context)
