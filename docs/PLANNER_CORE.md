# 智能层 `planner_core`：五个功能如何合成一个闭环

这份文档对应 Proposal 的「三层结构」与「闭环」：

```text
长期目标 ──► 学期里程碑 ──► 每周任务
   ▲                          │
   │                          ▼
能力画像 ◄──── 执行反馈与成绩 ◄─┘
```

代码在 `src/planner_core/`。目标不是再写一个待办清单，而是把五个各自成立的模块
接成一条**可重复、可解释、可评测**的流水线：

```text
来源记录 ─► 归一化/去重 ─► 冲突规则 ─► 能力画像 ─► 复习预算 ─► 约束排程 ─► 计划 + 解释
                ▲                                              │
                └──────────── 执行反馈（进度/自评）◄────────────┘
```

## 1. 目录结构

```text
src/planner_core/
├── core/           领域模型、周时间坐标、配置、JSON 存储、文本特征
├── normalization/  单条观测 → 去重 / 实体对齐 / 字段采信
├── conflicts/      计划一致性、时间合理性、来源矛盾、容量缺口
├── knowledge/      BKT（EM）+ 简化 Rasch + 知识点画像 + 复习预算
├── scheduling/     CP-SAT 模型 + 纯 Python 兜底 + 排程解释
├── evaluation/     四套离线基准、指标、误差分类、汇总报告
├── pipeline/       唯一把五个模块串起来的地方（含演示场景）
├── adapters/       复用仓库已有 task_normalization / conflict_engine / commute 的薄适配
└── cli.py          命令行：demo / run / eval
```

约束：

* 五个功能子包**互不 import**（唯一例外是共享的 `core`），调用顺序由 `pipeline` 决定；
* 每个子包只依赖标准库，不需要数据库、不联网、不调 LLM；
* 旧模块 `src/task_normalization.py`、`src/conflict_engine.py`、`src/commute.py` 原样保留，
  由 `adapters/legacy.py` 转换格式，旧网页和 30 多个旧测试不受影响。

## 2. 数据流与关键接口

```python
from planner_core.pipeline import PlannerPipeline

report = PlannerPipeline(root="D:/TUM", planner_dir="D:/TUM/Planner").run(
    week_start="2026-11-30", mode="auto")   # auto：有真实记录用 live，否则 demo

report["normalization"]  # 观测数、合并数、待确认数、错误码计数
report["tasks"]          # 合并后的任务（含 field_choice / observation_ids）
report["profile"]        # 逐课程、逐知识点的掌握度和不确定性
report["review_plan"]    # 考前复习预算（ReviewAllocation）
report["plan"]           # 排程结果：items、dropped、diagnostics、explanations
report["conflicts"]      # 冲突报告 + 待确认队列
report["summary"]        # 网页顶部的一句话摘要
```

单独使用某个模块也可以：

```python
from planner_core.normalization import align, summarize
from planner_core.conflicts import detect
from planner_core.knowledge import BKTModel, build_profile, review_plan
from planner_core.scheduling import solve
```

## 3. 归一化 + 去重 / 实体对齐

输入是 `Observation`（一条来源记录），输出是 `CanonicalTask`（一件事只有一条）。

* **强身份**：同课程 + 同类型 + 同题号 → 同一实体（邮箱/Artemis/Moodle 的 ID 不互信，
  但课程 + 编号互信）；
* **弱匹配**：同课程、同类型族、题号相同或标题相似度够高，且截止日期在容差内；
  跨课程从不自动合并，宁可多一条「待确认」；
* **字段采信**：每个字段按「来源可信度 → 时间精度 → 新旧」排序。官方教务系统 > 教授/助教 >
  学生转述；两条同样可信的来源给出不同截止时间时，保留更可信的一条，并记
  `E_N_DUE_CONFLICT`，不悄悄挑一个；
* **可解释**：`field_choice` 记录每个字段采信了哪条证据、为什么；`observation_ids` 保留
  合并前的全部记录，评测可以按「观测对」算去重 P/R/F1；
* **待确认**：缺课程、日期歧义、题号矛盾、置信度低于 0.6 的任务进 `needs_review`，
  不进入排程（`held_tasks`），避免把猜测写进计划。

误差码见 `normalization.NORMALIZATION_CODES`，例如 `E_N_DUE_CONFLICT`、
`E_N_MISSING_COURSE`、`E_N_DATE_AMBIGUOUS`。

## 4. 冲突检测规则引擎

`conflicts.detect(tasks, plan=..., commitments=..., config=...)` 是纯函数，规则可逐条核对：

| 规则 | 严重度 | 说明 |
|---|---|---|
| `C2_IMPLAUSIBLE_TIME` | warning | 截止/考试在 00:00–05:00（例如考试排到凌晨三点），很可能是抽取错误 |
| `C3_PAST_DUE` | warning | 未完成且已经过期 |
| `C4_DUPLICATE_UNMERGED` | warning | 同课程同日期同类型族、标题相似，却仍是多条 |
| `C5_TIME_OVERLAP` | blocking | 计划块互相重叠 |
| `C6_DEADLINE_LATE` | blocking | 排到的结束时间晚于截止 |
| `C7_DAILY_OVERLOAD` | blocking | 单日计划超过每日学习上限 |
| `C8_COMMUTE_GAP` | warning | 相邻两节在不同地点，间隔小于通勤表/缓冲 |
| `C9_CAPACITY_DEFICIT` | warning | 任务总量超过本周可用时间（排程器的诚实诊断） |
| `C10_HIGH_PRIORITY_DROPPED` | warning | P4/P5 任务没排进去 |
| `C11_OUTSIDE_WAKING` | blocking | 计划块落在 07:00–23:00 之外 |
| `C12_COMMITMENT_OVERLAP` | warning | 固定课表自身有重叠 |
| `C1_REVIEW` | — | 数据不确定，只进待确认队列，不冒充冲突 |

每条冲突带 `id`、`detail`、`affected`、`evidence`、`suggestions`（都标
`requires_confirm: True`）。引擎只提议，不改写计划。旧的「调课通知 vs 安排基线」引擎
（R0–R8）仍由 `adapters.legacy_conflict_report()` 提供，两套规则分工不同。

## 5. 知识追踪

### BKT（主模型）

每个「课程 × 知识点」拟合四个参数：`p_L0`（初始掌握）、`p_T`（每次练习学会的概率）、
`p_S`（会但做错）、`p_G`（不会但蒙对）。用 EM/Baum-Welch 在前向-后向统计量上迭代，
参数夹在 0.01–0.99；软观测（自评 0.85 / 0.5 / 0.15）按权重进入似然。

输出：

* `mastery`：最后一次观测后的 `P(已掌握 | 证据)`；
* `uncertainty`：后验归一化熵；证据少时接近 1，网页提示「用一次小测校准」；
* `params`：四个参数和似然，便于解释「为什么判断它弱」。

### 简化 Rasch（1PL）

`P(答对) = sigmoid(θ_学习者 − b_题目)`，带 L2 正则的交替牛顿法拟合；用于有多次小测、
题目难度可比时的能力估计。当前闭环主要用 BKT，Rasch 作为评测与扩展接口保留。

### 复习预算

`need = (1 - mastery) × 考试权重 × 遗忘系数`，按比例分配（默认 120 分钟/周，单块 15–90
分钟，最多 8 个知识点），并生成 `review` 任务进入排程。只为「最近 21 天有考试」的课程分
预算，没有考试就不硬塞复习。

## 6. 约束排程

### 模型（CP-SAT）

* 一周 7×24 小时分钟坐标；睡眠（23:00–07:00）和固定课表（含前后缓冲）作为必占区间，
  统一进入 `NoOverlap`，不再手写「第几片属于哪一天」；
* 每个任务可拆成 1–2 段（`max_chunks`），段时长固定、总和等于任务时长；段必须连续、
  且按时间排序。单段默认不超过 120 分钟；超过 `max_chunks × 120` 分钟的更长的任务会
  按 `max_chunks` 均分，单段可能超过 120 分钟（避免把长任务拆得过碎）；
* 任务可选（`done`），所以模型永远可行；排不下就放弃低价值任务，并在 `dropped`
  里给出可核对的原因；
* 每日学习上限按「段开始日」计费，跨天由睡眠区间自然阻止；
* 目标：按时完成 `1000 × 优先级`，迟到完成 `200 × 优先级`，迟到每满一小时扣
  `10 × 优先级`（不足一小时按比例，等价每分钟 `10/60` 分）。迟到超过约 20 小时，
  迟到收益为负，求解器会主动放弃而不是排到三天后。

### 纯 Python 兜底

没有 OR-Tools 时（或用户显式 `engine="heuristic"`）使用：

1. 三种确定性排序（截止优先、优先级优先、价值密度优先）各贪心排一次，取目标最高；
2. 局部交换：用低价值的已排任务腾出的空档，换入被放弃的高价值任务；
3. 目标函数与 CP-SAT 完全一致，评测可以直接比较。

### 解释

`explain()` 不调 LLM，只输出可核对的事实：当天此前固定课表占多少分钟、已排多少任务、
当天额度用掉多少、更早的日期为什么没有空档、距截止还有几小时。这样 Proposal 里的
「为什么把它放在周四晚」有据可查。

### 对你原来那段 OR-Tools 代码的修改

| 原写法 | 问题 | 现在 |
|---|---|---|
| `late >= starts[i] + dur - dl`（不区分是否排） | **放弃的任务也会被罚款**，所以模型宁愿排一堆迟到任务 | 只在 `done` 为真时施加迟到约束；放弃时 `late = 0` |
| `prio*100*done - late*prio` | 完成奖励远大于迟到惩罚，排到哪一天都划算 | 按时奖励/迟到收益/每分钟惩罚三级权重，迟到超约 20h 不如放弃 |
| 只按 `0..H` 连续编号 | 无法知道任务落在星期几，也无法加单日上限 | 周内分钟 + 按天计费；睡眠/课表用 `NoOverlap` |
| 没有分段、没有每日上限、没有通勤缓冲 | 8 小时任务被当成一整块，某天可能排 10 小时 | 1–2 段、单段 ≤120 分钟、每日上限、课表前后缓冲 |
| 没有解释 | 无法回答「为什么周四晚」 | `plan.explanations` 逐条事实 |
| 无法处理排不下 | 只能看到 `dropped` 索引 | `dropped` 带 `reason_code` / `detail`、容量缺口诊断 |

CP-SAT 的测试在安装 OR-Tools 后自动启用；本机没有安装时，服务层自动退回兜底，
不会让网页挂掉。安装（在项目自己的 `.venv` 里）：

```powershell
uv pip install ortools
```

## 7. 评测集 + 误差分类

`evaluation/` 有四个 suite：normalization、conflicts、knowledge、scheduling；
指标包括聚类 P/R/F1、字段准确率、冲突 P/R/F1、掌握度 MAE、Brier、按时率、硬约束违规数。
误差码统一在 `evaluation/taxonomy.py`，每个码带模块、严重度、解释和修复提示。
运行：

```powershell
python -I -B src/planner_core/cli.py eval --out 运行/智能排程/评测
```

基准数据在 `tests/fixtures/planner_core/`，全部是合成数据，不含个人记录。

## 8. 命令行与网页

### 命令行

```powershell
python -I -B src/planner_core/cli.py demo
python -I -B src/planner_core/cli.py run --mode auto --week 2026-11-30 --out 运行/智能排程
python -I -B src/planner_core/cli.py eval --fail-on-errors
```

`demo` 使用一份相对本周生成的合成场景（含重复来源、来源冲突、凌晨考试、过期任务、
薄弱知识点），不读取个人数据。

### 网页

* 页面：`#/smart-plan`（导航「智能排程」），可看上一周/下一周；
* 接口：`GET /api/smart-plan?week=YYYY-MM-DD&mode=auto|live|demo`，只读；
* 显示：本周排程网格（固定课表 + 任务 + 解释）、能力画像、复习预算、冲突、待确认、
  放弃原因、归一化统计；
* 不写任何 Planner 文件；打开页面不需要登录、不联网。

## 9. 测试

```powershell
python -I -B tests/test_planner_core_normalization.py
python -I -B tests/test_planner_core_conflicts.py
python -I -B tests/test_planner_core_scheduling.py
python -I -B tests/test_planner_core_knowledge.py
python -I -B tests/test_planner_core_pipeline.py
python -I -B tests/test_web_smart_plan.py   # 需要项目 .venv（starlette/mcp）
```

旧测试完全不用改：新包没有动 `src/` 下任何旧模块，也没有动旧网页路由的语义。

## 10. 与 Proposal 的对应关系

| Proposal 里的点 | 实现 |
|---|---|
| 异构信息归一化、去重与实体对齐 | `normalization/`，字段级采信 + 待确认 |
| 抽取的不确定性、置信度与人工纠错 | `Observation.confidence`、`requires_review`、`held_tasks` |
| 排程是约束下的权衡，不是排序 | `scheduling/`，CP-SAT + 兜底 + 容量诊断 |
| 诚实告知不可满足 | `dropped.reason_code`、`C9_CAPACITY_DEFICIT` |
| 画像的可验证性 | `knowledge/` + `evaluation/` 的合成基准 |
| 可解释排程 | `explanations`：固定课表、每日额度、截止余量 |
| 反馈闭环 | `进度.json` 的完成度/自评 → 知识画像 → 下一次排程 |
