# 归账高可用故障演练与容灾验收报告（T07）

- **执行时间（UTC）**：`2026-12-02T02:47:11.599369+00:00`
- **演练依据**：《归账后续开发计划》第 5 章（H1–H4 与 5.1 故障演练标准）
- **总体结论**：4 / 4 项故障注入与容灾校验全部通过

## 1. 演练结果汇总

| 序号 | 演练项 | 目标标准 | 实测结果 | 结论 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | 双 API 停机切换（H1） | 停一台 API，< 60s 恢复，会话与账单可用 | 停 `api-1` 后 **1.0293s** 切至 `api-2`，会话保持，月报毛支出 `5050` 分一致 | PASS |
| 2 | Worker 宕机租约接管（H2） | 仅接管过期租约，旧持有者写回被拒绝，仅一份草稿 | `worker-1`（`claim_version=1`）过期后由 `worker-2`（`claim_version=2`）在 **0.0407s** 接管；旧写回已拒绝 | PASS |
| 3 | 加密备份与备用库恢复（H3） | 独立恢复密钥解密恢复，原件/规则/月报一致 | 备份耗时 **0.0185s**，恢复 RTO **0.0059s**，RPO **0s**，SHA-256 与业务数据 100% 一致 | PASS |
| 4 | 确认入账重试幂等（H4） | 跨 API 重试不产生重复交易 | 同一 `request_id` 经 `api-1` → `api-2` 重放，总入账 **2** 笔，重复 **0** 笔 | PASS |

## 2. 备用库恢复后数据一致性核对（H3）

- 用户数：`1`
- 个人分类规则数：`1`
- 已入账交易数：`2`
- 导入原件解密核验通过：`1 / 1`
- 2026-11 月报汇总：`{"income_fen": 0, "gross_expense_fen": 5050, "refund_fen": 0, "net_expense_fen": 5050, "balance_fen": -5050}`

## 3. 接管实例运维指标快照（`/ops/metrics`）

```json
{
  "instance_id": "api-2",
  "worker_embedded": false,
  "uptime_seconds": 1.7,
  "requests_total": 4,
  "requests_2xx": 4,
  "requests_4xx": 0,
  "requests_5xx": 0,
  "error_rate": 0.0,
  "queue": {
    "uploaded": 0,
    "processing": 0,
    "expired_leases": 0,
    "pending_review": 0,
    "failed": 0,
    "completed": 1
  }
}
```
