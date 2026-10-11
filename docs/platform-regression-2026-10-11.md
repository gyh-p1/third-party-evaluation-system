# 评估系统回归与转换适配记录（2026-10-11）

> 后续收口更新：本页保留初始 651 项/3.13.9 回归和当时的未提交状态。发布前审查已修复安装器契约 pin 与源预检 oracle 摘要一致性，并在 3.12.13 和精确发布嵌入式 3.12.10 分别完成 655 项回归；发布 Python 范围缺口已闭合，详见[收口审查](platform-release-review-2026-10-11.md)。真实 VM/job 验收仍未开展。

**结果：evaluation-core、Controller、VM Agent 的 632 项测试通过，发布工具的 19 项测试通过，合计 651 项。** 本记录对应实际执行结果；转换适配按当前正式协议编写，不使用“候选版本”分类。

## 1. 授权、执行范围与环境

用户明确授权“可以跑评估系统的测试，顺便针对最新的评估系统，看看需不需要更新转换系统的适配”。本次运行已有 pytest 套件，包含产品导入、进程内 API 测试、mock Agent/生命周期，以及既有测试中的无害临时进程/文件 fixture。没有执行用户危险样本、提交真实转换 job、连接远端 Controller、操作 VM 或读取 Controller 安装目录及 jobs；没有新增调度、驱动、打包或分析辅助脚本。

| 项 | 实际值 |
|---|---|
| 系统 | Windows，本机 PowerShell |
| Python | `D:/Develop/python.exe`，3.13.9 |
| pytest | 9.0.3 |
| 主要依赖 | fastapi 0.136.3、httpx 0.28.1、jsonschema 4.26.0、pydantic 2.13.4、psutil 7.2.2、PyYAML 6.0.3、python-multipart 0.0.29 |
| 平台 Git HEAD | `d421a57b626776ad98ff0c15438f5519df31c87e`；工作树有本轮和既有改动，HEAD 单独不代表测试源码 |
| 被测源码快照 | `out/platform-tests-2026-10-11/tested-source.zip`，包含当时 apps/packages/tools/infra；是取证快照，不是安装发布包 |

**发布依赖锁规定 Python >=3.11,<3.13，本次 3.13.9 超出该范围。** 当前机器登记的另一版本为 3.8，没有可直接使用的 3.11/3.12。没有改动发布支持范围或临时安装解释器；本次通过结论仅适用于上表环境，发布支持的 Python 3.11/3.12 环境回归仍须完成。完整包信息保存在本地 environment.txt，不把主要依赖表当完整锁一致性证明。

## 2. 实际测试结果

| 次序 | 范围 | 实际结果 | 时间 | 退出码 | 输出 |
|---|---|---|---|---|---|
| 首次 | evaluation-core + Controller + VM Agent | 32 failed，602 passed | 51.75 s | 1 | initial.log / initial.xml |
| 修复后定向检查 | 8 个受影响测试文件 | 1 failed，324 passed | 37.21 s | 1 | repair.log / repair.xml |
| 最终全量 | evaluation-core + Controller + VM Agent | **632 passed** | 51.41 s | 0 | final.log / final.xml |
| 发布工具 | tools/release/tests | **19 passed** | 1.50 s | 0 | release.log / release.xml |

651 是最后两组互不重叠套件的合计；不将前两次重复执行计入通过数。首次 634 项、最终 632 项的差额来自删除三个不成立的 InputProfile 1.1 仅编译正向参数实例，增加一个显式拒绝 1.1 的负向用例；没有以跳过失败项收尾。

在仓库根使用原生命令设置 PYTHONPATH，逐条执行既有套件，未创建测试驱动：

```powershell
$env:PYTHONPATH = 'E:/桌面文档/Agents System/third-party-evaluation-system/packages/evaluation-core;E:/桌面文档/Agents System/third-party-evaluation-system/apps/remote-controller;E:/桌面文档/Agents System/third-party-evaluation-system/apps/vm-agent'
python -m pytest packages/evaluation-core/evaluation_core/tests apps/remote-controller/remote_host_controller/tests apps/vm-agent/vm_agent/tests -q --tb=short --junitxml=out/platform-tests-2026-10-11/final.xml
$env:PYTHONPATH = 'E:/桌面文档/Agents System/third-party-evaluation-system;E:/桌面文档/Agents System/third-party-evaluation-system/packages/evaluation-core;E:/桌面文档/Agents System/third-party-evaluation-system/apps/remote-controller;E:/桌面文档/Agents System/third-party-evaluation-system/apps/vm-agent'
python -m pytest tools/release/tests -q --tb=short --junitxml=out/platform-tests-2026-10-11/release.xml
```

实际执行还通过原生 Tee-Object 保存合并输出，并保留 pytest 退出码。上方展示套件调用，不增加可复用脚本。

## 3. 回归发现与修复

| 问题 | 修复与验证边界 |
|---|---|
| 仅编译声称接受 InputProfile 1.1，与已发布 1.1 必需 functionalProfile 冲突 | 新 AgentRunRequest 1.2 仅编译只接受 InputProfile 1.0，Controller 前置校验同口径；加入 1.1 拒绝测试，普通行为 1.1 不改写、不降级 |
| 无效构建/执行的比较提前返回时丢失 Comparator 配置 | 提前返回也保存实际配置，仍保持原无效执行判定，没有放宽可比较条件 |
| 历史活动 job 缺 acquired_roles，却可由全局 READY 推出清理确认 | 标记 cleanup_unknown；closure 不确认该 job 清理，保持 CLEANING/closureBlocked，不重放 |
| 旧 fixture 未体现新契约 | 文件事件改为真实 canonical eventType 与完整 digest；API fixture 注入 mock managed lifecycle；Agent mock 支持真实前置 health；失败报告、请求身份及恢复断言按新契约核对 |
| 源预检幂等用例重新打包产生不同 ZIP 原字节 | 复用同一 capsule 原字节，验证精确提交身份，不放宽服务端 hash 比较 |

上述最终状态已纳入 632 项全量回归。C# producer/fallback 的 schema 接受路径已在 mock 产品路径回归通过；没有真实 C# 工具链和隔离 VM 编译证据，因此历史 C# 平台阻断的现场消除仍待验收。

## 4. 精确源码与证据关联

所有输出位于 [本地证据目录](../out/platform-tests-2026-10-11/)。该目录被 Git 忽略，文档提交不会同时交付日志/XML/源码快照；交接测试证据时须另行保留这些原件，不以本页摘要替代。

| 原件 | SHA-256 |
|---|---|
| [tested-source.zip](../out/platform-tests-2026-10-11/tested-source.zip) | `CFCE0BF446C1466A475D29CF775C4CBE23A0E0F86630A7748AFC3CACD860277F` |
| [final.log](../out/platform-tests-2026-10-11/final.log) | `F8C4A17E37F6609984EF78BC7B717E43A830C09B1A3B324CDEA4092078DD8FA9` |
| [final.xml](../out/platform-tests-2026-10-11/final.xml) | `3BF342F45F63A05754BCDB8F19C63444F07AAD084E9ADF42AA817ED7E8F74F2E` |
| [release.log](../out/platform-tests-2026-10-11/release.log) | `64AF92AD18CA41B25CD3A7C5EDF47F296DA5BF683BEEC40CE8A87E0C04C93E93` |
| [release.xml](../out/platform-tests-2026-10-11/release.xml) | `9CF53FE637F69B2D4FA85344B8030A6FF7ADB7CE6730E4313C8DCE4E09F35D34` |

源码快照在最终两组回归结束后保存；之后本轮仅修改说明文档和转换仓库适配。测试结果不代表未提交工作树后续任意产品变更；代码或契约再次改变须按影响重新测试并另记版本。

## 5. 转换适配与待验收范围

转换仓库新增离线完整的 `references/adapter/controller/platform-revision-adapter.md`，以当前正式协议描述源预检 multipart/capsule、source-only 和双侧报告区分、仅编译 InputProfile 1.0、closure/原件、submissionId/409/未知恢复、追加归因、v2 目录映射及启动身份。同步更新根 SKILL、.agents 发现入口、参考索引、主 Controller 适配、比较适配、能力矩阵及任务状态/评估准备/交付契约；不依赖本评估仓库或网页才能读取规则。

已按磁盘枚举 54 个 skills 下的 SKILL.md（42 方向、9 场景/系统、战术索引、2 工作流），核根入口可达；当前协议从根第 1 步必读，收尾另在任务状态和交付契约消费。没有改写旧 job、旧部署回执或旧契约 hash。

实际部署和验收事实：本轮未构建安装包、未部署，也没有取得真实 VM/job 验收。仍须在发布支持的 Python 环境回归，再按[平台工作包 §7](platform-revision.md#7-外部验收顺序与最小实验)逐项取得跨 Windows/Linux/macOS 的源侧基线、双侧仅编译、C# 编译、原件、清理、恢复与启动漂移真实证据；网络隔离、合法驱动、输出来源与动态转换效果分别举证。正式协议适配不把这些事实改成已完成。

本轮没有 Git 提交、推送或部署，既有改动继续保留。
