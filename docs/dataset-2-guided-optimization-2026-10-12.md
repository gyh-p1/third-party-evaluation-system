# 历史过程产物驱动的评估优化候选

> 提交前续审：2026-10-12，用户允许两侧修订完成后提交推送并准备打包。五模块及实际消费者回读完成，补修 job_service 的 runner_assignments 内值/legacy selected_runner 类型核对：对象/数组身份在 profiles.get 前阻断，避免不可哈希值中断恢复；仍保 request/未知清理/closure_blocked，不重放。既有 test_job_recovery.py 增加三个参数反例（本轮未执行），核原接受材料不变、未造报告/未清忙。
> 本批 SOURCE_TEXT_COMPLETE / STATIC_REVIEWED，可提交源码。保留现役1.0.29；拟新发布1.0.30，安装包构建/校验、运行回归与现场部署另行留证，旧655项不是本次结果。准备见[新发布交接](release-1.0.30-handoff.md)。

状态：源码已修订，未运行测试/回归，未构建、部署或连接真实VM。2026-10-12用户要求先完成知识、流程和评估优化，最终由用户另行确认全量回归；不沿用README的历史655项作为本次验证。

## 本轮改动

| 文件 | 改动 | 边界 |
|---|---|---|
| evaluation_core/evidence_builder.py | digest与sizeBytes消费同一未归一化编码字节；normalizedText仍独立做CRLF→LF | 文本builder不能恢复已经丢失的原始二进制，字节采集producer仍以真实全流事实覆盖；旧job不改写。exact不再借文本builder暗中容忍CRLF，展示差异用冻结normalized-text/结构策略 |
| evaluation_core/evidence_comparator.py | stdout/stderr diff分别定位execution通道，并给出source/target证据引用 | 比较模式、criticality、退出码及语义分类未放宽；完整原件不由diff摘要代替 |
| evaluation_core/report_builder.py | 人读报告显示配置比较通过维度小计matched+semantic-match，并保留两类 | 保留已发布JSON中的matchedDimensions原义，不新增schema字段；维度数不冒充任务数/完整功能率。有效matched与semantic_pass在冻结观察范围都可通过，观察/输入/oracle/编译/交付仍分别核 |
| services/job_closure.py | 独立证据层同时显示execution状态、实际exitCode与timedOut | completed不代表成功，closure完整也不表示功能PASS；program/driver provenance仍需独立依据，不伪造其验证状态 |
| services/job_service.py | 启动恢复发现request已落盘而state缺失时，保留接受身份、生成可查询的恢复故障状态并进入既有取证/收尾路径 | 不重放样本、不推定未执行、不把清理未知写成功，closure_blocked仍阻断。身份缺失/损坏请求保留并记录恢复阻断；本改动不是无条件清忙 |

仅同步一条已有摘要测试的旧口径断言：原来把CRLF/LF摘要相等写成要求，现在区分原始摘要并保留normalizedText可相同的要求。没有执行该测试，也没有新增知识验证/回归任务。

代码修改的是现有评估系统源码，未创建转换编排工具/驱动；未触碰任何部署安装目录/jobs，也未改样本或原始历史证据。当前服务器配置未改变；发布前须另行回归、确认源码/契约及发布身份，不能将候选静态文本当部署能力。

## 比较与分类口径

先核版本、输入/状态到达和真实观察有效性，再用冻结策略消噪，最后功能分类与分层统计。跨语言/系统可允许展示位置、对象键序、动态值和已认可诊断外形等差异；保护业务字段/类型/值、数组顺序义务、相对文件名、退出/续行、时序定义和关键副作用。只有允许差异且有效观察支持的matched/semantic_pass才进入冻结范围比较通过小计，原标签与两类数量保留。

本轮继续消费已有strict/noise-tolerant-v1/v2、workspace_path_pairs、normalized-text、json-structural及文件范围/保护配置；没有擅自增加InputProfile字段、默认忽略stderr/所有动态端口/所有exe、数值容差或数组重排。需要新语义比较关系的任务先明确其业务定义及平台支持，不能让现有宽泛token隐去关键行为。功能profile的实际能力和原始provenance边界仍按当前实现，不因人读统计增加而自动扩展。

## 静态检查与后续

### R-15/R-16 逐项收口补充（2026-10-12）

转换工作包已按用户要求继续审定 R-11–R-16，本节追加当前源码维护结果，不覆盖前文初轮范围或历史测试数字：

- job_closure 人读层另列 build.status/build.exitCode，并保留执行状态/真实退出/timedOut；manifest 角色非对象时不在展示路径调用其 get，也不补构建 PASS。
- report_builder 有 comparison 维度明细时列 observed/applicable 的 matched+semantic-match 配置通过维度及两类；没有明细则明确小计不可得，不从 coverage 反算。JSON matchedDimensions 原义保持，code/comparison 标签不代独立编译、退出或 oracle；这些维度数不是通过任务数。
- job_service 幂等身份查找遇不可读/非对象 request 阻断；已知相同提交身份的 state 缺失/损坏/未知状态返回原 jobId 与 RECOVERY_REQUIRED，不新建或重放。启动恢复对非对象 state、角色形状损坏 manifest、非对象 runner assignments 及失败报告生成/持久化失败保留阻断；原 request 与失败材料不删除，清理未知不改成功。
- 人工回读 evidence_builder 的摘要/size 字节对象、VM bounded producer 覆盖、比较器 stdout/stderr 引用、现有静默文件佐证及 verdict 路径。静默原始流与独立退出/oracle 的有效性仍分别核，不从空流或同退出直接升 matched；现有 scoped 文件 digest 佐证保持原限制。

R-15/R-16 当前源码候选及相关说明记 SOURCE_TEXT_COMPLETE / STATIC_REVIEWED。未执行测试、解析器、编译、Controller/VM、真实恢复或全量回归，也未构建部署；不能把静态检查说成运行已通过。没有新增 schema、preset、比较器/驱动工具或提交端批量程序，没有让宽泛消噪删除真实业务义务。当前已运行服务仍须按实际发布身份判断。

后续回归需另获用户确认，覆盖 request-only、损坏根对象/state/manifest/角色、恢复报告生成和持久化失败、原 submissionId/不同材料、closure/未知清理、无明细报告、两个通过维度类别、source-only/build-only/V2/V3 展示和摘要对象；仅列范围，本次未执行或生成辅助测试程序。

人工读了修改前后的相关函数、调用点、现有报告schema、bounded_capture原始字节摘要及已有source-only/build-only入口；git diff --check只检查文本空白。未运行pytest、解析器、编译器、发布工具、Controller/VM或样本；没有本轮通过数。

用户确认全量回归时需覆盖摘要/换行模式、双通道diff引用、V2/V3/build-only/source-only报告展示、语义匹配小计和原matchedDimensions兼容、request-only恢复及损坏/不完整staging/清理未知分支。之后再决定构建和部署；历史job证据及运行授权不回填。
