# 关键坑存在性验证与修订撤回记录

日期：2026-10-13。状态：VERIFYING_EXISTENCE（存在性/归因核对中），未标记修订完成。

追加范围状态：用户随后允许应用评估侧可采纳部分。**本次两类证据诊断提示的源码修订已完成、静态回读完成；测试/现场验收 UNVERIFIED。** 下述 ROOT 自动补齐仍保持撤回，相关根因仍待证。

用户明确要求先验证“坑”的真实存在性，不因列为坑就修复。本轮曾提前新增 macOS DOTNET_ROOT 发现逻辑、对应测试及消费说明；因根因未实证，已撤回这些实现和规则改动。此文件保留过程记录，不是现行能力声明或修复交接。

## 已证实与未证实

D2-158 精确 job `eval-20261012-152838-2112e407` 的原 evidence 支持：macOS 目标 build completed/0；直接运行 apphost exit 131，stderr 为 `.NET location: Not found` 与找不到 libhostfxr.dylib；提交工程已含 RollForward=Major。Linux 后续 `eval-20261012-153321-44c22f27` 采用相同程序树，进入 usage 路径并匹配。

它证明这一次启动故障真实发生，不证明整机 hostfxr 缺失，也不证明由 Agent 缺 DOTNET_ROOT、默认安装路径、架构或某个确定代码缺陷导致。当前候选源码的环境继承方式只是定位线索，不能反推实际部署进程环境，更不能凭这个假设改平台。

目前没有取得该 macOS job 时刻的 dotnet 真实安装根、适用架构的 hostfxr 文件、Agent 与子进程的非敏感环境、精确部署实现与配置对应，以及单变量条件下的对照证据。因此自动补 DOTNET_ROOT 的修复不进入现行实现；未执行测试、编译、安装包构建、部署、真实 VM 或转换样本。

## 后续门槛

17 条分别核“具体事件是否发生”“在什么版本/输入条件发生”“原因是否可定位”“当前是否仍存在”“是否需要修改”。旧版系统事件、协议合法拒收、源侧 SDK 不兼容、一般操作纪律不自动算作新版平台缺陷。

优先收集已有原件；仅在现有证据不足且有批准的隔离/输入/驱动条件时设计单变量试验，不编写辅助程序，不访问 Controller 安装目录或 jobs。明确当前代码/配置责任并完成修订后才能标修订完成；运行验证与现场部署另外记录，不能用源码或 mock 通过代替 macOS 验收。

详细存在性台账由转换仓库的 `docs/stages/stage4/reviews/key-pitfalls-audit-2026-10-13/existence-check.md` 维护。原 evidence、旧审查和预存工作区改动保留。

## 本次评估侧采纳的诊断提示

对原第4、12、13条，采纳“从真实失败文本提供排查线索”的部分。D2-158 的宿主查找失败和 D2-061 的驱动 SyntaxError 原 evidence 已读取；当前 VM Agent 回传原 stderr，但没有对应结构化提示。后者是旧版历史案例，仅用来定义已有真实错误特征，不证明新版已重现同一操作故障。

`apps/vm-agent/vm_agent/app/observations.py` 在现有模块内增加纯文本诊断函数，`app/main.py` 在普通执行和 processes 分支取得 run_raw 后共同消费：

| 诊断 code | 触发条件 | 解释边界 |
|---|---|---|
| DOTNET_HOST_LOOKUP_FAILURE_REPORTED | 本角色 C#/.NET、真实整数退出131、空stdout、未超时且完整未截断stderr同时含 App host version、.NET location: Not found 和精确 libhostfxr.dylib/0x80008083 特征 | 表示stderr报告了该错误，安装/架构/环境仍须验证；不证明库从整机缺失或 Agent 的 ROOT 配置错误 |
| DRIVER_SYNTAX_ERROR_REPORTED | 真实退出1、空stdout、未超时且完整stderr；命令直接用Python解释器调用run_case.py，File行指向本次被调用的精确路径并含SyntaxError | 表示该流报告驱动位置的解析错误；实际批准版本和输出来源仍需回读，不把任意业务源码/导入文件的SyntaxError归入驱动 |

两者均为现有 collectorDiagnostics 形状的 warning/dimension=null，消息为固定非敏感提示，不复制原stderr/环境。stderr、stdout、摘要、退出码、execution.status、观察状态和原平台判定保持原生成路径；采集成功与业务是否运行分别解释。现有比较器只因 error 等证据不足条件拒采，warning不改可比较性，源码已回读该消费者。

不更改命令、环境、RollForward、OS或样本，不自动重跑或自动修复，不新增schema、门禁、比较器或独立辅助工具；没有根据PID关系或CS5001待证因果改平台。两处产品模块已在release-files.json登记，无需扩大发布清单。

## 检查与交付

- 在既有 test_observations.py 增加正常识别及成功/其他退出、非整数、超时、stdout非空、截断/未完整采集、缺特征、非.NET角色、非驱动命令/错误位置反例；核输入原件不变、observed仍保持。
- 在既有 test_agent_run.py 增加 source/target × output/processes × 两类签名的mock回传用例，核原退出/stderr/status和schema形状；不执行任何 .NET/Python驱动或样本。
- 人工回读 producer、共同调用点、warning消费者、diagnostic schema和发布清单；git diff --check通过。新增源码/测试及README/本记录回读完成。
- **未运行pytest、编译、发布构建、Controller/VM或危险样本，未部署；没有测试通过数。** 源码完成不代表现役平台已有提示、真实根因已修复或17条均是平台缺陷。后续运行验收须按用户确认范围取得独立证据，历史655项测试不适用于本次。
