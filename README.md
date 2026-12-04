# 租约调度网关

接收执行请求，按任务类型分配带过期时间的租约并核对抗体回执与超时回收。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 接收端点 | `endpoint` | 接收端点 | 端点地址、协议类型、认证方式 |
| 租约分配 | `lease` | 租约 | 租约编号、任务类型、分配时间 |
| 回执核验 | `callback` | 回执 | 回执编号、关联租约、回执状态 |
| 超时回收 | `timeout` | 超时回收 | 租约编号、超时时长、回收时间 |
| 队列管理 | `queue` | 队列 | 队列名称、最大长度、当前积压 |
| 重试策略 | `retry` | 重试策略 | 策略名称、最大次数、退避间隔 |
| 流量控制 | `throttle` | 流量控制 | 控制名称、窗口时长、请求上限 |
| 执行器状态 | `worker` | 执行器 | 执行器编号、运行状态、当前任务 |
| 路由规则 | `routing` | 路由规则 | 规则名称、匹配条件、目标队列 |
| 审计日志 | `audit` | 审计日志 | 事件时间、事件类型、租约编号 |
| 黑名单 | `blacklist` | 黑名单 | 来源标识、封禁原因、封禁时间 |
| 配额配置 | `quota` | 配额 | 配额名称、周期类型、最大调用、可用额度、原审批编号 |
| 限额委派 | `quota_delegation` | 限额委派单 | 委派单号、授权空间、被委派人、授权操作、状态、台账事件 |
| 额度调整单 | `quota_adjustment` | 额度调整单 | 调整单号、审批编号、空间、原额度/目标额度、执行组回执 |
| 定时任务 | `schedule` | 定时任务 | 任务名称、cron表达式、上次执行 |
| 依赖检查 | `dependency` | 依赖检查 | 检查名称、前置任务、超时阈值 |
| 优雅停服 | `drain` | 优雅停服 | 停服时间、排空窗口、未完成任务 |
| 告警规则 | `alert` | 告警规则 | 规则名称、监控指标、告警阈值 |
| 检查点 | `checkpoint` | 检查点 | 检查点名称、快照时间、恢复位置 |
| 死信队列 | `deadletter` | 死信 | 死信编号、原始队列、失败原因 |
| 命名空间 | `namespace` | 命名空间 | 空间编号、空间名称、隔离级别、资源限制、负责人、额度管理权限 |
| 熔断规则 | `circuit` | 熔断规则 | 规则名称、失败阈值、半开探测 |

## 限额委派验收流程

前端导航中的「限额委派」对应 `/quota_delegation` 专用控制台；后端领域逻辑位于
`backend/app/services/delegation.py`，专用接口前缀为 `/api/quota_delegation`。

- 授权只认 `quota_delegation` 中状态为「有效」的委派单，核对被委派人、授权空间和授权操作；
  `namespace.负责人` 仅作登记，不能限制或授予跨空间操作。
- 配额配置仍可通过统一动作 `POST /api/quota/{quota_id}/actions`，动作名 `配额确认`
  进入同一套核对流程；也可调用 `POST /api/quota_delegation/quota-confirm`。
- 标准验收链路：
  1. `POST /api/quota_delegation/adjustments`：甲凭 `DEL-S2-JIA-001` 申请 S2 50→60。
  2. `POST /api/quota/1/actions`（`{"action":"配额确认"}`）：核对委派与 S2 归属，配额更新为 60，
     审批链保留 `APR-S2-ORIG-50` 和 `APR-S2-RAISE-60`，结果回写委派台账。
  3. `POST /adjustments/{id}/group-events`：依次 `dispatch`、`start_allocation`、`disconnect`。
  4. `POST /delegations/DEL-S2-JIA-001/revoke`：撤销甲的 S2 委派；已生效调整不回滚。
  5. 用同一撤销委派重复送审同一 60 审批时，只返回已生效调整；新的 70 调整按越权/失效拒绝。
  6. `POST /successors` 为乙建立 `DEL-S2-YI-002`；乙原有的 `DEL-S3-YI-001` 仍可独立办理 S3。
  7. `POST /adjustments/{id}/group-events`（`reconnect`）后，
     `POST /adjustments/{id}/receipts` 上报实际占用（例如 6），S2 可用额按
     `60 - 执行组已分配 6 - 新租约占用` 重算。
  8. `POST /leases` 为 S2 新租约关联剩余额度；已发给执行组的 6 次不会再次作为新租约占用。

`backend/tests/test_quota_delegation.py` 用独立临时 SQLite 数据库覆盖上述完整链路和幂等行为。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
