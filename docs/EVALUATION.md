# 第 18 组：评测集与误差分类

本模块对应六项工程增强中的第 5 项。使用人工标注答案调用真实函数，输出指标与错误明细。
接口核对基线：e614c6ada3802df06541c0ef52f2af8ce4187863。评测器仅使用 Python 标准库，无新增第三方依赖。

## 运行

在项目根目录运行，Python 3.12+。macOS / Linux 仅支持这里的离线评测，不代表完整应用支持这些系统。

```bash
python3 -I -B tests/test_planner_evaluation.py
python3 -I -B src/planner_evaluation.py --suite all --out 运行/评测
```

Windows PowerShell 使用项目原有环境：

```powershell
.\.venv\Scripts\python.exe -I -B tests\test_planner_evaluation.py
.\.venv\Scripts\python.exe -I -B src\planner_evaluation.py --suite all --out 运行\评测
```

生成 report.json（指标与每条结果）和 errors.csv（Excel 可打开的错误明细）。只有指定 --out 才写报告。
不读取个人 Planner 状态，不写计划、课表或进度，不访问网络、凭据、LLM API 或发布接口。

## 文件与真实接入点

| 文件 | 作用 |
|---|---|
| src/planner_evaluation.py | 评测器、CLI、真实接口适配 |
| tests/test_planner_evaluation.py | 19 项离线测试 |
| tests/fixtures/evaluation/normalization.json | 8 条人工声明答案的合成归一化案例 |
| tests/fixtures/evaluation/conflicts.json | 7 条合成冲突案例 |
| tests/fixtures/evaluation/conflicts_policy_probe.json | 单独讨论的未确认产品规则，不进入默认统计 |

归一化调用 TaskNormalizer.normalize(record)，课程配置由 course_map.load_course_map() 读取。
flatten_normalized() 保留原系统的日期精度：只有日期时 due_at 为空，不能擅自补成 23:59。
精确时间按 UTC 时刻比较；时区和夏令时歧义须保留待确认信息。

冲突检测调用 conflict_engine.detect(**record)。按 rule、severity、change_id、date、affected、interval 严格匹配事件。
不比较生成时间、内容摘要 ID、事件顺序；重复预测计为误报。needs_review 按变更 ID 单独评分。
模型或算法只收到 input 的副本，不会拿到 expected。

## 指标

| 指标 | 定义 |
|---|---|
| per_field.*.accuracy | 每个归一化字段与人工答案一致的比例 |
| linked_deadline P/R/F1 | 精确截止时刻和任务身份共同匹配；仅日期、课程未知的记录不算已关联截止时间 |
| conflicts P/R/F1 | 冲突事件的严格匹配精确率、召回率与 F1 |
| needs_review P/R/F1 | 人工确认分流的精确率、召回率与 F1 |
| exact_case_rate | 整条案例的所有被评字段或事件均符合预期的比例 |

Precision = TP/(TP+FP)，Recall = TP/(TP+FN)，F1 = 2TP/(2TP+FP+FN)。分母为 0 显示 null。
函数异常或输出格式错误记录 TARGET_EXCEPTION，漏掉的标准事件仍计 FN。
一条案例可有多种错误，错误分类计数不能相加当作错误案例数。

主要错误分类：COURSE_ALIGNMENT、ENTITY_KEY、TASK_TYPE、TASK_NUMBER、WRONG_DEADLINE、DATE_PRECISION、
REVIEW_ROUTING、UNCERTAINTY_GUARD、MISSED_CONFLICTS、SPURIOUS_CONFLICTS、MISSED_NEEDS_REVIEW、SPURIOUS_NEEDS_REVIEW。

fixture_sha256 与 target_sha256 用于追溯数据和主要目标文件，不是完整环境锁定。
local_evaluation_elapsed_ms 包含本地导入和评分开销，不能作为求解器耗时或 LLM 延迟。

## 扩充评测集

每条案例有 case_id、input、expected。人工按项目规则标注 expected，由另一位组员复核；不能把当前代码输出直接复制为答案。
使用虚构课程、去标识化文本；基准和导出的报告经过现有 planner.assert_safe_data() 检查。不要提交账号、邮件全文、Cookie 或 Token。
建议每模块逐步补到 30–50 条，另留未参与调参的测试集。当前 15 条仅为小规模合成检查集，不能代表真实用户准确率。

```bash
python3 -I -B src/planner_evaluation.py --suite conflicts --cases tests/fixtures/evaluation/my_conflicts.json --out 运行/评测
```

自定义 normalization 基准需保留 course_map 与 rules；课程对照表路径相对于项目根目录。
默认有评测差异仍返回 0，方便先看报告；加 --fail-on-errors 时有差异返回 1，基准格式或输出错误返回 2。

## 来源矛盾的独立规则探针

探针假设：两个官方来源互相矛盾时，仅进入待确认队列，暂不输出确定冲突。此口径待团队确认。
现有引擎会标记待确认，同时对候选时间提示潜在冲突；因此探针当前报告一条 SPURIOUS_CONFLICTS。
这体现产品解释差别，尚不能认定为算法错误，不应加入 CI 验收门禁。

```bash
python3 -I -B src/planner_evaluation.py --suite conflicts --cases tests/fixtures/evaluation/conflicts_policy_probe.json --out 运行/规则探针
```

## 尚未评测的能力

1. 原始文字或截图的 GenAI 抽取：当前只评测结构化观察记录的归一化，不能当作端到端抽取准确率。后续接实际模型调用，记录模型、prompt 版本和响应。
2. 时段排程约束违反率：正式任务目前主要只有 minutes；待排程器输出 start_at、end_at、任务 ID 和硬约束后接入。冲突事件指标不等于排程违反率。
3. 能力画像校准度：study_feedback.py 当前汇总反馈与耗时，没有预测答对概率；待模型给出作答前的 p_correct 并拿到实际 0/1 结果后再计算 Brier score。

报告在 not_evaluated 中明确列出上述三项。当前也不评分解释文本质量、通勤方案质量或 opportunities，不覆盖全部冲突规则。

## 验证记录

基线本地验证：19 项新增评测器测试，以及原有归一化 10 项、冲突 41 项、通勤 14 项、反馈 1 项测试均通过。
默认合成案例归一化 8/8、冲突 7/7 符合预期，仅代表这些样例。
完整 tests/mcp_smoke.py 已尝试；验证环境缺少项目原有依赖 requests，服务未能启动，所以未完成该项检查。请在团队完整环境中补跑。
本模块不新增网页或 MCP 工具注册，不改原有依赖配置。
