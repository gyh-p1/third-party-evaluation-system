# 1.0.29 发布包与部署交接

本页提供本轮评估平台发布的打包和部署步骤。修订范围、原建议处置、发布 Python 实测和剩余能力见[收口审查](platform-release-review-2026-10-11.md)。转换系统按当前正式协议消费接口，平台现场事实仍按实际回执保存。

## 1. 发布身份和材料

- releaseVersion：`1.0.29`。
- contractSetHash：`sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac`。
- 发布包：`dist/codeconvert-remote-stack-1.0.29-windows-linux-macos-x64.zip` 及同名 `.zip.sha256`。
- 支持 Windows/Linux/macOS x64；Windows 内嵌 Python 3.12.10，Linux/macOS 使用已有钉住的 3.12.10 环境。组件 health version 可能仍为 1.0.0，不以该值代替 releaseVersion/manifestHash/启动身份。
- 发包时保留最终平台和转换仓库提交 ID、包 SHA、manifestHash、contractSetHash、依赖 provenance 和回归原件。下载缓存、密钥、配置、job、测试数据与日志不放进安装包。

## 2. 本机打包与校验

在评估仓库根目录逐条使用已有工具；没有新建打包/调度脚本：

```powershell
$env:SOURCE_DATE_EPOCH = git show -s --format=%ct HEAD
python tools/release/build_remote_stack.py --release-version 1.0.29 --dependency-root .release-deps --output-dir dist
python tools/release/build_remote_stack.py --verify dist/codeconvert-remote-stack-1.0.29-windows-linux-macos-x64.zip
Get-FileHash -Algorithm SHA256 -LiteralPath dist/codeconvert-remote-stack-1.0.29-windows-linux-macos-x64.zip
```

校验必须成功，包实际 SHA 必须与 `.zip.sha256` 一致。发布工具校验完整白名单、各文件字节/大小、manifestHash、四个 wheelhouse 的锁版本和角色入口。相同版本而内容不同会被拒绝，不强制覆写旧包；产品/契约再次改变时重新审查并使用新发布版本。

这里只打包可信平台产品和依赖，不编译/运行转换样本，也不启动本机 Controller/VM Agent 服务。源码快照与安装 ZIP 用途不同。

## 3. 现场准备与升级顺序

1. 平台维护者通过获准接口核所有 job 无活动、无未知提交/调用、无清理阻断；备份现有发布回执、受控配置和快照，保留原 job/证据。未知状态先处理，不用 READY 或 health-only 结果代替该次 job 清理。
2. 核四角色包 SHA/manifestHash 相同，确认 Linux/macOS 钉住的 Python/工具链已具备。配置与凭据由平台维护者在既有受控位置管理，不写入包、转换仓库或日志；单 Controller 进程使用作业存储。
3. Controller 停止接收新任务，在各 VM 内升级三类 Agent，保留旧发布和回执用于回退；然后升级 Controller。任何角色未完成不开放新任务，避免契约集合不一致。
4. 保存三端实际 health、runners、安装回执和启动材料：契约须等于上方完整值，implementationIdentity.available=true、restartRequired=false；保存 Controller/Agent/evaluationCore 身份。核 supportedJobKinds、supportedEvaluationModes 与实际工具链/观察维度，比较 preset/完整配置另核。
5. 先完成逐项授权、合法入口和网络/数据隔离核对，再按平台工作包 §7 做真实无害验收。服务可达、READY/clean 和回滚快照不证明样本网络隔离。

安装命令形状如下，**由获授权的平台维护者在对应目标上执行**；ConfirmNoActiveJobs/确认开关只在已有实际核对证据后使用。Linux/macOS 的 dry-run 也会核受控环境，不能移到本机执行。

```powershell
# Windows Controller：先检查，再按已验证配置安装
.\install-controller.ps1 -DryRun
.\install-controller.ps1 -ConfirmNoActiveJobs -ControllerConfigPath '<existing-controller-config>' -RunnerProfilesPath '<existing-runner-profiles>'

# Windows VM Agent
.\install-agent-windows.ps1 -DryRun
.\install-agent-windows.ps1 -ConfirmNoActiveJobs
```

```bash
# Linux VM，按既有受控根目录/配置，由 root 执行
bash install-agent-linux.sh --dry-run --confirm-no-active-jobs
bash install-agent-linux.sh --confirm-no-active-jobs

# macOS VM，由既有 d9lab 身份执行已有发布的升级
bash install-agent-macos.sh --dry-run --upgrade --confirm-no-active-jobs
bash install-agent-macos.sh --upgrade --confirm-no-active-jobs
```

涉及旧部署清理的选项只能按安装器真实计划和受控回执使用，不手动枚举/修改 Controller 安装目录及 jobs，不加未知路径清理、不绕过身份检查。本会话不执行上述安装命令。

## 4. 最小真实验收

按[平台工作包 §7](platform-revision.md#7-外部验收顺序与最小实验)手工逐项验收并保留精确版本原件：独立源侧只分配 source；源失败和无基线不投入模型；仅编译不启动样本/不比较；C# producer/fallback 与真实编译诊断；观察不足不能通过；v2 只消除声明目录差异；相同 submissionId 恢复原 job、不同材料拒收；HTTP 原 body/请求链、未知调用与清理阻断；启动漂移拒绝新执行；annotations 不改变原件。

验收入口/fixture 只能引用用户或获批平台已提供的精确版本，不生成新的辅助驱动，不自动遍历批次。健康验收与真实编译/行为/清理分别记录；编译、链接、启动、观察充分性、独立义务、对称比较和交付完整性分层。

任一项未通过保留真实失败/缺口，暂停受影响新任务，不改目标代码掩盖平台故障，不改原 verdict，不删除困难样本或覆盖历史成功/失败记录。

## 5. 回退

同样先确认无活动/未知 job；维护者按既有安装器的受控回退路径和原发布回执恢复四角色一致的旧包、配置/快照，再核真实健康和对应契约身份。保留新旧原件及失败材料，不回滚或删除历史 jobs 取巧，不从新包修改几个 schema 伪装旧版。

`docs/build-only.patch` 只代表历史文本改动，不能用于现场部署回退，也不能整份强制反向覆盖已叠加的本轮源码。
