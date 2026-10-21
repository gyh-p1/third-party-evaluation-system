# 2026-10-21 审查问题修订与回归

用户确认修订[审查报告](evaluator-change-review-2026-10-21.md)中的 R1/R2/R3。本轮仅修正维护审阅、执行时间与比较保护三个评估边界，不改写 D4 的源／目标、输入、历史 job 或原始判定；未部署或操作真实 Controller／VM。

## 1. 修订内容与依据

| 问题 | 实际修改 | 保持的边界 |
|---|---|---|
| R1：旧 job 的审阅未绑定 VM 配置 | JobMaintenance 将原件 evidenceFingerprint 和 reviewToken 分开；后者绑定 job、原件及 plan 的精确恢复 scope／scope 缺口。POST、后台执行、逐台恢复前后重新核对。快照／VMX／Agent 地址变化使旧审阅失效 | POST 仍仅 action/reviewToken/operator/reason 四字段；不改原 job 证据。新成功回执核记录中的已审阅 scope 及当前原件，不因以后配置变化重新恢复旧 VM；旧成功格式继续按原件及操作摘要验证。旧 runnerId 不证明历史物理身份，维护者仍核合法映射／授权 |
| R2：指纹采集先于阶段超时监控 | 普通及进程观察路径均将指纹采集移入后台 LaunchObservation；不等待元数据才进入 communicate_bounded。最多 2 个未完成观察，0.25 s 尽力预算、64 KiB 分块且总计至多 64 MiB，取消／超时／失败或未完成时保留 UNVERIFIED；进入采集前已耗尽墙钟预算不能因随后退出 0 变成成功 | 不增加程序预算、不替换程序输入输出。取消在读块／OS 查询之间协作进行，阻塞 OS 读不能强行中断，后台线程不 join、不阻挡主执行路径，数量受限；不声称完整输入消费或每段输出来源已认证 |
| R3：新 v3 默认仍吞固定高端口差异 | v3 默认文本 token 仅 timestamps，同时关闭 temporary-paths 和 ephemeral-ports；动态端口只在冻结允许且有保护条件时显式配置 | v1/v2 默认保留；显式端口 token 的既有算法与重复关联约束保留。数值区间不证明动态性，混合固定／动态流不能得到字段级保护时用严格比较。旧报告不重算 |

产品修改位于 `apps/remote-controller/.../job_maintenance.py`、`apps/vm-agent/.../{launch_provenance,main,process_collector}.py` 和 `packages/evaluation-core/.../evidence_comparator.py`。正式回归分别补入 test_job_maintenance.py、test_maintenance_extensions.py、test_evaluator_optimization.py，没有新增转换辅助驱动或调度程序。

转换侧同步 controller-job-recovery-adapter、comparison-policy-adapter、platform-revision-adapter §6.3 及方案导航；产品侧恢复文档、README、前轮收口与审查入口指向本记录。此前记录和失败原件保留，未把历史失败改为成功。

## 2. 实际验证

复用既有 `out/release-venv/Scripts/python.exe`（Python 3.12.13），不新增／下载依赖。状态根及导入用配置均位于 `out/evaluator-revision-20261021/`；配置显式使用 mock provider、禁启动准备／版本查询、使用维护目录，无真实 VM 或安装目录访问。所有新增 Agent 用例禁止进程启动，涉及执行路径的测试使用模拟进程、采集结果／时钟及线程事件，不运行样本。

| 验证范围 | 结果 | 原件 |
|---|---|---|
| 三个改动模块的定向维护回归 | **124 passed / 37.53 s** | focused-v3.log/xml |
| evaluation-core 全部、Controller 全部、选定 Agent 维护测试、发布工具 | **877 passed / 114.17 s** | regression.log/xml |
| 两仓库 Git 文本检查 | diff --check 通过 | 原生命令结果 |
| 分类器身份 | 最终 2.6 SHA 仍为 9a74610cbd293dea2280002a43edf71f28be3fc4e64ea866dcd2224b1c34d28d | 原生 SHA256 回读；本轮未改／未重跑分类器 |

定向与完整回归有交集，不相加。877 项是在此前 857 项上增加 20 项边界／兼容用例，不是新增转换通过数。完整套件仍不包含真实 Agent 样本执行／进程采集 fixture 的测试，不冒充实机程序验收。

新增用例核：legacy scope 的 snapshot／VMX／Agent URL 变化、排队后与恢复中漂移、原成功回执及新回执保持；普通执行／进程观察均不因慢元数据延迟超时／原输出，已超预算退出 0 仍超时；观察数量限制、失败／取消／完成的证据状态；固定低／高端口的 v3 默认保护、旧预设及显式动态端口与重复关系兼容。

原审查的 `out/evaluator-maintenance-20261021-review/review-probes-v3.log/xml` 保留 **3 failed** 的修前证据。本轮正式回归承接反例并补齐控制条件；不回写旧日志或仅靠变更断言取得通过。当前输出目录均受既有忽略规则约束。

测试准备的实际失败也保留：首条启动命令被自动审批以 blocked by policy 拒绝；移除环境删除操作后，空配置环境变量被解释成目录，首次收集报错（focused.log/xml）。改用显式维护配置后，focused-v2 发现一个模拟进程缺 kill 接口的测试夹具错误（120 passed/1 failed），补齐夹具并增补边界后 focused-v3 和完整回归通过。没有将这些准备失败归为样本或产品执行失败。

## 3. 语义及交付范围

这三个修订属于本次授权的评估边界纠错：scope 变化时拒绝过期审阅、到期时不延长进程允许存活、固定高端口变化不默认降为噪声。它们会有意改变对应错误边界的受理／判定；不能宣称所有输入的返回值完全相同。样本业务算法、转换方向、独立断言语义、安全授权与隔离要求、已有成功事实／历史原判均保留。

本轮未更改 schema 或分类器身份；契约集合继续为 `sha256:53a6cb1bb7be5377fb3fdcc19754ec7a48badb58e1d143c16885cafc0693fad7`，发布工具回归核其 pin。实现字节已变化，即使集合相同也必须核真实发布／实现身份，不能把旧服务视为已修正。

真实部署、离线供应、隔离环境的解析正负验收、跨系统原字节及维护故障恢复仍未执行；维护单测不升级 D4 旧结论。保留既有及并行工作区改动，未暂存、提交或推送。
