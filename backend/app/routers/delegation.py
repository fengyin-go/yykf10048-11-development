"""限额委派专用接口：把委派核对、配额确认、执行回执和租约占用串成可验收流程。"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services.delegation import WorkflowError, workflow

router = APIRouter(prefix="/api/quota_delegation", tags=["限额委派"])


class DelegationCreatePayload(BaseModel):
    space_code: str
    delegatee: str
    grantor: str = "管理员"
    delegation_no: str | None = None
    delegatee_id: str | None = None
    operations: list[str] | None = None
    remark: str | None = None


class RevokePayload(BaseModel):
    actor: str = "管理员"
    reason: str | None = None


class SuccessorPayload(BaseModel):
    space_code: str
    successor: str
    grantor: str = "管理员"
    delegation_no: str | None = None


class AdjustmentRequestPayload(BaseModel):
    space_code: str
    actor: str
    target_limit: int
    delegation_ref: str | int | None = None
    operation: str = "quota.adjust"
    approval_no: str | None = None
    adjustment_no: str | None = None
    group: str | None = "异地执行组"
    reason: str | None = None
    request_key: str | None = None


class ConfirmPayload(BaseModel):
    confirmer: str = "配额确认接口"


class QuotaConfirmPayload(BaseModel):
    quota_ref: str | int | None = None
    space_code: str | None = None
    adjustment_ref: str | int | None = None
    adjustment_no: str | None = None
    approval_no: str | None = None
    confirmer: str = "配额确认接口"


class GroupEventPayload(BaseModel):
    event: Literal["dispatch", "start_allocation", "start", "disconnect", "reconnect", "connect"]
    group: str | None = None
    detail: str | None = None
    actor: str | None = None


class ReceiptPayload(BaseModel):
    allocated: int = Field(ge=0)
    actor: str = "乙"
    receipt_no: str | None = None
    note: str | None = None


class LeaseApplicationPayload(BaseModel):
    space_code: str
    requested_quota: int = Field(default=1, ge=1)
    lease_no: str | None = None
    actor: str | None = None
    task_type: str | None = None
    ttl_hours: int = Field(default=24, ge=1, le=720)
    request_key: str | None = None


def rejected(exc: WorkflowError) -> ActionResult:
    return ActionResult(ok=False, message=str(exc))


@router.get("/console")
def console_snapshot() -> dict[str, Any]:
    return workflow.console_snapshot()


@router.post("/reset", response_model=ActionResult)
def reset_scenario() -> ActionResult:
    try:
        snapshot = workflow.reset_demo_scenario()
        return ActionResult(
            ok=True,
            message="限额委派验收场景已重置：S2 原额度 50、甲的 S2 委派、S3 独立委派均已就绪",
            entry=snapshot,
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/delegations", response_model=ActionResult)
def create_delegation(payload: DelegationCreatePayload) -> ActionResult:
    try:
        entry = workflow.create_delegation(
            space_code=payload.space_code,
            delegatee=payload.delegatee,
            grantor=payload.grantor,
            delegation_no=payload.delegation_no,
            delegatee_id=payload.delegatee_id,
            operations=payload.operations,
            remark=payload.remark,
        )
        return ActionResult(
            ok=True,
            message=f"限额委派单 {entry['委派单号']} 已生效，授权范围：{entry['权限范围']}",
            entry=entry,
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/delegations/{delegation_ref}/revoke", response_model=ActionResult)
def revoke_delegation(delegation_ref: str, payload: RevokePayload) -> ActionResult:
    try:
        entry = workflow.revoke_delegation(
            delegation_ref,
            actor=payload.actor,
            reason=payload.reason,
        )
        return ActionResult(
            ok=True,
            message=f"委派单 {entry['委派单号']} 已撤销；已生效调整和原审批依据继续保留",
            entry=entry,
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/successors", response_model=ActionResult)
def appoint_successor(payload: SuccessorPayload) -> ActionResult:
    try:
        entry = workflow.appoint_successor(
            space_code=payload.space_code,
            successor=payload.successor,
            grantor=payload.grantor,
            delegation_no=payload.delegation_no,
        )
        return ActionResult(
            ok=True,
            message=f"接班人 {payload.successor} 已取得 {payload.space_code} 的新限额委派 {entry['委派单号']}",
            entry=entry,
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/adjustments", response_model=ActionResult)
def request_adjustment(payload: AdjustmentRequestPayload) -> ActionResult:
    try:
        entry = workflow.request_adjustment(
            space_code=payload.space_code,
            actor=payload.actor,
            target_limit=payload.target_limit,
            delegation_ref=payload.delegation_ref,
            operation=payload.operation,
            approval_no=payload.approval_no,
            adjustment_no=payload.adjustment_no,
            group=payload.group,
            reason=payload.reason,
            request_key=payload.request_key,
        )
        replayed = bool(entry.get("_replayed"))
        message = (
            f"撤销委派的重复送审仅识别已生效调整 {entry.get('调整单号')} / {entry.get('审批编号')}，未新增调整"
            if replayed
            else f"额度调整单 {entry['调整单号']} 已提交，等待配额确认接口核对委派与空间归属"
        )
        return ActionResult(ok=True, message=message, entry=entry)
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/adjustments/{adjustment_ref}/confirm", response_model=ActionResult)
def confirm_adjustment(adjustment_ref: str, payload: ConfirmPayload) -> ActionResult:
    try:
        entry = workflow.confirm_adjustment(
            adjustment_ref,
            confirmer=payload.confirmer,
        )
        return ActionResult(
            ok=True,
            message=(
                f"配额确认通过：{entry['空间编号']} 额度已更新为 {entry['目标额度']}，"
                "调整结果回写委派台账，原审批依据保留"
            ),
            entry=entry,
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/quota-confirm", response_model=ActionResult)
def quota_confirm(payload: QuotaConfirmPayload) -> ActionResult:
    try:
        quota_ref: Any = payload.quota_ref or payload.space_code or "S2"
        context = {
            "space_code": payload.space_code,
            "adjustment_ref": payload.adjustment_ref,
            "adjustment_no": payload.adjustment_no,
            "approval_no": payload.approval_no,
            "confirmer": payload.confirmer,
        }
        entry, message = workflow.confirm_quota_config(quota_ref, context)
        return ActionResult(ok=True, message=message, entry=entry)
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/adjustments/{adjustment_ref}/group-events", response_model=ActionResult)
def group_event(adjustment_ref: str, payload: GroupEventPayload) -> ActionResult:
    try:
        if payload.event == "dispatch":
            entry = workflow.dispatch_to_group(
                adjustment_ref,
                group=payload.group,
                actor=payload.actor,
            )
            message = f"调到 {entry['目标额度']} 的批准已送达 {entry['执行组']}"
        else:
            entry = workflow.record_group_event(
                adjustment_ref,
                payload.event,
                detail=payload.detail,
                actor=payload.actor,
            )
            message = f"执行组事件 {payload.event} 已记录：{entry.get('分配状态')}"
        return ActionResult(ok=True, message=message, entry=entry)
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/adjustments/{adjustment_ref}/receipts", response_model=ActionResult)
def report_receipt(adjustment_ref: str, payload: ReceiptPayload) -> ActionResult:
    try:
        adjustment = workflow.report_group_usage(
            adjustment_ref,
            allocated=payload.allocated,
            actor=payload.actor,
            receipt_no=payload.receipt_no,
            note=payload.note,
        )
        quota = workflow.find_quota(adjustment.get("空间编号"))
        return ActionResult(
            ok=True,
            message=(
                f"使用回执已核对：{adjustment['空间编号']} 按实际分配 {payload.allocated} 次更新可用额 "
                f"{quota.get('可用额度')}；已发额度不重复计入新租约"
            ),
            entry={"adjustment": adjustment, "quota": quota},
        )
    except WorkflowError as exc:
        return rejected(exc)


@router.post("/leases", response_model=ActionResult)
def create_lease(payload: LeaseApplicationPayload) -> ActionResult:
    try:
        result = workflow.create_lease_application(
            space_code=payload.space_code,
            requested_quota=payload.requested_quota,
            lease_no=payload.lease_no,
            actor=payload.actor,
            task_type=payload.task_type,
            ttl_hours=payload.ttl_hours,
            request_key=payload.request_key,
        )
        lease = result["lease"]
        quota = result["quota"]
        return ActionResult(
            ok=True,
            message=(
                f"新租约 {lease['租约编号']} 已关联 {payload.space_code} 已核实额度，"
                f"占用 {payload.requested_quota} 次后可用 {quota.get('可用额度')}"
            ),
            entry=result,
        )
    except WorkflowError as exc:
        return rejected(exc)
