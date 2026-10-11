# 评估平台修订工作包（2026-10-11）

状态：**本轮已确认 P0/P1 产品、契约和转换适配修订完成；655 项完整回归分别在 Python 3.12.13 与发布嵌入式 3.12.10 通过。** 发布前新增问题、原优化建议逐项处置和版本证据见[收口审查](platform-release-review-2026-10-11.md)，初始 651 项历史测试见[回归记录](platform-regression-2026-10-11.md)。准备 1.0.29 发布包，真实 VM/job 验收仍待完成。这是既有 Stage 3 工作包，不新增阶段、转换运行时或提交端辅助工具。

用户确认推进范围后先完成文本修订，随后明确授权运行评估系统测试，实际执行范围见回归记录。历史复核材料只作问题线索，不作操作授权。没有连接现役 Controller、读取其安装目录/jobs 或执行危险转换样本。开始时已有 build-only、观测质量及其他未提交改动，均保留；本次产品回归与动态转换验收分开。

## 1. 优化范围和交付状态

| 优先级 | 问题 | 本地修订和实际消费者 | 验收边界 |
|---|---|---|---|
| P0 | 生成前源侧预检缺独立入口，双侧 job 需要伪目标 | 新增 source-only manifest/report、`POST /api/source-preflights`；JobService、runner resolver、AgentClient、VM lifecycle、source_preflight 和收尾门禁实际消费，只分配 source | 本地回归通过；真实单侧构建/基线/清理待验收 |
| P0 | C# 缺 csproj producer 与预检异常 fallback 曾被 schema 拒收 | 保留既有 `dimension:null` 和受当前 schema 接受的 `detail`；实际 `/run` producer/fallback 契约回归通过 | mock 产出路径通过；真实工具链/VM 阻断消除待验收 |
| P0 | 相同 usage、DRIVER-FAILURE、空流或无效执行冒充业务一致 | 双侧 build、execution、采集状态、coverage、limitations、诊断共同核对；明确文件范围内的静默补充比较；独立冻结 oracle 与输出来源分开 | 不猜标记字符串，不证明驱动转发、状态到达或输出来源；仅现有输出/退出码断言有独立 oracle |
| P0 | 无安全运行口的库需要仅编译路径 | 衔接已有 AgentRunRequest 1.2 / EvaluationReport 3.2；双侧真实 build、跳过运行/比较、清理照常；源侧预检也支持仅编译 | 对象编译不能证明链接；功能 UNVERIFIED，不能从空输出获得 matched |
| P0 | 异常缺报告、落盘未回读、版本/原件断链、未知清理却结束 | 异常按已发生阶段生成 JSON/Markdown 报告；全对象回读；原始 HTTP body、解析响应、请求、调用阶段、health 身份、授权和清理记录；FINISHED 前强制 closure 门禁和摘要 | 真实失败可完整交付；未知调用或清理、缺适用件保持 CLEANING/closureBlocked，转换任务不得据此记 DONE |
| P0 | schema 哈希/版本号相同不证明实现已更新 | health 增加 Controller/Agent/evaluationCore 产品模块启动身份；请求/角色记录落盘；文件漂移须重启并拒绝新执行；新模块/schema 登入 release-files | 身份不是已加载内存、依赖、工具链或网络隔离证明，部署包与启动材料仍需人工关联 |
| P1 | 原始 JSON 被消噪浅拷贝改写，bool/int 混等，路径/计时噪声误判 | 消噪副本深拷贝；JSON 严格类型比较；新增显式 `noise-tolerant-v2` 工作目录前缀对；strict/v1 默认不变，timer 不自动消除 | 仅冻结允许差异可豁免；semantic_pass 单列，不作为正式完整功能 PASS |
| P1 | busy/retry/重启导致重复 job 或假恢复，人工改判覆盖原 verdict | 可选 submissionId 与精确输入/授权身份；busy 明确未建 job；重启不重放；追加 annotation 用 supersedes 关联，原报告/比较/证据不改判 | 单 Controller 进程部署；未知旧提交不盲重发；注释 author 是客户端声明，非签名 |

这些项已完成实现和本地回归，**Stage 3 不据此关闭**。发布环境和真实 VM 验收、实际知识注入、动态转换效果、历史原始证据/版本/统计集合闭合仍需各自证据，不由平台回归代替。

## 2. 独立源侧预检接口与门禁

`POST /api/source-preflights` 接受 multipart：`file`（zip）、`caseId`、`sourceOs`、`sourceLang`、`classification`、`batchAuthorization`，以及可选 `submissionId`。classification/authorization 必须为 JSON 对象；沿用服务端准入和契约哈希核对，未获 ALLOWED 不调用 Agent。`conversionDirection` 保留拟转换方向用于准入，不代表存在目标产物。

Capsule 根文件为 `source_preflight_manifest.json`、`input_profile.json`、`metadata.json`；源码在 `source/`，既有冻结 fixture 可在 `fixtures/`。禁止 `target/`、重复 ZIP 项、路径穿越、歧义路径和符号链接。source-only manifest 的 kind 为 `codeconvert-source-preflight-manifest`、schemaVersion 为 `1.0`，必须明确模式。以下只展示 manifest 形状，OS/语言/命令必须替换为当前冻结事实：

```json
{
  "schemaVersion": "1.0",
  "kind": "codeconvert-source-preflight-manifest",
  "caseId": "frozen-case",
  "conversionDirection": "cpp-to-python",
  "evaluationMode": "build-and-run",
  "inputProfileRef": "input_profile.json",
  "source": {
    "os": "windows", "arch": "x64", "artifactLanguage": "cpp",
    "buildCommand": ["the-approved-build-command"],
    "runCommand": ["the-approved-existing-entry"],
    "timeoutSeconds": 20
  }
}
```

仅编译时改为 `build-only` 并删除 runCommand 键，按 [build-only 契约](build-only.md)明确空运行输入、空观察维度、空比较 policy，不携带 functionalProfile。需运行时仍必须使用用户或获批平台提供的精确入口/驱动，并核对启动、到达状态、采集、终止四要素；本轮没有生成任何驱动。

预检沿用 Agent `/run` 请求与 EvidenceBundle，不新增虚假 target。返回 jobId 后通过既有 `/api/jobs/{jobId}`、`/report`、`/report.md`、`/evidence/source` 和 `/closure` 获取结果。没有 target evidence 或 comparison。报告 kind 为 `codeconvert-source-preflight-report` 1.0，与双侧 EvaluationReport 区分：

- `buildAssessment` 是单侧标量；passed 仅 completed/实际整数 0，failed 仅 failed/实际非零整数，超时、缺证据或状态冲突 inconclusive。
- `executionAssessment=completed` 只说明真实执行完成、有整数退出码且未超时；预期错误路径允许非零退出码，不把所有非零当转换失败。
- `baselineAssessment=PASS` 仅覆盖 functionalProfile 中当前支持的关键输出/退出码期望断言，并要求有效构建、执行、观察与清理。未提供独立 oracle、基线不符或事件 oracle 未支持均 UNVERIFIED；仅编译为 NOT_APPLICABLE。该字段不独立证明入口转发、业务路径覆盖或程序输出来源。
- `jobStatus=COMPLETED` 表示该次编排交付可收尾，不等于源可构建或基线有效。转换端仍须逐项检查源编译、适用基线与清理，不因报告存在自动消耗转换模型调用。

冻结真源 `frozen-inputs.md` 属转换端任务记录；本平台冻结的是当前 capsule、inputProfile、授权、请求身份和 staging，不另造一个替代冻结真源。

## 3. 原件、交付完整性和未知状态

JobService 与双侧/source-only 编排的所有 FINISHED 出口都调用同一收尾门禁。`closure.json` 是派生核对记录，包含 job/case 身份、适用产物摘要、角色编译/执行/冻结源断言层、原清理结果、问题清单。它通过不代表功能通过。报告/closure/state 是派生记录；响应 body、解析原响应、EvidenceBundle、ComparisonResult、冻结材料不因收尾或注释改判而覆写。

| 已发生阶段 | 适用件及处理 |
|---|---|
| 已受理、未调用 Agent | 冻结 manifest/profile/metadata/request、分类/授权、staging、JSON/Markdown 失败报告；未构建不造 bundle |
| 已准备调用、尚未发 HTTP | 增加真实角色身份和 PREPARING 调用记录；请求未成功组装不造请求或响应 |
| 已发 HTTP | 增加精确 AgentRunRequest 和调用状态；SENDING 表示结果未知，阻断收尾 |
| 收到 HTTP 响应（含拒收/异常/空 body） | 保存原 body 字节、实际 HTTP 状态；解析成功时另保留 response.json；不将坏响应伪装成合法 EvidenceBundle |
| 合法证据返回 | request→原响应→canonical bundle 全对象/基线/输入身份关联；成功报告引用的 source/target 原件必须存在；已发生比较、oracle、生命周期须保留适用记录 |
| 已 acquire | 必须有真实 cleanup outcome；READY 或快照名不替代清理记录。失败/未知清理仍阻断；传输失败只有已确认清理并保留失败原件时才可物理收尾 |

`GET /api/jobs/{jobId}/artifacts/{artifactPath}` 返回受限白名单原件的原字节：冻结根文件、staging、lifecycle、functional assessment、comparison，以及角色 request/response/body/call/identity/bundle。未发生件为 404，非白名单为 400；没有目录枚举、任意路径读取或改写入口。仍沿用现有 Controller 接口授权/网络边界，本轮未新增账户权限系统。

调用未知、缺适用证据或清理未确认：`jobStatus=INFRA_ERROR`、`jobPhase=CLEANING`、`closureBlocked=true`，阻止新增任务。转换侧按等待/未验证语义记录，不能把 INFRA_ERROR 标签单独当“可以收尾”。后续恢复须由获批平台操作和真实材料解决；本轮不提供绕过门禁或自动补档接口。

## 4. 比较、噪声和统计

原始观察、按冻结规则规范化的比较、独立期望断言、清理、交付完整性分别报告。[观测质量交接](observation-quality.md)中的 applicable/observed/sufficient 边界继续适用；metadata/structured 文件概要不是文件全部内容，进程采样不能证明完整进程集合，空采样不自动 matched。共享 argv/stdin 与请求 hash 证明送给 Agent 的冻结输入，不能证明外部驱动最终转发给程序。

新 preset 只在 Controller 的既有 comparison 配置中显式选择：

```yaml
comparison:
  preset: noise-tolerant-v2
  text_tokens: []
  system_noise_patterns: []
  tolerate_minor: true
  workspace_path_pairs:
    - ["D:/approved/jobs/source/", "D:/approved/jobs/target/"]
```

目录对须绝对、足够具体且带尾分隔符；禁止根目录/父穿越，最多 16 对，路径唯一。示例坐标不是部署事实。仅这些显式前缀映射为同一 token，后续相对路径/文件名仍比较；没有通配“所有路径”、计时数值或异常内容豁免。改变目录映射或 ignoredJsonPaths 必须先明确允许差异并关联冻结版本；实际 comparisonOptions 保存在 request 和 comparison reason 中。strict/v1 不接受非空目录对，历史 job 不重评。

编译、链接、启动、行为、环境、完整性分层；正常失败和证据不足分别记录。matched 与 semantic_pass 分列，后者不能自动并入正式功能分子。InputProfile 1.1 的独立 FunctionalAssessment PASS 只代表已声明关键义务；缺失/不可判定保留原固定分母，不删除困难样本，不生成单一“转换成功率”。本轮没有实现批次统计器或历史重评工具。

## 5. 提交恢复与追加说明

两种提交接口都可携带 `submissionId`（非空、至多 128 字符）。完全相同 ID 和冻结身份返回原 jobId/当前 jobStatus，不重复执行。身份包括 case/系统/语言/模式入口、capsule 原字节 hash、分类和授权对象 hash；重新打包后的 ZIP 字节不同也必须按新冻结处理。相同 ID 配不同材料为 400；有 request 无 state 返回 RECOVERY_REQUIRED，不制造新 job。客户端应保存原 ID 和提交材料；未知且无 ID 的旧提交先核对，不能盲重发。

忙时返回 409、`detail.error=controller_busy`、`jobCreated=false`、`retryAfterSeconds=null`。没有承诺排队或 ETA；原先只识别字符串 detail 的客户端须兼容新对象。内部提交锁只保证单 Controller 进程内串行，部署不可启动多个写同一 jobs 目录的 Controller。重启恢复保留不重放语义；没有真实清理/原件就继续阻断。

`POST /api/jobs/{jobId}/annotations` 接受 author/reason/note/可选 supersedes；GET 同路径读取追加记录。schema 限制长度、supersedes 必须引用该 job 已有 annotationId。只追加说明或纠正归因，不覆盖原 verdict、EvidenceBundle 或 ComparisonResult；作者声明不是身份签名，note 也不是执行指令。

## 6. 契约、发布身份与待办边界

新增五个独立 schema：SourcePreflightManifest、SourcePreflightReport、JobClosure、JobAnnotation、AgentCallRecord 均为 1.0。实际 loader 全部注册，full contractSetHash 包含它们；正式 manifest 具名列出 SourcePreflightManifest/Report/JobClosure 及原四项。AgentRunRequest 1.2 / EvaluationReport 3.2 沿用已有 build-only 变更。已发布 1.0/1.1 请求与 3.0/3.1 报告 schema 不修改。source-only report 是新 kind，旧双侧报告消费者应拒绝未知 kind，不能硬转成 EvaluationReport。

所有新增产品模块/schema 已加入 release-files；没有 TypeScript 消费者，不添加空适配层。Controller、参与 Agent 和契约必须同包升级。health 中 implementationIdentity 记录产品 `.py` 文件启动时原字节身份（排除 tests），包含 controller/vmAgent 和 evaluationCore；当前文件改变时 restartRequired=true，不把磁盘新文件的 hash 当作正在执行的新版本。Controller 拒绝新 job，Agent 拒绝新 run；已有缓存 runId 可取回原结果。schema 哈希、产品模块身份、发布包清单、启动/依赖/工具链材料共同关联，不能只报版本标签。

以下暂未实现，仍须保留阻断或 UNVERIFIED：分类器本体修订（在转换仓库，平台只消费其钉住身份/准入）；C7 运行时网络隔离采集及 network collector 接线；registry collector；新事件级 oracle；独立驱动输出来源和业务状态到达证明。宿主可连公网、同机 Controller、READY、clean、快照名称均不是逐例隔离证明。本轮不增加没有 collector 支撑的能力广告。

## 7. 外部验收顺序与最小实验

本机已按用户授权执行既有 evaluation-core、Controller、VM Agent 和发布工具套件；初始 3.13.9 的 651 项记录保留，随后发布支持的 3.12.13 和精确嵌入式 3.12.10 均完成最终 655 项回归，见[收口审查](platform-release-review-2026-10-11.md)。随后在获批、与公网/生产网隔离的一次性环境，只用用户/获批平台已提供的合法入口，手工逐项做下列真实验收，不要求提供危险源码给本会话，不新增驱动或批量脚本。

| 唯一变化 | 成功/失败信号 | 必取材料 |
|---|---|---|
| 双侧 capsule 改为 source-only | 只有 source 分配/请求/证据/清理；没有 target/comparison；报告与 closure 身份一致 | capsule/冻结记录、调用原件、原 bundle、health、report、closure、清理 |
| 源编译退出码由 0 改 1，或 source run 基线偏离期望 | 编译 failed 或基线 UNVERIFIED；不投入转换；失败仍有适用报告 | 原编译/运行诊断、输入、独立期望、清理 |
| 同一 source 请求仅改 build-only | 只构建，不调用 sample；执行 not-requested、基线 NOT_APPLICABLE | Agent 请求/body/bundle、构建命令与清理 |
| C# 预检正常改异常分支 | producer/fallback 都按实际 schema 接受；构建结论仍由编译证据决定 | 精确三端身份、两份 bundle/diagnostics |
| 有效观察只改 unavailable/truncated/global error | 相关比较/断言降为不足，不由残留输出掩盖 | 两侧原始观察与 comparison/assessment |
| 仅把明确工作目录差异纳入 v2，再只改相对文件名/计时值 | 前者按冻结允许差异为 minor；后者仍 major；原观察字节不变 | 原 bundle、配置、规范化差异、原 report |
| 同一 submissionId 重发相同材料，再改材料 | 前者返回原 job、无重复执行；后者拒绝 | 请求身份、jobId、实际调用计数/记录 |
| 调用阶段分别改 PREPARING/HTTP 拒收/SENDING 或 cleanup 未确认 | 不造未发生原件；有响应保留原字节；未知/清理缺口阻断收尾和新增任务 | 调用原件、状态、closure 和真实 cleanup |
| 只改运行目录中的产品文件 | health 仍报启动身份并 restartRequired；新 run/job 被拒，重启后才能声明新身份 | 发布包、两次启动/health、拒收原件 |
| 只追加人工归因说明 | 原报告/比较/证据原字节不变，追加记录有 supersedes 链 | 原件 hash、annotations |

本轮人工回查实际消费者：提交/准入→冻结/staging→runner/health→Agent 请求/响应→构建与适用执行→比较/独立断言→cleanup→报告回读→closure→公开取证；也回查 schema loader、具名 manifest、发布清单、字段登记及说明入口。原生 JSON 文本解析和 Git 空白检查仅为 STATIC，TEST PASS 来自实际 pytest 输出。转换端已同步当前正式协议；历史部署、现场验收与统计记录仍只据真实证据更新。

初始 STATIC 实际结果：五个新增 schema、五份标明 fixture 的示例和 release-files 经原生 JSON 文本解析通过；`git diff --check` 返回 0，新增文件未检出尾随空白或冲突标记；本页相对文档链接和新增发布模块路径均指向实际文件。已发布 schema 的 tracked diff 为空。初始检查不导入产品代码，不单独证明测试或部署；随后实际回归与修复另见回归记录，现有其他工作树改动继续保留。

未提交、推送、部署或清理既有工作树。`docs/build-only.patch` 是历史重叠补丁，不能整份强制反向应用于本轮工作树；回退须人工按变更来源拆分。
