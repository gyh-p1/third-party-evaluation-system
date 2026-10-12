# 1.0.30 发布准备（2026-10-12）

状态：源码修订完成/静态审阅；拟议发布版本1.0.30。未构建完整安装包、未运行本次回归、未部署；现役仍以1.0.29实际回执为准。本轮用户授权两仓修订完成后提交推送并准备打包。

## 内容与边界

[本轮维护说明](dataset-2-guided-optimization-2026-10-12.md)记录五模块的摘要对象、双流引用、比较小计、分层展示与恢复修订；启动恢复补runner分配内值/legacy身份核对并保存损坏材料，test_job_recovery既有套件补对象/数组/数值三个反例。旧655项是旧提交/环境证据，不作为本次通过。契约schema无本轮改动，不对同版本包热改源码。

先生成精确提交源码ZIP供审阅，再在获准产品构建环境运行已有产品测试与发布工具。本机不运行转换样本或启动Controller/VM Agent；本次仅完成原生文本/Git检查及源码归档。依赖缓存现有.release-deps，源码ZIP不含该缓存/凭证/作业；完整离线包由工具白名单消费已有锁与四个wheelhouse。

## 构建与核验（待执行）

在两仓提交身份确认、已有产品套件通过且获准的构建环境中，逐条使用现有工具，不写辅助脚本：

```powershell
$env:SOURCE_DATE_EPOCH = git show -s --format=%ct HEAD
python tools/release/build_remote_stack.py --release-version 1.0.30 --dependency-root .release-deps --output-dir dist
python tools/release/build_remote_stack.py --verify dist/codeconvert-remote-stack-1.0.30-windows-linux-macos-x64.zip
Get-FileHash -Algorithm SHA256 -LiteralPath dist/codeconvert-remote-stack-1.0.30-windows-linux-macos-x64.zip
```

准确Python与依赖路径沿用既有发布锁/已准备环境，不默认PATH里的python正确；保存完整输出、返回码、实际releaseVersion/manifestHash/contractSetHash及依赖provenance。同版不同内容必须拒绝，不能强覆旧包；verify成功才记包可交付，源码文本检查不代它。

## 现场部署与验收（待执行）

沿用[已有1.0.29交接§3–5](release-1.0.29-handoff.md#3-现场准备与升级顺序)的受控安装/回退方法，新包坐标改1.0.30。先通过获准接口核无活动/未知job与清理阻断并保存旧回执/配置，四角色同包升级、契约/实现身份/实际工具链分别核。提交Agent不读写安装目录/jobs，不从源码包直接覆盖现役文件。

回归重点：原CRLF/LF摘要与normalized-text分工、非UTF8编码字节size/digest、双通道evidenceRefs、matched/semantic-match小计及旧JSON兼容、source-only/build-only/V2/V3报告、request-only/损坏根对象/角色/runner身份、报告失败/未知清理/不重放。按合法材料、逐例隔离及原件验证；新反例测试目前只有文本，无运行结果。

用户本次授权的是提交推送与打包准备；本文件不声称已发布/部署，不触发安装、VM、样本或自动调度。源码归档回执另存交付目录，完整安装ZIP身份只能由真实构建/verify回填。
