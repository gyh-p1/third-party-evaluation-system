# 评估优化第二轮：可开发缺口收口

后续 2026-10-21 审查发现的维护 scope 令牌、进程指纹检查影响时限、v3 默认端口消噪三个边界已按用户确认修订，最新实现与回归见[审查修订记录](evaluator-review-revision-2026-10-21.md)。下文保留 2026-10-20 的开发快照和证据，不替代后续修订记录；仍未发布／部署。

日期：2026-10-20。依据：用户明确要求“除了环境限制，继续进行未完成的开发工作”。本页记录最新候选源码；此前[首批记录](evaluator-optimization-2026-10-20.md)中的 E4/E6/E7 等待开发状态与 039751… hash 是上一阶段快照。

本轮已补齐方案中可以独立进行的产品开发，并完成维护回归。尚未发布、部署、供应真实离线依赖、在隔离 VM 运行验收或重评 D4。通用业务输入消费／每个 stdout 写入者的来源没有证据时仍为 UNVERIFIED，这属于明确的证据范围，不以标签替换真实取证。

## 1. 新增开发与适用范围

| 项目 | 已落实的源码功能 | 保留的真实边界 |
|---|---|---|
| E4 离线依赖供给 | 新增 OfflineDependencyCatalog 1.0、配置 pin、目录及依赖包摘要校验、缺失／损坏／越界诊断、Agent health 库存；不导入、不安装、不联网 | availability 是目录声明；artifactStatus 证明供应件的实际存在／字节，installationStatus 未经独立材料仍 UNVERIFIED。真实包、许可及镜像安装是环境工作，不伪造已安装 |
| E5 独立断言 | 新增含数组 JSON Pointer、错误字段和预期非零退出的合法 InputProfile 1.1 示例；新增只读 oracle-consumption API，核精确 profile/input/bundle/义务及汇总关联；Markdown 展示消费记录 | ASSESSED 与 PASS 分开；缺独立断言 NOT_REQUESTED/UNVERIFIED；义务／断言数量不代表输入或分支覆盖，二者仍 UNVERIFIED |
| E6 原字节与执行关联 | captureRawOutput 显式冻结；VM Agent 回传有界原字节，Controller 恢复 VM 前校验、保存、回读；既有 artifacts API 可下载；readiness/closure 核同一字节、SHA 和长度；记录实际 OS 进程／可观察到的 executable SHA 与 offered stdin/argv 摘要 | 未截断且管道 EOF 才给完整 rawArtifactRef；前缀另存 .prefix.bin。短进程或不可读 executable 不猜指纹；stdin 写入意图不等于应用消费；不把多进程共用管道认证为仅业务程序输出 |
| E7 分类器上下文 | 分类器 v2.6：C# TypeForwardedFrom 属性内版本元数据、Python 本地异常类／验证函数中可定位的字段参数；完整源集合出现网络信号即撤销豁免；未知接收者／重绑定／版本赋值不加白名单；新增精确登记及平台受信 SHA | 不修改历史结果，不因词形 host.name/Version= 一律放行。新受信名单属于候选平台；旧服务未升级前不能假定接受 2.6 |
| E8 实际文件消费 | 正式平台 buildValidation=powershell-parser:1.0；固定产品解析程序通过 EncodedCommand 启动，文件名经 JSON stdin 传数据；文件前后 SHA 与 Parser.ParseFile 错误集合形成见证；覆盖全部已暂存 .ps1/.psm1/.psd1，不能只解析 fixture；Controller 在接收、比较前及 closure 独立核对 | 这是平台语法后端，不是转换 Agent 编写的临时驱动。只解析不执行提交脚本；默认只用 pwsh，使用 powershell 须显式冻结，绝不自动降级。普通任意命令没有这种见证时仍不认证文件消费 |
| E10 工具链细分 | Windows 库存包含 MSVC cl/clang-cl；可选固定版本查询区分 gcc/clang/msvc；查询 GNU/Clang 默认目标、SDK 列表与 linker locator；角色身份原件保存库存；实际可见进程驱动摘要回填 toolchainFingerprint | 默认目标不是当前编译命令的全量 ABI 证明，linker locator 不是实际链接调用。未知、探针失败、来不及观察的进程均保留未知；实际编译仍由真实诊断定案 |
| E15 阶段／加载归因 | Python/Ruby/PowerShell/.NET 加载签名及 .NET/Go SDK/还原签名单列阶段诊断；不改原流／退出／比较；人读报告分开 syntax-only、加载、执行和 oracle | 诊断名带 REPORTED，责任 UNVERIFIED；不把库无 main、框架缺失或源码缺伴随定义变成转换缺陷，不制造依赖桩、工程钩子或入口 |

E1/E2/E3/E9/E11/E12/E13/E14 的先前源码实现继续保留并纳入本轮回归；E16 原有维护恢复及管理者授权智能体执行的策略也保留。新字段没有改变转换的冻结／分类／源预检／自审／评估／交付门禁，没有新增自动调度或模型调用。

收口时还修复 E1/E14 的同名文件漏计：分类器以 basename 显示文件时，内容身份保留每条记录；不同目录同名文件可完整受理，漏掉其中一份仍拒收，重复位置／无法区分的重复记录不静默合并。E2 的 networkIsolation 必须为对象，configured 若提供必须为真实布尔；字符串或数字不能绕过隔离证明检查。

## 2. 新候选协议与取证

最新集合为 `sha256:53a6cb1bb7be5377fb3fdcc19754ec7a48badb58e1d143c16885cafc0693fad7`。本轮继续修订**尚未发布的** AgentRunRequest 1.3、SourcePreflightManifest 1.1／comparison manifest 1.1；新增独立 schema、fixture、Python loader、字段登记及发布清单。已发布旧 schema 1.0/1.1/1.2 请求与源预检 1.0 文件原字节不改。Controller/Agent 及授权 contractHash 需一致升级，不能把新字段交给旧服务。

请求角色可加 `captureRawOutput: true`。默认不启用。每阶段／每通道的原字节以 RAW_STREAM_CAPTURE 1.0 诊断信封携带 Base64，通过既有响应回传，不新增远端 HTTP 下载脚本。每条流最多保留 4 MiB，原采集限制更小时依原限制；全流 digest/size 与保留字节 digest/size 分开。Controller 拒绝越界引用、重复身份、坏 Base64、摘要／长度不符或未经请求的信封；原始 HTTP body、JSON、派生文本和 .bin 关系均保留。已存在而不同的原字节文件不得覆盖。空 stdout/stderr 原字节合法，仍需对应摘要／回读。

下载复用 `GET /api/jobs/{jobId}/artifacts/evidence/{role}-{build|execution}-{stdout|stderr}.bin`；只有实际产生的固定引用可下载，前缀文件名包含 `.prefix.bin`。`artifact-readiness` 追加逐件原字节状态，不因文件可下载推定比较或 cleanup 通过。opaque 旧引用不被映射或联网取回。

PowerShell 解析计划示例，外层为 manifest 1.1，下面是 source 角色的相应字段：

```json
{
  "artifactLanguage": "powershell",
  "captureRawOutput": true,
  "buildValidation": {
    "kind": "powershell-parser", "schemaVersion": "1.0",
    "interpreter": "pwsh", "files": ["script.ps1"]
  }
}
```

buildValidation 与 buildCommand 互斥；源预检和 build-only 必须有其一。build-only 仍禁止 runCommand/runTimeoutSeconds、业务 argv/stdin、行为观察和 FunctionalProfile；平台解析器的 JSON 控制输入不属于业务 stdin。合法路径必须是源树内唯一相对路径，不能穿越、引用 fixture 或遗漏已知脚本；显式 PowerShell .txt/.text 亦可列入。每文件 2 MiB、总计 16 MiB，超过记准备范围不足，不改写源代码。通用转换继续可用原 buildCommand；不强制所有任务转为专用解析。

PLATFORM_PARSER_WITNESS 关联精确文件 SHA、限定解析器、产品程序摘要、解析错误总数及每文件最多 32 个错误位置；不回显源码错误行。退出 0 但无正确见证／文件集合／完整错误集合不能 PASS，保留真实退出并记 BUILD_VALIDATION_INVALID；独立 build/code 结论 inconclusive，不能误记为目标转换错误。

已识别的旧式 PowerShell -Command/-EncodedCommand 或 Parser.ParseFile/ParseInput 构建调用也标记 LEGACY_POWERSHELL_PARSER_UNVERIFIED；raw build 为 completed/0 不提升为有效语法结论，Controller 会独立复核这一限定。通用命令保留原执行形状，没有证据时不认证任意业务输入消费。

新增 `GET /api/jobs/{jobId}/oracle-consumption` 返回 OracleConsumption 1.0：精确输入与断言 hash、NOT_REQUESTED/NOT_EVALUATED/ASSESSED/UNVERIFIED、原 assessmentStatus、关联原件和义务／断言计数。它是只读索引，不重算／改写旧裁决。完整示例在 `packages/evaluation-contracts/fixtures/independent-error-input-profile-1.1.json`；JSON Pointer `/errors/0/field` 和 exitCode 的空 pointer，与 ignoredJsonPaths 的点路径不是同一种语法。

Controller health 公布 supportedRawStreamCaptureVersions、supportedBuildValidations、supportedOracleConsumptionVersions、acceptedClassifierSha256；Agent 同时公布 supportedPowerShellParserInterpreters、工具链和离线目录库存。提交前核真实两端声明及产品身份；源码存在不代表已部署。

## 3. 分类器与环境供给

v2.6 最终源文件 `code_convert/tools/safety_classifier_v2.py` SHA-256：`9a74610cbd293dea2280002a43edf71f28be3fc4e64ea866dcd2224b1c34d28d`，对应 `tools/classifier-registration.json`；LF 身份由 .gitattributes 固定。平台候选仅接受登记的精确 2.5／最终 2.6 SHA，不接受任意新版、前缀或修改件；未部署的 42a935… 中间稿已撤出候选受信集合。旧 2.5 结果不回写为 2.6，必须按真实输入／版本重分类。转换 Agent 不因维护授权自动取得样本执行或目录访问权限。

最终字段上下文规则还排除内置异常名／super 重绑定、类构造器替换、描述符、非简单异常构造器及动态命名空间修改。它是有边界的静态上下文规则，未知形式保留候选，不是完整 Python 数据流／可达性证明。

离线目录由平台维护方提供 path 与 SHA pin，配置项 capabilities.dependency_catalog/dependency_catalog_sha256。无目录或不正确时如实 unverified；读取包只在被 pin 的目录树内，摘要失败不降级为可用。安装包／SDK 版本查询默认关闭，显式 probe_toolchain_versions=true 才在 VM Agent 启动时运行固定工具查询，每工具 2 s、每流 4 KiB；失败不作真实构建诊断。cl /Bv 的无输入退出 2 只对该版本查询接受，绝不放宽样本编译错误。

实际安装离线包、修复 SDK 镜像、提供许可／来源及现场隔离都尚未执行。数据集缺源依赖定义仍需完整输入材料，评估系统不补桩伪造源可构建。

## 4. 本轮证据

本机仅运行维护测试，所有新 Agent 测试禁止创建进程；解析器／编译器／VM／HTTP 回应使用固定 fixture 或 mock。没有运行、编译或重评 dataset-3/dataset-4，也没有真正启动 PowerShell 解析器、SDK 探针、Controller 恢复或产品部署。既有源码／未提交改动保留，未暂存、提交或推送。

CPython 3.12.13，复用既有 out/release-venv，无新增全局依赖。最终平台主回归（evaluation-core、Controller、选定 Agent 维护测试、发布工具）**857 passed，95.82 s**；最终分类器含登记校验 **79 tests OK，1.058 s**。两套均为系统维护测试，不是转换成功数。最终日志及 JUnit 保存在忽略目录 `out/evaluator-maintenance-20261020/`：phase2-delivery-check.log/xml、classifier-26-final-candidate.log。中间的 843／845／849 项和 78 项分类器回归原件都保留，与最终套件有交集，不相加；它们不代替最终源码证据。

失败／修正历史亦保留：phase2-focused-before 发现合法空 stderr .bin 被 closure 当作空结构件；已改为仅在原信封校验并回读成功时接受合法空二进制。phase2-contract-focused 的两个旧 pin 失败已随新集合同步修复。首次分类器回归指出旧版本断言及新增豁免未接入完整源集合 guard，修正并补名称重绑定／构造器负例后最终 79 项通过；这些失败原件没有覆盖成成功记录。

剩余工作是发布打包、两端一致部署、真实离线供应与隔离环境验收。现场须覆盖 PS 正负解析及变量传递、冷缓存预算、跨系统原字节／前缀和恢复故障注入；实际结果取得前不提升旧报告或 UNVERIFIED 标记。
