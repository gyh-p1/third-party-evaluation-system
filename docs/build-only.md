# Build-only 协议与验收交接

本页维护当前 build-only 协议；独立源侧预检及收尾/身份/恢复机制见 [平台修订工作包](platform-revision.md)。历史补丁已有重叠，不能整份强制反向应用。

2026-10-11；状态：**当前协议已实现，最终 655 项回归在发布支持环境和精确发布运行时均通过；真实 VM 验收待完成**。此前 632 项产品测试的历史环境和结果保留在[回归记录](platform-regression-2026-10-11.md)。请求前核实时接口与参与端身份，不能沿用历史版本和 hash。

后续发布前收口：最终 655 项套件在 3.12.13 及精确发布嵌入式 3.12.10 均通过，Python 支持范围回归已补齐；真实 VM 编译/未运行/清理验收仍待完成，见[收口审查](platform-release-review-2026-10-11.md)。

## 机制

复用 `POST /api/jobs`、comparison capsule、分类/批次授权门禁、runner 分配、快照清理和原始 evidence 接口。comparison manifest 增加显式 `evaluationMode: "build-only"`；不填时仍走原先构建→运行→比较路径。两侧都必须有非空 `buildCommand`，两侧 **不得出现 runCommand 键**（null 也不接受）。旧 Controller 因缺 runCommand 拒绝此 capsule，不会静默把它当普通运行任务。

Controller 手动提交的 capsule 形状不变：source/、target/、comparison_manifest.json、input_profile.json、metadata.json。继续随附 classification 与 batchAuthorization；没有新增提交端工具、打包程序或驱动。

以下只是 manifest 片段，须填入当前项冻结的真实 OS/架构/语言/命令与 caseId；命令数组沿用平台既有表达能力：

```json
{
  "kind": "codeconvert-comparison-manifest",
  "schemaVersion": "1.0",
  "caseId": "the-frozen-case",
  "evaluationMode": "build-only",
  "inputProfileRef": "input_profile.json",
  "source": {
    "os": "linux", "arch": "x64", "artifactLanguage": "c",
    "buildCommand": ["cc", "-c", "library.c", "-o", "library.o"]
  },
  "target": {
    "os": "linux", "arch": "x64", "artifactLanguage": "cpp",
    "buildCommand": ["c++", "-c", "library.cpp", "-o", "library.o"]
  }
}
```

完整 InputProfile 保留既有身份、环境、目录、timeout、fixtures 等字段；`argv=[]`、`stdin=null`、`observationPolicy.dimensions=[]`（必须显式）、`comparisonPolicy={}`，不得携带 functionalProfile。Controller 和 Agent schema 均拒绝不符合这些条件的请求。没有业务入口的库无需造中性运行驱动。

Controller 发送 **AgentRunRequest 1.2**，build-only 只接受 InputProfile **1.0**，只调用一次真实 buildCommand，保留构建 stdout/stderr/exitCode/duration。构建成功后直接回传，不启动样本。构建失败/超时也回传，execution 为 blocked；构建成功时 execution 为 unavailable，退出码 null、时长 0。两种情况都带 `BUILD_ONLY_EXECUTION_SKIPPED` 诊断，五个行为维度为 not-applicable。Controller 校验跳过执行的证据形态。2026-10-11 回归发现原“接受 1.1”的声明矛盾：已发布 1.1 强制 functionalProfile，仅编译却禁止它；已收口新 1.2 请求和 Controller 前置校验，不改已发布 1.1，不自动降级原行为任务。

源构建失败或超时不阻止目标构建；**源清理污染仍立即停止**，目标不执行，保留源证据、目标编译 inconclusive。目标清理失败也保留已取得编译证据与污染结论。正常收尾不调用 comparator 或 functional assessment，不创建 comparison/result.json。

build-only 并不保证 buildCommand 本身没有执行面：构建脚本、编译器插件等仍可能产生副作用，必须按冻结命令与隔离授权审阅；禁止把业务运行藏进 buildCommand。`-c` 只检查对象编译，不能据此宣称链接通过。

## 报告与版本

build-only 输出 **EvaluationReport 3.2**：

- `evaluationMode=build-only`，`buildAssessment.source/target` 分别为 passed/failed/inconclusive。
- passed 仅在该侧真实 build.status=completed 且 exitCode=0；failed 仅在 build.status=failed 且有非零整数 exitCode；超时、启动失败、缺证据和不一致状态均 inconclusive。具体语法/依赖/链接归因仍须读编译器原诊断，不能把任意构建失败等同语法失败。
- `runs.*.execution.performed=false`，但 evidenceBundleRef 仍指向原始编译证据；`comparisonRef=null`，没有比较 artifact，行为覆盖计数均为 0。
- `runVerdict=not-evaluated`；`codeVerdict=behaviorVerdict=inconclusive`。这两个旧的综合结论不承载仅编译通过；功能 **UNVERIFIED**。任务 COMPLETED 表示编排收尾，不代表编译成功。
- 环境清理/污染结论独立保留。评估前失败或中途失败的报告同样使用 3.2，并按已取得证据报告编译；未发生侧不补造 evidence。

已发布 AgentRunRequest 1.0/1.1、EvaluationReport 3.0/3.1 schema 保持原文件；正常 job 仍按旧版本发请求和出报告。新增 1.2/3.2 注册到实际 Python loader、最新 contract manifest 与 release-files；Controller/Agent health 新增 supportedEvaluationModes。新增 schema 会改变完整 contractSetHash，**Controller 与所有参与 Agent 必须同包升级**，旧 Agent 会在既有 hash 门禁被拒。

仓库没有 TypeScript 消费者，未添加无消费者的兼容层。外部报告消费者须明确支持 3.2 后才能读取新模式；旧消费者应拒绝未知版本，不将编译报告转成行为 PASS。

## 人工检查与待验证

初始人工追踪：提交校验→分类准入→InputProfile 限制→runner 维度预检→模式传递/1.2 选择→Agent 构建与跳过运行→源/目标清理→证据校验→3.2 报告/Markdown→异常报告→schema loader/contract manifest/release-files。当时仅使用原生文本读取、检索、JSON 文本解析和 Git diff 检查；随后用户授权实际运行已有测试，执行范围另见回归记录，没有连接现役 Controller 或执行危险转换样本。

已纳入最终通过套件的回归用例：

| 单一变量/场景 | 预期信号 |
|---|---|
| 仅把普通请求改为 build-only | mock 命令调用只有 build；不调用行为采集或比较；保留双侧 build |
| 源编译 exitCode 改成 1 或 null | 前者源 failed，后者源 inconclusive；清理正常时两者仍构建目标 |
| 目标编译 exitCode 改成 1 | 目标 failed；功能仍 inconclusive |
| 源/目标 cleanup 改成 contaminated | 保留已取证据、QUARANTINED；源污染时不构建目标 |
| 同 runner 改成跨系统双 runner | 两侧依次分配/清理，模式和证据不混用 |
| 增加 runCommand、观察维度或运行输入，或删除 buildCommand | Agent 400 且无命令调用 |
| 分类改成 BLOCKED | Controller 403，零 Agent 调用 |
| 报告改成 matched、执行 performed=true 或非零行为覆盖 | 新报告 schema 拒绝 |

这些用例已随本地产品套件通过；原日志/XML 和被测源码身份见回归记录。本仓库没有搭建新测试框架。仍须在发布支持 Python 环境补回归，并在获批一次性隔离环境做真实编译/清理验收；本地 mock 结果不能替代真实工具链和隔离证据。

再做一项真实最小验收：同一合法无害库 capsule，固定所有输入，唯一改变 manifest 的 mode 和相应不可运行字段；在正确升级、已验证隔离的 VM 中确认双侧编译诊断、样本未启动、无 comparison、清理恢复；另一轮只改变一侧为合法编译错误，确认另一侧证据仍取得。转换适配已按当前协议同步，现场验收记录在实测证据齐备后另行追加。

双侧 build-only 仍使用双侧 capsule；生成前独立源预检使用当前 `POST /api/source-preflights`，见平台工作包，不造目标绕过顺序。没有增加提交、打包或测试调度脚本。

## 回退

2026-10-11 后续[观测质量修订](observation-quality.md)已叠加修改 `report_builder.py`、`test_agent_run.py`、README 与字段登记；本页原 `build-only.patch` 保持历史原件，没有重新生成。下述“已通过反向检查”属于生成该补丁时的记录，不能用于当前工作树。当前回退须先拆清这些重叠改动，不直接反向应用旧补丁，不强制覆盖，也不连带删除开始时已有安装脚本/tools 改动。

本轮改动清单以同目录 `build-only.patch` 为准；补丁排除开始时已存在的两个 Agent 安装脚本改动与 tools/，不覆盖它们。该补丁包含新增 schema/fixture 的删除反向操作。回退前在仓库根执行 `git apply --reverse --check --ignore-space-change docs/build-only.patch`，检查通过后再执行 `git apply --reverse --ignore-space-change docs/build-only.patch`；空白匹配选项用于本地 LF/CRLF 差异。本轮已通过该反向适用性检查，未实际回退。有后续重叠修改时停止并按 diff 人工回退，不强制覆盖。

本页与补丁保留作审计交接记录；原补丁只代表生成时版本，不覆盖之后叠加的修订。code_convert 的“仅编译机制（2026-10-11）”与当前协议适配位于另一仓库，不在补丁内；回退平台协议时须同步人工调整适配，不连带回退其他既有改动。部署与本地工作树回退分别处理，以实际发布记录为准。
