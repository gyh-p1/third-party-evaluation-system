# Controller metadata 阻塞处置（2026-10-19）

## 结果与范围

北京时间 2026-10-19 19:50，已解除 `eval-20261019-111238-052e6ca2`（D3-019）造成的全局 busy。现役仍是 1.0.32；未替换运行代码、重启 Controller、改变 VM 快照或提交有效样本。本轮按用户要求进行平台维护，不推进转换任务、改写其冻结或评估结论。

唯一故障 job 已整体移至远端：

```text
D:\CodeConvertRemote\MaintenanceArchive\controller-closure-20261019\eval-20261019-111238-052e6ca2
```

31 个文件、88,717 字节，迁移前后全部相对路径、长度、SHA-256 一致。归档根目录保存 `inventory-before.json`、`inventory-after.json` 和 `maintenance-receipt.json`。原 `state.json`、`closure.json`、metadata、提交包和所有报告/证据均保留，未把失败改写为成功。

## 实际根因

状态 API 与 closure 原件显示：

- 原 job 状态 `INFRA_ERROR`，阶段 `CLEANING`，`closureBlocked=true`。
- `cleanupConfirmed=true`；source/target 的 job 专属清理记录均为 `passed`、`contaminated=false`，不是根据全局 READY 推断。
- 唯一 closure issue 是 `metadata.json` 的 JSON 解析错误：第 15 行、第 64 列、字符偏移 1288。字符串内部引号使用了双反斜杠，导致字符串提前结束。
- 两侧调用、执行及清理已有记录；日志于 `2026-10-19T11:14:01.743922+00:00` 记录 finished，此后指定状态和 closure 哈希稳定。
- 现役 `_extract_comparison_capsule()` 只检查 metadata 文件存在，没有解析它；`close_job()` 在最后才解析全部必需 JSON。入口因此放入了无法通过关闭检查的材料。

合法 JSON 字符串内部引号应为 `\"cmd\"`。修订提交端副本时只纠正文档字段的 JSON 表达，保存旧材料，重新核验与打包；不得改写归档原件或沿用旧 ZIP 哈希。

## 维护决策与核验

已确认原 job 的终止与实际清理，只对这个精确目录作同卷整体迁移，退出现役 jobs 集合；没有修改其他 job、关闭门禁或把未知清理当成功。没有再次重启服务，现役 busy 检查会重新读取 jobs 集合。

处置前后使用同一个无样本、故意无效的 ZIP 探针，附空 JSON 对象；该探针只检验忙碌检查之后的 ZIP 拒绝路径，不触发 Agent：

| 检查 | 结果 |
|---|---|
| 处置前 POST | 409 `controller_busy`，`jobCreated=false` |
| 处置后 POST | 400 `comparison capsule is not a valid zip file` |
| health | 200，`ready=true`、3 ready / 0 blocked |
| runners | 三者 READY、`contaminated=false`，1.0.32 快照未变 |
| contractSetHash | `sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac` |
| Controller 实现身份 | `sha256:8ebaa6dd6b81097b23cced09b4ab9489d828e6c6e8c3e308a1c8770cd782fc7f`，未变、无需重启 |

原始 API 响应、探针响应头/body、远端维护回执和两份清单存于相邻转换仓库 `outputs/controller-maintenance-20261019/`。迁移后首次清单比较命令因 Windows PowerShell JSON 数组包装产生假差异；重新分别解析持久化的两份清单后逐字段比较无差异，并独立核验原 state/closure 的 SHA-256 不变，才写完成回执。

归档使旧 job 退出当前 API 及 submissionId 去重集合；查询旧 job 会 404。此 404 来自已留证的维护迁移，不能泛化为“没有接收过”。D3-019 原失败材料继续保留，不标为 closure complete 或功能成功。需要新评估时，先修正提交端 metadata，按契约复核原件、冻结、分类、授权与隔离，再记录新 attempt、重打包；使用 submissionId 时生成新 ID。不要重发原损坏 capsule。任务本身的最终交付与状态由转换端依原证据处理。

## 防复发源码修订与测试

评估源码基线：`60ddeef`。在 `job_service.py` 的 capsule 提取边界新增 metadata 的 UTF-8 JSON 解析及对象类型检查，发生在写入接收记录和分派 Agent 之前。失败走既有 400 与未受理目录清理路径；成功保留原字节供 staging 和证据使用，不重写 metadata。两种提交入口共享该校验。

新增 `test_metadata_admission.py`：坏引号、截断、非法 UTF-8、数组/null/字符串/数字等非对象，覆盖 comparison/source-only 与 build-and-run/build-only；检查 400、不调用 Agent、不 acquire VM、不留 job/busy。另核合法转义及自定义字段原字节保留、closure 正常完成。

测试在远端独立维护目录 `D:\CodeConvertRemote\Precheck\metadata-admission-20261019`，使用复制的 CPython 3.12.10 离线测试运行时、仓库基线加精确修改；测试清除生产配置/状态/VMware 凭据环境项，使用 mock Agent/VM，不运行真实转换样本。

| 验证 | 实际结果 |
|---|---|
| 原源码 + 四个双反斜杠引号反例 | 4 failed / 26 deselected，错误接收为 200，退出码 1 |
| 修订源码 + metadata、comparison、source-preflight、recovery、staging 五个测试文件 | 95 passed in 14.93s，退出码 0 |

日志、JUnit XML 和返回码在维护目录 `metadata-red.*`、`metadata-regression.*`；本地副本在上述 incident 输出目录。测试仅支持这些维护路径，不等于真实样本编译/功能验证或新版本验收。

**源码修补尚未发布或部署，也未提交推送。** 当前运行的 1.0.32 仍有这一接收校验缺口；此轮已解除既有阻塞，后续提交必须先验证 metadata JSON，持久化修补需随新的受检发布交付。没有通过忽略 closure 问题或更改原评估结果来解除门禁。

## 后续持久化恢复修订

针对“重启仍 busy 且缺少维护入口”的反馈，已补独立管理员鉴权的诊断/恢复入口，保留原失败证据和受理去重、持久化审计回执，并将恢复与运行任务/runner 恢复互斥。说明与操作边界见 [Controller job 恢复](controller-job-recovery.md)。最终远端四套测试为 780 passed in 39.77s，退出码 0；原 95 项及后续 777 项记录继续保留。该源码同样尚未发布部署或提交推送。

2026-10-19 20:15（Asia/Shanghai）最后只读核对线上 health/runners：ready=true、3 ready/0 blocked，contractSetHash 与 Controller/evaluation-core 实现身份均与处置后相同，无 restartRequired。此核对仅支持服务与 runner 状态，不代表待发布维护 API 已部署，也不触发新样本 job。原件为本地维护证据目录的 health-final.json 和 runners-final.json。
