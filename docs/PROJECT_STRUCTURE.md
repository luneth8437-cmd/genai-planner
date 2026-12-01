# 项目文件结构

此清单记录项目源码、配置、说明文档、测试及测试样例，方便 AI 快速了解仓库布局（2026-11-29 把模块移进 `src/` 时核对）。
已省略 Git 内部目录（`.git/`）、Python 缓存目录（`__pycache__/`）和本机预览配置（`.claude/`）。
运行时数据（计划、进度、专注记录、检查记录、材料索引等）不在本目录，而在 `<学习根目录>\Planner\`（学习根目录默认是项目的上一层，
或环境变量 `TUM_STUDY_ROOT`）；课程文件在各课的 `Official\`。

```text
genai-planner\
├── src/                      全部程序代码（27 个模块，见下文）
├── web/                      网页界面：index.html、app.js、style.css、图标
├── master-program-planner/   选课规划界面（React + Vite；dist/ 不进仓库，发行包会带上）
├── tests/
│   ├── fixtures/             虚构/脱敏的 HTML、JSON 样例（artemis、assign、conflicts、planner/计划、render、成绩页、课程对照表）
│   ├── test_*.py             25 个离线测试
│   ├── test_*.cjs            3 个，用 node 运行
│   ├── mcp_smoke.py          MCP 工具注册检查（经根目录入口启动）
│   ├── preview_offline.py    用虚构数据预览真实网页
│   └── live_check.py         真实账号验证（需联网和凭据）
├── docs/
│   ├── nightly-plan/         每晚学习计划：README.md、每晚任务说明.md、规划设定.模板.md
│   ├── screenshots/          README 用的界面截图（虚构数据）
│   ├── INSTALL.md、AI_INSTALL.md、USAGE.md、DESIGN_SYSTEM.md
│   └── PROJECT_STRUCTURE.md  本文件
├── examples/
│   ├── 课程对照表.md          课程对照表模板（虚构编号）
│   ├── 安排基线.模板.json     冲突检测的固定课表模板
│   ├── 通勤时间.模板.json     跨地点步行/骑车通勤参考表模板
│   └── 通勤测量值.示例.json   commute-import 的输入格式示例
├── extras/
│   └── tum-moodle-keepalive.user.js   油猴脚本：Moodle/TUMonline 标签页保持登录
├── tum_moodle_auto.py        入口：所有命令（setup、test、mcp、ui、install-shortcut……）
├── planner.py                入口：学习计划命令（每晚任务用）
├── practice.py               入口：Java 练习题检测（每晚任务和 运行测试.bat 用）
├── study_check.py            入口：日间检查（每晚/日间任务用）
├── conflict_engine.py        入口：冲突检测命令（网页与手动调用用）
├── moodle-ui.bat             双击启动网页界面（带终端，排查问题用）
├── chatgpt-bridge.bat        双击连接 ChatGPT 只读版
├── requirements.txt
├── README.md、README.zh-CN.md、AGENTS.md、CLAUDE.md、LICENSE
└── .gitignore、.gitattributes
```

**根目录的五个 `.py` 只是入口**：各十几行，把 `src/` 加进 `sys.path` 后运行 `src/` 里的同名模块。桌面快捷方式、`.mcp.json`、
Codex 配置、每晚定时任务和它的权限白名单、生成的 `运行测试.bat` 都按这几个文件名调用，所以它们留在根目录、名字不变。
被误当模块导入时（根目录排在 `src/` 前面），入口会把自己换成 `src/` 里的真模块。

不进仓库、只在各人本机的文件：`.venv/`、`.mcp.json`（含本机路径）、`.claude/settings.local.json`、`AGENTS.local.md`（个人说明）、
`.playwright-mcp/`（截图工具的临时文件）。

## `src/` 里的模块

模块之间按顶层模块名互相导入（`import planner`），不是包；入口和各模块自己把 `src/` 加进 `sys.path`。依赖项目根目录位置的只有：
`web/`（`moodle_web.WEB_DIR`、`app_window.ICON_FILE`）、根目录入口（`tum_moodle_auto.ENTRY`、`practice.write_runner`）和学习根目录
（`Path(__file__).resolve().parents[2]`，在 `course_map`、`planner`、`practice`、`study_materials` 四处）。

### 站点访问与同步

| 模块 | 用途 |
|---|---|
| `tum_moodle_auto.py` | TUM SSO 登录、Moodle 客户端、MCP 工具注册（完整 20 个 / 只读 15 个）及全部命令。 |
| `artemis.py` | Artemis 登录、课程、讲座、练习、频道与帖子/回复只读获取、附件下载和同步适配。 |
| `tumonline.py` | TUMonline 官方令牌接口：个人日历、我的课程、正式成绩（只读）。 |
| `moodle_sync.py` | Moodle/Artemis 文件预览与同步、路径安全、按类型存放及同步状态（v1–v3）管理。 |
| `moodle_render.py` | Moodle HTML 转结构化文字、表格和标签渲染。 |
| `moodle_assign.py` | 作业页面 HTML 解析（未经真实页面验证）。 |
| `entrepreneurship.py` | 仅供 MGTHN0133 两门 Moodle 课使用的 Lecture/Exercise 分类、Session 前缀和论文别名规则。 |
| `material_reorganize.py` | 已同步资料的本地整理与恢复（经 `planner.py materials reorganize` 调用，默认只预览）。 |
| `local_lock.py` | 多进程共享目录互斥，Windows 命名 mutex，不创建锁文件。 |
| `course_map.py` | 解析 `<学习根目录>\课程对照表.md`，得到每门课的本地文件夹、Moodle/Artemis 编号和同步目标。 |

### 课程清单、计划与检查

| 模块 | 用途 |
|---|---|
| `course_board.py` | 课程清单（首页）：按课程列日期、讲次课件、习题、其他资料和知识点；标记写 `清单进度.json`。 |
| `date_audit.py` | 漏录检查：从最新检查的课程主页和老师/助教帖子里找没记下的考核日期。 |
| `planner.py` | 学习计划文件的读取、打勾写入、欠账/顺延计算、计划检查；命令 `debt`、`validate`、`carry`、`revise`、`materials`、`points`、`feedback` 等。 |
| `planner_runtime.py` | 柏林目标日期、阶段恢复、草稿校验和原子发布（prepare/stage/publish）。 |
| `planner_presentation.py` | 只读生成状态、任务资料继承、当天安排/补旧工作量汇总和 Moodle 日历合并，不发布或改写计划。 |
| `file_cache.py` | 本地 JSON 的解析缓存（文件没变就复用），给只读的计划和材料索引读取提速。 |
| `study_check.py` | 白天检查与每晚采集：同步并采集任务和公告快照，维护 `检查记录.json` 与提醒 outbox（`collect`、`ingest`、`view`、`ack`、`audit`、`dismiss`）。 |
| `study_settings.py` | 从 Markdown 规划设定读取预算、课程与特殊日期。 |
| `study_materials.py` | 下载与解读之间的持久材料队列、版本和页码摘要。 |
| `study_feedback.py` | 最近七天实际耗时与理解度的只读汇总和估时建议。 |
| `artemis_checks.py` | Artemis 练习页上用户自己的勾选（`Planner\Artemis练习.json`）。 |
| `practice.py` | Java/JUnit 检查、唯一日题登记、代码指纹和评估记录；`--init-runner` 生成 `运行测试.bat`。 |
| `focus.py` | 番茄钟与专注统计：`<学习根目录>\Planner\专注记录.json` 的计时状态、记录、设置及统计纯函数。 |
| `commute.py` | 跨地点通勤时间参考表：地点对的步行/骑车分钟数。纯查表、离线静态数据，不渲染地图、不调用地图服务、不含密钥；未收录的地点对退回保守估算并标记估算。 |
| `conflict_engine.py` | 冲突检测规则引擎：调课通知进来后用 9 条确定性规则找受影响的既有安排（柏林时区、半开区间、幂等冲突 id、证据链）。R2 按地点对比较步行/骑车（未配置通勤表时退回固定缓冲）。命令 `init`、`ingest`、`detect`、`ack`、`commute-init`、`commute-check`、`commute-show`、`commute-import`。网页 `GET /api/conflicts` 严格只读，`ingest`/`ack`/`commute` 写入需 `confirm: true`。 |

### 界面与启动

| 模块 | 用途 |
|---|---|
| `moodle_web.py` | 本机网页界面后端（只听 127.0.0.1 的 JSON 接口，令牌/Host/Origin 校验）；`--app` 模式下 `src/` 里的代码一改就自动重启。 |
| `app_window.py` | 桌面快捷方式启动：无终端，页面开在 Chrome 标签页里；单实例（`ui --app`、`install-shortcut [--resident] [--tailscale]`）。 |

## 说明文档

| 路径 | 用途 |
|---|---|
| `README.md` | 项目介绍、功能和截图、两种安装方式入口、安全说明、常见问题。 |
| `docs/INSTALL.md` | 手动安装的完整步骤（依赖、账号、TUMonline、课程对照表、连接 Claude Code / Codex、快捷方式、更新与卸载）。 |
| `docs/AI_INSTALL.md` | 让 Claude Code / Codex 代为安装配置：给使用者的开头，和给 AI 代理的逐步流程与规则。 |
| `docs/USAGE.md` | 详细用法：AI 提问、网页界面各页面、ChatGPT 只读、同步、学习计划、限制、隐私。 |
| `docs/DESIGN_SYSTEM.md` | 网页界面设计规范（Munich '72 Studio）：颜色、字体、组件、响应式、无障碍。 |
| `docs/screenshots/` | README 里的界面截图，用 `tests/preview_offline.py --today-plan` 的虚构数据在 1440×900 下截取。 |
| `docs/nightly-plan/` | 每晚学习计划（可选）：设置方法、给定时任务看的每晚说明、规划设定模板。 |
| `examples/课程对照表.md` | 课程对照表模板（虚构编号）。 |
| `examples/安排基线.模板.json`、`通勤时间.模板.json`、`通勤测量值.示例.json` | 冲突检测与通勤参考表的模板和输入示例（数值需各人按自己课表/实测填写）。 |
| `AGENTS.md` | 给 AI 编程代理的开发说明：已实测的接口事实、架构、安全约束、已知问题。 |
| `CLAUDE.md` | 让 Claude Code 读取 `AGENTS.md` 和本机的 `AGENTS.local.md`。 |

## 测试目录

Python 测试均用项目的 Python 加 `-I -B` 运行（测试从 `src/` 加载模块）；`.cjs` 用 `node tests/<文件>` 运行。全部不联网（`live_check.py` 除外）。

| 路径 | 覆盖内容 |
|---|---|
| `tests/test_offline.py` | Moodle 工具与客户端的离线回归/集成行为。 |
| `tests/test_assign.py` | 作业解析及对应 HTML 样例。 |
| `tests/test_sync.py` | 文件同步、状态记录、路径安全和失败场景。 |
| `tests/test_client_sync.py` | 文件认证恢复、有限重试、page/label 边界及接口漂移。 |
| `tests/test_entrepreneurship.py` | Entrepreneurship 分类命名、论文别名、版本分离、可恢复迁移及旧计划引用。 |
| `tests/test_render.py` | HTML 渲染、表格及标签顺序。 |
| `tests/test_artemis.py` | Artemis 解析、请求安全、频道/帖子分页与未读保护、下载和同步。 |
| `tests/test_tumonline.py` | TUMonline 只读端点白名单、解析、错误说明和令牌脱敏。 |
| `tests/test_web.py` | 网页接口的访问控制、参数校验、确认写入、串行执行和计划接口。 |
| `tests/test_course_map.py` | 课程对照表解析。 |
| `tests/test_course_board.py` | 课程清单的分组、日期、标记、知识点。 |
| `tests/test_date_audit.py` | 漏录检查的日期写法、只读和忽略。 |
| `tests/test_planner.py` | 学习计划文件的读取、打勾校验、欠账、顺延和写入。 |
| `tests/test_planner_runtime.py` | 分段欠账、补跑、DST、发布中断恢复、材料证据和预算。 |
| `tests/test_planner_presentation.py` | 只读生成状态、顺延任务继承资料、当天/补旧工作量口径、Moodle 日历合并。 |
| `tests/test_file_cache.py` | 解析缓存的复用、重写检测和只读共享。 |
| `tests/test_study_check.py` | 检查记录的来源隔离、失败保留、提醒阈值去重、冲突、损坏拒写和隐私。 |
| `tests/test_materials.py` | 下载后中断、部分页码、发布对账、历史版本和损坏索引。 |
| `tests/test_practice.py` | 真实编译一道小题并跑 JUnit（缺 javac/java 或 JUnit jar 时跳过）。 |
| `tests/test_practice_records.py` | 相同代码只调整一次难度，零分尝试与旧题缺基线。 |
| `tests/test_feedback.py` | 可选反馈、样本门槛和只读估时建议。 |
| `tests/test_focus.py` | 番茄钟计时、暂停、跨午夜拆分、统计口径、补录、导入导出及网页路由。 |
| `tests/test_commute.py` | 通勤参考表的校验、别名归一、对称地点对、实测/估算/同一地点、legacy 兼容形态和未测量清单。 |
| `tests/test_conflict_engine.py` | 9 条规则、半开区间、逐周展开、幂等、输入脱敏，R2 的步行/骑车判定与估算降级，以及 `report` 只读／`ingest` 合并／`ack` 只写回执／`init` 不覆盖／通勤表导入。 |
| `tests/test_web_conflicts.py` | 冲突接口的令牌校验、GET 严格只读、写操作需 confirm、回执不触碰计划文件，以及通勤参考表暴露与录入只写 `通勤时间.json`。 |
| `tests/test_plan_dates.cjs` | 网页日期函数在任何浏览器时区下都按柏林日期计算（含夏令时切换）。 |
| `tests/test_exercise_order.cjs` | Artemis 练习页按发布周分组和排序。 |
| `tests/test_plan_priority.cjs` | 「建议先做」只从当天课程任务中选，日期未定的事项不显示倒计时。 |
| `tests/mcp_smoke.py` | 经根目录入口启动 MCP 服务，检查工具注册。 |
| `tests/preview_offline.py` | 用系统临时目录里的虚构数据预览真实网页（`--today-plan`、`--stress`、`--interrupted`）。 |
| `tests/live_check.py` | 明确指定课程的真实验证（需联网和凭据），下载仅进入系统临时目录。 |
