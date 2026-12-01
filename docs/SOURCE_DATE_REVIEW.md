# Planner 任务归一化

在仓库目录运行 `python -I -B study_check.py normalize`，可从已有的本地检查记录读取 Moodle、Artemis 等来源的事项，逐条输出 JSON。也可以用 `--input` 读取上游抽取的任务数组，或 `tumonline_calendar` 工具输出的 JSON。这个命令只读取本地文件并输出到终端。

用虚构的邮件、Moodle 作业和公告演示（以下是一条命令）：

```powershell
python -I -B study_check.py normalize --map tests/fixtures/course_map.md --rules tests/fixtures/normalization/rules.json --input tests/fixtures/normalization/tasks.json
```

三条记录的 `course_key` 都是 `IMG0001`，`title_key` 都是 `assignment 7`。邮件和 Moodle 的截止时间都换算成 `2030-11-30T22:59:00+00:00`，公告中的新时间另有一条记录。输出保留原始标题、时间文字和来源，供后续代码判断这些记录是否对应同一个任务。

| 输入字段 | 约定 |
|---|---|
| `source`、`title` | 必填。来源可用 `moodle`、`artemis`、`email`、`announcement` 等。 |
| `source_id`、`url` | 可选的来源记录编号和链接。链接沿用检查命令的站点校验。 |
| `course_id`、`course_key`、`module_code`、`course`、`semester` | 可选的课程线索。Moodle 和 Artemis 平台编号按来源区分，课程代号跨学期重复时可传课程对照表中的学期。 |
| `kind` 或 `task_type`、`task_number` | 可选的上游类型与编号。模块也会从标题提取词和编号。 |
| `published_at`、`due_at`、`raw_due`、`start_at`、`end_at` | 可选的时间字符串。`raw_due` 是缺少 `due_at` 时的输入。支持 ISO 8601、德式日期、部分英文和德文日期，以及 `tomorrow`、`next Monday` 等相对日期。 |

默认使用本机的课程对照表。需要添加课程别名或按课程指定 `Exercise` 对应的类型时，可参考 [规则样例](../tests/fixtures/normalization/rules.json) 传入 `--rules`。Python 调用方可直接使用 `task_normalization.TaskNormalizer.normalize(record)`。

输出中的 `times` 记录原值、柏林当地日期、精度和解析问题，带时刻的值同时以 UTC 输出到 `due_at`、`start_at` 等字段。仅有日期时保留日期精度，时刻字段为 `null`。相对日期使用发布时间。缺少年份时，取距离发布时间最近的候选并标记待核对。课程别名冲突、夏令时歧义和斜线日期等情况通过 `issues` 和 `requires_review` 提示。

### 核对歧义截止日期

打开本机学习面板，从主导航进入 **归一化确认**。页面列出本地检查记录里有两种有效解释的斜线截止日期，例如 `03/04/2030`。核对原始来源后选择日期，再点 **确认日期**。已确认的记录可以通过 **修改日期** 更新选择，刷新后会读取保存的确认结果。

选择保存在 `Planner/归一化日期确认.json`。原始日期文字、来源链接和日期精度会保留。有其他待核对问题的记录仍显示相应的归一化问题。新来源日期会生成新的核对项。

命令行也能处理已采集的记录，或通过 `--input` 处理同一份外部输入：

```powershell
python -I -B study_check.py normalize
python -I -B study_check.py confirm-date <date_review.id> 2030-04-03
python -I -B study_check.py confirm-date <date_review.id> 2030-03-04 --revision 1
```

修改时使用 `date_review.confirmation.revision` 的当前值。

用虚构数据演示真实网页时，可在 PowerShell 从仓库目录运行下面三行。网页启动后，进入 **归一化确认**，可以保存、刷新、再修改同一条记录。

```powershell
$demoPlanner = Join-Path ([System.IO.Path]::GetTempPath()) ("planner-date-demo-" + [guid]::NewGuid())
python -I -B study_check.py --root "$demoPlanner" ingest --input tests/fixtures/normalization/date-review.json
.\.venv\Scripts\python.exe -I -B tum_moodle_auto.py ui --map tests/fixtures/course_map.md --planner "$demoPlanner"
```

## 核对跨来源截止时间

在本机 Planner 主导航或「智能排程」中打开 **归一化确认**。具有相同课程、学期、任务类型和编号的记录如果来自不同平台，并给出了互相冲突的截止时间，页面会给出 **确认采用的截止时间**。核对每个候选项旁边的原始标题、日期与来源链接，选择一个时间后点击 **确认采用时间**。

已保存的选择会显示在记录下方，可通过 **修改采用时间** 修改。选择写入本机 Planner 目录的 `跨来源截止时间确认.json`。有效来源内容发生变动后，相关候选组需要重新确认。

`study_check.py normalize` 输出中，每条相关的原始观察记录保留自己的 `due_at` 和原始日期，并附带共享的 `source_date_review.confirmation`。确认对象记录采用的日期、具体时刻（已知时）、候选项编号及版本。智能排程在确认前暂缓安排该任务。确认或修改后，当前周按采用的截止时间重新计算，任务仍须满足其他排程约束。
