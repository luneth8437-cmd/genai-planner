# My TUM Helper

> [English](README.md)

把 TUM 的 **Moodle、Artemis 和 TUMonline** 接到你的 AI 助手（Claude Code、Codex 等）上，再配一个只在本机运行的学习面板：
每门课的课件、习题和考核日期一页看清，课件自动下载并分好类，番茄钟记下你学了多久。
另有一个独立的**选课规划**界面，用来把整个硕士阶段的课程排进学期。

非官方项目，与 TUM、Moodle、Artemis、TUMonline 的开发者均无关。只能看到你的账号本来就能看到的内容。

![课程清单：每门课的考核日期、课件和习题，右侧是可能漏录的日期](docs/screenshots/course-board.png)

## 两个界面

| 界面 | 解决的问题 | 什么时候用 | 运行方式 |
|---|---|---|---|
| **学习助手** | 这学期实际要做什么：课程清单、每日学习计划、番茄钟、专注统计、Artemis 练习、成绩、TUMonline 同步 | 学期进行中，天天用 | 仅本地运行 |
| **选课规划** | 整个学位怎么排：按学分目标把课程分配到学期，检查 thesis 门槛与研讨课要求 | 选课前、学期交界 | 本地运行，或独立访问公网版 |

顶部导航可在两个界面之间切换，明暗主题保持一致。

## 三个容易混淆的概念

很多人第一次打开会问「这不是重复了吗」。其实它们是三件不同的事：

- **每日学习计划**（学习助手 → 历史计划）
  今晚做哪几道题、看哪节课的录像。由同步来的任务生成，按天推进。
- **课程清单**（学习助手 → 课程清单）
  这学期我实际选了哪些课。数据来自 TUMonline 同步，用于跟踪作业、成绩和进度。
- **选课规划**（选课规划界面）
  我整个硕士阶段打算怎么排课。手动把目录里的课程拖到学期和分类里，
  用来核对 30/30/18/12 学分结构、48 学分的 thesis 门槛、以及研讨课要求。

一句话：**前两个回答「现在做什么」，最后一个回答「两年怎么排」。**

## 它们如何共存

- **数据互不读取。** 选课规划只存在浏览器 localStorage；
  学习助手只读自己的计划文件夹和同步结果。改动一边不会影响另一边。
- **主题共享。** 两个界面读写同一个 `tum-ui-theme`，切换后保持一致。
- **公网版只有选课规划。** 学习助手依赖本机账号与文件，不会也不应该部署到公网；
  公网版页面不会显示学习助手入口。

## 功能一览

### 课程清单（首页）

每门课一块，展开后左边是**课件**（按讲次合并），右边是**习题**（按次数合并），上面是**考核日期**（测验、作业截止、考试，带倒计时）。
每项可以标「做完」，老师传了新版本会提示；课件还能分成 2–4 个**知识点**，标「会 / 模糊 / 不会」。
右侧「**可能漏录的日期**」会从课程主页和老师/助教的帖子里找出提到了、但还没记下的考核日期，提醒你核对。
打开首页不登录、不联网，很快。

### 课件自动整理

同一门课 Moodle 和 Artemis 的文件合在一个 `Official` 文件夹，按 `Slides`、`Exercises`、`Exams`、`Other` 分类，不照搬网站上的层级。
先预览会下载什么，确认后才下载；线上更新时换成新版、旧版移到回收站，你批注过的文件保留。网页「同步中心」可以一键同步所有课。

### 番茄钟和专注统计

| 番茄钟 | 专注统计 |
|---|---|
| ![番茄钟：选课程后开始专注，右侧是今天的记录和占比](docs/screenshots/pomodoro.png) | ![专注统计：每天、每小时、每门课的专注时间](docs/screenshots/focus-stats.png) |

25/35/45/60 分钟或自定义时长，选好在学哪门课就开始；刷新页面、关标签页、电脑睡眠都不会丢计时。
统计按日、周、月、年看专注时间、完成的番茄、一天中的专注时段、各课程用时、连续天数和热力图。

### Artemis 练习

![Artemis 练习：按发布周分组，自己勾选做完没有，一键复制仓库地址](docs/screenshots/artemis-exercises.png)

按发布周分组列出每门 Artemis 课的练习，显示截止时间、是否计分和得分；自己勾选做完没有；练习模式和正式仓库的地址一键复制成 `git clone`。

### 问 AI

| 你可以问 | 用到的工具 |
|---|---|
| “列出我这学期的课” | `list_courses`、`artemis_courses`、`tumonline_courses` |
| “看看数据库这门课有哪些资料和说明” | `list_activities`、`list_files`、`read_page` |
| “未来两周有什么要交的？” | `upcoming_deadlines`、`assignments`、`artemis_exercises` |
| “FoP 的 Artemis 公告里说监督练习怎么安排？” | `artemis_channels`、`artemis_posts`（含老师和助教的回复） |
| “我的正式成绩和下周的考试安排？” | `tumonline_grades`、`tumonline_calendar`（TUMonline 官方令牌接口） |
| “查一下 Moodle 上的加分测验得分” | `grades`（只有各课在 Moodle 里记的分数） |
| “先预览，再把离散结构的课件同步到电脑上” | `sync_course`、`artemis_sync`（默认只预览） |

一共 20 个工具，全部只读（下载和同步只写你的电脑）。课程名称写一部分、简称或编号都行。

### 学习计划

![学习计划：当天安排、建议先做、各门课的任务和即将到来的截止与测验](docs/screenshots/history-plan.png)

开启[每晚学习计划](docs/nightly-plan/README.md)后，AI 每晚排好第二天每门课要做的事（看哪几页课件、做哪几道题、多长时间），
你在页面上勾「完成 / 一半 / 没做」，没做完的自动顺延，欠账和本周进度实时更新。右侧「即将到来」按天数倒数近期的测验和截止，
也合并了 Moodle 日历里的事项。以前每天的计划和打勾记录都保留在「历史计划」里。

### 自适应练习与资料检索

从课程清单的知识点开始离线练习。核对答案并自评后，学习助手会保存这次记录并更新学习画像。
「资料检索」提供本机原文和页码。配置本机模型后可以按语义搜索。
[练习与画像](docs/ADAPTIVE_PRACTICE.md) · [本地资料检索](docs/LOCAL_RETRIEVAL.md)

### 冲突与变更

课程调课、换教室或取消时，「冲突与变更」页会检查时间重叠、步行和骑车通勤时间，以及受影响的预习任务。
每条建议附带通知来源和原文。信息不全的通知进入待人工确认队列。通勤时间来自本机参考表。[使用说明](docs/USAGE.md#冲突与变更调课通知)
点「导入 TUMonline 课表…」可预览并将实际课程与考试加入本地课表，供冲突检测使用。

![冲突与变更页显示通勤时间和冲突建议](https://github.com/user-attachments/assets/e6902f29-e721-4ecc-879d-3342f5156d21)

### 其他

- **浅色 / 深色**两套主题，右上角切换；选课规划跟随同一设置。
- **课程**、**成绩**页：不用 AI 也能浏览课程内容、看 Moodle 成绩。

<details>
<summary>深色模式截图</summary>

![课程清单的深色模式](docs/screenshots/course-board-dark.png)

</details>

### 进阶（都可选）

- **每晚学习计划**：每晚 23:30 由 Claude / Codex 定时任务同步课件、读公告、出 Java 练习题，生成第二天的计划；白天还可以再检查一次截止日期。
  见 [docs/nightly-plan/](docs/nightly-plan/README.md)。
- **ChatGPT 只读**：通过 OpenAI 官方安全隧道在 ChatGPT 网页版里查询，只开放查看类工具。
- **从另一台设备远程打开**：经 Tailscale 访问 Windows 上的面板，只放行你自己的账号。
- **Moodle 保持登录**：油猴脚本 `extras/tum-moodle-keepalive.user.js`。

完整用法见 [docs/USAGE.md](docs/USAGE.md)。

## 安装

**macOS** 可在本机运行两个界面，见 [Mac 安装与启动](docs/INSTALL_MAC.md)。

### Windows

需要：Windows 10/11、TUM 账号、[Git](https://git-scm.com/download/win)、[uv](https://docs.astral.sh/uv/)（Python 管理工具，会自动装好
Python 3.12）。想用 AI 的话，再装 [Claude Code](https://docs.claude.com/en/docs/claude-code) 或 [Codex](https://github.com/openai/codex) 之一。
只有自己构建选课规划界面时才需要 [Node.js](https://nodejs.org/) 20+；发行包已包含构建产物，解压即用，不需要 Node。

### 方式一：手动安装（约 10 分钟）

在 PowerShell 里，先进入你放 TUM 资料的文件夹（下面以 `D:\TUM` 为例，它就是“学习根目录”）：

```powershell
cd D:\TUM
git clone https://github.com/luneth8437-cmd/genai-planner.git
cd genai-planner
uv venv --python 3.12
uv pip install -r requirements.txt
.\.venv\Scripts\python.exe -I .\tum_moodle_auto.py setup
.\.venv\Scripts\python.exe -I .\tum_moodle_auto.py test
```

然后连接 AI、写课程对照表、创建桌面快捷方式，需要的话再开通 TUMonline（`setup-tumonline`），详见 **[docs/INSTALL.md](docs/INSTALL.md)**。

### 方式二：让 Claude Code / Codex 帮你装

装好 Git、uv 和 Claude Code（或 Codex）后，在 PowerShell 里：

```powershell
cd D:\TUM
git clone https://github.com/luneth8437-cmd/genai-planner.git
cd genai-planner
claude
```

（用 Codex 就把最后一行换成 `codex`。）然后对它说：

> 请按 docs/AI_INSTALL.md 帮我安装和配置 TUM 学习小助理。

它会检查环境、装依赖、注册 MCP 工具、帮你生成课程对照表。**只有输入 TUM 密码这一步要你自己在单独的终端窗口里完成**，
不要把密码发给 AI。流程见 **[docs/AI_INSTALL.md](docs/AI_INSTALL.md)**。

### 首次构建选课规划（本地模式需要）

学习助手启动后，选课规划挂在同一个地址的 `/planner/`。源码仓库不带构建产物，第一次使用前构建一次：

```powershell
cd master-program-planner
npm ci
npm run build
```

构建完成后刷新 `/planner/` 即可，无需重启。也可以只做静态部署：把 `master-program-planner/dist/` 整个目录放到任意静态网站托管，
公网版只有选课规划，不包含学习助手。发行包已经包含 `dist/`，不需要安装 Node。

## 文件夹约定

```text
D:\TUM\                      ← 学习根目录（可以是任何文件夹）
├── genai-planner\           ← 本项目
├── 课程对照表.md             ← 每门课的本地文件夹和 Moodle/Artemis 编号（模板：examples/课程对照表.md）
├── Planner\                 ← 学习计划、打勾记录、番茄钟记录（网页界面自动创建需要的文件）
└── Semester 1 (WS 2026-27)\
    └── INHN0002 Fundamentals of Programming\
        ├── Official\        ← 同步下来的官方资料：Slides、Exercises、Exams、Other
        └── _Inbox\          ← 单个文件下载默认放这里
```

项目不放在学习根目录里时，设置用户环境变量 `TUM_STUDY_ROOT` 指向它。

## 安全与隐私

- **只读**：不交作业、不发帖、不报名、不改任何网站设置。
- 账号、密码和（可选的）TOTP 种子只存在系统凭据库（**Windows 凭据管理器**或 **macOS 钥匙串**）；登录会话只在内存里，不写文件、不进日志，错误信息会遮住会话值。
- 程序只连接 `www.moodle.tum.de`、登录用的 `login.tum.de` 和 `tumidp.lrz.de`、`artemis.tum.de`，以及 TUMonline 令牌接口
  （`campus.tum.de` 上几个只读的 `wbservicesbasic` 函数，不用密码，令牌也存在凭据管理器）；网页里其他网站的链接会被拒绝。
- 登录被拒绝时立即停止，不会反复尝试（避免账号被锁）。
- 下载永不覆盖已有文件；本机网页界面只监听 `127.0.0.1`，每次启动换新的访问令牌。
- 选课规划的数据只存在浏览器 localStorage，不上传、不调用学习助手接口；本地模式受同样的 CSP 和访问校验保护。
- AI 会看到你让它查的课程内容和成绩；课程页面和论坛里的文字只当资料，AI 不应执行其中的指令。

## 常见问题

**Q：我在选课规划里换了一门课，课程清单会跟着变吗？**
不会。选课规划是「打算选」，课程清单是「已经选」。真正选课仍然在 TUMonline 完成。

**Q：学习助手能看到我的选课方案吗？**
看不到。两者没有数据通道，这是有意的设计。

**Q：公网版为什么没有学习助手？**
学习助手需要读取本机文件、调用本机账号，只在本地运行。

- **两步验证**：目前只支持 TOTP，需要验证器最初设置时的 base32 密钥（不是六位验证码）。没开两步验证的账号留空即可。
- **改了 TUM 密码**：重新运行一次 `setup`。
- **Artemis 发来“新登录”邮件**：每次小助理重启后第一次用 Artemis 都会登录一次，属正常；可在 Artemis 通知设置里关掉。
- **课程颜色是灰色**：网页里的课程颜色按课程代号写在 `web/app.js` 的 `COURSE_CLASSES`，别的课显示默认颜色，可以自己加。
- **访问 `/planner/` 只看到说明页**：还没构建，按「首次构建选课规划」执行一次；发行包用户请确认用的是带 `dist/` 的发行包。
- **macOS**：完成 [Mac 安装](docs/INSTALL_MAC.md)后，双击 `moodle-ui.command` 启动。Linux 暂无完整安装流程。

## 开发

```text
genai-planner/
├── src/            程序代码（Moodle/Artemis/TUMonline 客户端、MCP 工具、同步、计划、网页后端）
├── web/            网页界面（原生 HTML/CSS/JS，无外部资源）
├── master-program-planner/  选课规划（React + Vite，单独构建到 dist/）
├── tests/          离线测试和虚构样例；preview_offline.py 用虚构数据预览网页
├── docs/           安装、用法、每晚计划、设计规范、截图
├── examples/       课程对照表模板
├── extras/         油猴脚本
├── tum_moodle_auto.py   入口：所有命令（setup、test、mcp、ui……）
├── planner.py · practice.py · study_check.py · conflict_engine.py   本地计划与冲突检测入口
└── moodle-ui.bat · moodle-ui.command           双击启动
```

根目录的五个 `.py` 是入口，代码都在 `src/`。快捷方式、MCP 配置和定时任务都按这几个文件名调用。完整清单见
[docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md)。
选课规划的源码在 `master-program-planner/`，构建与开发命令：`npm ci`、`npm run dev`、`npm run build`。

给 AI 编程代理的开发说明在 [AGENTS.md](AGENTS.md)（Claude Code 通过 `CLAUDE.md` 读取它）：已实测的接口事实、架构、安全规则、
已知问题。个人的路径、账号、流程写在自己的 `AGENTS.local.md`（不进仓库）。

离线测试（不联网、不读凭据）：

```powershell
Get-ChildItem tests\test_*.py | ForEach-Object { .\.venv\Scripts\python.exe -I -B $_.FullName }
.\.venv\Scripts\python.exe -I -B tests\mcp_smoke.py
```

欢迎提 Issue 和 Pull Request。提交前请确认测试样例（`tests/fixtures/`）里没有个人信息、cookie 或 `sesskey`。

## 发布

发行包是「源码 + 已构建的选课规划」，用户解压后无需 Node：

```powershell
cd master-program-planner
npm ci
npm run build      # 产物写入 master-program-planner\dist
cd ..
$skip = @('.git', 'master-program-planner\node_modules')
$items = Get-ChildItem -Force | Where-Object { $_.Name -notin $skip }
Compress-Archive -Path $items.FullName -DestinationPath ..\genai-planner.zip -Force
```

确认压缩包里有 `master-program-planner\dist\index.html` 和 `dist\assets\`，且不含 `master-program-planner\node_modules`。
解压到干净目录后直接运行 `tum_moodle_auto.py ui`，访问 `/planner/` 应正常显示，全程不需要 Node。

## 项目来源

学习助手来自 [jiangsykk13/tum-study-helper](https://github.com/jiangsykk13/tum-study-helper)。
MMDT 选课规划来自 [omaewamoushindei/tum-mmdt-planner](https://github.com/omaewamoushindei/tum-mmdt-planner)。
TseRainTse 接入了选课规划，并贡献了课程冲突检测和通勤时间参考表。

## 许可证

[MIT](LICENSE)
