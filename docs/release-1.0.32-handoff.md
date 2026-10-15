# 1.0.32 发布与分类器 v2.5 接入

日期：2026-10-15，北京时间。用户授权完成 v2.5 接入、新包构建与部署。15:43 四角色已统一 1.0.32，新快照已实际恢复，health-only 及实现身份验收通过；当前分类器与平台受信 SHA 已对齐。真实转换样本未执行。

## 发布身份

| 对象 | 精确值 |
|---|---|
| 基线源码 | `f71e0577f993304a7b8880240c7786e92a2ec3af` 加本轮工作区修订；没有冒称为新的干净提交 |
| 基线 Git ZIP SHA-256 | `73176d2a47cfb76b64bbf85d0e3124aafdbc64f3d0f23f7336c38e5f91ce794c` |
| releaseVersion | `1.0.32` |
| ZIP | `codeconvert-remote-stack-1.0.32-windows-linux-macos-x64.zip` |
| bytes | 34,183,099 |
| ZIP SHA-256 | `d3b00822c79266d4937ceb42fe16b6b981492cf1edffec700fa96dc5609e5184` |
| manifestHash | `sha256:fe6c9178bd092c26dd122c0c8ff15e5441ccf30995b03d517bc1880316265c50` |
| contractSetHash | `sha256:8090cfcc71697e552c93d4531fdce9dc17b92be41cb306fcbe081a4af3ec4aac` |
| 受信分类器 v2.5 SHA-256 | `299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f` |

只更新 evaluation_core/submission_admission.py 的精确受信 SHA，不放宽 ALLOWED、源身份、凭证、授权或隔离门禁。v2.4 和未验收 v2.5 候选的旧 SHA 不再接受；需使用新受信原件重新分类，不改历史结果身份。原 1.0.31 包和记录保留。比较配置与消噪默认保持。

## 产品回归与构建

远端独立准备目录 `D:\CodeConvertRemote\Precheck\release-1.0.32-20261015`，复制既有离线维护运行时并调整测试副本路径，使用 CPython 3.12.10 x64。清除进程中的生产配置/状态/VMware口令环境项后运行既有四套件，不启动现役服务、不访问现役 jobs、不执行转换样本。

完整产品回归 **720 passed in 26.28s**，退出码0。新增/扩展检查覆盖 v2.5 精确 pin、旧/未知/未验收 SHA 拒收、两种提交入口拒收且不分派 Agent。真实已验收 v2.5 在维护目录对 `value = 1` 文本生成原始分类结果，由核心准入测试直接读取消费，未伪写分类器身份；相应 JSON fixture 随测试提交，不进入安装包。既有缺字段、非法 JSON、源不匹配、凭证和授权测试继续通过。

源码基线归档后逐件覆盖本轮改动，采用源提交已有 builder 和锁定离线依赖生成新包，并独立 --verify 通过。SOURCE_DATE_EPOCH=1792039601。工作区补丁、日志/XML/返回码保存在本机 `out/release-1.0.32-2026-10-15`；远端准备目录保存实际源码和构建/验证原件。未在本机运行构建或产品测试，未重建旧包。

## 部署与分发

四角色收到同一 ZIP，沿用已有配置和原安装器；Agent 升级后创建并实际恢复新基线，最后安装 Controller。Linux 安装的 sudo 由用户终端交互完成。最终状态见转换仓库 `docs/stages/stage1/reports/1.0.32部署与快照更新记录-2026-10-15.md`，未取得的现场结果不提前宣布。

分类器不属于平台安装白名单，作为已登记系统工具单独按最终 SHA 分发。远端不可变原件在 `D:\CodeConvertRemote\Tooling\safety-classifier\2.5\299f339b57dfb83ce2b9bf1fe640c2b32ccdb6badf8c898a7116f7613d26f57f\safety_classifier_v2.py`。系统侧每项分类仍按转换契约复制到获准外部临时目录，核同 SHA 后调用；不在 Controller release/jobs 中放分类器，不把原件目录当样本工作区。

health-only、实现摘要和受信源码核对只证明部署身份，不证明真实任务隔离、编译或功能通过。真实样本仍按冻结、分类、源预检及适用就绪条件逐项执行；本轮不提交有效 capsule。

最终 Controller ready=true、三 Runner READY/clean、blockedRunnerCount=0；新基线为 CC-Eval-Windows-8Lang-1.0.32、CC-Eval-Linux-8Lang-1.0.32、CC-Eval-Mac-7Lang-1.0.32-AutoLogin，macOS 自动登录通过。四侧 evaluationCore 为 `sha256:0159210c94dc451206f0cdf1c107282bdb7e86309694c51e5a8465f870e9a9df`，均 available=true、restartRequired=false。非执行 manifest-as-invalid-ZIP 探测返回预期400而非busy。原比较配置未变，Runner 配置只换快照引用，旧发布/快照保留。

实际远端提交工作区 tools/safety_classifier_v2.py 已先备份旧v2.4，再更新为上方v2.5精确字节；只更新该文件，未覆盖工作区其他改动。原始健康、门禁与分类器对齐回执保存于 rel-1.0.32 和转换仓库报告旁。
