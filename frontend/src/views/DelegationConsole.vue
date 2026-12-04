<template>
  <section class="page delegation-console" data-testid="delegation-console">
    <header class="page-head">
      <div>
        <h2>命名空间限额委派</h2>
        <p class="page-desc">
          委派单是跨空间额度调整的唯一授权依据：配额确认同时核对委派单、配额配置和空间归属；
          撤销委派不影响已生效调整，执行组迟到回执按实际占用核对，新租约只使用剩余额度。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="refresh-console" type="button" :disabled="loading" @click="reload">
          {{ loading ? '加载中…' : '刷新台账' }}
        </button>
        <button class="btn primary" data-testid="reset-scenario" type="button" :disabled="Boolean(busyId)" @click="resetScenario">
          重置 S2/S3 验收场景
        </button>
      </div>
    </header>

    <div v-if="successMessage" class="message ok" role="status" data-testid="success-message">{{ successMessage }}</div>
    <div v-if="errorMessage" class="message err" role="alert" data-testid="error-message">{{ errorMessage }}</div>

    <div class="stat-row">
      <article v-for="q in quotaCards" :key="String(q.id)" class="stat-card" :data-space="String(q.空间编号)">
        <span class="stat-label">{{ q.空间编号 }} · {{ q.配额名称 }}</span>
        <strong class="stat-value">{{ q.可用额度 ?? q.剩余额度 ?? '—' }}</strong>
        <span class="stat-sub">上限 {{ q.最大调用 }} · 执行组已分配 {{ q.已分配额度 ?? 0 }} · 租约占用 {{ q.租约占用额度 ?? 0 }}</span>
      </article>
      <article class="stat-card">
        <span class="stat-label">有效委派单</span>
        <strong class="stat-value">{{ activeDelegationCount }}</strong>
        <span class="stat-sub">已撤销 {{ revokedDelegationCount }} 单</span>
      </article>
      <article class="stat-card">
        <span class="stat-label">已生效调整</span>
        <strong class="stat-value">{{ effectiveAdjustmentCount }}</strong>
        <span class="stat-sub">原审批依据全程保留</span>
      </article>
    </div>

    <section class="panel">
      <h3>空间配额与审批依据</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>空间</th><th>配额编号</th><th>上限</th><th>可用额</th>
              <th>执行组已分配</th><th>租约占用</th><th>原审批</th><th>当前审批</th><th>当前委派</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="q in snapshot?.quotas ?? []" :key="String(q.id)" :data-testid="`quota-row-${q.空间编号}`">
              <td>{{ q.空间编号 }}</td>
              <td>{{ q.配额编号 ?? '—' }}</td>
              <td>{{ q.最大调用 }}</td>
              <td><strong>{{ q.可用额度 ?? q.剩余额度 }}</strong></td>
              <td>{{ q.已分配额度 ?? 0 }}</td>
              <td>{{ q.租约占用额度 ?? 0 }}</td>
              <td>{{ q.原审批编号 ?? '—' }}</td>
              <td>{{ q.当前审批编号 ?? '—' }}</td>
              <td>{{ q.当前委派单号 ?? '无有效委派' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <div class="console-grid">
      <section class="panel">
        <h3>新增限额委派单</h3>
        <form class="form-grid" @submit.prevent="submitCreateDelegation">
          <label class="field">
            <span>授权空间</span>
            <select v-model="createForm.space_code" data-testid="create-delegation-space">
              <option value="S2">S2 核心命名空间</option>
              <option value="S3">S3 协作命名空间</option>
              <option value="S4">S4 待确认空间</option>
            </select>
          </label>
          <label class="field">
            <span>被委派人</span>
            <input v-model="createForm.delegatee" data-testid="create-delegation-person" required />
          </label>
          <label class="field">
            <span>委派单号（可空）</span>
            <input v-model="createForm.delegation_no" placeholder="自动生成" />
          </label>
          <fieldset class="field operation-checks">
            <legend>授权操作</legend>
            <label v-for="op in operationOptions" :key="op.value" class="check-label">
              <input v-model="createForm.operations" type="checkbox" :value="op.value" />
              {{ op.label }}
            </label>
          </fieldset>
          <div class="form-actions">
            <button class="btn primary" data-testid="submit-create-delegation" type="submit" :disabled="busyId === 'create-delegation'">
              {{ busyId === 'create-delegation' ? '提交中…' : '登记并生效' }}
            </button>
          </div>
        </form>
      </section>

      <section class="panel">
        <h3>撤销后指派接班人</h3>
        <form class="form-grid" @submit.prevent="submitSuccessor">
          <label class="field">
            <span>接管空间</span>
            <select v-model="successorForm.space_code" data-testid="successor-space">
              <option value="S2">S2</option>
              <option value="S3">S3</option>
            </select>
          </label>
          <label class="field">
            <span>接班人</span>
            <input v-model="successorForm.successor" data-testid="successor-person" required />
          </label>
          <label class="field">
            <span>新委派单号</span>
            <input v-model="successorForm.delegation_no" data-testid="successor-no" required />
          </label>
          <div class="form-actions">
            <button class="btn primary" data-testid="submit-successor" type="submit" :disabled="busyId === 'successor'">
              {{ busyId === 'successor' ? '办理中…' : '建立接班人委派' }}
            </button>
          </div>
          <p class="hint">新委派只覆盖选定空间和额度操作；甲已撤销的 S2 委派不能继续送审。</p>
        </form>
      </section>

      <section class="panel wide">
        <h3>提交额度调整（按委派归属核对）</h3>
        <form class="form-grid" @submit.prevent="submitAdjustment">
          <label class="field">
            <span>目标空间</span>
            <select v-model="adjustForm.space_code" data-testid="adjust-space">
              <option value="S2">S2</option>
              <option value="S3">S3</option>
            </select>
          </label>
          <label class="field">
            <span>办理人</span>
            <input v-model="adjustForm.actor" data-testid="adjust-actor" required />
          </label>
          <label class="field">
            <span>调到额度</span>
            <input v-model.number="adjustForm.target_limit" type="number" min="0" data-testid="adjust-target" required />
          </label>
          <label class="field">
            <span>委派单号</span>
            <input v-model="adjustForm.delegation_ref" data-testid="adjust-delegation-no" required />
          </label>
          <label class="field">
            <span>调整单号</span>
            <input v-model="adjustForm.adjustment_no" />
          </label>
          <label class="field">
            <span>审批编号</span>
            <input v-model="adjustForm.approval_no" />
          </label>
          <label class="field">
            <span>执行组</span>
            <input v-model="adjustForm.group" />
          </label>
          <div class="form-actions">
            <button class="btn primary" data-testid="submit-adjustment" type="submit" :disabled="busyId === 'adjustment'">
              {{ busyId === 'adjustment' ? '送审中…' : '提交额度调整' }}
            </button>
          </div>
        </form>
        <p class="hint">可将上方表单保持为甲 / S2 / 60 / DEL-S2-JIA-001，在撤销后重复提交同一审批，验证只识别已生效调整。</p>
      </section>

      <section class="panel wide">
        <h3>新租约申请关联已核实额度</h3>
        <form class="form-grid" @submit.prevent="submitLease">
          <label class="field">
            <span>空间</span>
            <select v-model="leaseForm.space_code" data-testid="lease-space">
              <option value="S2">S2</option>
              <option value="S3">S3</option>
            </select>
          </label>
          <label class="field">
            <span>申请额度数</span>
            <input v-model.number="leaseForm.requested_quota" type="number" min="1" data-testid="lease-amount" required />
          </label>
          <label class="field">
            <span>租约编号</span>
            <input v-model="leaseForm.lease_no" data-testid="lease-no" required />
          </label>
          <label class="field">
            <span>申请人/调度器</span>
            <input v-model="leaseForm.actor" />
          </label>
          <div class="form-actions">
            <button class="btn primary" data-testid="submit-lease" type="submit" :disabled="busyId === 'lease'">
              {{ busyId === 'lease' ? '关联中…' : '申请并关联额度' }}
            </button>
          </div>
        </form>
      </section>
    </div>

    <section class="panel">
      <h3>限额委派台账</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>委派单号</th><th>空间</th><th>被委派人</th><th>授权操作</th><th>状态</th>
              <th>生效时间</th><th>撤销信息</th><th>台账</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in snapshot?.delegations ?? []" :key="String(row.id)" :data-testid="`delegation-row-${row.委派单号}`" :data-status="row.status">
              <td>{{ row.委派单号 }}</td>
              <td>{{ row.空间编号 }}</td>
              <td>{{ row.被委派人 }}</td>
              <td>{{ operationText(row.授权操作) }}</td>
              <td><span class="status-pill" :class="statusClass(String(row.status))">{{ row.status }}</span></td>
              <td>{{ row.生效时间 ?? '—' }}</td>
              <td>
                <template v-if="row.status === '已撤销'">
                  {{ row.撤销时间 ?? '—' }}<br />{{ row.撤销原因 ?? '' }}（{{ row.撤销人 ?? '管理员' }}）
                </template>
                <template v-else>—</template>
              </td>
              <td>
                <details class="event-details">
                  <summary>查看 {{ Array.isArray(row.台账事件) ? row.台账事件.length : 0 }} 条</summary>
                  <ul class="event-list">
                    <li v-for="(event, index) in row.台账事件 ?? []" :key="index">
                      <strong>{{ event['事件'] }}</strong>：{{ event['详情'] ?? '' }}
                    </li>
                  </ul>
                </details>
              </td>
              <td class="row-actions">
                <button
                  v-if="row.status === '有效'"
                  class="link danger"
                  :data-testid="`revoke-${row.委派单号}`"
                  type="button"
                  :disabled="busyId === `revoke-${row.id}`"
                  @click="revokeCurrent(row)"
                >撤销委派</button>
                <span v-else class="muted-text">已失效</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <h3>额度调整审批、执行组回执与租约占用</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>调整单/审批</th><th>空间</th><th>申请人</th><th>额度变化</th><th>确认状态</th>
              <th>执行组/送达</th><th>分配与回执</th><th>事件</th><th>操作与回执核对</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in snapshot?.adjustments ?? []" :key="String(row.id)" :data-testid="`adjustment-row-${row.调整单号}`" :data-status="row.审批状态">
              <td>
                {{ row.调整单号 }}<br /><span class="muted-text">{{ row.审批编号 }}</span>
              </td>
              <td>{{ row.空间编号 }}</td>
              <td>{{ row.申请人 }}</td>
              <td>{{ row.原额度 }} → {{ row.目标额度 }}（{{ Number(row.调整增量 ?? 0) > 0 ? '+' : '' }}{{ row.调整增量 ?? 0 }}）</td>
              <td><span class="status-pill" :class="statusClass(String(row.审批状态))">{{ row.审批状态 }}</span></td>
              <td>{{ row.执行组 || '—' }}<br /><span class="muted-text">{{ row.送达状态 }}</span></td>
              <td>
                {{ row.分配状态 }}<br />
                实际分配：{{ row.实际分配数 ?? 0 }}<br />
                <span class="muted-text">{{ row.回执编号 ?? '回执未到' }}</span>
              </td>
              <td>
                <details class="event-details">
                  <summary>查看 {{ Array.isArray(row.events) ? row.events.length : 0 }} 条</summary>
                  <ul class="event-list">
                    <li v-for="(event, index) in row.events ?? []" :key="index">
                      <strong>{{ event['事件'] }}</strong>：{{ event['详情'] ?? '' }}
                    </li>
                  </ul>
                </details>
              </td>
              <td class="row-actions action-cell">
                <button
                  v-if="row.审批状态 === '待确认'"
                  class="link"
                  :data-testid="`confirm-adjustment-${row.id}`"
                  type="button"
                  :disabled="busyId === `confirm-${row.id}`"
                  @click="execute(`confirm-${row.id}`, () => confirmAdjustment(row.id))"
                >配额确认</button>
                <button
                  v-if="row.审批状态 === '已生效' && row.送达状态 === '未送达'"
                  class="link"
                  :data-testid="`dispatch-${row.id}`"
                  type="button"
                  :disabled="busyId === `group-${row.id}`"
                  @click="execute(`group-${row.id}`, () => recordGroupEvent(row.id, 'dispatch', { group: '异地执行组' }))"
                >送达执行组</button>
                <button
                  v-if="row.审批状态 === '已生效' && ['已送达', '已断线', '已重连'].includes(String(row.送达状态)) && row.分配状态 === '未开始'"
                  class="link"
                  type="button"
                  :disabled="busyId === `group-${row.id}`"
                  @click="execute(`group-${row.id}`, () => recordGroupEvent(row.id, 'start_allocation'))"
                >开始分配</button>
                <button
                  v-if="row.分配状态 === '分配中'"
                  class="link danger"
                  type="button"
                  :disabled="busyId === `group-${row.id}`"
                  @click="execute(`group-${row.id}`, () => recordGroupEvent(row.id, 'disconnect'))"
                >模拟断线</button>
                <button
                  v-if="row.送达状态 === '已断线'"
                  class="link"
                  type="button"
                  :disabled="busyId === `group-${row.id}`"
                  @click="execute(`group-${row.id}`, () => recordGroupEvent(row.id, 'reconnect'))"
                >组内重连</button>
                <span v-if="row.审批状态 === '已生效'" class="receipt-cell">
                  <input
                    v-model.number="receiptAmounts[row.id]"
                    type="number"
                    min="0"
                    :placeholder="`实际数 ${row.实际分配数 ?? 0}`"
                    :data-testid="`receipt-amount-${row.id}`"
                  />
                  <button
                    class="link"
                    :data-testid="`report-receipt-${row.id}`"
                    type="button"
                    :disabled="busyId === `receipt-${row.id}`"
                    @click="submitReceipt(row)"
                  >核对回执</button>
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <footer class="page-foot">
      <span>数据由 FastAPI 事务写入 SQLite；所有拒绝均不改变已核实额度。</span>
      <span v-if="loading">正在刷新…</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  appointSuccessor,
  confirmAdjustment,
  createDelegation,
  createQuotaLease,
  loadDelegationConsole,
  recordGroupEvent,
  reportGroupReceipt,
  requestAdjustment,
  resetDelegationScenario,
  revokeDelegation,
  type AdjustmentRow,
  type ConsoleSnapshot,
  type DelegationRow,
} from '@/api/delegation'

const snapshot = ref<ConsoleSnapshot | null>(null)
const loading = ref(false)
const busyId = ref('')
const successMessage = ref('')
const errorMessage = ref('')
const receiptAmounts = reactive<Record<number, number>>({})

const operationOptions = [
  { value: 'quota.adjust', label: '额度调整' },
  { value: 'quota.receipt', label: '使用回执' },
  { value: 'quota.lease', label: '租约占用' },
  { value: 'quota.confirm', label: '配额确认' },
]

const operationLabels: Record<string, string> = {
  'quota.adjust': '额度调整',
  'quota.receipt': '使用回执核对',
  'quota.lease': '新租约额度占用',
  'quota.confirm': '配额确认',
}

const createForm = reactive({
  space_code: 'S2',
  delegatee: '甲',
  delegation_no: '',
  operations: ['quota.adjust', 'quota.receipt', 'quota.lease'] as string[],
})

const successorForm = reactive({
  space_code: 'S2',
  successor: '乙',
  delegation_no: 'DEL-S2-YI-002',
})

const adjustForm = reactive({
  space_code: 'S2',
  actor: '甲',
  target_limit: 60,
  delegation_ref: 'DEL-S2-JIA-001',
  adjustment_no: 'QADJ-S2-RAISE-60',
  approval_no: 'APR-S2-RAISE-60',
  group: '异地执行组',
  reason: '',
})

const leaseForm = reactive({
  space_code: 'S2',
  requested_quota: 2,
  lease_no: 'LEASE-S2-UI-001',
  actor: '租约调度器',
})

const quotaCards = computed(() =>
  (snapshot.value?.quotas ?? []).filter((q) => ['S2', 'S3', 'S4'].includes(String(q.空间编号))),
)
const activeDelegationCount = computed(
  () => (snapshot.value?.delegations ?? []).filter((d) => d.status === '有效').length,
)
const revokedDelegationCount = computed(
  () => (snapshot.value?.delegations ?? []).filter((d) => d.status === '已撤销').length,
)
const effectiveAdjustmentCount = computed(
  () => (snapshot.value?.adjustments ?? []).filter((a) => a.审批状态 === '已生效').length,
)

function operationText(operations: unknown): string {
  if (!Array.isArray(operations)) return String(operations ?? '—')
  return operations.map((op) => operationLabels[String(op)] ?? String(op)).join('、')
}

function statusClass(status: string): string {
  if (status === '有效' || status === '已生效' || status === '已确认') return 'status-ok'
  if (status === '已撤销' || status === '已拒绝' || status === '已撤回' || status === '已断线') {
    return 'status-bad'
  }
  return 'status-pending'
}

async function reload(): Promise<void> {
  loading.value = true
  errorMessage.value = ''
  try {
    snapshot.value = await loadDelegationConsole()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '台账读取失败'
  } finally {
    loading.value = false
  }
}

async function execute(busyKey: string, task: () => Promise<{ message: string }>): Promise<void> {
  busyId.value = busyKey
  successMessage.value = ''
  errorMessage.value = ''
  try {
    const result = await task()
    successMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    busyId.value = ''
  }
}

async function resetScenario(): Promise<void> {
  await execute('reset', () => resetDelegationScenario())
}

async function submitCreateDelegation(): Promise<void> {
  await execute('create-delegation', () =>
    createDelegation({
      space_code: createForm.space_code,
      delegatee: createForm.delegatee,
      delegation_no: createForm.delegation_no.trim() || undefined,
      operations: createForm.operations,
    }),
  )
}

async function submitSuccessor(): Promise<void> {
  await execute('successor', () =>
    appointSuccessor({
      space_code: successorForm.space_code,
      successor: successorForm.successor,
      delegation_no: successorForm.delegation_no.trim(),
    }),
  )
}

async function submitAdjustment(): Promise<void> {
  await execute('adjustment', () =>
    requestAdjustment({
      space_code: adjustForm.space_code,
      actor: adjustForm.actor,
      target_limit: Number(adjustForm.target_limit),
      delegation_ref: adjustForm.delegation_ref,
      adjustment_no: adjustForm.adjustment_no.trim() || undefined,
      approval_no: adjustForm.approval_no.trim() || undefined,
      group: adjustForm.group,
      reason: adjustForm.reason || undefined,
    }),
  )
}

async function submitLease(): Promise<void> {
  await execute('lease', () =>
    createQuotaLease({
      space_code: leaseForm.space_code,
      requested_quota: Number(leaseForm.requested_quota),
      lease_no: leaseForm.lease_no.trim(),
      actor: leaseForm.actor || undefined,
    }),
  )
}

function revokeCurrent(row: DelegationRow): void {
  void execute(`revoke-${row.id}`, () =>
    revokeDelegation(row.委派单号, '管理员', `工作台撤销 ${row.委派单号}`),
  )
}

function submitReceipt(row: AdjustmentRow): void {
  const allocated = Number(receiptAmounts[row.id] ?? row.实际分配数 ?? 0)
  void execute(`receipt-${row.id}`, () =>
    reportGroupReceipt(row.id, {
      allocated: Number.isFinite(allocated) && allocated >= 0 ? allocated : 0,
      actor: successorForm.successor || '乙',
      receipt_no: `RCP-UI-${row.id}-${Date.now()}`,
      note: '工作台重连后核对实际占用',
    }),
  )
}

onMounted(reload)
</script>

<style scoped>
.delegation-console {
  padding-bottom: 24px;
}
.stat-sub {
  display: block;
  margin-top: 6px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin: 16px 0;
}
.panel h3 {
  margin: 0 0 12px;
  font-size: 17px;
  color: #234236;
}
.console-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 14px;
}
.console-grid .wide {
  grid-column: 1 / -1;
}
.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
  align-items: end;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12px;
  color: var(--muted);
}
.field input,
.field select {
  width: 100%;
  min-height: 40px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px 10px;
  font: inherit;
  color: #192e27;
  background: #fff;
}
.operation-checks {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 10px;
  margin: 0;
}
.operation-checks legend {
  padding: 0 4px;
}
.check-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-right: 12px;
  color: #344e40;
  font-size: 13px;
}
.check-label input {
  width: auto;
  min-height: auto;
}
.form-actions {
  display: flex;
  align-items: end;
}
.hint {
  grid-column: 1 / -1;
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}
.message {
  border-radius: 8px;
  padding: 10px 14px;
  margin: 12px 0;
  font-size: 13px;
  line-height: 1.6;
}
.message.ok {
  background: #e7f6ec;
  border: 1px solid #b7e0c2;
  color: #166534;
}
.message.err {
  background: #fdecec;
  border: 1px solid #f3c2c2;
  color: #b42318;
}
.status-pill {
  display: inline-block;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 12px;
  white-space: nowrap;
}
.status-ok {
  background: #e7f6ec;
  color: #166534;
}
.status-bad {
  background: #fdecec;
  color: #b42318;
}
.status-pending {
  background: #fff4df;
  color: #9a6700;
}
.muted-text {
  color: var(--muted);
  font-size: 12px;
}
.muted-text,
.event-list {
  word-break: break-word;
}
.event-details summary {
  cursor: pointer;
  color: var(--brand);
  font-size: 12px;
  white-space: nowrap;
}
.event-list {
  max-width: 360px;
  max-height: 180px;
  overflow: auto;
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}
.action-cell {
  min-width: 260px;
  align-items: flex-start;
}
.receipt-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  flex-wrap: wrap;
}
.receipt-cell input {
  width: 78px;
  min-height: 32px;
  padding: 4px 6px;
  border: 1px solid #9eafa4;
  border-radius: 6px;
}
.link.danger {
  color: #b42318;
}
@media (max-width: 720px) {
  .console-grid {
    grid-template-columns: 1fr;
  }
  .panel {
    padding: 12px;
  }
  .form-grid {
    grid-template-columns: 1fr;
  }
}
</style>
