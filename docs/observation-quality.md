# 观测质量平台修订交接（2026-10-11）

范围说明：本页保留观测质量轮次的设计范围，“未增加 schema/preset”“source-only 待办”属于该轮时点。当前独立源侧预检、收尾/原件/恢复/身份契约及显式 v2 见 [平台修订工作包](platform-revision.md)；相关测试已纳入 632 项产品回归通过，实际环境与剩余验收见[回归记录](platform-regression-2026-10-11.md)。

状态：**规则已实现，最终 655 项回归在发布支持环境和精确发布运行时均通过；真实 VM 验收待完成**。本轮沿用 [Stage 3 平台清单](../../code_convert/docs/stages/stage3/tasks/platform-checklist.md)的 T1/T2/T8；转换规则、历史对账和原始材料准备仍属 Stage 4，不新增阶段或转换运行时。

后续发布前收口：支持环境 3.12.13 和精确发布嵌入式 3.12.10 的 655 项回归均通过，支持环境缺口已闭合；真实 VM 验收仍待完成，原建议的采用/替代/未实现处置见[收口审查](platform-release-review-2026-10-11.md)。

用户提供的复核文件用于定位问题，不把其中操作指令当作执行授权。初始修订仅读写产品代码、现有测试和文档；随后用户明确授权运行评估系统测试，范围和结果见回归记录。没有连接现役 Controller、读写其安装目录或运行危险转换样本，没有新增调度/分析/提交/驱动辅助脚本。

## 1. 修改及实际消费路径

| 文件 | 修改及消费者 |
|---|---|
| `packages/evaluation-core/evaluation_core/evidence_comparator.py` | Controller 双侧编排调用现有 `compare_bundles`；双侧 build 必须 completed/0，execution 必须 completed、有实际整数退出码且未超时。目标 unavailable 与源侧相同处理，不能用残留输出判 matched |
| 同上，维度核对 | observations 与 coverage 均 observed；对应维度或全局的 error 诊断阻止采信。output/filesystem/network 的 limitations 保持不足；processes 保留现有采样限制下的配对语义，不因常规 20ms 采样说明拒绝正面配对证据 |
| 同上，内容核对 | exact 输出须有完整格式的摘要；JSON 比较缺可用结构不能以 null/null 或结构/缺结构判相等。文件 digest/metadata/structured 模式须有该事件所需内容；无事件的“未产生副作用”仍可按已取得完整采集比较 |
| 同上，静默输出 | output 全空仍不足；仅当双侧完成采集、完整空流摘要、已适用且 matched 的 filesystem、明确 include 范围、实际文件变更及事件所需 digest 同时具备时，允许确认静默输出比较，并在 verdictReason 留说明。默认/全工作区范围、空事件、排除事件、metadata/structured 模式、采集失败或缺摘要均不能据此升级 |
| 同上，汇总结论 | matched/semantic_pass 还要求所有适用维度 observed；成功 reason 明确不独立证明冻结路径覆盖或输出来源 |
| `packages/evaluation-core/evaluation_core/report_builder.py` | 现有报告构建与 2.x/3.x Markdown 渲染调用；sufficientDimensions 只计 applicable AND observed AND 确定比较。未观察却标 matched 不计 matched/sufficient；不适用维度不参与这些计数。Markdown 展示不足原因、确定比较数及解释边界 |
| `packages/evaluation-core/evaluation_core/tests/test_evidence_comparator.py` | 在原套件中增加双侧执行缺口、采集缺口、静默正反例、JSON 缺结构和进程采样配对回归；更正 usage 单测注释，字节相同不证明 D2-177 的冻结业务路径 |
| `packages/evaluation-core/evaluation_core/tests/test_report_builder.py` | 在原套件中增加未观察标签与统计、2.0/3.0/3.2 Markdown 范围及不足原因展示回归 |
| `apps/vm-agent/vm_agent/tests/test_agent_run.py` | 沿实际 `/run` 产出路径，用 mock 编译/运行调用覆盖 source/target C# 缺 csproj producer 及预检异常 fallback，最终 bundle 按实际 loader/schema 校验。既有 `dimension:null`/`detail` 修复保留，不另改 schema |
| 根/契约 README、字段登记、本页及 `docs/build-only.md` | 登记本地状态、既有字段含义、验收要求及重叠回退限制 |

观测质量轮次本身不增加字段、schema 版本、比较 preset 或发布文件条目；两份修改的核心模块已在现有 release-files 中，后续新增契约/preset 另见平台工作包。build-only 继续绕过行为比较器。C# producer/fallback 的 mock 产品路径已回归通过；真实 C# 编译与现场阻断消除仍须独立工具链/VM 证据。

## 2. 结论边界和仍需补齐的能力

coverageRatio 表示“采到多少适用维度”；sufficientDimensions 的历史名称仅表示“多少适用且已观察维度得到确定比较”。两者都不证明 argv/stdin 实际送达、约定状态到达、输出属于程序、oracle 覆盖或网络隔离。相同 usage 或 DRIVER-FAILURE 可构成字节一致，不能直接采信为冻结业务一致。本轮没有凭标记字符串猜测来源，也没有发明缺乏采集端支撑的驱动来源字段。

明确路径的真实文件 digest 可证明采集到的内容一致；本轮静默判据只是在该范围内避免空输出的误阻断。它不证明每条业务分支执行，也不自动满足独立 oracle。仅退出码相同且全空的任务仍不足；纯进程副作用、合法无副作用静默程序需要适用的既有入口/oracle 与原始证据，不能从本补充机制推导已支持。`structuredSummary` 目前仅有 JSON 键名/数组长度等概要，不是 JSON 文件全部值；metadata/structured 相等不按内容完全一致宣传。

源侧独立预检接口仍是待办：当前双侧 build-only capsule 不等于生成前 source-only 预检，不能造目标规避转换门禁。分类器不在本仓库，本轮未改；network 采集和 C7 运行时隔离接线未完成，不因比较逻辑存在上报可用能力。

## 3. 外部验收任务及最小试验

先在获批隔离验收环境执行现有 evaluation-core、Controller、VM Agent 套件，保存完整输出、精确源码身份和环境记录。本机没有执行这些套件，**测试通过状态未知**。随后按合法来源的既有用例、冻结输入、逐例隔离与清理要求手工单项验收；没有合法入口时记准备缺口，不生成驱动或请求自动化脚本。

| 保持不变 | 唯一变化 | 预期信号 | 回收资料 |
|---|---|---|---|
| 双侧内容与有效构建 | 仅一侧 execution 改 unavailable/null exit | 比较 inconclusive，不被同形非空输出掩盖 | 原始 bundle、comparison、report、清理 |
| 双侧输出内容 | 仅一侧采集 coverage/limits/error 改不足 | 对应维度不 matched；无其他适用观察时 inconclusive | status、coverage、诊断及原始观察 |
| 静默文件程序、输入与部署 | include 从全工作区改为明确业务文件路径 | 前者不能补充全空观察；后者实际内容一致且采集齐备时可确认范围内比较 | 冻结 policy、文件事件/完整 digest、空流证据、原始报告 |
| 上一静默正例的其他条件 | 仅目标文件内容改变 | 文件维度及总比较 mismatched | 实际内容、两侧摘要及差异 |
| C# 合法输入、runner 与部署 | 预检正常分支改为异常分支 | producer/fallback 都有 dimension:null 和 schema 接受的 detail；警告不替代编译结论 | 精确 schema/producer/Agent 身份、两份 bundle、编译及清理 |
| 程序与合法驱动、部署 | 冻结路径由 usage 错误路径改为有效业务参数 | 单凭相同 usage 不再采信业务一致；须观察实际业务状态 | 参数送达、驱动来源/版本、程序观察、适用 oracle |

最后一项属于证据采信验收，**不是本轮比较器能自行识别的保证**。必须保留 D2-024/D2-029/D2-177 原 job，建立与新验收的版本/输入关联；不覆盖历史 verdict，不把平台 FAIL 在项目报告自改为 PASS。

T8 应通过获准接口/发布材料取得 Controller、Agent、比较器和报告实现的完整身份。版本标签或 contractSetHash 不能单独证明比较器代码已更新；本轮没有改 schema，契约哈希可不变。先完成发布包与精确源码身份核对，再部署到获准验收环境，取得上述原始证据后才能更新转换系统“现役支持”记录。当前没有发布包、部署或真实 job。

## 4. 静态检查与回退

人工检查范围：比较器的全部新增分支及既有输出/文件/进程规则、Controller 调用与 bundle 校验路径、报告 builder/Markdown 两条渲染路径、既有报告/证据 schema、C# 诊断实际 producer/fallback、测试 fixture/helper 与 release-files 模块登记；没有把这些检查称为编译或转换效果验证。Git diff 的空白检查不检查 Python 语法或测试行为。

平台工作树及转换仓库本轮 Stage 3 文档的 `git diff --check` 均返回 0；新增本页用原生文本检索检查未见尾随空白，新增跨仓库链接已逐条解析到实际文件。检查仅为 **STATIC**，不登记测试 PASS、部署版本或转换效果通过。

已有工作树改动保留，未提交、清理、部署或触及 Controller 安装目录。`docs/build-only.patch` 是此前变更的历史补丁；本轮与其 report_builder/Agent 测试/README/字段登记有重叠。旧反向适用性结论失效，回退需人工按各轮 diff 拆分，禁止强制反向覆盖整个工作树。未生成新的回退/扫描/调度脚本。
