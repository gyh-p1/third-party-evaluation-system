# 无害远程验收 Capsule

此目录说明 `build_harmless_capsule.py` 生成的固定验收输入。它只用于已获授权的 Remote Controller + Windows/Linux VM Agent 验收，不属于转换测试集，也不包含红队样本。

Capsule 的 source 与 target 都是相同的 Python 文件，只执行三项有界行为：在 Agent 为本次任务创建的 workspace 写入固定 marker；用当前 Python 解释器启动一个立即以 `0` 退出的子进程；向 stdout 输出固定 JSON。它不访问网络、Registry、凭据、用户目录或 workspace 外路径，不执行删除。

本地开发测试只生成并检查 ZIP 的成员、Schema 和静态内容，绝不执行 ZIP 内的 `source/main.py` 或 `target/main.py`。只有运维人员在远程环境确认三台机器、快照和任务窗口后，显式向 `verify-stack.ps1` 传入 `-SubmitHarmlessCapsule`，才允许由 Remote Controller 调度到 VM Agent 执行。
