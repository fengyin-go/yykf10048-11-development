"""限额委派验收场景：覆盖跨空间越权、撤销后重放、迟到回执和租约额度去重。"""
from __future__ import annotations

import pytest

from app.routers.delegation import (
    AdjustmentRequestPayload,
    ConfirmPayload,
    request_adjustment as api_request_adjustment,
    confirm_adjustment as api_confirm_adjustment,
)
from app.services import SERVICES
from app.services.delegation import (
    DelegationPermissionError,
    WorkflowError,
    find_row,
    workflow,
)
from app.store import store


@pytest.fixture(autouse=True)
def reset_delegation_scenario():
    workflow.reset_demo_scenario()
    yield


def quota(space_code: str) -> dict:
    return workflow.find_quota(space_code)


def adjustment(ref: str | int) -> dict:
    return workflow.find_adjustment(ref)


def test_s2_original_50_still_maps_to_original_approval():
    q2 = quota("S2")
    assert int(q2["最大调用"]) == 50
    assert int(q2["可用额度"]) == 50
    assert q2["原审批编号"] == "APR-S2-ORIG-50"
    assert q2["审批链"][0]["审批编号"] == "APR-S2-ORIG-50"

    delegation = workflow.find_delegation("DEL-S2-JIA-001")
    assert delegation["被委派人"] == "甲"
    assert delegation["status"] == "有效"
    assert workflow.authorized_spaces(delegation) == ["S2"]


def test_jia_s2_delegation_is_rejected_for_s3():
    with pytest.raises(DelegationPermissionError) as exc_info:
        workflow.request_adjustment(
            space_code="S3",
            actor="甲",
            target_limit=40,
            delegation_ref="DEL-S2-JIA-001",
        )

    message = str(exc_info.value)
    assert "越权拒绝" in message
    assert "S3" in message
    assert "DEL-S2-JIA-001" in message
    assert "S2" in message

    # 越权操作不得产生调整单或改变 S3 原有 30 次额度。
    assert int(quota("S3")["最大调用"]) == 30
    assert len(store.rows("quota_adjustment")) == 2


def test_delegation_operation_scope_is_enforced():
    delegation = workflow.create_delegation(
        space_code="S4",
        delegatee="丙",
        delegation_no="DEL-S4-BING-001",
        operations=["quota.adjust"],
    )
    assert delegation["授权操作"] == ["quota.adjust"]

    workflow.authorize(actor="丙", space_code="S4", operation="quota.adjust")
    with pytest.raises(DelegationPermissionError, match="未授权操作 quota.receipt"):
        workflow.authorize(actor="丙", space_code="S4", operation="quota.receipt")

    with pytest.raises(DelegationPermissionError, match="没有.*有效限额委派"):
        workflow.authorize(actor="S2 空间登记负责人", space_code="S2", operation="quota.adjust")


def test_full_revocation_late_receipt_and_lease_flow():
    # 1. 甲凭 S2 委派申请把原 50 调到 60；确认前配额仍为 50。
    raised = workflow.request_adjustment(
        space_code="S2",
        actor="甲",
        target_limit=60,
        delegation_ref="DEL-S2-JIA-001",
        adjustment_no="QADJ-S2-RAISE-60",
        approval_no="APR-S2-RAISE-60",
        group="异地执行组",
        reason="S2 新增 10 次额度",
    )
    assert raised["id"] == 3
    assert raised["原额度"] == 50
    assert raised["目标额度"] == 60
    assert raised["调整增量"] == 10
    assert raised["审批状态"] == "待确认"
    assert int(quota("S2")["最大调用"]) == 50

    # 2. 配额配置的「配额确认」接口核对委派单和空间归属，然后回写台账。
    updated_quota, message = SERVICES["quota"].run_action(1, "配额确认", {})
    assert updated_quota["最大调用"] == 60
    assert "配额确认通过" in message
    assert updated_quota["原审批编号"] == "APR-S2-ORIG-50"
    assert "APR-S2-ORIG-50" in updated_quota["审批依据"]
    assert "APR-S2-RAISE-60" in updated_quota["审批依据"]
    assert [item["审批编号"] for item in updated_quota["审批链"]] == [
        "APR-S2-ORIG-50",
        "APR-S2-RAISE-60",
    ]

    raised = adjustment("APR-S2-RAISE-60")
    assert raised["审批状态"] == "已生效"
    assert raised["台账回写状态"] == "已回写"
    jia_ledger = workflow.find_delegation("DEL-S2-JIA-001")["台账事件"]
    assert any(
        event["事件"] == "调整结果回写台账" and "60" in event["详情"]
        for event in jia_ledger
    )

    # 3. 批准送达异地执行组；组内开始分配后断线，此时迟到回执尚未核对。
    workflow.dispatch_to_group(raised["id"], group="异地执行组")
    workflow.record_group_event(raised["id"], "start_allocation")
    workflow.record_group_event(raised["id"], "disconnect")
    raised = adjustment(raised["id"])
    assert raised["送达状态"] == "已断线"
    assert raised["分配状态"] == "已断线"
    q2 = quota("S2")
    assert q2["已分配额度"] == 0
    assert int(q2["可用额度"]) == 60

    # 4. 管理员撤销甲在 S2 的委派；已生效调整和原审批依据不受影响。
    revoked = workflow.revoke_delegation(
        "DEL-S2-JIA-001",
        actor="管理员",
        reason="甲不再负责 S2",
    )
    assert revoked["status"] == "已撤销"
    assert revoked["撤销人"] == "管理员"
    assert workflow.find_delegation("DEL-S2-JIA-001")["status"] == "已撤销"
    raised = adjustment("APR-S2-RAISE-60")
    assert raised["审批状态"] == "已生效"
    assert raised["审批编号"] == "APR-S2-RAISE-60"
    assert int(quota("S2")["最大调用"]) == 60
    assert any(event["事件"] == "委派撤销联动" for event in raised["events"])

    # 5. 用撤销的委派再次送审同一已生效调整：只识别旧的生效调整，不新增。
    replay = workflow.request_adjustment(
        space_code="S2",
        actor="甲",
        target_limit=60,
        delegation_ref="DEL-S2-JIA-001",
        approval_no="APR-S2-RAISE-60",
    )
    assert replay["_replayed"] is True
    assert replay["审批状态"] == "已生效"
    assert replay["调整单号"] == "QADJ-S2-RAISE-60"
    assert len(store.rows("quota_adjustment")) == 3
    assert int(quota("S2")["最大调用"]) == 60

    # 撤销委派不能借新目标再次送审。
    with pytest.raises(DelegationPermissionError, match="只认已经生效的调整"):
        workflow.request_adjustment(
            space_code="S2",
            actor="甲",
            target_limit=70,
            delegation_ref="DEL-S2-JIA-001",
            approval_no="APR-S2-RAISE-70",
        )
    assert not any(
        row.get("审批编号") == "APR-S2-RAISE-70"
        for row in store.rows("quota_adjustment")
    )

    # 6. 接班人乙取得 S2 新委派；乙原有的 S3 委派仍可独立办理其他空间。
    successor_s2 = workflow.appoint_successor(
        space_code="S2",
        successor="乙",
        delegation_no="DEL-S2-YI-002",
    )
    assert successor_s2["status"] == "有效"
    assert "quota.receipt" in successor_s2["授权操作"]
    yi_s3 = workflow.find_delegation("DEL-S3-YI-001")
    authorized_s3 = workflow.authorize(
        actor="乙", space_code="S3", operation="quota.adjust"
    )
    assert authorized_s3["委派单号"] == yi_s3["委派单号"]

    s3_adjustment = workflow.request_adjustment(
        space_code="S3",
        actor="乙",
        target_limit=35,
        delegation_ref="DEL-S3-YI-001",
        approval_no="APR-S3-RAISE-35",
    )
    assert s3_adjustment["审批状态"] == "待确认"
    q3, _ = SERVICES["quota"].run_action(2, "配额确认", {})
    assert int(q3["最大调用"]) == 35
    assert q3["原审批编号"] == "APR-S3-ORIG-30"
    assert int(quota("S2")["最大调用"]) == 60

    # 7. 执行组重连并给出实际占用 6；接班人按已分配数更新 S2 可用额。
    workflow.record_group_event(raised["id"], "reconnect")
    receipt = workflow.report_group_usage(
        raised["id"],
        allocated=6,
        actor="乙",
        receipt_no="RCP-S2-60-001",
        note="组内重连后回报实际占用 6",
    )
    q2 = quota("S2")
    assert receipt["实际分配数"] == 6
    assert q2["已分配额度"] == 6
    assert q2["租约占用额度"] == 0
    assert int(q2["可用额度"]) == 54
    assert int(q2["剩余额度"]) == 54
    assert any(
        event["事件"] == "迟到使用回执回写"
        for event in workflow.find_delegation("DEL-S2-YI-002")["台账事件"]
    )
    assert any(
        event["事件"] == "迟到使用回执回写"
        for event in workflow.find_delegation("DEL-S2-JIA-001")["台账事件"]
    )

    # 同一使用回执迟到/重复提交必须幂等，不能重复扣减。
    duplicate_receipt = workflow.report_group_usage(
        raised["id"],
        allocated=6,
        actor="乙",
        receipt_no="RCP-S2-60-001",
    )
    assert duplicate_receipt["_replayed"] is True
    q2 = quota("S2")
    assert q2["已分配额度"] == 6
    assert int(q2["可用额度"]) == 54

    # 8. 更新后的 S2 上，新租约只关联剩余的已核实额度，不重复占用已发额度。
    lease_result = workflow.create_lease_application(
        space_code="S2",
        requested_quota=2,
        lease_no="LEASE-S2-NEW-001",
        actor="租约调度器",
    )
    lease = lease_result["lease"]
    q2 = quota("S2")
    assert lease["空间编号"] == "S2"
    assert lease["额度占用"] == 2
    assert lease["额度核验"] == "已核实"
    assert q2["已分配额度"] == 6
    assert q2["租约占用额度"] == 2
    assert int(q2["可用额度"]) == 52
    stored_lease = store.find("lease", lease["id"])
    assert stored_lease is not None
    assert stored_lease["租约编号"] == "LEASE-S2-NEW-001"
    assert stored_lease["空间编号"] == "S2"

    # 超过剩余可用额的新租约必须拒绝，且不落租约。
    with pytest.raises(WorkflowError, match="额度不足"):
        workflow.create_lease_application(
            space_code="S2",
            requested_quota=53,
            lease_no="LEASE-S2-EXCESS",
        )
    assert find_row(store.rows("lease"), "LEASE-S2-EXCESS", ["租约编号"]) is None
    assert int(quota("S2")["可用额度"]) == 52

    # 同一租约编号重复申请不能再次占用。
    repeated_lease = workflow.create_lease_application(
        space_code="S2",
        requested_quota=2,
        lease_no="LEASE-S2-NEW-001",
    )
    assert repeated_lease["replayed"] is True
    assert len([row for row in store.rows("lease") if row.get("空间编号") == "S2"]) == 1
    assert int(quota("S2")["可用额度"]) == 52

    # S3 的租约使用 S3 自己的 35 额度，不影响 S2。
    s3_lease = workflow.create_lease_application(
        space_code="S3",
        requested_quota=5,
        lease_no="LEASE-S3-NEW-001",
    )
    assert s3_lease["lease"]["空间编号"] == "S3"
    q3 = quota("S3")
    assert int(q3["最大调用"]) == 35
    assert int(q3["可用额度"]) == 30
    assert int(quota("S2")["可用额度"]) == 52


def test_dedicated_action_contract_returns_ok_false_for_cross_space():
    denied = api_request_adjustment(
        AdjustmentRequestPayload(
            space_code="S3",
            actor="甲",
            target_limit=40,
            delegation_ref="DEL-S2-JIA-001",
        )
    )
    assert denied.ok is False
    assert "越权拒绝" in denied.message

    accepted = api_request_adjustment(
        AdjustmentRequestPayload(
            space_code="S2",
            actor="甲",
            target_limit=60,
            delegation_ref="DEL-S2-JIA-001",
            approval_no="APR-API-S2-60",
        )
    )
    assert accepted.ok is True
    assert accepted.entry is not None
    assert accepted.entry["审批状态"] == "待确认"

    confirmed = api_confirm_adjustment(accepted.entry["id"], ConfirmPayload())
    assert confirmed.ok is True
    assert confirmed.entry is not None
    assert confirmed.entry["审批状态"] == "已生效"
    assert int(quota("S2")["最大调用"]) == 60


def test_generic_modules_are_registered_and_listable():
    delegation_service = SERVICES["quota_delegation"]
    adjustment_service = SERVICES["quota_adjustment"]
    delegation_items, delegation_total = delegation_service.list_entries(size=50)
    adjustment_items, adjustment_total = adjustment_service.list_entries(size=50)
    assert delegation_total >= 2
    assert adjustment_total >= 2
    assert any(item["委派单号"] == "DEL-S2-JIA-001" for item in delegation_items)
    assert any(item["审批编号"] == "APR-S2-ORIG-50" for item in adjustment_items)


def test_generic_delegation_lifecycle_action_persists():
    service = SERVICES["quota_delegation"]
    entry, missing = service.create_entry({
        "委派单号": "DEL-S2-GENERIC-001",
        "空间编号": "S2",
        "被委派人": "测试接班人",
        "授权操作": ["quota.adjust"],
    })
    assert missing == []
    assert entry is not None
    assert entry["status"] == "草稿"

    submitted, message = service.run_action(entry["id"], "提交委派", {})
    assert submitted is not None and submitted["status"] == "待生效"
    assert "提交" in message or "委派" in message

    activated, message = service.run_action(entry["id"], "生效委派", {})
    assert activated is not None and activated["status"] == "有效"
    persisted = workflow.find_delegation("DEL-S2-GENERIC-001")
    assert persisted["status"] == "有效"
    assert persisted["被委派人"] == "测试接班人"
