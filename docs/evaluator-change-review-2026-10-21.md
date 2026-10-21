# 转换侧与评估侧改动审查（2026-10-21）

审查目标：确认改动有原问题或必要契约依据、处于本次优化授权范围，保持样本业务语义；区分边界补充、明确纠错和无关功能扩张。本页是审查记录，不是发布批准或 D4 重评结果。

结论：主要改动有明确依据，未发现新增攻击能力、重写 D4 业务程序或另建转换运行时。转换知识强调保持源语义，评估扩展主要补输入校验、取证、诊断与恢复边界。但不能断言评估系统全部行为原样不变：分类误报修正、语言别名准入、v2 路径保护、旧 PowerShell 解析降为未验证均有意改变相应边界的受理／判定。下文保留当次审查复现的三个问题和失败证据；用户随后确认修订，最新处置见[修订记录](evaluator-review-revision-2026-10-21.md)，不以新结果覆盖原审查失败。

## 1. 已复现的实现问题

### R1 / P1：旧 job 的审阅令牌未绑定实际恢复 scope

位置：[job_maintenance.py](../apps/remote-controller/remote_host_controller/app/services/job_maintenance.py) 的 `_fingerprint`（54 行）、旧 job 分支（144 行）、`start`（255 行）。

`reviewToken` 只摘要 job 文件。没有 `request.recoveryScope` 的旧 job 以当前 runner 配置生成 VM scope。维护者取得 plan 后，若同 runnerId 的 snapshot／VMX／Agent 配置改变，job 文件未变，旧 token 仍有效；POST 会把当前新 scope 当作已审阅范围。后台复核只比较 POST 时记录的 scope，不能发现 GET→POST 的变化。此问题不需要改变 job 文件，也不是隔离环境缺失。

纯 mock 复现：旧 job 的 plan 显示原快照，随后仅将当前 runner 快照换成 `different-unreviewed-snapshot`，携带旧 token 请求恢复。实际 HTTP 200、`SUCCEEDED`，mock 恢复使用新快照；应当拒绝并要求重新审阅。带完整受理 scope 的新 job 有额外配置一致性检查，不能把本结论外推到所有 job。

建议：分开原件指纹与审阅指纹，把精确恢复 scope／必要操作上下文绑定到审阅令牌；GET→POST→后台执行均复核。旧 job 仅有 runnerId 时，不宣称能证明历史 VM 物理身份；缺该依据的恢复应明确限制或补齐合法映射。

### R2 / P2：进程指纹采集先于超时监控，可能改变阶段时间语义

位置：[main.py](../apps/vm-agent/vm_agent/app/main.py) 531–535 行；[process_collector.py](../apps/vm-agent/vm_agent/app/process_collector.py) 59–75 行；[launch_provenance.py](../apps/vm-agent/vm_agent/app/launch_provenance.py) 31–38 行。

新代码启动子进程后同步观察 OS 进程并读取、摘要最多 64 MiB 的 executable，然后才调用带超时的 `communicate_bounded`。扣除已经花费的时间不能补回之前未启用的超时监控；若进程在慢采集期间已经超预算并退出，后续 wait 可立即成功。

纯 mock 复现：请求预算 1 s，模拟指纹检查期间子进程持续运行到第 5 s 后退出 0，结果仍 `success=true`、`duration_ms=5000`。测试不启动进程、不等待 5 s。此测试证明调用顺序与超预算后的成功路径，不是实测某台 VM 的哈希耗时。

建议：先启用输出采集与阶段截止时间，再做可中止、受限的尽力指纹检查；超时取证保持 UNVERIFIED，不应延长程序允许存活时间。普通执行与进程观察两条路径应保持一致。

### R3 / P2：新增 v3 仍默认按端口数值消噪，不能保证固定端点保护

位置：[evidence_comparator.py](../packages/evaluation-core/evaluation_core/evidence_comparator.py) 43–45、228–241 行；转换侧 [比较适配](../../code_convert/references/adapter/controller/comparison-policy-adapter.md) 的“候选 v3 临时路径保护”。

v3 默认排除了 temporary-paths，却仍默认包含 ephemeral-ports。仅凭 `port 50000` 的数值范围即替换 token，不能知道它是动态分配还是固定业务配置。数据回归中，固定文本 `configured service port 50000`→`configured service port 50001` 被降为 minor；默认 tolerate_minor=true 时，可继续支持宽松通过。这与方案 E12“固定端口变化不得掩盖”的保护要求不一致。

端口 token 算法在 HEAD 已存在；本轮没有首次引入该历史风险。问题在于新增 v3 继承它，而文档的固定端点保护表述过强。严格比较未受此影响，已保存旧结果没有被重算。

建议：新 v3 默认不启用端口消噪；动态关系仅在冻结允许且实际模式支持时显式使用。若保留默认，应收窄文档承诺并对混合固定／动态输出使用严格策略。不要为了“保持兼容”让新安全预设延续不满足保护条件的默认值；旧 v1/v2 的兼容范围另行保留。

## 2. 依据与范围核对

| 改动组 | 直接依据 | 范围判断与语义边界 |
|---|---|---|
| O1/O2/O4：Unicode、JSON 接受域、NUL、长度／深度、验证清单 | D4 交付审计 §4 的已定位分叉、原源码／目标和语言 API 语义 | 属于源行为保持及边界知识补充；没有新增统一拒绝策略、样本驱动或无限测试义务。环境缺库不自动豁免其它可测边界 |
| O3/O5：命名、逻辑模块、PowerShell 集合与清理 | 原甲方要求、D4-006 真实修订及集合／Rune 语义 | 保持合法原名及职责，必要改名有映射；不强制拆文件，不用惯用 API 改源业务 |
| O6/O7、E1/E2/E3/E14：身份、UTC、启动、完整文件集合 | D4-001/006 的拒收、D4-007 的启动失败；报告 #1 I-02/I-25 | 别名只归一登记名称，case／字节／数量继续核对；真实未来／过期授权仍拒绝；隔离布尔类型修正收紧非法值，不扩大授权 |
| E8/E11/E13/E15：文件消费、分阶段就绪、观察与 oracle 分层 | 报告 #1 I-15/I-08/I-11/I-19 及缺依赖／加载记录 | 固定平台解析器、只读库存、原件关联与诊断有依据；实际 shell 0 不再无条件被采信是有意纠错，非零退出／空输出仍按冻结含义处理 |
| E9/E10：阶段预算及工具链细分 | 报告 #2 I-32、#1 I-14/I-16 | 显式新字段才分阶段，旧预算优先级保留；默认关闭版本查询，库存不冒充实际构建能力。R2 是附加指纹检查造成的时间边界问题 |
| E12：路径消噪 | 报告 #2 I-31 的漏分隔符被掩盖 | v2 有根对时移除整路径吞噬属于定向纠错，v3 属新可选策略；会改变受影响新比较的结论，属于有依据的判定修正。R3 仍待解决 |
| E4/E5/E6：离线目录、独立断言、原字节及进程身份 | D4 的离线依赖、缺 oracle、rawArtifactRef/null 与 provenance/UNVERIFIED | 补可核证据，不自动安装／下载，不扩张业务能力；原字节默认关闭、前缀不冒充完整流，提供输入不冒充应用已消费 |
| E7：分类器 2.6 | D4-004 的 host.name、报告 #1 I-26 的版本元数据误报 | 有限静态上下文与正反例回归，完整源集合的网络信号撤销豁免，无全局 hostname／版本白名单；输出受理边界有意改变，须精确登记后消费 |
| E16：维护恢复／授权智能体操作 | 已有 Controller busy 事件／恢复文档、用户明确的授权方式 | 大部分维护代码是本轮前已存在的待发布改动，本轮保留、补适配与回归；不改旧 verdict，不将调度释放当清理原档闭环。R1 需要修正 |

依据文件：[转换方案](../../code_convert/docs/test/dataset-4/OPTIMIZATION-PLAN-2026-10-20.md)、[实施记录](../../code_convert/docs/test/dataset-4/OPTIMIZATION-RESULT-2026-10-20.md)、[E1–E16 方案](../../code_convert/docs/test/dataset-4/EVALUATOR-IMPROVEMENTS-2026-10-20.md)、[报告输入快照](../../code_convert/docs/test/dataset-4/evaluator-review-inputs/README.md)、[产品开发收口](evaluator-optimization-completion-2026-10-20.md)。用户在审查中恢复了六份原缺失文档，现已回读；文档缺失不再列为遗留问题。dataset-3 输入是归因索引，本轮没有对应原 job，不能声称已独立重验其全部故障。

## 3. “功能语义不变”的适用结论

- **样本业务实现**：八份 D4 最终主目标 SHA-256 均与交付审计 §3.1 一致；Git 未显示本批样本语言代码／输入／工程改动。可以确认本批优化没有重写这八份业务产物；这不证明产物原有的全量等价问题已经解决。
- **转换主流程与边界**：仍由当前模型按单项冻结、分类、适用源预检、转换、自审／有限修复、评估、分层交付；维护授权、样本执行授权、网络隔离独立，未增加转换调度框架或策略生成器。
- **评估主能力**：源／目标构建运行、原观察、独立断言、比较、清理继续分层；原始报告不追改。新字段／API／诊断与防误判属于本次范围，旧已发布请求／源预检 schema 字节保留。
- **明确改变的受理／判定边界**：别名等价、分类器误报豁免、非法授权类型拒收、v2 路径纠错、旧 PS 解析未验证限定。这些有依据且应显式发布；不能同时承诺评估系统所有输入、错误码和 verdict 永远完全相同。
- **暂不能承诺的部分**：R1/R2/R3 以及真实 VM 验收。R1/R2 与维护授权范围、程序时间边界有关，R3 与比较保护有关；均不属于可直接以环境限制豁免的事项。

额外核对固定 PS 解析器所用官方 API：PowerShell 7.6 [Parser.ParseFile 源码](https://github.com/PowerShell/PowerShell/blob/v7.6.0/src/System.Management.Automation/engine/parser/Parser.cs) 提供 AST／tokens／ParseError；本实现显式消费错误集合，方向合理。API 存在和 mock 正负见证仍不代替实际解释器的正负验收。

## 4. 本轮验证与变更

审查基线：code_convert HEAD `2bfc829`、评估仓库 HEAD `60ddeef` 及两边当前工作树，包括未跟踪新文件。两树均有先前未提交修改，未将全部 diff 归因本批。

2026-10-21 复跑既有维护套件：**857 passed / 108.55 s**；分类器 **79 tests OK / 1.195 s**，登记 SHA 与当前文件一致。新增三个审查负例为 **3 failed / 2.87 s**，分别复现 R1/R2/R3；失败即缺陷信号，未改成通过。测试集合不相加为转换通过数。

原件：`out/evaluator-maintenance-20261021-review/` 下的 `regression.log/xml`、`classifier.log`、`test_review_findings.py`、`review-probes-v3.log/xml`；较早的 probes 原件另存未覆盖。复用既有 out/release-venv，使用数据／模拟 Agent／VM、模拟进程及虚拟时钟，不启动真实样本或 Controller/VM 服务。两仓库 diff --check 通过。

本轮只新增本审查记录和忽略目录中的维护回归证据／审查测试；没有修改产品实现、转换规则、样本、历史 job、判定或部署。未暂存、提交、推送。后续最小修正应针对 R1/R2/R3，并保留上述反例；不需要据此重构整个系统。
