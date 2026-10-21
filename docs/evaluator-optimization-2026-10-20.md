# dataset-4 评估侧优化：源码实施与验收记录

最新续轮已补齐可独立开发缺口，见[第二轮收口](evaluator-optimization-completion-2026-10-20.md)。本页保留首轮实现／测试快照；E4/E6/E7 的“未完成”和 039751… 是当时状态，不是最新源码。当前候选 hash 为 53a6cb…，仍未发布部署。

日期：2026-10-20。状态：候选源码开发，本轮未发布、部署或提交真实评估。依据为转换仓库的 E1–E16 方案及两份故障归因报告；报告是问题线索，不是已经独立重验的现役故障。

本轮在评估系统源码仓库开发，保留开始前已有的 Controller 维护恢复、metadata 准入及相关测试改动；没有访问 Controller 安装目录/jobs。转换样本不在本机编译、解析或运行。维护测试使用既有 CPython 3.12 测试环境、数据 fixture、模拟 HTTP/VM/Agent；新增 Agent 测试有进程启动禁止断言，执行入口全部替换为 fake。

## 1. 已实现范围及仍需完成的部分

| 方案项 | 本轮源码结果 | 验证范围／剩余条件 |
|---|---|---|
| E1 身份／语言别名 | 准入按登记语言别名比较方向，保留原 manifest、分类及文件身份；新增字段级错误和有界文件差集／内容计数 | 正确别名放行；真实方向、case、task、哈希、文件数量差异仍拒绝。沿用原内容摘要多重集策略，容忍分类树／capsule 名称布局差别；不是新增按文件名放行策略 |
| E2 时间诊断 | 缺失／不可解析与未来授权分开；403 附本次真正校验的 serverTimeUtc | 不返回原授权文本／密钥，不放宽未来或过期授权；不自动回填客户端时间 |
| E3 启动与构建阶段 | COMMAND_LAUNCH_FAILED 区分 build/run、cwd 不存在、入口缺失、权限及其它 OS 错误；保留原 stderr 与退出事实 | Windows 裸 exe 查找行为保持原样，继续要求显式合法入口；构建成功不覆盖启动失败 |
| E5 独立断言 | 新增回归锁定双方相同错误输出仍不能满足独立 oracle，沿用已有 FunctionalProfile | 不新增通用事件 oracle，不提升旧 UNVERIFIED，不把 output 维度 coverage 当路径覆盖 |
| E8 命令传递 | 每阶段记录 shell=false、命令表示、实际解析／解析后路径定位的 argv 摘要、参数个数及相对 cwd；数组参数中的 $ 正文不会再经 Agent 外壳展开 | 只证明 Agent 收到／准备调用的 argv 身份；不证明解析器消费了预期文件。inputConsumption 继续 UNVERIFIED；真实 PowerShell 正负解析对照及调用端外壳复验待隔离环境进行，不能宣布空跑问题已全面解决 |
| E9 阶段预算 | AgentRunRequest 1.3、源预检 manifest 1.1、comparison manifest 1.1；构建与运行分开冻结；HTTP 预算覆盖实际两阶段加宽限；BUILD_TIMEOUT 无编译器退出码时单列 | 默认/旧请求优先级不变，不设全局 180 s，不自动改用户预算；新能力缺失时拒绝执行而非丢字段 |
| E10 工具链 | Agent health 给出可用工具清单，可选择在启动时用固定参数、2 s／每流 4 KiB 上限查询版本；Controller 保存角色身份快照中的清单 | GCC 名称实际报告 clang 时记 clang；版本探针默认关闭，失败/未请求不猜版本；ABI、SDK、链接器及实际构建选择仍未知。不是 MSVC／SDK 或离线包安装功能 |
| E11 分阶段取证 | 新增 GET /api/jobs/{jobId}/artifact-readiness，逐件给出 available/pending/missing/not-applicable/invalid，核结构化件 schema／可核身份 | source-only、build-only、无独立 oracle 各按适用范围；CLEANING 中 evidence 已就绪不推定 report 或 cleanup 已完成。库存快照非跨文件原子快照，closure 仍是真源；missing 不自动表示应该生成的义务违约 |
| E12 归一化保护 | 修复 v2 有显式根时仍套用整条临时路径掩盖的漏洞；新增 opt-in noise-tolerant-v3，默认不掩盖临时路径，显式启用时必须有精确根对 | 相同业务后缀可保留有限 semantic match；漏分隔符、文件名、重复关系、未登记根及固定端口变化仍保留。v1 与无根旧 v2 保持旧行为，strict 默认不变；旧报告不重算 |
| E13 基线归因 | 缺独立 oracle 与输出观察无效／截断分别列原因，Markdown 解释进程完成、观察、独立断言三者 | 没 oracle 不自动等于源构建失败；没有观察也不形成有效基线。平台 UNVERIFIED 不改判 |
| E14 包装和准入 | 身份差集诊断接入双侧与源预检 API，比较提交的非对象分类／授权 JSON 在受理前拒绝；沿用现有 ZIP 路径及 metadata 硬拒绝 | ZIP/源树保护与已有 metadata 回归一并核；不新增打包工具、不自动修写冻结 capsule |
| E15 分层报告 | 新阶段诊断与现有 build/execution/functional/closure 分层相接，保留真实编译失败，不依赖 codeVerdict | 不创建库 main、AfterBuild 钩子、假依赖或新样本驱动；依赖／加载问题继续按实际阶段归因 |
| E16 恢复 | 复用原有待发布维护代码并执行其模拟故障回归；维护文档同步管理者可授权智能体执行的政策 | 本轮未触发实际恢复。独立维护凭据、reviewToken、精确 VM scope、活动任务互斥和 SUCCEEDED/cleanup/scheduling 三重核对不变；有授权不等于已部署 |
| E4 离线依赖 | 未安装或提供新的离线语言包／SDK | 需要环境维护提供可追溯的离线供给、许可及版本证据；未承诺完整 Unicode 或 WindowsDesktop targeting pack |
| E6 原字节／工具身份 | 原有 Agent HTTP response.body 原件路径继续保留；本轮增加 argv 身份及候选工具清单 | 程序 stdout/stderr 独立原字节下载、实际选中工具指纹和程序/驱动输出来源认证未实现；rawArtifactRef=null 和 provenance=UNVERIFIED 继续如实保留 |
| E7 分类器上下文 | 本轮未改登记安全分类器及其 SHA | 应由分类器维护流程对字段标签／程序集版本及混合网络反例单独回归、登记；不以全局白名单修复误报 |

## 2. 新旧协议与发布影响

新增 schema 与 fixture 已登记 loader 和 release-files，原已发布 schema 文件不改写。具名契约清单将最新 AgentRunRequest 指向 1.3、SourcePreflightManifest 指向 1.1；旧 1.0/1.1/1.2 Agent 请求和 1.0 源预检仍由原适配处理。EvaluationReport、InputProfile、EvidenceBundle 及旧比较标签不新增版本。

新契约集合：`sha256:0397516d5317a0d4b6c1fd51df19889bfd79da7d1f73d28689974008ce2a2283`。Linux/macOS 安装器 pin 已随源码同步，新增回归核 pin 与实际 schema 集合一致。Controller 与 Agent 必须一起升级；本文不代表现役 contractSetHash。

新 manifest 的角色示例（示意，不提交）：

```json
{
  "buildCommand": ["go", "build", "-o", "program", "main.go"],
  "runCommand": ["./program"],
  "buildTimeoutSeconds": 120,
  "runTimeoutSeconds": 30
}
```

外层使用 manifest schemaVersion=1.1。每阶段依次取显式阶段字段、旧 manifest.timeoutSeconds、InputProfile.timeoutSeconds、默认 20 s。build-only 禁止 runCommand/runTimeoutSeconds，仍禁止 stdin/argv/行为观察与 FunctionalProfile。Controller 仅在角色声明阶段字段时发送 AgentRunRequest 1.3，并核 Agent 宣告支持；否则沿原版本选择。HTTP 超时至少为实际请求的构建预算＋运行预算＋原 60 s 回传宽限，且不低于既有配置时限。

Controller health 显式宣告 supportedComparisonManifestVersions、supportedSourcePreflightManifestVersions、supportedArtifactReadinessVersions；调用端须据实际声明及产品身份选新协议。版本库存使用 `capabilities.probe_toolchain_versions: true` 显式开启，仅 VM Agent 启动时查询固定系统工具；默认 false 不启动任何版本进程。健康清单只列可用候选，不代表构建实际使用的工具，更不证明 ABI/SDK/隔离。

新的安全路径策略可在合法变体中显式选择，根对须来自该次精确环境证据，不用示例代替：

```yaml
comparison:
  preset: noise-tolerant-v3
  text_tokens: [temporary-paths]
  workspace_path_pairs:
    - ['/tmp/example/source/session/', 'C:\Temp\example\target\session\']
```

根后的业务相对路径保持比较；不会把嵌套目录分隔符全局改写成等价。v1 仍可能掩盖整条路径，不适合证明路径拼接正确；新任务优先使用 strict 或显式受限 v3。配置变更不追认旧 semantic_pass，原件与原判照旧保存。

## 3. 本轮检查与未验证边界

测试命令使用 `out/release-venv/Scripts/python.exe -B -m pytest`，PYTHONPATH 指向当前源码四个根，状态目录指向忽略的 out/evaluator-maintenance-20261020/state；不继承现役 VMware/维护凭据。JUnit 和终端日志保存在同一忽略目录。没有安装依赖或修改全局 Python。

实际解释器为 CPython **3.12.13**。已取得以下结果，范围有交集，不能相加为独立通过总数，也不是 dataset-4 转换通过数：

| 检查 | 实际结果 | 本地原件 |
|---|---|---|
| 初始定向回归 | 45 passed，5.58 s | focused.xml |
| 主回归：evaluation-core 全部、Controller 全部、选定 Agent 维护测试 | **748 passed，85.89 s** | regression.log / regression.xml |
| 增补源预检 1.1／拒收／探针边界与发布工具 | 85 passed，10.74 s | final-focused-release.log / final-focused-release.xml |
| 最终收口：新功能、实际 AgentClient、两端 health、config、契约集合、发布工具 | **142 passed，12.32 s** | final-verification.log / final-verification.xml |

以上原件位于 out/evaluator-maintenance-20261020/，受原 .gitignore 忽略，不参与代码交付。主回归未运行 Agent 实际启动 fixture 的 test_agent_run.py、process/capture 等进程测试；新 Agent 行为由禁止进程启动的模拟测试覆盖。没有将 mock 结果称为真实 PowerShell/编译器/VM 验收，也没有沿用历史 780 项数值。

契约 pin 检查曾按预期发现两个旧 pin，并发现旧测试仍修改此前具名 schema，已修正；该失败原件为 contract-pins-before.xml，未覆盖为成功记录。随后主回归及最终收口均通过。新增 schema/模块已进入发布清单，回归核对全部 schema 被列入，旧四份请求／源预检 schema 的 Git diff 为空。

两个源码仓库的 git diff --check 通过；新增未跟踪产品文件、测试、schema 与开发文档另用原生行末空白检索检查，无匹配。人工核对候选适配链接、root 导航和新／旧协议职责；文档检查不代替产品回归。

本轮没有运行 dataset-3/dataset-4 程序、构建转换目标、接入现役 Controller 或 VM、重评历史 job、部署／安装／打包产品、调用恢复接口、改动分类器。真实 Windows/Linux 的冷缓存预算、PowerShell 正负解析、网络隔离及维护恢复仍是发布前复验项。代码与模拟测试完成不等于这些动态验收已经完成。

不暂存、提交或推送；本仓库原有未提交改动保留。转换仓库的操作文档仍须先辨识实际服务协议，不能把本文候选字段直接写入旧服务 capsule。
