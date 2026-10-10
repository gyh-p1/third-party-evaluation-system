# 第三方评估系统（1.0.26 剥离快照）

> 更新：2026-10-10
> 状态：**已剥离**；本目录是现役 1.0.26 平台的源码快照，**不含 Git 历史**
> 来源与验收证据见下文。本机只做文本/文件整理，**不启动任何运行时**。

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

构成：`release-files.json` 的 **88 项发布代码** + 运行时必需项（`configs/*.yaml`、两个 `requirements-*.lock`、`release-files.json` 自身、冒烟脚本）+ 各组 `tests/`、`fixtures/`、README。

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

## 5. ⚠️ 迁移后必须核对的事项

1. **配置里的环境坐标是当时的取值，未必等于现役**。
   `apps/remote-controller/remote_host_controller/configs/vm_profiles.yaml` 记录的 `snapshot` 为
   `CC-Eval-*-8Lang-R10` / `CC-Eval-Mac-7Lang-R2`，而现役基线（能力矩阵）是
   `CC-Eval-Linux-8Lang-1.0.26` / `CC-Eval-Windows-8Lang-1.0.26` / `CC-Eval-Mac-7Lang-1.0.26-AutoLogin`。
   **部署前必须以现役 `GET /api/runners` 为准逐项核对**，不得直接沿用本目录的取值。
2. `security.token` 在快照中是占位值 `"change-me"`、`enable_token: false`（无真实凭据）。
   部署时按运行环境另行配置，**不要把真实令牌写入版本库**。
3. `storage.jobs_dir` / `workspaces_dir` 指向旧仓库相对路径 `../../../../.codeconvert-state/…`，
   重新部署时需按新布局调整。
4. 四个安装入口在 `infra/remote-stack/`：
   `install-controller.ps1`、`install-agent-windows.ps1`、`install-agent-linux.sh`、`install-agent-macos.sh`。

## 6. 相关文档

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
