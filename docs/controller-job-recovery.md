# Controller 持久化 busy 的维护恢复

本页描述 2026-10-19 的待发布源码能力；当时现役 1.0.32 没有这些维护 API，当前部署仍须现场核实。必须随受检新版本交付，不直接替换运行中 release 的文件。按用户 2026-10-20 明确的授权政策，维护可由管理者授权的智能体执行，无需管理者本人操作；已有授权覆盖本次 Controller、job、实际 VM scope、动作与有效期时可沿用。普通转换授权不自动包含维护权限，维护 token 也不扩大既有授权范围；不授予安装目录/jobs 的文件系统访问。

沿用现有单 Controller 进程部署：同一 jobs 目录只由一个进程管理，不启用多个 uvicorn worker 或并行服务实例；活动 worker/维护互斥属于该进程的协调状态。release 回执本身落盘并在新进程重新验证。

## 为什么重启仍 busy

`ready=true` 表示服务与契约可用，runner `READY` 表示该 runner 当前可调度；二者不证明历史 job 的 closure 已完成。Controller 会从磁盘重新读取未终态、状态损坏或 `closureBlocked=true` 的 job，重启会继续阻止提交。这种默认拒绝行为不能简单删除。

修订将“原评估是否闭环”与“是否继续占用调度”分别保存：原 state、closure、报告和原始证据不改写，维护产生独立记录与 release 标记。解除调度不把失败变为成功、不补造缺失证据，也不将转换端 WAITING 自动改为 DONE。旧 job 仍可查询，submissionId 仍关联原 job，不会重放样本。

## 诊断与权限

health 新增 `submissionReadiness`（busy、blockingJobs、liveExecution、maintenanceOperationId），409 的 detail 新增具体 blockingJobs。`ready` 原有语义不变。活动 worker 或 runner 恢复与维护互斥，排队执行也算活动。不能用超时到点自动清锁。

维护 API 使用独立 `Authorization: Bearer …`。管理者或获其授权的维护执行者须将至少 32 字符的强随机 `CODECONVERT_MAINTENANCE_TOKEN` 注入 **Controller 进程**环境；不能只在客户端 shell 设置，也不能依赖未实现的 YAML security 字段。凭据通过部署环境的受保护秘密注入机制配置，不写进仓库、作业、命令记录或报告；跨主机应经受保护通道。未配置/短 token 返回 503，错误凭据返回 403。只向获授权的维护执行者提供受保护使用通道；未获维护授权的一般提交者不调用这些接口。

原生 PowerShell 操作示例，假设管理员已从本机安全凭据源将 token 注入 `$env:CODECONVERT_MAINTENANCE_TOKEN`，不回显其值；以下仅调用维护接口，不提交样本：

```powershell
$controllerUrl = 'http://127.0.0.1:8443'
$maintenanceHeaders = @{ Authorization = 'Bearer ' + $env:CODECONVERT_MAINTENANCE_TOKEN }
Invoke-RestMethod "$controllerUrl/api/maintenance/blockers" -Headers $maintenanceHeaders
$jobId = '<诊断返回的精确 jobId>'
$review = Invoke-RestMethod "$controllerUrl/api/maintenance/jobs/$jobId" -Headers $maintenanceHeaders
$review
```

GET plan 返回状态/受理身份可读性、原始清理证据结论、VM scope、已有维护记录与 `reviewToken`。受理身份缺失或损坏时拒绝两种恢复，避免丢失 submissionId 去重。新作业 scope 来自受理时记录的完整配置身份；即使状态丢失仍可按它恢复，快照/VMX/Agent URL 与受理时不一致会拒绝恢复。旧作业必须在原状态含明确 runner assignments，维护者再核对其所指当前配置与合法 VM 映射；plan 的当前 scope 不证明历史物理 VM 身份，映射无法确认时不得执行。不根据 OS 或全局 READY 猜测 VM。

2026-10-21 审查修订将原件指纹 `evidenceFingerprint` 与审阅令牌分开：reviewToken 绑定 job、精确原件指纹和当前展示的 scope／scope 缺口。GET→POST→后台执行及逐台恢复前后均核对；旧 job 即使原文件未变，当前快照／VMX／Agent 地址变化也会使旧审阅失效。令牌形状及 POST 的四字段保持不变，过期只重新获取并审阅 plan，不盲重试。

## 选择恢复方式

1. `release-cleaned`：仅在 `releaseEligible=true` 时使用。要求原状态已终止、没有 current role/cleanup unknown；acquired/attempted roles、闭环里的实际清理记录、call 身份均可验证，清理经过至少一次真实回滚、无污染且 READY。适用于 metadata/报告完整性导致 closure 被阻塞，而实际清理已经完成的情况。
2. `restore-and-release`：在 `recoveryEligible=true` 时，按 plan 列出的精确 VM scope 实际 stop → revert snapshot → start → Agent health/契约核验。新作业的保守 scope 包含受理时所有配置 runner，可能回滚三台 VM，管理员须先审阅。全部恢复成功才解除调度；任一失败、污染或写盘失败都保持阻塞。源/目标程序不会重放。

```powershell
$maintenanceBody = @{
    action = 'release-cleaned' # 或审阅 scope 后选择 restore-and-release
    reviewToken = $review.reviewToken
    operator = '<管理员身份>'
    reason = '<本次诊断、处置依据及变更记录号，不含秘密>'
} | ConvertTo-Json
$operation = Invoke-RestMethod "$controllerUrl/api/maintenance/jobs/$jobId/recover" `
    -Method Post -Headers $maintenanceHeaders -ContentType 'application/json' -Body $maintenanceBody
$operation
```

请求只能有这四个字段。过期的 reviewToken 返回 409，应重新 GET 并重新审阅，不能直接循环重试。运行中、启动准备中或已有维护操作也返回 409。HTTP 202/PENDING 仅表示排入维护；HTTP 200 也必须读取业务 status，只有 `SUCCEEDED` 是操作成功。

逐次手工 GET 原 plan 查看 operations，直到出现真实终态，然后核对：

```powershell
Invoke-RestMethod "$controllerUrl/api/maintenance/jobs/$jobId" -Headers $maintenanceHeaders
Invoke-RestMethod "$controllerUrl/api/jobs/$jobId"
Invoke-RestMethod "$controllerUrl/api/health"
Invoke-RestMethod "$controllerUrl/api/runners"
```

应看到相应维护记录 `SUCCEEDED`、`cleanupConfirmed=true`、`schedulingReleased=true`；health 的 blockers 已不含该 job。其他阻塞项仍逐项处理。原 `closureBlocked`、失败结果或缺证据仍原样保留。状态本身损坏时，普通 job 查询返回 409 `job_state_unreadable`，改查管理员 plan 和原始可读证据，不能声称旧状态已修复。

新评估必须修正实际输入问题、记录新 attempt，并按转换契约重新核对冻结、准入和隔离。若使用 submissionId，新的评估使用新的 ID；旧 ID 继续返回原 job（状态损坏时返回 RECOVERY_REQUIRED），不会创建第二个执行。

## 崩溃与失败后的行为

每次操作以唯一 ID 存于 `maintenance/<operationId>.json`，包含操作者、原因、受审阅记录摘要、scope 和逐台真实恢复结果。成功后才原子写 `maintenance-release.json`，标记绑定操作文件哈希及原执行/受理/清理记录摘要。启动扫描和提交忙碌检查都验证它；缺失、损坏或原记录变化则继续阻塞。

新操作记录额外保存 reviewContextVersion、evidenceFingerprint 和 recoveryScopeIssue。成功回执按记录中的已审阅 scope 与当前原件指纹验证，不因成功后未来配置变化重复恢复历史 VM。旧格式已成功回执继续按其原件指纹／记录摘要验证，不改写旧记录；旧未完成操作不凭旧令牌自动执行，重新 GET／审阅。

若在 PENDING 时进程终止，不会凭残留 PENDING 放行，也不自动重放恢复；重启完成后管理员重新取 plan、审阅并发起新的恢复。若成功回执已落盘且记录未变化，重启保持释放结果，并跳过对该历史 job 的重写。既有 runner-recover 与 job 维护也互斥。

无法读取受理身份、旧作业没有可证实 VM scope、磁盘/ACL 故障或 VM 无法回滚时，API 会拒绝安全放行；先修复底层故障。必要时由获授权管理员备份并整体归档精确 job，逐文件核对摘要，保留维护回执；归档退出 jobs 也会退出 API 与去重集合，须明确告知提交端，不能当成“从未接收”。不要删除文件、改终态、伪造 closure 或清空整个 jobs。

## 复发预防与验证范围

capsule 接收阶段先解析 metadata，要求有效 UTF-8 JSON 对象，非法内容返回 400、未创建受理记录且不分派 Agent。合法对象保留原字节。该检查同时覆盖 comparison/source-preflight 和两种 evaluationMode。

2026-10-19 在远端独立维护目录、离线 CPython 3.12.10 下运行 Controller、evaluation-core、VM Agent 与 release 工具测试：**780 passed in 39.77s，退出码 0**。使用 mock Agent/VM 和故障注入，不运行真实转换样本。覆盖坏 metadata、去重/查询保留、服务重新初始化、过期审阅、活动任务/runner 恢复互斥、状态损坏、受理身份丢失、旧 scope、实际生命周期调用链、回滚失败、损坏回执、写盘失败和中断重试。最终日志/JUnit 为 `maintenance-final.log/xml`（保留此前 777 项回归原件），独立维护目录为 `D:\CodeConvertRemote\Precheck\metadata-admission-20261019`。尚未在已安装服务上启用或验收这些新 API。
