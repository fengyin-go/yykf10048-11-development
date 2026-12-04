"""命名空间限额委派与额度调整领域流程。

核心约束：

1. 命名空间的「负责人」只是登记字段，不能作为跨空间额度操作的授权依据。
2. 只有状态为「有效」的限额委派单，才能证明谁可以替哪个空间办理哪类额度操作。
3. 配额确认时同时核对配额配置、委派单和空间归属；确认成功后原子更新配额，
   并把调整结果回写委派台账。
4. 委派撤销不删除撤销前已经生效的调整，也不破坏原始审批链。
5. 异地执行组迟到的使用回执按回执编号幂等核对；已经划拨给执行组的额度只扣一次，
   不能再作为新租约的可用额度重复占用。
"""
from __future__ import annotations

import copy
import re
from datetime import datetime
from typing import Any

from app.seed import SEED_ROWS
from app.services.base import BaseModuleService
from app.store import store

NAMESPACE_MODULE = "namespace"
QUOTA_MODULE = "quota"
DELEGATION_MODULE = "quota_delegation"
ADJUSTMENT_MODULE = "quota_adjustment"
LEASE_MODULE = "lease"

QUOTA_ADJUST = "quota.adjust"
QUOTA_RECEIPT = "quota.receipt"
QUOTA_LEASE = "quota.lease"
QUOTA_CONFIRM = "quota.confirm"

KNOWN_OPERATIONS = {
    QUOTA_ADJUST,
    QUOTA_RECEIPT,
    QUOTA_LEASE,
    QUOTA_CONFIRM,
}

OPERATION_ALIASES = {
    "额度调整": QUOTA_ADJUST,
    "调整额度": QUOTA_ADJUST,
    "配额调整": QUOTA_ADJUST,
    "办理额度调整": QUOTA_ADJUST,
    "使用回执": QUOTA_RECEIPT,
    "回执核对": QUOTA_RECEIPT,
    "上报实际占用": QUOTA_RECEIPT,
    "上报使用回执": QUOTA_RECEIPT,
    "额度租约": QUOTA_LEASE,
    "租约占用": QUOTA_LEASE,
    "新租约额度": QUOTA_LEASE,
    "配额确认": QUOTA_CONFIRM,
    "确认配额": QUOTA_CONFIRM,
}

OPERATION_LABELS = {
    QUOTA_ADJUST: "额度调整",
    QUOTA_RECEIPT: "使用回执核对",
    QUOTA_LEASE: "新租约额度占用",
    QUOTA_CONFIRM: "配额确认",
}


class WorkflowError(Exception):
    """业务校验失败；路由统一转换为 {ok: false, message}。"""

    def __init__(self, message: str, *, code: str = "WORKFLOW_REJECTED") -> None:
        super().__init__(message)
        self.code = code


class DelegationPermissionError(WorkflowError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="DELEGATION_FORBIDDEN")


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalize_space(value: Any) -> str:
    """把 S2、s2、「S2 核心命名空间」等写法归一化为 S2。"""
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"S\s*0*([0-9]+)", text, flags=re.IGNORECASE)
    if match:
        return f"S{int(match.group(1))}"
    return text.upper().replace(" ", "")


def normalize_operation(value: Any) -> str:
    text = str(value or "").strip()
    if text in KNOWN_OPERATIONS:
        return text
    return OPERATION_ALIASES.get(text, text)


def to_int(value: Any, field: str = "数值") -> int:
    if isinstance(value, bool):
        raise WorkflowError(f"{field}必须是整数")
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    if not text:
        raise WorkflowError(f"缺少{field}")
    try:
        return int(float(text))
    except (TypeError, ValueError) as exc:
        raise WorkflowError(f"{field}必须是整数，收到：{value!r}") from exc


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def find_row(
    rows: list[dict[str, Any]],
    ref: Any,
    fields: list[str],
    *,
    entity: str = "记录",
) -> dict[str, Any] | None:
    if ref is None or ref == "":
        return None
    if isinstance(ref, int) or str(ref).strip().isdigit():
        target_id = int(ref)
        for row in rows:
            if int(row.get("id", 0) or 0) == target_id:
                return row
    text = str(ref).strip()
    for field in fields:
        for row in rows:
            if str(row.get(field, "") or "").strip() == text:
                return row
    # 编号大小写差异（如 s2 与 S2）做一次精确的大小写归一匹配；
    # 不能用正则抽取 S 后数字，否则 APR-S2-...-60 会误匹配 APR-S2-...-50。
    lowered = text.casefold()
    for field in fields:
        for row in rows:
            if str(row.get(field, "") or "").strip().casefold() == lowered:
                return row
    return None


def ledger_event(event: str, detail: str = "", **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"时间": now_iso(), "事件": event, "详情": detail}
    item.update(extra)
    return item


class DelegationWorkflow:
    """限额委派、配额确认、执行回执和租约额度占用的原子流程。"""

    # ---------- 基础查找 ----------

    def find_namespace(self, space_code: Any) -> dict[str, Any]:
        code = normalize_space(space_code)
        if not code:
            raise WorkflowError("缺少空间编号，无法核对命名空间归属")
        namespaces = store.rows(NAMESPACE_MODULE)
        for row in namespaces:
            if normalize_space(row.get("空间编号")) == code:
                return row
        for row in namespaces:
            if normalize_space(row.get("空间名称")) == code:
                return row
        for row in namespaces:
            if code in normalize_space(row.get("空间名称", "")):
                return row
        raise WorkflowError(f"命名空间不存在或未登记归属：{code}", code="NAMESPACE_NOT_FOUND")

    def find_quota(self, space_code: Any) -> dict[str, Any]:
        code = normalize_space(space_code)
        quotas = store.rows(QUOTA_MODULE)
        for row in quotas:
            if normalize_space(row.get("空间编号")) == code:
                return row
        for row in quotas:
            if code and code in normalize_space(row.get("配额名称", "")):
                return row
        raise WorkflowError(f"配额配置不存在：空间 {code} 尚未关联配额", code="QUOTA_NOT_FOUND")

    def find_delegation(self, ref: Any) -> dict[str, Any]:
        row = find_row(
            store.rows(DELEGATION_MODULE),
            ref,
            ["委派单号"],
            entity="限额委派单",
        )
        if row is None:
            raise WorkflowError(f"限额委派单不存在：{ref}", code="DELEGATION_NOT_FOUND")
        return row

    def find_adjustment(self, ref: Any) -> dict[str, Any]:
        row = find_row(
            store.rows(ADJUSTMENT_MODULE),
            ref,
            ["调整单号", "审批编号"],
            entity="额度调整单",
        )
        if row is None:
            raise WorkflowError(f"额度调整单或审批不存在：{ref}", code="ADJUSTMENT_NOT_FOUND")
        return row

    @staticmethod
    def actor_matches(delegation: dict[str, Any], actor: str) -> bool:
        wanted = str(actor or "").strip().casefold()
        if not wanted:
            return False
        for field in ("被委派人", "被委派人ID", "经办人", "办理人"):
            value = delegation.get(field)
            if value is not None and str(value).strip().casefold() == wanted:
                return True
        return False

    @staticmethod
    def authorized_spaces(delegation: dict[str, Any]) -> list[str]:
        spaces = delegation.get("授权空间")
        if isinstance(spaces, str):
            spaces = re.split(r"[,，、;；\s]+", spaces)
        if not isinstance(spaces, list) or not spaces:
            spaces = [delegation.get("空间编号")]
        return [code for code in (normalize_space(item) for item in spaces) if code]

    @staticmethod
    def authorized_operations(delegation: dict[str, Any]) -> list[str]:
        operations = delegation.get("授权操作") or delegation.get("权限操作") or [QUOTA_ADJUST]
        if isinstance(operations, str):
            operations = re.split(r"[,，、;；\s]+", operations)
        return [normalize_operation(item) for item in operations if str(item or "").strip()]

    def check_delegation(
        self,
        delegation: dict[str, Any],
        space_code: Any,
        operation: Any,
        actor: str | None = None,
    ) -> None:
        code = normalize_space(space_code)
        op = normalize_operation(operation)
        if actor and not self.actor_matches(delegation, actor):
            raise DelegationPermissionError(
                f"越权拒绝：「{actor}」不是委派单 {delegation.get('委派单号')} 的被委派人"
            )
        if delegation.get("status") != "有效":
            raise DelegationPermissionError(
                f"委派单 {delegation.get('委派单号')} 状态为「{delegation.get('status')}」，"
                "不能用于新增额度送审；已经生效的调整仍按原审批依据保留"
            )
        spaces = self.authorized_spaces(delegation)
        if code not in spaces:
            raise DelegationPermissionError(
                f"越权拒绝：委派单 {delegation.get('委派单号')} 仅授权空间 {spaces}，"
                f"不能替 {code} 办理{OPERATION_LABELS.get(op, op)}；负责人字段不能扩大授权"
            )
        operations = self.authorized_operations(delegation)
        if op not in operations:
            raise DelegationPermissionError(
                f"越权拒绝：委派单 {delegation.get('委派单号')} 未授权操作 {op}，"
                "委派权限只覆盖授权的空间和额度操作"
            )

    def authorize(
        self,
        *,
        actor: str,
        space_code: Any,
        operation: Any = QUOTA_ADJUST,
        delegation_ref: Any = None,
    ) -> dict[str, Any]:
        if not str(actor or "").strip():
            raise WorkflowError("缺少办理人，无法核对限额委派归属", code="ACTOR_REQUIRED")
        code = normalize_space(space_code)
        op = normalize_operation(operation)

        if delegation_ref is not None:
            delegation = self.find_delegation(delegation_ref)
            self.check_delegation(delegation, code, op, actor)
            return delegation

        matches: list[dict[str, Any]] = []
        for delegation in store.rows(DELEGATION_MODULE):
            if delegation.get("status") != "有效":
                continue
            if not self.actor_matches(delegation, actor):
                continue
            if code in self.authorized_spaces(delegation) and op in self.authorized_operations(delegation):
                matches.append(delegation)
        if matches:
            return max(matches, key=lambda row: int(row.get("id", 0) or 0))

        actor_delegations = [
            row for row in store.rows(DELEGATION_MODULE)
            if self.actor_matches(row, actor)
        ]
        if not actor_delegations:
            raise DelegationPermissionError(
                f"越权拒绝：办理人「{actor}」没有 {code} 的有效限额委派单；"
                "命名空间负责人字段不能替代委派授权"
            )

        target_delegations = [
            row for row in actor_delegations
            if code in self.authorized_spaces(row)
        ]
        if target_delegations:
            delegation = max(target_delegations, key=lambda row: int(row.get("id", 0) or 0))
            # 统一走委派校验，分别给出撤销、跨空间或操作未授权的准确拒绝原因。
            self.check_delegation(delegation, code, op, actor)

        delegation = max(actor_delegations, key=lambda row: int(row.get("id", 0) or 0))
        spaces = sorted({
            code_value
            for row in actor_delegations
            for code_value in self.authorized_spaces(row)
        })
        raise DelegationPermissionError(
            f"越权拒绝：{actor} 持委派单 {delegation.get('委派单号')}，授权空间为 {spaces}；"
            f"不能办理 {code} 的{OPERATION_LABELS.get(op, op)}"
        )

    # ---------- 委派台账 ----------

    def create_delegation(
        self,
        *,
        space_code: Any,
        delegatee: str,
        grantor: str = "管理员",
        delegation_no: str | None = None,
        delegatee_id: str | None = None,
        operations: list[str] | tuple[str, ...] | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        code = normalize_space(space_code)
        if not code:
            raise WorkflowError("缺少授权空间编号")
        delegatee = str(delegatee or "").strip()
        if not delegatee:
            raise WorkflowError("缺少被委派人")
        op_list = [normalize_operation(op) for op in (operations or [QUOTA_ADJUST])]
        invalid = [op for op in op_list if op not in KNOWN_OPERATIONS]
        if invalid:
            raise WorkflowError(f"未知额度操作：{invalid}")

        with store.multi_edit(DELEGATION_MODULE, QUOTA_MODULE) as tables:
            namespace = self.find_namespace(code)
            quota = self.find_quota(code)
            delegations = tables[DELEGATION_MODULE]
            number = delegation_no or f"DEL-{code}-{next_id(delegations):03d}"
            if any(str(row.get("委派单号")) == number for row in delegations):
                raise WorkflowError(f"限额委派单已存在：{number}", code="DUPLICATE_DELEGATION")

            duplicate = next(
                (
                    row for row in delegations
                    if row.get("status") == "有效"
                    and self.actor_matches(row, delegatee)
                    and code in self.authorized_spaces(row)
                    and set(op_list) & set(self.authorized_operations(row))
                ),
                None,
            )
            if duplicate is not None:
                raise WorkflowError(
                    f"{delegatee} 已有 {code} 的有效委派单 {duplicate.get('委派单号')}，"
                    "请先撤销旧委派或使用新的授权范围"
                )

            entry = {
                "id": next_id(delegations),
                "status": "有效",
                "pending": False,
                "abnormal": False,
                "委派单号": number,
                "空间编号": code,
                "空间名称": namespace.get("空间名称", code),
                "授权空间": [code],
                "被委派人": delegatee,
                "被委派人ID": delegatee_id or f"user-{delegatee}",
                "授权人": grantor,
                "授权操作": op_list,
                "权限范围": f"仅 {code}；" + "、".join(OPERATION_LABELS[op] for op in op_list),
                "生效时间": now_iso(),
                "撤销时间": None,
                "撤销人": None,
                "撤销原因": None,
                "关联配额": quota.get("配额编号"),
                "台账版本": 1,
                "台账事件": [
                    ledger_event(
                        "委派生效",
                        f"{grantor} 向 {delegatee} 授予 {code} 的额度操作权限",
                        操作人=grantor,
                        被委派人=delegatee,
                        授权空间=[code],
                        授权操作=op_list,
                    )
                ],
                "附注": remark or "委派权限仅覆盖授权的空间和额度操作；负责人字段不作为授权依据",
            }
            delegations.append(entry)

            quota["当前委派单号"] = number
            history = quota.setdefault("委派历史", [])
            history.append({
                "委派单号": number,
                "被委派人": delegatee,
                "状态": "有效",
                "生效时间": entry["生效时间"],
            })
        return entry

    def appoint_successor(
        self,
        *,
        space_code: Any,
        successor: str,
        grantor: str = "管理员",
        delegation_no: str | None = None,
    ) -> dict[str, Any]:
        """撤销原委派后，为接班人建立只覆盖指定空间和额度操作的新委派。"""
        return self.create_delegation(
            space_code=space_code,
            delegatee=successor,
            grantor=grantor,
            delegation_no=delegation_no,
            operations=[QUOTA_ADJUST, QUOTA_RECEIPT, QUOTA_LEASE, QUOTA_CONFIRM],
            remark=f"{successor} 为 {space_code} 限额委派接班人；不得沿用甲已撤销的委派",
        )

    def revoke_delegation(
        self,
        delegation_ref: Any,
        *,
        actor: str = "管理员",
        reason: str | None = None,
    ) -> dict[str, Any]:
        with store.multi_edit(DELEGATION_MODULE, QUOTA_MODULE, ADJUSTMENT_MODULE) as tables:
            delegation = self.find_delegation(delegation_ref)
            if delegation.get("status") == "已撤销":
                return delegation

            code = normalize_space(delegation.get("空间编号"))
            delegation["status"] = "已撤销"
            delegation["pending"] = False
            delegation["abnormal"] = False
            delegation["撤销时间"] = now_iso()
            delegation["撤销人"] = actor
            delegation["撤销原因"] = reason or "管理员撤销限额委派"
            delegation.setdefault("台账事件", []).append(
                ledger_event(
                    "撤销委派",
                    delegation["撤销原因"],
                    操作人=actor,
                    撤销原因=delegation["撤销原因"],
                )
            )
            delegation["台账版本"] = int(delegation.get("台账版本", 1)) + 1

            for quota in tables[QUOTA_MODULE]:
                if (
                    normalize_space(quota.get("空间编号")) == code
                    and quota.get("当前委派单号") == delegation.get("委派单号")
                ):
                    quota["当前委派单号"] = None
                    quota.setdefault("委派历史", []).append({
                        "委派单号": delegation.get("委派单号"),
                        "被委派人": delegation.get("被委派人"),
                        "状态": "已撤销",
                        "撤销时间": delegation["撤销时间"],
                        "撤销人": actor,
                    })

            for adjustment in tables[ADJUSTMENT_MODULE]:
                if adjustment.get("委派单号") == delegation.get("委派单号"):
                    adjustment.setdefault("events", []).append(
                        ledger_event(
                            "委派撤销联动",
                            "委派已撤销；撤销前已生效的调整、审批编号和原审批依据继续保留",
                            操作人=actor,
                            委派单号=delegation.get("委派单号"),
                        )
                    )
        return delegation

    # ---------- 额度调整与配额确认 ----------

    def request_adjustment(
        self,
        *,
        space_code: Any,
        actor: str,
        target_limit: Any,
        delegation_ref: Any = None,
        operation: Any = QUOTA_ADJUST,
        approval_no: str | None = None,
        adjustment_no: str | None = None,
        group: str | None = "异地执行组",
        reason: str | None = None,
        request_key: str | None = None,
    ) -> dict[str, Any]:
        code = normalize_space(space_code)
        target = to_int(target_limit, "目标额度")
        if target < 0:
            raise WorkflowError("目标额度不能为负数")

        with store.multi_edit(
            DELEGATION_MODULE,
            QUOTA_MODULE,
            ADJUSTMENT_MODULE,
            NAMESPACE_MODULE,
        ) as tables:
            # 显式使用已撤销委派再次送审时，只允许重放/识别撤销前已经生效的同一调整。
            if delegation_ref is not None:
                supplied = self.find_delegation(delegation_ref)
                if supplied.get("status") != "有效":
                    effective = self._find_replayable_effective_adjustment(
                        tables[ADJUSTMENT_MODULE],
                        delegation=supplied,
                        space_code=code,
                        target=target,
                        approval_no=approval_no,
                    )
                    if effective is not None:
                        effective.setdefault("events", []).append(
                            ledger_event(
                                "撤销委派重复送审",
                                "仅命中并识别撤销前已生效的调整，未新增额度调整",
                                办理人=actor,
                                委派单号=supplied.get("委派单号"),
                            )
                        )
                        supplied.setdefault("台账事件", []).append(
                            ledger_event(
                                "撤销委派重复送审",
                                f"识别已生效调整 {effective.get('调整单号')} / {effective.get('审批编号')}",
                                办理人=actor,
                            )
                        )
                        return {**effective, "_replayed": True}
                    raise DelegationPermissionError(
                        f"委派单 {supplied.get('委派单号')} 已撤销；用撤销的委派再次送审只认已经生效的调整，"
                        "当前没有可重放的已生效调整，不能新增送审"
                    )

            delegation = self.authorize(
                actor=actor,
                space_code=code,
                operation=operation,
                delegation_ref=delegation_ref,
            )
            namespace = self.find_namespace(code)
            quota = self.find_quota(code)
            adjustments = tables[ADJUSTMENT_MODULE]

            if approval_no:
                existing = find_row(adjustments, approval_no, ["审批编号", "调整单号"])
                if existing is not None:
                    return {**existing, "_replayed": True}
            if request_key:
                existing = next(
                    (row for row in adjustments if row.get("请求幂等键") == request_key),
                    None,
                )
                if existing is not None:
                    return {**existing, "_replayed": True}

            current = to_int(quota.get("最大调用", quota.get("当前额度", 0)), "当前额度")
            number = adjustment_no or f"QADJ-{code}-{target}-{next_id(adjustments):03d}"
            approval = approval_no or f"APR-{code}-ADJ-{next_id(adjustments):03d}"
            if any(str(row.get("调整单号")) == number for row in adjustments):
                raise WorkflowError(f"额度调整单已存在：{number}", code="DUPLICATE_ADJUSTMENT")

            direction = "增额" if target > current else "减额" if target < current else "持平"
            original_approval = str(quota.get("原审批编号") or "")
            adjustment = {
                "id": next_id(adjustments),
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "调整单号": number,
                "审批编号": approval,
                "请求幂等键": request_key,
                "委派单号": delegation.get("委派单号"),
                "委派ID": delegation.get("id"),
                "空间编号": code,
                "空间名称": namespace.get("空间名称", code),
                "申请人": actor,
                "办理操作": normalize_operation(operation),
                "原额度": current,
                "目标额度": target,
                "调整增量": target - current,
                "调整方向": direction,
                "原审批编号": original_approval,
                "原审批依据": quota.get("原审批依据") or quota.get("审批依据") or original_approval,
                "审批依据": "；".join(
                    part for part in [
                        f"原审批 {original_approval}" if original_approval else "",
                        f"本次审批 {approval}（{current}→{target}）",
                    ] if part
                ),
                "审批状态": "待确认",
                "确认时间": None,
                "确认人": None,
                "执行组": group or "",
                "送达状态": "未送达",
                "分配状态": "未开始",
                "实际分配数": 0,
                "回执编号": None,
                "回执时间": None,
                "回执记录": [],
                "台账回写状态": "待回写",
                "备注": reason or "",
                "events": [
                    ledger_event(
                        "提交额度调整",
                        f"{actor} 凭 {delegation.get('委派单号')} 申请 {code} 额度 {current}→{target}",
                        办理人=actor,
                        委派单号=delegation.get("委派单号"),
                        原额度=current,
                        目标额度=target,
                    )
                ],
            }
            adjustments.append(adjustment)
            delegation.setdefault("台账事件", []).append(
                ledger_event(
                    "额度调整送审",
                    f"调整单 {number} / 审批 {approval}：{current}→{target}",
                    办理人=actor,
                    调整单号=number,
                    审批编号=approval,
                )
            )
            delegation["台账版本"] = int(delegation.get("台账版本", 1)) + 1
            return adjustment

    @staticmethod
    def _find_replayable_effective_adjustment(
        adjustments: list[dict[str, Any]],
        *,
        delegation: dict[str, Any],
        space_code: str,
        target: int,
        approval_no: str | None = None,
    ) -> dict[str, Any] | None:
        candidates = [
            row for row in adjustments
            if row.get("审批状态") == "已生效"
            and normalize_space(row.get("空间编号")) == space_code
            and (
                row.get("委派单号") == delegation.get("委派单号")
                or row.get("委派ID") == delegation.get("id")
            )
            and to_int(row.get("目标额度"), "目标额度") == target
        ]
        if approval_no:
            approved = [
                row for row in candidates
                if row.get("审批编号") == approval_no or row.get("调整单号") == approval_no
            ]
            if approved:
                return max(approved, key=lambda row: int(row.get("id", 0) or 0))
        return max(candidates, key=lambda row: int(row.get("id", 0) or 0), default=None)

    def confirm_adjustment(
        self,
        adjustment_ref: Any,
        *,
        confirmer: str = "配额确认接口",
    ) -> dict[str, Any]:
        with store.multi_edit(
            ADJUSTMENT_MODULE,
            DELEGATION_MODULE,
            QUOTA_MODULE,
            NAMESPACE_MODULE,
            LEASE_MODULE,
        ) as tables:
            adjustment = self.find_adjustment(adjustment_ref)
            if adjustment.get("审批状态") == "已生效":
                return {**adjustment, "_replayed": True}
            if adjustment.get("审批状态") != "待确认":
                raise WorkflowError(
                    f"调整单 {adjustment.get('调整单号')} 当前状态为「{adjustment.get('审批状态')}」，不能确认"
                )

            code = normalize_space(adjustment.get("空间编号"))
            delegation = self.find_delegation(adjustment.get("委派单号"))
            # 配额确认接口必须再次核对当前委派、空间归属和操作范围。
            self.check_delegation(
                delegation,
                code,
                adjustment.get("办理操作", QUOTA_ADJUST),
                actor=adjustment.get("申请人"),
            )
            namespace = self.find_namespace(code)
            quota = self.find_quota(code)

            if normalize_space(namespace.get("空间编号")) != code:
                raise WorkflowError("配额确认失败：命名空间归属与调整单不一致", code="OWNERSHIP_MISMATCH")
            if normalize_space(quota.get("空间编号")) != code:
                raise WorkflowError("配额确认失败：配额配置与命名空间归属不一致", code="OWNERSHIP_MISMATCH")
            if quota.get("配额编号") and delegation.get("关联配额") and quota.get("配额编号") != delegation.get("关联配额"):
                raise WorkflowError("配额确认失败：委派单关联配额与空间配额配置不一致", code="QUOTA_MISMATCH")

            current = to_int(quota.get("最大调用", 0), "配额上限")
            target = to_int(adjustment.get("目标额度"), "目标额度")
            snapshot_original = to_int(adjustment.get("原额度", current), "调整前额度")
            if snapshot_original != current:
                raise WorkflowError(
                    f"配额确认失败：调整快照为 {snapshot_original}，当前配额为 {current}，请重新核对后送审",
                    code="QUOTA_STALE",
                )

            # 原始审批依据永久保留；审批链只追加，不覆盖。
            quota.setdefault("审批链", [])
            if not any(item.get("审批编号") == adjustment.get("审批编号") for item in quota["审批链"]):
                quota["审批链"].append({
                    "审批编号": adjustment.get("审批编号"),
                    "调整单号": adjustment.get("调整单号"),
                    "额度": target,
                    "生效时间": now_iso(),
                    "来源": "配额确认接口",
                    "委派单号": delegation.get("委派单号"),
                })
            quota["最大调用"] = target
            quota["当前额度"] = target
            if not quota.get("基线额度"):
                quota["基线额度"] = current
            quota["当前审批编号"] = adjustment.get("审批编号")
            quota["审批依据"] = "；".join([
                str(quota.get("原审批编号") or "原始审批") + f"（原始 {quota.get('基线额度', current)} 次）",
                f"{adjustment.get('审批编号')}（调整至 {target} 次）",
            ])
            quota["status"] = "已确认"
            quota["pending"] = False
            quota["abnormal"] = False

            self.recompute_quota(quota, tables[ADJUSTMENT_MODULE], tables[LEASE_MODULE])

            adjustment["审批状态"] = "已生效"
            adjustment["status"] = "已生效"
            adjustment["pending"] = False
            adjustment["abnormal"] = False
            adjustment["确认时间"] = now_iso()
            adjustment["确认人"] = confirmer
            adjustment["台账回写状态"] = "已回写"
            adjustment.setdefault("events", []).append(
                ledger_event(
                    "配额确认生效",
                    f"已核对委派 {delegation.get('委派单号')} 与空间 {code} 归属；S2 额度更新为 {target}",
                    确认人=confirmer,
                    委派单号=delegation.get("委派单号"),
                    配额编号=quota.get("配额编号"),
                )
            )

            delegation["台账版本"] = int(delegation.get("台账版本", 1)) + 1
            delegation.setdefault("台账事件", []).append(
                ledger_event(
                    "调整结果回写台账",
                    f"{adjustment.get('调整单号')} 已生效，{current}→{target}；当前可用 {quota.get('可用额度')}",
                    调整单号=adjustment.get("调整单号"),
                    审批编号=adjustment.get("审批编号"),
                    配额上限=target,
                    可用额度=quota.get("可用额度"),
                )
            )
        return adjustment

    def confirm_quota_config(self, quota_ref: Any, context: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
        """供现有「配额确认」动作/接口调用：按配额行找到待确认调整并完成核对。"""
        context = context or {}
        quota = find_row(store.rows(QUOTA_MODULE), quota_ref, ["配额编号", "空间编号", "配额名称"], entity="配额")
        if quota is None and context.get("space_code"):
            quota = self.find_quota(context["space_code"])
        if quota is None:
            raise WorkflowError(f"配额配置不存在：{quota_ref}", code="QUOTA_NOT_FOUND")

        adjustment_ref = context.get("adjustment_ref") or context.get("adjustment_no") or context.get("approval_no")
        if not adjustment_ref:
            code = normalize_space(quota.get("空间编号") or context.get("space_code"))
            pending = [
                row for row in store.rows(ADJUSTMENT_MODULE)
                if row.get("审批状态") == "待确认" and normalize_space(row.get("空间编号")) == code
            ]
            if pending:
                adjustment_ref = max(pending, key=lambda row: int(row.get("id", 0) or 0))["id"]

        if adjustment_ref is not None:
            adjustment = self.confirm_adjustment(adjustment_ref, confirmer=context.get("confirmer", "配额确认接口"))
            updated_quota = self.find_quota(adjustment.get("空间编号"))
            message = (
                f"配额确认通过：已核对委派单 {adjustment.get('委派单号')} 与空间 "
                f"{adjustment.get('空间编号')} 归属一致；额度已更新为 {adjustment.get('目标额度')}，"
                "调整结果已回写委派台账并保留原审批依据"
            )
            return updated_quota, message

        with store.edit(QUOTA_MODULE):
            current = store.find(QUOTA_MODULE, int(quota["id"])) if str(quota.get("id", "")).isdigit() else quota
            if current is None:
                raise WorkflowError("配额配置不存在或已归档")
            current["status"] = "已确认"
            current["pending"] = False
        updated = store.find(QUOTA_MODULE, int(quota["id"])) if str(quota.get("id", "")).isdigit() else quota
        return updated or quota, f"配额「{quota.get('配额名称', quota_ref)}」已确认"

    # ---------- 异地执行组送达、断线重连和使用回执 ----------

    def dispatch_to_group(
        self,
        adjustment_ref: Any,
        *,
        group: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        with store.multi_edit(ADJUSTMENT_MODULE, DELEGATION_MODULE) as tables:
            adjustment = self.find_adjustment(adjustment_ref)
            if adjustment.get("审批状态") != "已生效":
                raise WorkflowError("只有已生效的额度调整才能送达异地执行组")
            target_group = group or adjustment.get("执行组") or "异地执行组"
            adjustment["执行组"] = target_group
            adjustment["送达状态"] = "已送达"
            adjustment.setdefault("events", []).append(
                ledger_event("审批送达执行组", f"调到 {adjustment.get('目标额度')} 的批准已送达 {target_group}", 操作人=actor)
            )
            delegation = find_row(tables[DELEGATION_MODULE], adjustment.get("委派单号"), ["委派单号"])
            if delegation is not None:
                delegation.setdefault("台账事件", []).append(
                    ledger_event("审批送达执行组", f"{adjustment.get('审批编号')} 已送达 {target_group}")
                )
        return adjustment

    def record_group_event(
        self,
        adjustment_ref: Any,
        event: str,
        *,
        detail: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        event_map = {
            "start_allocation": ("开始分配", "分配中"),
            "start": ("开始分配", "分配中"),
            "disconnect": ("执行组断线", "已断线"),
            "reconnect": ("执行组重连", "已重连"),
            "connect": ("执行组重连", "已重连"),
        }
        if event not in event_map:
            raise WorkflowError(f"未知执行组事件：{event}", code="INVALID_GROUP_EVENT")
        label, allocation_status = event_map[event]
        with store.multi_edit(ADJUSTMENT_MODULE) as tables:
            adjustment = self.find_adjustment(adjustment_ref)
            adjustment["分配状态"] = allocation_status
            if event == "disconnect":
                adjustment["送达状态"] = "已断线"
            elif event in {"reconnect", "connect"}:
                adjustment["送达状态"] = "已重连"
            adjustment.setdefault("events", []).append(
                ledger_event(label, detail or f"异地执行组{label}", 操作人=actor)
            )
        return adjustment

    def report_group_usage(
        self,
        adjustment_ref: Any,
        *,
        allocated: Any,
        actor: str,
        receipt_no: str | None = None,
        note: str | None = None,
        operation: Any = QUOTA_RECEIPT,
    ) -> dict[str, Any]:
        amount = to_int(allocated, "实际分配数")
        if amount < 0:
            raise WorkflowError("实际分配数不能为负数")
        if not str(actor or "").strip():
            raise WorkflowError("缺少回执核对人（接班人），无法核对委派权限")

        with store.multi_edit(
            ADJUSTMENT_MODULE,
            DELEGATION_MODULE,
            QUOTA_MODULE,
            LEASE_MODULE,
        ) as tables:
            adjustment = self.find_adjustment(adjustment_ref)
            code = normalize_space(adjustment.get("空间编号"))
            # 迟到回执由当前有效的接班人委派核对；甲已撤销的 S2 委派不能办理。
            successor_delegation = self.authorize(
                actor=actor,
                space_code=code,
                operation=operation,
            )

            receipts = adjustment.setdefault("回执记录", [])
            receipt_number = receipt_no or f"RCP-{adjustment.get('id')}-{len(receipts) + 1:03d}"
            duplicate = next((item for item in receipts if item.get("回执编号") == receipt_number), None)
            if duplicate is not None:
                return {**adjustment, "_replayed": True}

            receipt = {
                "回执编号": receipt_number,
                "实际分配数": amount,
                "上报人": actor,
                "时间": now_iso(),
                "备注": note or "异地执行组重连后给出的实际占用",
            }
            receipts.append(receipt)
            adjustment["实际分配数"] = amount
            adjustment["回执编号"] = receipt_number
            adjustment["回执时间"] = receipt["时间"]
            adjustment["分配状态"] = "已回执"
            adjustment["送达状态"] = "已重连"
            adjustment["台账回写状态"] = "已回写"
            adjustment.setdefault("events", []).append(
                ledger_event(
                    "使用回执核对",
                    f"回执 {receipt_number}：该增额批准下实际分配/占用 {amount} 次",
                    回执编号=receipt_number,
                    实际分配数=amount,
                    核对人=actor,
                )
            )

            quota = self.find_quota(code)
            self.recompute_quota(quota, tables[ADJUSTMENT_MODULE], tables[LEASE_MODULE])

            original_delegation = find_row(
                tables[DELEGATION_MODULE],
                adjustment.get("委派单号"),
                ["委派单号"],
            )
            written_delegation_ids: set[Any] = set()
            for delegation in (original_delegation, successor_delegation):
                if delegation is None:
                    continue
                delegation_id = delegation.get("id") or delegation.get("委派单号")
                if delegation_id in written_delegation_ids:
                    continue
                written_delegation_ids.add(delegation_id)
                delegation.setdefault("台账事件", []).append(
                    ledger_event(
                        "迟到使用回执回写",
                        f"{adjustment.get('调整单号')} 实际分配 {amount}；"
                        f"按已分配数更新后 {code} 可用额度为 {quota.get('可用额度')}",
                        回执编号=receipt_number,
                        实际分配数=amount,
                        核对人=actor,
                        可用额度=quota.get("可用额度"),
                    )
                )
                delegation["台账版本"] = int(delegation.get("台账版本", 1)) + 1
        return adjustment

    @staticmethod
    def recompute_quota(
        quota: dict[str, Any],
        adjustments: list[dict[str, Any]],
        leases: list[dict[str, Any]],
    ) -> None:
        """按已生效调整回执和已关联租约重算可用额。

        执行组已划拨数量与新租约占用是两类不可重复的占用：回执中的额度只从可用额扣一次，
        后续新租约只能使用剩余额度。
        """
        code = normalize_space(quota.get("空间编号"))
        group_allocated = 0
        for adjustment in adjustments:
            if adjustment.get("审批状态") != "已生效":
                continue
            if normalize_space(adjustment.get("空间编号")) != code:
                continue
            group_allocated += to_int(adjustment.get("实际分配数", 0), "实际分配数")

        lease_occupied = 0
        for lease in leases:
            if normalize_space(lease.get("空间编号")) != code:
                continue
            if lease.get("状态") in {"已撤回", "已释放", "已拒绝", "已取消"}:
                continue
            lease_occupied += to_int(lease.get("额度占用", lease.get("申请额度", 0)), "租约额度")

        limit = to_int(quota.get("最大调用", quota.get("当前额度", 0)), "配额上限")
        available = max(0, limit - group_allocated - lease_occupied)
        quota["已分配额度"] = group_allocated
        quota["租约占用额度"] = lease_occupied
        quota["已占用额度"] = group_allocated + lease_occupied
        quota["可用额度"] = available
        # 兼容既有租约服务读取的「剩余额度」字段。
        quota["剩余额度"] = available

    # ---------- 新租约关联已核实额度 ----------

    def create_lease_application(
        self,
        *,
        space_code: Any,
        requested_quota: Any = 1,
        lease_no: str | None = None,
        actor: str | None = None,
        task_type: str | None = None,
        ttl_hours: int = 24,
        request_key: str | None = None,
    ) -> dict[str, Any]:
        code = normalize_space(space_code)
        requested = to_int(requested_quota, "申请额度")
        if requested <= 0:
            raise WorkflowError("新租约申请额度必须大于 0")
        if ttl_hours <= 0:
            raise WorkflowError("租约有效期必须大于 0")

        with store.multi_edit(LEASE_MODULE, QUOTA_MODULE, ADJUSTMENT_MODULE, DELEGATION_MODULE) as tables:
            quota = self.find_quota(code)
            if quota.get("status") != "已确认":
                raise WorkflowError(f"空间 {code} 的配额尚未通过配额确认，新租约不能关联未核实额度")

            leases = tables[LEASE_MODULE]
            if request_key:
                existing = next((row for row in leases if row.get("额度申请幂等键") == request_key), None)
                if existing is not None:
                    return {"lease": existing, "quota": quota, "replayed": True}
            if lease_no:
                existing = find_row(leases, lease_no, ["租约编号"])
                if existing is not None:
                    return {"lease": existing, "quota": quota, "replayed": True}

            self.recompute_quota(quota, tables[ADJUSTMENT_MODULE], leases)
            available = to_int(quota.get("可用额度", 0), "可用额度")
            if requested > available:
                raise WorkflowError(
                    f"额度不足：{code} 已核实可用额度为 {available}，本次新租约申请 {requested}；"
                    "已发给异地执行组并核对的额度不会再次作为新租约占用"
                )

            from datetime import timedelta

            now = datetime.now()
            number = lease_no or f"LEASE-{code}-{next_id(leases):04d}"
            latest_adjustment = max(
                (
                    row for row in tables[ADJUSTMENT_MODULE]
                    if row.get("审批状态") == "已生效" and normalize_space(row.get("空间编号")) == code
                ),
                key=lambda row: int(row.get("id", 0) or 0),
                default=None,
            )
            lease = {
                "id": next_id(leases),
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "租约编号": number,
                "任务类型": task_type or f"{code} 额度租约",
                "分配时间": now.date().isoformat(),
                "过期时间": (now + timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
                "负责人": actor or quota.get("负责人", "租约调度器"),
                "空间编号": code,
                "额度占用": requested,
                "申请额度": requested,
                "额度申请幂等键": request_key,
                "关联配额": quota.get("配额编号"),
                "关联审批": quota.get("当前审批编号"),
                "关联调整单": latest_adjustment.get("调整单号") if latest_adjustment else None,
                "额度核验": "已核实",
                "附注": "新租约关联已核实额度；执行组已划拨额度不重复占用",
                "events": [
                    ledger_event(
                        "租约关联额度",
                        f"租约 {number} 占用 {requested} 次；占用前可用 {available}",
                        空间编号=code,
                        额度占用=requested,
                    )
                ],
            }
            leases.append(lease)
            self.recompute_quota(quota, tables[ADJUSTMENT_MODULE], leases)

            for delegation in tables[DELEGATION_MODULE]:
                if (
                    delegation.get("status") == "有效"
                    and code in self.authorized_spaces(delegation)
                    and QUOTA_LEASE in self.authorized_operations(delegation)
                ):
                    delegation.setdefault("台账事件", []).append(
                        ledger_event(
                            "新租约关联额度",
                            f"租约 {number} 占用 {requested}；{code} 剩余可用 {quota.get('可用额度')}",
                            租约编号=number,
                            额度占用=requested,
                        )
                    )
                    break
        return {"lease": lease, "quota": quota, "replayed": False}

    # ---------- 看板与测试场景 ----------

    def console_snapshot(self) -> dict[str, Any]:
        return {
            "namespaces": store.rows(NAMESPACE_MODULE),
            "quotas": store.rows(QUOTA_MODULE),
            "delegations": store.rows(DELEGATION_MODULE),
            "adjustments": store.rows(ADJUSTMENT_MODULE),
            "leases": [
                row for row in store.rows(LEASE_MODULE)
                if row.get("空间编号")
            ],
        }

    def reset_demo_scenario(self) -> dict[str, Any]:
        modules = (
            NAMESPACE_MODULE,
            QUOTA_MODULE,
            DELEGATION_MODULE,
            ADJUSTMENT_MODULE,
            LEASE_MODULE,
        )
        with store.multi_edit(*modules) as tables:
            for module in modules:
                tables[module] = copy.deepcopy(SEED_ROWS.get(module, []))
        return self.console_snapshot()


workflow = DelegationWorkflow()


class QuotaDelegationService(BaseModuleService):
    MODULE = DELEGATION_MODULE
    ENTITY = "限额委派单"
    LIST_FIELDS = [
        "委派单号",
        "空间编号",
        "空间名称",
        "被委派人",
        "授权人",
        "授权操作",
        "状态",
        "生效时间",
        "撤销时间",
        "附注",
    ]
    REQUIRED_FIELDS = ["委派单号", "空间编号", "被委派人"]
    STATUS_ORDER = ["草稿", "待生效", "有效", "已撤销"]
    ACTION_RULES = {
        "提交委派": "待生效",
        "生效委派": "有效",
        "撤销委派": "已撤销",
    }
    NEGATIVE_ACTIONS: list[str] = []

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        context = context or {}
        if action == "撤销委派":
            entry = workflow.revoke_delegation(
                entry_id,
                actor=context.get("actor", "管理员"),
                reason=context.get("reason"),
            )
            return entry, (
                f"限额委派单 {entry.get('委派单号')} 已撤销；"
                "撤销前已生效的调整继续保留原审批依据"
            )
        if action == "生效委派":
            with store.edit(self.MODULE):
                entry = store.find(self.MODULE, entry_id)
                if entry is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                entry["status"] = "有效"
                entry["pending"] = False
                entry["生效时间"] = entry.get("生效时间") or now_iso()
                entry.setdefault("台账事件", []).append(ledger_event("委派生效", "工作台手动生效"))
            return entry, f"限额委派单 {entry.get('委派单号')} 已生效"
        return super().run_action(entry_id, action, context)


class QuotaAdjustmentService(BaseModuleService):
    MODULE = ADJUSTMENT_MODULE
    ENTITY = "额度调整单"
    LIST_FIELDS = [
        "调整单号",
        "审批编号",
        "空间编号",
        "申请人",
        "原额度",
        "目标额度",
        "审批状态",
        "执行组",
        "实际分配数",
        "台账回写状态",
        "附注",
    ]
    REQUIRED_FIELDS = ["调整单号", "空间编号", "申请人", "目标额度"]
    STATUS_ORDER = ["待确认", "已生效", "已拒绝", "已撤回"]
    ACTION_RULES = {
        "配额确认": "已生效",
        "提交确认": "待确认",
        "撤回调整": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回调整"]

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "配额确认":
            adjustment = workflow.confirm_adjustment(entry_id)
            return adjustment, (
                f"调整单 {adjustment.get('调整单号')} 已通过配额确认，"
                "配额和委派台账已原子回写"
            )
        return super().run_action(entry_id, action, context)
