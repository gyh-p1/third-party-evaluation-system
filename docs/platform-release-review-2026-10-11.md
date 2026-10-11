# 评估侧发布前收口审查（2026-10-11）

**结论：本轮已确认的 P0/P1 平台修订及转换适配已完成实现、回归和静态交接，可以提交推送并准备 1.0.29 发布包。** 该结论限定于本轮修订范围，不关闭整个 Stage 3，不将未纳入实现的能力或真实 VM 验收写成已完成。

## 1. 本轮交付对账

| 已确认工作 | 实际实现及消费者 | 收口情况 |
|---|---|---|
| 独立源侧预检 | source-only manifest/report、source-preflights API、单 source runner、分类/授权门禁、构建/适用基线及清理 | 已实现；不需要或接受 target 树 |
| 双侧及源侧仅编译 | AgentRunRequest 1.2、EvaluationReport 3.2；InputProfile 1.0；真实 build、明确跳过运行和比较 | 已实现；不静默降级行为 1.1 |
| C# 诊断产出契约 | 实际 `/run` 的缺 csproj producer 与异常 fallback，经实际 loader 校验 | mock 路径回归通过；真实 C# 工具链验收另列 |
| 观察充分性、JSON 与统计 | 有效 build/execution/capture、全局诊断、明确文件范围静默补充、深拷贝、严格 bool/int 类型、coverage 解释 | 已实现；独立 oracle 与业务覆盖分开 |
| 收尾及证据链 | 实际阶段核件、请求/角色身份/原 HTTP body/解析响应/canonical bundle/冻结条件/清理；异常报告；closure 阻断 | 已实现；未知调用或清理不结束、不重放 |
| 原件与归因 | 白名单原字节 API、append-only annotations/supersedes | 已实现；不覆盖原 verdict/原件 |
| 提交恢复 | 可选 submissionId 精确材料复用，busy 未建 job 与未知 ETA，遗留 job 无清理证明保持阻断 | 已实现；不声称分布式去重、搜索或自动重试 |
| 实现与发布身份 | Controller/Agent/evaluationCore 启动身份、文件漂移阻断、实际 schema loader 与 release-files 登记 | 已实现；安装器契约 pin 已同步当前集合 |
| 转换适配 | 离线完整请求、报告 kind、取证/closure、恢复和比较规则；发现入口→根步骤 1→框架契约强制加载 | 已同步；54 个分支 Skill 的根回链已回查 |

## 2. 原始优化输入逐项处置

输入文档中的建议用于问题审查，不自动构成实现命令。本次回读 optimization-inputs.md §3.1–3.9，按其问题类别逐项对账：

| 原始问题类别 | 当前处置与明确边界 |
|---|---|
| 耗时/绝对目录/动态端口/archive_bytes 消噪 | v2 只映射明确绝对目录前缀，保留相对文件名和计时值；保存实际配置。计时/压缩大小不全局忽略，需冻结允许差异、可用的明确字段策略或重新准备 oracle；混合差异中剩余 major 仍阻断 |
| C# schema 拒收 | producer/fallback 契约回归通过，已发布 EvidenceBundle schema 不改写；真实目标编译与历史阻断现场消除待验收 |
| 空观察/退化观察 matched | 有效执行、采集、内容和覆盖共同核对，空流不能独立通过；字符串相同不能证明业务到达。没有独立采集支撑时不按 DRIVER-FAILURE/usage 字样猜测来源，输出来源保留 UNVERIFIED |
| semantic_pass 计数误读 | verdict、维度观察/确定比较数、独立关键断言分别解释，不合成单一成功率，不把 semantic_pass 当编译或完整业务 PASS |
| digest 与 normalizedText 误读 | 保留两侧原 stream/digest 与规范化比较、规则配置；深拷贝不改原 JSON；原 HTTP body 不冒充程序 stdout 原字节 |
| stderrMode 无忽略档位 | 保持 exact/normalized-text/json-structural；未新增忽略整条流的档位。目录差异可按已冻结 v2 精确映射，真实错误及未知允许差异保留判定，不以隐藏 stderr 求通过 |
| 分类器 hostname 误判 | 分类器本体在转换仓库，未在本次平台修订中修改；平台继续消费钉住身份和准入，不手改分类 JSON。误判仍须独立修订/重新分类材料 |
| caseId、busy、freeze note 更正 | 前置身份说明，真实服务端准入；busy 返回未建 job/未知 ETA；submissionId 恢复原回执；annotations 追加更正，不改原件 |
| applicable/coverage 与中途证据误读 | 统计解释明确输入声明≠充分观察；终态还核 closure/清理，CLEANING/未知不能收尾；原件按真实阶段取回 |

仍未实现的能力：网络隔离运行时采集及 network collector 接线、registry collector、事件级独立 oracle、程序/驱动输出来源和状态到达独立证明、分类器本体修订、忽略整条 stderr 的新协议。它们不属于本轮已确认实现范围，继续保留准备缺口或 UNVERIFIED，不将其计作完成。

## 3. 审查新发现及修复

1. Linux/macOS 安装器仍钉旧 `a9ed1445…` 契约集合，当前包会被拒收。已同步为 `sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac`，增加两个安装器 pin 对当前完整 schema 集合的回归。
2. 源预检主报告可为 PASS，而 closure/Markdown 仍默认 UNVERIFIED；仅编译摘要也错误显示未请求 oracle。已从真实源侧义务和清理取得 closure 状态，Markdown 按对应报告 kind/mode 判读；补 PASS、不符期望和仅编译一致性断言。
3. 先前只运行 Python 3.13.9，超出发布锁范围。通过 uv 发现已有 3.12.13，建立独立测试环境；再解压发布工具生成的嵌入式 Python 3.12.10 到本仓库忽略目录验证精确发布运行时。没有改变发布 Python 范围或安装全局依赖。

## 4. 实际回归与证据

| 执行 | 范围和结果 | 时间 | 退出码 |
|---|---|---|---|
| 新问题定向复现 | 6 failed，20 passed，原始失败保留 | 12.73 s | 1 |
| Python 3.12.13 | evaluation-core + Controller + VM Agent + release，**655 passed** | 62.43 s | 0 |
| 发布嵌入式 Python 3.12.10 | 相同完整套件，**655 passed** | 60.12 s | 0 |

655 = 634 项产品测试 + 21 项发布工具测试；两次完整执行不重复计数。新增四个参数实例验证两个安装器 pin 与源预检 PASS/UNVERIFIED 一致性，其余已有仅编译/源预检断言被加强。此前 [651 项历史回归](platform-regression-2026-10-11.md)保留原环境和结果，不覆盖。

3.12.13 环境按两份发布锁安装产品依赖。3.12.10 使用准备好的 Windows Agent wheelhouse 离线安装两份锁；pytest 9.0.3 从独立测试环境加载，产品依赖路径在其前。仅测试副本的 `python312._pth` 加入仓库模块和测试依赖路径，原 runtime.zip 未改；不是安装包运行时配置变更。既有无害临时进程 fixture 在用户授权的产品测试范围执行，没有危险转换样本或真实 VM/job。

完整输出位于本地 `out/platform-tests-2026-10-11/`，被 Git 忽略，须另行保留原件：

| 原件 | SHA-256 |
|---|---|
| audit-final-py312.log | `3830DC49B0B865034175E98DDCF305014ACCF9BF825669E431B7B7BCF3041FA0` |
| audit-final-py312.xml | `257CAEAC2E688E09921E96A1AA1464021D3EC8BF353AF489A6BF42876CB8EAEE` |
| audit-final-pinned.log | `8ED8502C863F30B9299446DF5AF8B9B83B015A136CE09B125E1846CB0AD21263` |
| audit-final-pinned.xml | `3133853848EC87425CE414E85A91121C412D208C0D6C23156B41D261B53CDF95` |
| audit-environment-pinned.txt | `4EB68645F2F52662D19BF42559E09E34377EB6A08D169D6D82E36FE96514FCF2` |
| audited-source.zip | `71F96C3709F08399ECD9C63B66131D9A82716E5249DA9A411487F9EE8A201586` |

audited-source.zip 覆盖最终产品/测试/发布目录；随后只补工程说明和转换适配。Git 提交会独立给出最终树身份。旧已发布 schema 的 tracked diff 为空；新增/修改的产品和说明文件 Git 空白检查通过。历史 `docs/build-only.patch` 原样保留，其中 unified diff 的空白上下文行会触发 trailing-whitespace 提示，不能为消除提示改写历史补丁；其 SHA-256 为 `9C15D675A6084F7E05D1E5AC87022392095E5793012F3FF8652E01292FB9C7F9`。没有将源码取证 ZIP、测试输出、依赖缓存、密钥或本地环境纳入提交范围。

## 5. 发布和现场验收

四个 wheelhouse 已准备：Controller Windows 24 个 wheel、Agent Windows 25、Agent Linux 28（含 cp311/cp312）、Agent macOS 25；Windows runtime 为固定 Python 3.12.10，源下载 SHA 已由现有工具校验。

提交推送后使用已有发布工具构建并校验 1.0.29 三系统离线包；具体命令、升级顺序、回退与验收见[部署交接](release-1.0.29-handoff.md)。实际包哈希、manifestHash 和源码提交以生成后的包校验记录为准，本页不预填成功。

本机尚未执行安装、服务切换、VM 操作或真实样本验收。现场须先确认无活动/未知 job，再同包升级三端并核契约/实现/工具链身份；源预检、双侧仅编译、真实 C# 编译、原件、清理和未知恢复逐项验收。网络/数据隔离、合法驱动、实际输出来源与业务覆盖仍分别举证。
