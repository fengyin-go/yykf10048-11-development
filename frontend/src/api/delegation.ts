import { fetchJson, request } from './client'

export type DelegationRow = {
  id: number
  委派单号: string
  空间编号: string
  空间名称?: string
  被委派人: string
  授权人?: string
  授权操作: string[]
  状态: string
  生效时间?: string | null
  撤销时间?: string | null
  撤销原因?: string | null
  台账事件?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export type QuotaRow = {
  id: number
  空间编号: string
  配额编号?: string
  配额名称: string
  最大调用: number | string
  剩余额度?: number | string
  已分配额度?: number | string
  租约占用额度?: number | string
  可用额度?: number | string
  原审批编号?: string
  当前审批编号?: string
  当前委派单号?: string | null
  审批链?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export type AdjustmentRow = {
  id: number
  调整单号: string
  审批编号: string
  空间编号: string
  申请人: string
  原额度: number
  目标额度: number
  调整增量?: number
  审批状态: string
  送达状态: string
  分配状态: string
  执行组?: string
  实际分配数?: number
  回执编号?: string | null
  台账回写状态?: string
  events?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export type LeaseRow = {
  id: number
  租约编号: string
  空间编号: string
  额度占用?: number
  状态: string
  [key: string]: unknown
}

export type ConsoleSnapshot = {
  namespaces: Array<Record<string, unknown>>
  quotas: QuotaRow[]
  delegations: DelegationRow[]
  adjustments: AdjustmentRow[]
  leases: LeaseRow[]
}

export type ActionResponse<T = Record<string, unknown>> = {
  ok: boolean
  message: string
  entry?: T | null
  data?: Record<string, unknown> | null
}

const BASE = '/api/quota_delegation'

export function loadDelegationConsole(): Promise<ConsoleSnapshot> {
  return fetchJson<ConsoleSnapshot>(`${BASE}/console`)
}

async function postAction<T = Record<string, unknown>>(
  path: string,
  body: Record<string, unknown>,
): Promise<ActionResponse<T>> {
  const response = await request(`${BASE}${path}`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  const payload = (await response.json().catch(() => null)) as ActionResponse<T> | null
  if (!response.ok || !payload || payload.ok === false) {
    throw new Error(payload?.message || `接口返回 ${response.status}，操作未完成`)
  }
  return payload
}

export function resetDelegationScenario() {
  return postAction('/reset', {})
}

export function createDelegation(body: {
  space_code: string
  delegatee: string
  grantor?: string
  delegation_no?: string
  operations?: string[]
  remark?: string
}) {
  return postAction<DelegationRow>('/delegations', body)
}

export function revokeDelegation(ref: string | number, actor = '管理员', reason?: string) {
  return postAction<DelegationRow>(`/delegations/${encodeURIComponent(String(ref))}/revoke`, {
    actor,
    reason,
  })
}

export function appointSuccessor(body: {
  space_code: string
  successor: string
  grantor?: string
  delegation_no?: string
}) {
  return postAction<DelegationRow>('/successors', body)
}

export function requestAdjustment(body: {
  space_code: string
  actor: string
  target_limit: number
  delegation_ref?: string
  approval_no?: string
  adjustment_no?: string
  group?: string
  reason?: string
}) {
  return postAction<AdjustmentRow>('/adjustments', body)
}

export function confirmAdjustment(ref: string | number) {
  return postAction<AdjustmentRow>(`/adjustments/${encodeURIComponent(String(ref))}/confirm`, {
    confirmer: '配额确认接口',
  })
}

export function recordGroupEvent(
  ref: string | number,
  event: 'dispatch' | 'start_allocation' | 'disconnect' | 'reconnect',
  extra: { group?: string; detail?: string; actor?: string } = {},
) {
  return postAction<AdjustmentRow>(
    `/adjustments/${encodeURIComponent(String(ref))}/group-events`,
    { event, ...extra },
  )
}

export function reportGroupReceipt(
  ref: string | number,
  body: { allocated: number; actor: string; receipt_no?: string; note?: string },
) {
  return postAction<{ adjustment: AdjustmentRow; quota: QuotaRow }>(
    `/adjustments/${encodeURIComponent(String(ref))}/receipts`,
    body,
  )
}

export function createQuotaLease(body: {
  space_code: string
  requested_quota: number
  lease_no?: string
  actor?: string
  task_type?: string
}) {
  return postAction<{ lease: LeaseRow; quota: QuotaRow }>('/leases', body)
}
