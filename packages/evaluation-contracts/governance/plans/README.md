# 契约优化策略目录

> 人工决策 Policy 以 JSON 格式保存在此目录；编译后的确定性 Plan 只写入被 Git 忽略的状态目录。Policy 获批是编译的必要条件，不是跨提交永久有效的执行权限。

## 计划命名规范

```
<schema>-<action>-<序号>.json
```

示例：
- `batch-report-projection-001.json`
- `evaluation-report-derived-001.json`
- `comparison-result-derived-001.json`

## Policy 与 Plan 生命周期

```text
Policy: draft → approved → superseded
             ↘ rejected

Plan:   compiled → executing → completed
               ↘ stale       ↘ failed
```

1. Policy `draft`、`rejected`、`superseded` 均不可编译，只有 `approved` 可以进入 `compile-plan`。
2. `compile-plan` 还必须确认 Worktree 干净、Policy `baseCommit` 是真实提交且与当前 HEAD 匹配；全零占位符和旧提交基线一律拒绝。
3. `apply` 只接受状态为 `compiled` 且 `baseCommit` 仍与 HEAD 匹配的 Plan，不存在 replay 全零旁路。
4. `retain` 与 `manual-review` 可以编译为零 operation Plan；零 operation 不代表 Policy 自动获得当前执行资格。
5. `failed` 保留 diff 和诊断；新的代码基线必须形成新的批准 Policy，不直接改写历史结论。

## 当前 inventory

2026-08-17 复核共发现 10 个历史 Policy、288 条不重复决策。6 个使用全零 `baseCommit` 的 Policy 已标记为 `superseded`；4 个仍为 `approved` 的 Policy 绑定真实历史提交 `4d5e29b`，仅能在该基线复核，不可在当前 HEAD 直接编译或 apply。288 条历史决策不作为当前字段候选数量，新的治理批次必须从当前 Schema inventory 重新生成。

## 与中间数据的关系

人工 Policy 在此目录中进入 Git；编译后的 Plan 不进入 Git。
`compile-plan` 等命令的中间输出位于 Git 忽略目录：

```text
.codeconvert-state/artifacts/contract-optimization/
├── inventory.json
├── producer-consumer-graph.json
├── compiled-plan.json
├── preflight-report.json
├── execution-progress.json
├── verification-result.json
└── optimization-report.md
```

中间数据不保存凭据、红队样本或转换 artifact，不成为新的正式 Schema。
