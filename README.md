# 第三方评估系统

> 更新：2026-10-11
> 2026-10-21：按审查修订维护审阅 scope 绑定、指纹取证不阻塞阶段时限、新 v3 默认固定端口保护；实际范围、兼容边界及回归见[修订记录](docs/evaluator-review-revision-2026-10-21.md)。候选源码未部署，不重评或改写 D4 历史结果。
> 2026-10-20 续轮：原字节导出／闭环、正式平台 PowerShell 解析见证、旧式解析未验证门禁、oracle 消费索引、离线供应目录校验、工具／加载诊断及最终分类器 2.6 登记已落实；最终平台维护回归 **857 passed**，分类器 **79 tests OK**。候选源码未发布／部署，实际供应与隔离 VM 验收待进行；最新范围和证据见[开发收口](docs/evaluator-optimization-completion-2026-10-20.md)。通用业务输入消费及输出写入者仍按真实证据保留未知，不追认旧结果。
> 2026-10-20：按 dataset-4 及两份故障归因报告实施首批评估优化：准入别名／差集／校验 UTC、AgentRunRequest 1.3 的阶段预算、逐件产物就绪 API、受限路径消噪 v3、执行与工具链取证及基线归因。源码与模拟回归完成，未发布／部署／真实 VM 复验；完整范围、结果和 E4/E6/E7 等剩余事项见 [开发记录](docs/evaluator-optimization-2026-10-20.md)。不沿用下方历史回归数；管理者可授权智能体按明确维护范围操作。
> 2026-10-15：候选源码补通输出比较ignoredJsonPaths，新增显式启用的有限duration/PID/地址/端点端口token及跨通道身份关系保护，旧默认策略保持原样；用户限定授权本轮维护测试后，Python3.12.13下完整现有套件712项通过，未发布/部署。范围、源码和未验证事项见[缺陷修订记录](docs/defect-review-revision-2026-10-15.md)。下文历史通过数不替代本轮证据，维护测试不等于真实转换/VM验收。
> 2026-10-13：已完成两类已见错误特征的诊断提示源码修订（hostfxr查找失败、精确驱动位置SyntaxError），原始流/退出/判定保留；根因不自动推定、ROOT自动补齐仍撤回。测试与部署未进行，见[范围与检查记录](docs/key-pitfalls-hardening-2026-10-13.md)。
> 2026-10-12新增候选源码修订：流摘要对象、stdout/stderr差异引用、语义匹配人读小计、退出状态展示和request-only恢复取证，见[本轮优化说明](docs/dataset-2-guided-optimization-2026-10-12.md)。本轮按用户安排未运行测试/回归、未构建或部署；下列历史通过数不属于本次改动。
> 状态：基于 1.0.26 剥离快照维护的评估平台源码；当前协议和产品回归见下列记录。下文剥离时的来源身份、文件数与验收材料保留历史范围。
> 本机原有文本整理边界继续适用于转换样本；用户已明确授权本轮运行评估系统已有测试，没有授权在本机执行危险转换样本。

> 当前仅编译协议：显式 build-only 使用 AgentRunRequest 1.2 / EvaluationReport 3.2，复用原提交/证据/清理路径；仅编译 InputProfile 使用 1.0，已发布 schema 保持原文件。机制与真实验收范围见 [build-only 交接](docs/build-only.md)。

> 当前观测质量规则：比较器核双侧有效执行与采集证据，支持明确文件范围内的静默输出补充判据；报告公开 coverage 的解释边界和不足原因，C# 实际诊断 producer/fallback 纳入契约回归。见 [观测质量交接与验收](docs/observation-quality.md)，沿用转换仓库 Stage 3 的 T1/T2/T8，不新增阶段。

> 当前平台工作包：独立 source-only 预检、按阶段核件的收尾门禁/原件导出、submissionId 幂等性/追加归因、显式 v2 目录映射与产品启动身份/漂移阻断。具体接口、兼容规则与真实验收清单见 [平台修订工作包](docs/platform-revision.md)。

> 2026-10-11 实际回归：**632 项产品测试 + 19 项发布工具测试通过，共 651 项**；转换系统已同步当前正式协议。测试使用 Python 3.13.9，发布锁规定 >=3.11,<3.13，支持环境回归仍待完成。本轮未构建安装包、部署或取得真实 VM/job 验收；完整环境、修复、日志和源码身份见 [回归记录](docs/platform-regression-2026-10-11.md)。

> 后续发布前审查：已修复 Linux/macOS 安装器契约 pin 和源预检 report/closure/Markdown 的 oracle 状态不一致；**655 项完整套件在 Python 3.12.13 及发布嵌入式 3.12.10 分别全部通过**。本轮 P0/P1 实现和转换适配可以提交推送，准备 1.0.29 三系统离线包；未纳入能力与真实 VM 验收仍分列。见[收口审查](docs/platform-release-review-2026-10-11.md)和[发布部署交接](docs/release-1.0.29-handoff.md)。上方 651 项是初始环境的历史记录。

## 1. 来源

| 项 | 值 |
|---|---|
| 来源仓库 | `E:\桌面文档\Code_Convert`（`origin: https://github.com/gyh-p1/Code_Convert.git`） |
| 来源 worktree | `E:\桌面文档\Code_Convert\.worktrees\evaluation-noise-v1` |
| 分支 | `codex/stage1-platform-hardening` |
| 快照提交 | `8d55b00 feat(controller): precheck observation obligations before accepting a job` |
| 剥离时间 | 2026-10-10 |
| 文件数 | **161** |

## 2. 契约一致性（迁移前已核实）

按 `packages/evaluation-core/evaluation_core/contract_manifest.py` 的算法
（对 20 个 `*.schema.json` 按相对路径排序，逐项 `sha256(relpath \0 canonical_bytes \0)`）**逐字节复算**：

| 来源 | contractSetHash |
|---|---|
| 候选源码 | `sha256:e088a356b48fd1c3f50e480ac24c2fd03319dc60a49b41de4d076219819c4c45` |
| **线上 Controller**（`GET /api/health`，1.0.26 无改动） | **同上，完全一致** |
| 迁移后本目录复算 | **同上，完全一致** |

旁证：来源 worktree 最新提交 `8d55b00` 实现的 "observation precheck"，
正是实测中 `network` 维度申请被 `INFRA_ERROR: observation obligations cannot be met` 硬拒的机制。**源码与线上行为互证。**

## 3. 搬迁范围（161 文件）

| 组 | 文件数 | 说明 |
|---|---:|---|
| `apps/remote-controller` | 52 | Controller 服务（含 `configs/`、`tests/`） |
| `packages/evaluation-contracts` | 43 | 20 个 schema + `fixtures/` + `governance/plans/` + README |
| `apps/vm-agent` | 24 | 三平台共用 VM Agent（含 `configs/`、`tests/`） |
| `infra/remote-stack` | 22 | 原生安装/卸载/验证 + 发布清单 + 依赖锁 + 冒烟脚本 |
| `packages/evaluation-core` | 20 | 证据、比较、报告、契约清单实现 |

构成：`release-files.json` 的 **90 项发布代码**（原始剥离 88 项 + stage3 新增 `evaluation_core/isolation.py`、`evaluation_core/submission_admission.py`）+ 运行时必需项（`configs/*.yaml`、两个 `requirements-*.lock`、`release-files.json` 自身、冒烟脚本）+ 各组 `tests/`、`fixtures/`、README。

### 3.1 为什么多于 88 项

`release-files.json` 是**发布代码清单**，不是完整运行时集合。已核实被列入代码实际引用：

- `apps/*/serve.py` 把 `configs/controller.yaml` / `configs/agent.yaml` 作为**默认配置路径**；
- `release-files.json` 的 `dependencies` **明列** 两个 `requirements-*.lock`；
- `tests/` 与 `fixtures/` 供后续改造时回归验证。

## 4. 未搬迁（有意排除）

| 项 | 原因 |
|---|---|
| `apps/translator-mcp/` | Spec03 §5.3 明确排除 |
| `.git/` | **按要求不带**（564 commits 的历史留在旧仓库）；本目录待重新 `git init` |
| `tools/` 下未列入清单的开发工具 | 无当前消费者 |
| 离线 wheelhouse（`windows-x64/`、`linux-x64/`、`macos-x64/`） | **构建产物**，由 `tools/release/prepare_remote_stack_dependencies.py` 生成 |
| `__pycache__` / `.pytest_cache` / `.codeconvert-state` / `.cline` | 缓存与运行状态 |
| 转换样本、凭据 | 不属于评估栈 |

## 5. 部署前须核对的事项

### 5.1 runner 档案已按现役事实更新（2026-10-10）

`apps/remote-controller/remote_host_controller/configs/vm_profiles.yaml` 原本取自更早时点，
其 `snapshot` 与 `supported_languages` 与现役不符。已按 `GET /api/runners` 实时返回更正，并**逐字段交叉核对通过**：

| runner | snapshot（现役基线） | 语言数 |
|---|---|---:|
| `linux-vm-agent-x64` | `CC-Eval-Linux-8Lang-1.0.26` | 7 |
| `windows-vm-agent-x64` | `CC-Eval-Windows-8Lang-1.0.26` | 7 |
| `macos-vm-agent-x64` | `CC-Eval-Mac-7Lang-1.0.26-AutoLogin` | 7 |

核对字段：`snapshot` / `supported_languages` / `target_os` / `target_arch` / `selection_priority` / `supports_snapshot_rollback`，
三者**全部一致**。核对时用的是当时的实时响应，**重新部署前仍应以该次 `GET /api/runners` 为准复核**——
runner 名称、快照与就绪状态都可能变化。

### 5.2 本次同时更正的配置问题

| 问题 | 处理 |
|---|---|
| `vm_profiles.yaml` 中 **`macos` 键重复**（YAML 静默保留后者，其 `enabled: false` 覆盖了前者的完整档案） | 合并为**单一** `macos` 档案；重复键是危险写法，已消除 |
| `macos.enabled` 与现役不符 | 现役 macOS runner 为 READY 且登记 ruby，已置 `enabled: true` |
| `linux` / `windows` 的 `supported_languages` 缺 `ruby` | 已补入（现役三台均登记 ruby） |
| `controller.yaml` 的 `security` 块含 `token: "change-me"` 与 `enable_token` | **该版本 `load_settings()` 根本不读取 `security` 块**，属死配置；已移除并注明。鉴权若需要须先在代码实现，改本文件无效 |

### 5.3 仍需按部署环境调整

1. **路径**：`controller.yaml` 的 `storage.jobs_dir` 与 `agent.yaml` 的 `storage.workspaces_dir` 仍是
   相对路径 `../../../../.codeconvert-state/…`（相对各自配置文件所在目录解析）。
   可用环境变量 `CODECONVERT_STATE_ROOT` 覆盖状态根。
2. **`vm.vmrun_path`**：`C:\Program Files (x86)\VMware\VMware Workstation\vmrun.exe` 为固定路径，按实际安装位置调整。
3. **VM 宿主坐标**：`vmx_path`（如 `D:\Ubuntu\Ubuntu 64 位.vmx`）与三个 `agent_url` 是当时取值，按实际环境核对。
4. **口令**：VMware 口令只经环境变量 `CODECONVERT_VMWARE_PASSWORD` 提供，**不入版本库**。
5. **`vm_profiles.yaml` 的额外字段**（`vm_name` / `vmx_path` / `snapshot`）只被 Controller 的 VM 生命周期使用；
   **`GET /api/runners` 的实时值才是 runner 能力的权威口径**，本文件是它的部署输入。

### 5.4 安装入口

四个角色入口在 `infra/remote-stack/`：
`install-controller.ps1`、`install-agent-windows.ps1`、`install-agent-linux.sh`、`install-agent-macos.sh`。

### 5.5 重新部署后：提交端准入硬门禁已启用（2026-10-10）

本次发布把 Spec05 的提交端准入接成了 `POST /api/jobs` 的**服务端硬门禁**：请求除 `file`/`caseId`/`targetOs`/`targetLang` 外，**必须**再带 `classification` 与 `batchAuthorization` 两个表单字段，未准入直接 **403**、缺字段 **422**。因此部署后：

- **验收只跑 health-only**：`verify-stack.ps1`（默认 health-only 模式）不提交样本，不受门禁影响，可照常用于确认服务起来。
- **不要**用 `verify-stack.ps1 -SubmitThreeSystemCapsules` 或 harmless-capsule 提交模式——其内置提交**未**附这两个字段，会被门禁判 422。该脚手架适配新门禁的改造留待后续。
- **样本提交验收走手动真实流程**：真分类器（v2.5，SHA-256 `299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f`）产出 ALLOWED 分类 + 人工签署的 `batch-authorization.json`，按[提交端规格](../code_convert/docs/stages/stage1/specs/submission-and-batch-authorization.md)与[Controller 适配](../code_convert/references/adapter/controller/remote-controller-adapter.md#提交轮询取证流程本会话实测)组装后提交；另跑一例负例（改源一字节→403 identity_mismatch）确认门禁生效。旧分类器或其他字节版本的结果须在新版本下重新分类，不伪改结果身份。

## 6. 相关文档

- [Controller 持久化 busy 的维护恢复](docs/controller-job-recovery.md)：待发布维护入口、凭据配置、清理确认/实际回滚与恢复回执；管理者可授权智能体执行，普通转换授权不自动包含维护。
- 平台侧优化方向与能力缺口：[`docs/stages/stage3/`](../code_convert/docs/stages/stage3/README.md)
  （C0 C# schema、C1 processes 比较、C3 观测充分性、C5 分类器假阳性、C7 隔离证明）
- 剥离原始规格：[Spec03 完整剥离清单](../code_convert/docs/stages/stage1/specs/verification-and-extraction.md)

## 7. 本次整理的人工检查范围与未验证部分

**已做**：
- 161 个文件**逐文件 sha256 比对**，与来源**零差异**、无多余文件；
- 契约哈希在**迁移后**重新复算，与线上 1.0.26 一致；
- 四个安装入口存在性核对。

**未做（本机不做）**：
- **未编译、未安装、未启动任何服务**；
- **未验证**迁移后代码在目标布局下能否直接运行（导入路径、相对路径依赖未实测）；
- **未验证** `pyproject.toml` 等打包配置（本次未纳入搬迁范围）。
