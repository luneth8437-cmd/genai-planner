# 交接与下一步（给组员）

这份文档是给「本机整合完、准备上传 GitHub、交给组员继续做」用的。它只讲**怎么验收、
怎么上传、谁负责哪块、接下来做什么**；设计和接口见 [PLANNER_CORE.md](PLANNER_CORE.md)。

## 1. 上传前在本机验收（建议 30 分钟）

在项目根目录执行：

```powershell
cd D:\DSH的工作台\genai-planner-main\genai-planner-main
uv venv --python 3.12
.venv\Scripts\activate
uv pip install -r requirements.txt

# 可选：启用 CP-SAT（不装也能跑，自动退回纯 Python 兜底）
uv pip install ortools
```

先跑新层（不需要账号、不联网）：

```powershell
python -I -B -m unittest discover -s tests -p "test_planner_core*.py"
python -I -B tests/test_smart_plan.py
python -I -B src/planner_core/cli.py eval --fail-on-errors
python -I -B src/planner_core/cli.py demo
```

再跑旧功能回归和网页（需要 `.venv` 里的 mcp/starlette）：

```powershell
python -I -B tests/test_web.py
python -I -B tests/test_web_conflicts.py
python -I -B tests/preview_offline.py
.\moodle-ui.bat
```

打开页面后重点看：

1. 导航「智能排程」能打开，`#/smart-plan` 不报错；
2. 「上一周 / 下一周 / 回到本周」能切换；
3. 没有真实检查记录时显示「演示数据」提示，有记录时显示「真实 Planner 数据」；
4. 排程块的「为什么排在这里」能展开；
5. 冲突、待确认、放弃原因、能力画像、复习预算都有内容；
6. 深色模式和手机宽度下没有横向溢出。

> 新路由需要重启一次后台；如果页面提示「服务端是在程序更新之前启动的」，重启
> `moodle-ui.bat` 即可。

**已知在本开发机上的限制**（PR 描述里要写清楚）：

- 开发机没有 OR-Tools，所以 `scheduling` 的 CP-SAT 分支只做了代码与编译检查，测试中的
  2 条 CP-SAT 用例被跳过；安装 `ortools` 后会自动启用，请重点复核「CP-SAT 目标值 ≥
  兜底解」和硬约束。
- 开发机没有项目 `.venv`（starlette/mcp），所以网页没有真正启动；页面只做了 JS 语法检查，
  后端 `smart_plan.build()` 有单测。请在 `.venv` 里跑一遍上面的网页验收。
- 开发机没有跑旧的全量测试；新代码没有改旧模块，但 `moodle_web.py` 增加了新 import 和路由，
  请在 `.venv` 里跑 `tests/test_web.py` / `test_web_conflicts.py`。
- `knowledge/` 和 `evaluation/` 在仓库里没有队友原实现，是按 Proposal 新写的；如果队友手上有
  原版，只需替换这两个子包内部，`pipeline` 接口保持不变。

## 2. 上传 GitHub 前检查

```powershell
git status --short
git diff --stat
```

不要提交：

- `.venv/`、`__pycache__/`、`*.pyc`
- `.mcp.json`、`AGENTS.local.md`、`.claude/settings.local.json`（本机路径/账号）
- `<学习根目录>\Planner\`、`运行\`、`ui.log`、`_work\`（个人计划、报告、临时文件）
- 任何真实姓名、邮箱、TUM ID、令牌、课程截图

`.gitignore` 已经覆盖大部分；建议再确认 `运行/` 和 `_work/`：

```powershell
git check-ignore -v .mcp.json AGENTS.local.md .venv 运行 _work
```

如果这是新仓库：

```powershell
git init
git add .
git commit -m "feat(planner-core): integrate normalization, conflicts, BKT, constraint scheduling and evaluation"
git branch -M main
git remote add origin https://github.com/<org>/<repo>.git
git push -u origin main
```

如果是在已有仓库上继续：新建 `planner-core` 分支、提交 PR，不要直接推 `main`；PR 描述至少写：

- 新增 `src/planner_core/` 五个子包和 `src/smart_plan.py`；
- 新网页 `#/smart-plan` 与只读接口 `GET /api/smart-plan`；
- 旧模块没有改，`adapters/` 复用 `task_normalization` / `conflict_engine` / `commute`；
- 测试结果（含 CP-SAT 是否安装、跳过了几条）；
- 已知边界（只读、单周、没有真实小测成绩时的画像来源）。

建议把 README 增加一小节「智能层」，链接到 `docs/PLANNER_CORE.md` 和本文件；页面截图放
`docs/screenshots/` 时确认是虚构数据。

## 3. 组员分工（按目录 ownership）

| 目录 | 负责内容 | 改之前要同步 |
|---|---|---|
| `src/planner_core/scheduling/` | CP-SAT 模型、兜底启发式、解释、容量诊断 | 目标权重改动会影响所有评测 gold |
| `src/planner_core/normalization/` | 实体对齐、去重、来源可信度、字段采信 | 阈值改动会影响 `normalization.json` |
| `src/planner_core/conflicts/` | C2–C12 规则、待确认队列 | 新规则要进 `taxonomy.py` 和冲突基准 |
| `src/planner_core/knowledge/` | BKT、Rasch、画像、复习预算 | 参数改默认值要重跑 knowledge 基准 |
| `src/planner_core/evaluation/` | 基准、指标、误差码、报告 | gold 只能因为产品行为变化而更新，并写理由 |
| `src/planner_core/pipeline/` + `src/smart_plan.py` | 五个模块的编排、真实数据适配 | 输出字段是网页/评测的契约，改字段要同步网页 |
| `src/planner_core/adapters/` | 旧模块格式转换 | 旧模块接口变了才改 |
| `web/` + `src/moodle_web.py` | 页面和路由 | 新路由要加 `tests/test_web_smart_plan.py` |

约定（建议写进 CONTRIBUTING 或 PR 模板）：

1. 五个功能子包**互不 import**，共享代码放 `core/`；跨模块编排只放 `pipeline/`。
2. 新增/修改错误码必须登记到 `evaluation/taxonomy.py`。
3. 改了默认阈值或启发式，必须说明评测指标变化；gold 不能为了让测试变绿而改。
4. 数据默认只读；任何写 Planner 的功能必须 `confirm: true`、原子写入、先校验。
5. 基准数据只用合成内容，不能放真实姓名/邮箱/课程记录。

## 4. 还没做、建议按优先级继续

### P0（上传后第一轮）

1. **在 `.venv` 里跑通全量旧测试 + CP-SAT**，确认 `test_planner_core_scheduling.py` 不再 skip。
2. **真实浏览器验收**「智能排程」，补一张虚构数据截图（README 用）。
3. **真实数据 dry run**：复制一份 `<学习根目录>` 到临时目录，设 `TUM_STUDY_ROOT` 指向副本，
   跑 `cli.py run --mode live`，检查 `held_tasks`、冲突、放弃原因；不要直接动真实 `Planner/`。
4. 把「只读」边界写进 README：这一版不自动改计划，避免误以为它会覆盖 `计划/*.json`。

### P1（组员接手的主要功能）

1. **接入真实小测/Artemis 分数**作为知识追踪证据：目前画像主要来自 `进度.json` 的完成度和
   自评；把 `artemis_exercises` / `grades` 的百分比转成 `KnowledgeEvent`，画像会更有说服力。
2. **把调课通知冲突并进同一页**：现在 `/api/conflicts`（旧 R0–R8）和 `/api/smart-plan`
   （新 C2–C12）是两套报告；README 和页面可以二选一或合并摘要。
3. **采用计划**：如果要做「把排程写回 `计划/<日期>.json`」，必须走 `planner._write_json`
   + `directory_lock` + `confirm: true`，并保留可撤销的旧文件；建议先做导出 JSON/ICS，
   不直接写计划。
4. **pipeline 评测套件**：`E_P_PIPELINE_SHAPE` 已登记但没有基准；给闭环输出加 3 个结构用例。
5. **多周/里程碑层**：Proposal 的长期层（目标 → 学期里程碑）目前还没实现；如果期末要讲
   「三层闭环」，这是最值得补的一块，可以先做「目标 → 能力项 → 课程/项目」的静态映射。

### P2（有余力再做）

- 排程性能：多周 horizon、任务预热 hint、把 `max_chunks` 做成按任务可配；
- 2PL IRT、按知识点聚合（现在真实数据的 topic 是任务标题，粒度偏细）；
- 页面缓存：按 `检查记录.json` / `进度.json` 的 mtime 缓存画像和归一化结果；
- 用 LLM 只做「文本 → 结构化记录」，核心数学保持确定性、可离线复现。

## 5. 给组员的第一条消息（可直接粘贴）

> 我把 Proposal 里的五块（归一化去重、冲突规则、BKT/IRT、约束排程、评测）整合在
> `src/planner_core/`，用 `pipeline/` 串成闭环，并加了网页「智能排程」页（`#/smart-plan`）。
> 旧模块没动，格式转换在 `adapters/`。设计见 `docs/PLANNER_CORE.md`，交接清单见
> `docs/HANDOFF.md`。
>
> 请先按 HANDOFF 第 1 节在本机跑：新层测试、`cli.py demo`、`cli.py eval`、旧网页测试，
> 然后启动 `moodle-ui.bat` 看「智能排程」。重点帮我看：CP-SAT 在你的机器上是否比兜底解更好、
> 真实检查记录下的归一化/冲突是否合理、页面在深色和手机宽度下是否正常。
>
> 分工建议按目录：排程/归一化/冲突/知识追踪/评测/网页各一人，改接口前先在群里说一声。
