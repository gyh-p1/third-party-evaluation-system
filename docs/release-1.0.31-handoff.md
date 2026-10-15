# 1.0.31 发布包与部署交接

日期：2026-10-15（北京时间）。状态：离线包已构建，独立包校验通过；尚未部署。用户确认准备新版本发布包及升级/回退材料，本次未连接 Controller、安装目录或 jobs，也未执行转换样本。

## 1. 发布身份

| 对象 | 精确身份 |
|---|---|
| 评估源码提交 | `f71e0577f993304a7b8880240c7786e92a2ec3af`，构建前工作区干净 |
| releaseVersion | `1.0.31` |
| ZIP | `dist/codeconvert-remote-stack-1.0.31-windows-linux-macos-x64.zip` |
| 大小 | 34,183,097 字节 |
| ZIP SHA-256 | `6a6a058987344c2b56f63a07f4c0acedac2d09641b024afbb3153061dd61487b` |
| manifestHash | `sha256:8baad3f4f51ddd660b7cd91aee128e7404fe08c4ded0f9831ae4faabe5ce07ef` |
| contractSetHash | `sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac` |
| SOURCE_DATE_EPOCH | `1792039601`，来自上述源码提交时间 |
| 依赖 provenance 副本 | `dist/release-1.0.31-dependency-provenance.json` |
| provenance SHA-256 | `25a77048f8659ee0cdc1f8d56323887ffabeceb193657fa2bea113763e038654` |

旁附同名 `.zip.sha256` 与原生 Get-FileHash 结果一致。三系统 x64 四角色使用同一不可变 ZIP；不覆盖旧 1.0.30。契约集合未变不代表实现未变，现场仍核 releaseVersion、manifestHash 与启动实现身份。

## 2. 变更与配置

包含 [缺陷修订](defect-review-revision-2026-10-15.md) 的 ignoredJsonPaths 输出入口传递，以及 durations、process-ids、memory-addresses、endpoint-ports 的显式消噪和跨通道身份保护；同时包含当前提交内的宿主/驱动诊断提示。原始证据和平台判定保留，警告不代替根因归属。

默认仍为 temporary-paths、timestamps、ephemeral-ports；新增 token 不自动启用。部署按保留原比较配置处理，需要启用时另冻配置与允许差异，不在升级时静默放宽。strict、exact 的精确义务及 State/业务计数器保护保持；没有新增忽略 stderr、网络/注册表采集或驱动来源协议。

分类器默认受信 SHA 仍为 v2.4 的 `009a6f31177b08334663340321494ace1e430de13f8a5687e6843ab26839f3a4`。本包不发布转换仓库的 v2.5 分类器，也不扩大信任列表。

## 3. 本次验证

复用本地现有 `out/release-venv/Scripts/python.exe`（Python 3.12.13）和 `.release-deps` 锁定离线缓存，无联网安装。实际使用既有工具，不新增辅助脚本。四组产品套件为 evaluation-core、Controller、VM Agent、release，使用 `-B`、`-p no:cacheprovider` 和当前源码 PYTHONPATH。

- 完整测试：`712 passed in 59.71s`，退出码 0；原件为 `out/release-1.0.31-2026-10-15/platform-full.log` 与 `platform-full.xml`。
- 构建：`python -B tools/release/build_remote_stack.py --release-version 1.0.31 --dependency-root .release-deps --output-dir dist`，退出码 0；原件为同目录 `build.log`。
- 独立校验：`python -B tools/release/build_remote_stack.py --verify dist/codeconvert-remote-stack-1.0.31-windows-linux-macos-x64.zip`，退出码 0；身份如 §1，原件为同目录 `verify.log`。

日志与 ZIP/provenance 被 Git 忽略，交接时须随包保留。测试证明本次产品套件范围，包校验证明白名单、文件摘要、manifest、锁定 wheelhouse 和入口完整性；均不证明现场安装、真实 VM、逐例隔离、启动或转换效果。Windows 包内运行时为 3.12.10；Linux/macOS 仍要求既有安装器钉定的 3.12.10 x64，macOS 还核 uv 0.12.22 及 d9lab GUI 会话。此轮未在这三类目标运行时重跑产品测试。

## 4. 现场升级与验收

以下步骤尚未执行，由获准平台维护者在部署窗口进行；本文件不是安装或样本执行回执。安装命令与身份边界沿用 [1.0.29 交接 §3](release-1.0.29-handoff.md#3-现场准备与升级顺序)，输入改为本次 1.0.31 的已校验包。

1. 通过获准接口确认无活动/未知 job、未决调用或清理阻断，停止接收新任务。保留原任务证据；READY/clean 不代替该核对，转换 Agent 不读取或修改 Controller 安装目录及 jobs。
2. 核四角色包 SHA 相同，备份实际现役安装回执、受控配置、服务/启动定义和快照；实际旧版本以现场身份为准。最后归档的旧版本为 1.0.30，其包 SHA 为 `cf48766f46d94307cdf0bee4d17aad7e798e90836ce07c23c3195104335ae661`，不能据旧记录推定当前仍相同。
3. 在各自目标执行已有安装器的 dry-run，核发布完整性、权限、Python/依赖及配置保留。Windows Agent、Linux Agent、macOS Agent 完成后再升级 Controller；无活动确认开关只在有证据时使用。四角色未齐备前不开新任务，不热改旧发布文件。
4. 回读四侧真实安装回执、health 与 runners：releaseVersion=1.0.31、manifestHash/contractSetHash 对应 §1，implementationIdentity.available=true、restartRequired=false；另保存 Controller/Agent/evaluationCore 的启动摘要。核原比较配置、工具链、支持模式及三侧就绪，配置丢失或身份不符即暂停。
5. 使用原包 `verify-stack.ps1` 的 health-only 模式（提供四角色实际地址，不传 SubmitHarmlessCapsule/SubmitThreeSystemCapsules）。保存原始 JSON；健康通过不证明样本隔离或功能通过。快照若更新，由平台方按受控流程核冷启动及实际恢复，旧快照保留。
6. 真实 source-only、build-only、JSON 忽略和显式消噪验收另按合法既有材料、冻结条件与逐例隔离执行，保留源/目标原观察、比较和清理。当前准备范围不提交有效 capsule，也不为这些验收新造驱动。

## 5. 回退与停止条件

任一角色安装/健康失败、身份不一致、待重启、配置变化未核清或清理状态未知，保持停收新任务并保存失败原件，不把文本检查或同契约 hash 当放行依据。

在确认无活动/未知调用且获准回退后，平台维护者根据升级前实际备份，使用受控发布/服务恢复流程恢复四角色一致的旧发布、启动定义、配置和相应快照；旧发布目录已存在时不可绕过安装器的同版拒绝保护或覆盖内容。恢复后重核回执、启动身份、契约、原比较配置及 health-only。不能只降 Controller、混用角色版本、反向套用历史 patch，或删除/回滚 jobs 掩盖问题。

本轮没有执行安装 dry-run、现场升级、配置启用、快照或回退。上述现场条件仍须在部署窗口实际核定，包可交付不等于现场部署条件已全部满足。
