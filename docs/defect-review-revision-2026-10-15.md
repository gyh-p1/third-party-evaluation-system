# 缺陷审阅后的评估源码修订（2026-10-15）

> 状态：源码修订及维护回归完成；Python3.12.13下712项完整套件通过。尚未发布/部署，未开展真实转换/VM验收，不沿用历史655项通过数。
> 授权：用户明确要求同时修订现有分类器与本评估仓库源码；开始时只读写文本，后明确授权“允许仅这轮维护测试在本机运行”。仅执行既有unittest/pytest及无害临时fixture，不运行数据集样本、不提交真实job、不操作现役Controller或部署目录/jobs。

## 1. 根因与实际修改

`packages/evaluation-core/evaluation_core/evidence_comparator.py` 的正常调用链是compare_bundles→compare_output_dimension→compare_streams。旧输出入口只下传mode，schema已有的ignoredJsonPaths没有送达低层。现在stdout/stderr均传列表；低层保留深拷贝、精确点分字典路径及仅JSON模式限制。回归从输出和整bundle入口检查允许字段变化、业务差异、未命中、两通道和原件不变，不只测低层函数。

显式text_tokens增加durations、process-ids、memory-addresses、endpoint-ports。旧v1/v2默认固定为temporary-paths/timestamps/ephemeral-ports；strict仍拒噪声，exact仍比较digest。新类别不加入默认配置，不改已发布InputProfile schema，也未改服务器配置文件。

| 类别 | 候选实现范围 | 保护/限制 |
|---|---|---|
| durations | duration/duration_ms/elapsed/elapsed_ms/scan_ms的非负十进制值，保留标签与紧邻单位 | ms/s等单位变化仍有差异；不是任意数值容差，性能/时限义务不允许这样放宽 |
| process-ids | PID/process_id等带冒号/等号的数字标签 | 保留同侧两通道重复关系；不把无标签业务数字当PID |
| memory-addresses | address/addr/pointer标签后的十六进制值，按数值建关系 | 不匹配任意十六进制载荷；不证明指向对象/内容相同 |
| endpoint-ports | host:port/IPv6括号与port标签的32768–65535候选值 | host、低端口、重复引用受保护；高位也可固定，冻结必须明确允许，混合精确端点流不能用此规则 |

新PID/地址/端口身份在一次输出比较中按source/target分别建表，并跨stdout/stderr复用，防止单流均匹配却掩盖跨流拆分/合并。旧路径/时间戳类别的跨流关系没有因此升级。原始观察不改写，差异仍保留原值摘要与实际配置说明。

## 2. 已有能力与未实现事项

- 独立source-preflights现有源码只分配source、拒target树并生成独立报告；现有API回归包含目标/comparison为404。此轮回读确认调用形状，不重复造预检模式，不证明部署或历史job已修复。
- 当前没有可证明“程序退出”与“驱动退出”来源的正式DRIVER-FAILURE/exit97协议。不能仅凭文本或退出码加error判失败；保持原观察/原判与来源缺口。合法提供者补精确驱动协议后再设计消费，不新造驱动。
- 没有增加整类State/counter忽略、ignore-stderr枚举、网络/注册表采集器或隔离证明。许可错误展示与业务失败仍分开。
- 相邻转换仓库的分类器v2.5是未验收候选，平台默认SANCTIONED_CLASSIFIER_SHA256仍为v2.4；没有扩大信任列表或使用候选放行任务。
- 本轮未修改开始时已有的Agent main/observations及其测试改动；README仅追加本轮导航，不覆盖旧记录。

## 3. 静态检查与待执行回归

已人工回读真实消费链、原始证据不变边界、旧默认选项和新增正反用例；两仓库git diff --check均返回0。空白检查本身不证明测试通过，实际测试结果另列如下；维护测试不证明部署或转换效果。

新增测试在现有`test_evidence_comparator.py`，覆盖输出/整bundle的忽略项、JSON以外不生效、旧默认保持、新类别显式启用、单位/host/低端口/业务计数/State差异、重复身份拆分/合并及跨通道关系。分类器测试仍在转换仓库现有`tools/test_safety_classifier_v2.py`，字符串fixture不会被作为样本执行。

用户限定授权后，复用仓库现有out/release-venv（Python3.12.13、pytest9.0.3），未联网安装或改变全局依赖。原生命令逐条调用既有套件，不生成辅助脚本。下面是已执行套件入口的简写，实际命令另含输出日志、JUnit及PYTHONPATH配置：

```text
python -I -B -m unittest discover -s tools -p test_safety_classifier_v2.py
python -B -m pytest packages/evaluation-core/evaluation_core/tests/test_evidence_comparator.py -q --tb=short
python -B -m pytest packages/evaluation-core/evaluation_core/tests apps/remote-controller/remote_host_controller/tests apps/vm-agent/vm_agent/tests tools/release/tests -q --tb=short
```

分类器以转换仓库为cwd，后两条以评估仓库为cwd；PYTHONPATH指向当前评估仓库根和evaluation-core、remote-controller、vm-agent。实际执行使用out/release-venv/Scripts/python.exe、-B及pytest的-p no:cacheprovider，终端文本经Tee-Object保存并保留真实退出码；不是程序原始字节取证。

| 执行 | 实际结果 | 退出码/证据 |
|---|---|---|
| 修订前比较器＋当前新增入口用例 | 3 failed、159 deselected；均为mismatched而非预期语义匹配 | 1，red-comparator.log/xml |
| 当前比较器完整单文件回归 | 162 passed，0.85s | 0，comparator-final.log/xml |
| evaluation-core＋Controller＋VM Agent＋release完整套件 | 712 passed，71.35s；含上行162项，不重复相加 | 0，platform-full.log/xml |
| 分类器基线与首轮当前稿 | 旧稿60项中7个失败记录（含subtest），当前稿60项通过；首个标点fixture不能区分旧稿，已收紧上下文并保留初次日志 | red-classifier*.log、classifier-final.log |
| 分类器属性边界反例→最终稿 | 新增data-xmlns/属性值内xmlns反例，63项中2项失败；修正后63项全部通过 | 1→0，classifier-attribute-red.log、classifier-final-2.log |

输出均在[本轮本地证据目录](../out/defect-review-tests-2026-10-15/)，被Git忽略，交接时须保留原件。baseline-core.tar和baseline-classifier.tar保存旧稿基线；tested-sources.tar保存最终4个实现/测试文件。基线来自转换HEAD 120d592c95984cc1cdd6009e2c0dbc1e9c2ab337、评估HEAD 3c136b074466c54daad85034379396135a924765，不把HEAD当当前未提交源码身份；具体哈希见转换仓库验收记录。

基线对照是在用户许可测试之后补做的区分验证，不声称全部实现遵循了“先执行红例才写代码”的时序。正式隔离、历史目标修复、真实job与部署没有在本轮执行。
