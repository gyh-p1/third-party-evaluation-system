# Evaluation Contracts

This directory is the source of truth for public evaluation fields shared by the VM Agent, Remote Controller, Evaluation Core, Translator, reports, and Cline workflows.

2026-10-20 最新候选源码包括 AgentRunRequest **1.3**、SourcePreflightManifest **1.1**、JobArtifactReadiness **1.0**，以及独立的 BuildValidation／OfflineDependencyCatalog／OracleConsumption schema。尚未发布的 1.3/1.1 已继续加入 captureRawOutput/buildValidation；已发布旧 schema 原字节不改。最新 hash 为 `sha256:53a6cb1bb7be5377fb3fdcc19754ec7a48badb58e1d143c16885cafc0693fad7`，Controller/Agent 必须同包升级；未发布或部署。完整范围与测试见[开发收口](../../docs/evaluator-optimization-completion-2026-10-20.md)。首轮 039751… 及下方历史 hash／通过数不代表当前候选版本。

当前平台契约：SourcePreflightManifest/Report、JobClosure、JobAnnotation、AgentCallRecord 五个独立 1.0 kind 已在实际 Python loader/全契约 hash 注册；前三项进入具名 contract manifest，全部 schema 与新增产品模块进入 release-files。source-only 是独立报告 kind，不复用双侧报告或伪 target；原件导出、收尾、submissionId、追加归因、显式 noise-tolerant-v2 与产品启动身份的消费者/边界见 [平台修订工作包](../../docs/platform-revision.md)。契约测试已随产品回归通过，精确环境和剩余验收见[回归记录](../../docs/platform-regression-2026-10-11.md)。完整 hash 已因新增契约改变，参与三端须同包升级；既有已发布 schema 不改写，旧消费者须拒绝未知 kind/version。

## Rules

当前完整契约集合为 `sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac`，Linux/macOS 安装器 pin 已同步；精确发布 Python 3.12.10 完整回归通过，见[收口审查](../../docs/platform-release-review-2026-10-11.md)。历史 hash 不回写为新版本。

- Public HTTP JSON, persisted JSON artifacts, and MCP results use canonical `camelCase`.
- JSON Schemas and canonical fixtures define the wire contract. Language-specific models consume this contract; they do not redefine it.
- A schema version with an external release commitment is immutable. Any incompatible change to such a version requires a new version and an explicit adapter.
- Compatible additions still require a schema-version decision, updated fixtures, and passing Python and TypeScript contract tests.
- Legacy aliases are accepted only by explicit adapters. Canonical artifacts never contain both legacy and canonical names.
- `semantic_pass` remains limited to the existing platform-dependent comparison rules.
  2026-10-09 用户授权的 Controller `noise-tolerant-v1` 试用配置可对显式文本/文件消噪产生 `minor` 差异，并以既有字段记录规则版本和配置。默认 strict 口径与所有已发布 Schema 字节不变，历史报告不重评，试用结果不回写正式质量基线；详见[使用说明](../../docs/development/评估消噪试用版使用说明.md)。
- Contract tests validate data only. They do not execute source samples, translated artifacts, or binaries.

## EvaluationReport Versions

- 当前观测质量规则保留现有字段、枚举及 Schema 文件，修正比较/统计实现的证据缺口处理和 Markdown 说明；旧报告不重评。`sufficientDimensions` 仅计适用、已观察、得到确定比较的维度，不证明冻结路径覆盖或程序输出来源；本地回归通过，详见[观测质量交接](../../docs/observation-quality.md)及回归记录。

- build-only 扩展使用 **AgentRunRequest 1.2 / EvaluationReport 3.2**。新增独立 schema，已发布 1.0/1.1 请求与 3.0/3.1 报告文件保持原字节；普通 job 的版本选择不变。1.2 的仅编译请求接受 InputProfile **1.0**，禁止 functionalProfile、运行输入与行为观察；1.1 强制 functionalProfile，与仅编译相冲突，因此明确拒绝，不自动降级。3.2 独立报告 buildAssessment，runVerdict=not-evaluated，codeVerdict/behaviorVerdict=inconclusive。正式 manifest 的最新版本登记改为 1.2/3.2，完整契约哈希随新增 schema 改变，Controller/Agent 必须一起升级。见[机制与验收](../../docs/build-only.md)。本剥离仓库无 TypeScript 消费者，故本轮只更新实际 Python 消费者；外部消费者须支持新版本后才接入 build-only。
- EvaluationReport 3.0 remains the immutable default report contract. EvaluationReport 3.1 preserves its verdict structure and adds an optional `functional-assessment` artifact kind only for InputProfile 1.1 jobs.
- EvaluationReport 3.0 has no top-level `selectedRunner`, `environment`, `sourceBundleRef`, or `targetBundleRef`. Each role owns its runner, execution, lifecycle, and failure facts.
- `selectedRunner` remains canonical inside AgentRunRequest and EvidenceBundle runtime objects. Its removal is limited to the EvaluationReport 3.0 top level.
- Contract loaders accept EvaluationReport 3.0, 3.1 and build-only 3.2, and reject legacy 2.0. SourcePreflightReport 1.0 is a separate kind. Product code does not normalize or migrate EvaluationReport 2.0.
- `comparisonRef` 是 Controller 证据空间中的 ComparisonResult identity，可以是 URI、绝对 identity 或其他非空不透明引用；它不是本地文件路径，任何消费者都不得直接将其映射为文件系统路径。Translator adapter 使用仅由本地 `resultPath` 派生的固定受控 sidecar 路径保存已获取的 ComparisonResult，lifecycle `comparisonPath` 表示该本地路径。

## Ownership

`field-registry.md` records the semantic owner for each public field. Any public field addition or rename must update the registry, schema, fixtures, Python consumer, and TypeScript consumer in the same change.

ComparisonResult 1.0 当前只保存 `sourceBundleId`、`targetBundleId`、`behaviorVerdict`、`verdictReason` 和五维 `dimensions`（另含契约识别字段）。EvidenceBundle `caseId` 是 case 身份唯一权威；ComparisonResult 不保存 coverage、diff 汇总或 score。EvaluationReport 的 `outcome.evidenceCoverage` 由 Report builder 从 ComparisonResult dimensions 单点投影，DiagnosticResult 保存唯一正式诊断评分。运行流程不读取或检测已删除字段。

## 远程批量与诊断契约

InputProfile 1.1 嵌入 `FunctionalProfile 1.0`；AgentRunRequest 1.1 承载它，Controller 使用 EvaluationReport 3.1 引用附加 `FunctionalAssessment 1.0`。已发布的 InputProfile 1.0、AgentRunRequest 1.0 与 EvaluationReport 3.0 字节和语义保持不变。Assessment 基于双侧 EvidenceBundle 与 ComparisonResult，逐条记录关键义务的 `PASS/FAIL/INCONCLUSIVE` 及证据引用。首版只对完整结构化输出与退出码做独立期望断言；其它已声明但尚无事件级 oracle 的维度只能 `INCONCLUSIVE`。它不覆盖现有 Controller `behaviorVerdict`、`codeVerdict`；旧 3.0 批量功能口径保持不变，3.1 case 只有 Assessment 为 `PASS` 才进入正式功能分子，缺失或不可判定保留在固定分母。网络/注册表 Collector 尚未实现。旧 Controller/Agent 不支持 1.1 时必须按契约拒绝，三角色升级需保持同一 contract set hash。

- `batch-progress-2.0.schema.json` 是 Remote Controller 批量主线的纯恢复账本契约。它只保存 Registry 文件路径与 SHA-256、caseId/ordinal 关联、workflow、Controller attempt、路径和错误；不复制 Registry 的 case 数量、验收配置或 source/target，也不保存 verdict 或环境结论副本。Registry 是批次业务事实唯一权威，BatchReport 必须验证 Registry 摘要后读取其元数据。
- BatchProgress 2.0 的 `controllerAttempts[].resultPath` 是兼容性可选新增字段，用于区分 Controller 规范结果 JSON 与 Markdown `reportPath`；旧的 2.0 进度文件仍可读取，新写入的已取报告 attempt 应保存该字段。
- `diagnostic-profile.schema.json` 声明每个 case 的完整能力画像；Registry 中的 `criticalCapabilities` 是 capability ID、证据维度、证据路径、权重和关键性的唯一权威。`capabilityId` 是符合 kebab-case 的开放标识符，产品不读取全局 capability vocabulary 或固定 ID 白名单；能力 ID 唯一、至少一项 critical、权重合计 100 由 Registry Schema、构建器和加载器校验。
- `diagnostic-result.schema.json` 保存基于规范证据派生的能力状态、缺陷和诊断分。`functionallyEligible` 仅当全部关键能力均为 `matched` 或 `semantic-pass` 时为 `true`，它只用于诊断，不替代正式的 95%/85% 验收指标。`not-observed` 与 `not-applicable` 的能力 `earned` 必须为 `null`；当全部能力均为这两种状态时，汇总 `score` 必须为 `{earned: null, possible: 0, coverage: 0, normalized: null}`，缺失证据不得产生正向分数。
- `batch-report.schema.json` 从正式 sidecar 生成只读的固定分母指标、证据问题、逐 case 机械投影、语言/平台/能力切片、缺陷聚类与 Repair 效果；环境结论只保存在 `cases[].verdict.environmentStatus`。正式语法正确率和功能正确率的分母始终是 `registeredCaseCount`，环境阻塞、工作流错误、跳过和证据缺失不会从正式分母移除；任何正式证据缺失、Schema 错误或身份冲突使结论为 `invalid-evidence`。
- EvaluationReport 中的 `evidenceBundleRef` 与 `comparisonRef` 仅是 Controller 证据空间 identity。Translator 将已获取的 source/target EvidenceBundle 和 ComparisonResult 保存到只由本地 `resultPath` 派生的固定 sidecar，绝不把 opaque ref 当作文件路径。

批量进度、诊断结果和聚合报告中的 verdict、状态及布尔值都是只读投影，用于恢复、诊断和聚合展示。代码事实仍以 Remote Controller 持久化并通过 Schema 校验的 `EvaluationReport 3.0/3.1` 为唯一来源；批量层不得猜测、提升或覆盖 Controller verdict。动态证据只允许来自 Remote Controller + Windows/Linux/macOS VM Agent；macOS 当前有固定无害三系统验收，普通转换质量须逐例验证。

## Verification

From the repository root, run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/contracts/check-evaluation-contracts.ps1
```

This command validates the current schema/fixture pairs, DiagnosticProfile constraints, aggregate-score invariants, unique capability IDs, JSON `date-time` formats through Python `jsonschema.FormatChecker`, Python adapters, and TypeScript adapters only. It does not start the VM Agent, submit a Controller job, invoke compilers, execute source samples, execute translated artifacts, or run generated binaries.

## Implemented Consumers

- `POST /api/jobs` is the Controller's only public job submission route. It accepts one source/target comparison capsule and exposes state, report, source evidence, target evidence, comparison, and lifecycle logs under the same job ID.
- `POST /run` is the Agent's only public execution route. It accepts canonical camelCase `AgentRunRequest`, verifies `inputProfileHash` and the uploaded artifact-tree hash, and returns a schema-valid `EvidenceBundle` directly. The optional `runId` is an idempotency key: repeating the same validated request returns the cached bundle, while reusing the key for different request content is rejected.
- Public multipart and JSON fields are canonical camelCase. Removed versioned routes, target-only jobs, report aliases, and snake_case HTTP aliases are not accepted.
- Phase 2 collects policy-scoped workspace filesystem events and controlled root/descendant process events.
- The Controller persists and validates source evidence before restoring the VM for target execution.
- Output capture is memory-bounded while retaining complete-stream digest and size metadata. Filesystem snapshots enforce configurable file-count, per-file, and total-byte ceilings; incomplete collection is `not-observed`, never a positive match.
- A truncated stream remains comparable in `exact` mode only after capture reaches EOF and its complete-stream digest is known. Full-content modes such as `normalized-text` and `json-structural` become inconclusive when differing complete digests cannot be explained from the retained prefix; a pipe that never reaches EOF makes output `not-observed`.
- The Controller rejects malformed InputProfile contracts and missing source/target artifact trees before VM acquisition.
- Request/manifest identity conflicts are rejected, while an unsupported source baseline runtime produces an inconclusive canonical report without running either artifact.
- `evaluation_report.md` is a human-readable view rendered only from canonical persisted models; JSON remains authoritative.

Registry, network, and ETW/WFP remain outside the current scope. Phase 2.5-A adds the multi-runner software contract; a real Linux VM and Windows/Linux remote acceptance remain a separate Phase 2.5-B gate.
