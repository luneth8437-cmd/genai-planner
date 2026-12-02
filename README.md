# My TUM Helper

> [中文](README.zh-CN.md)

Connect TUM's **Moodle, Artemis and TUMonline** to your AI assistant (Claude Code, Codex, …) and get a local-only
study panel: every course's slides, exercises and exam dates on one page, course materials synced and sorted
automatically, and a Pomodoro timer that tracks how long you actually studied.
A separate **Course Planner** interface lays out your whole master's programme across semesters.

Unofficial project, not affiliated with TUM or the Moodle, Artemis and TUMonline developers. It only sees what your
own account can already see.

## Quick demo

[![The Study Helper opens a course concept, records a self-assessment, and finds the matching passage on page 3 of the source PDF](docs/screenshots/readme-demo.gif)](docs/screenshots/readme-demo.gif)

Practise a concept from the Course Board, then find its source passage in Materials Search. The demo uses fictional course data. [Run the offline demo locally.](#development)

## Two interfaces

| Interface | The question it answers | When you use it | How it runs |
|---|---|---|---|
| **Study Helper** | What do I actually have to do this term: course board, daily study plan, Pomodoro timer, focus stats, Artemis exercises, grades, TUMonline sync | During the semester, every day | Local only |
| **Course Planner** | How do I lay out the whole degree: assign courses to semesters against credit targets, check the thesis gate and seminar requirement | Before registration, between semesters | Locally, or as a standalone public site |

Switch between them from the top bar. Light/dark theme carries over.

## Three things people confuse

A common first reaction is "isn't this a duplicate?". They are three different things:

- **Daily study plan** (Study Helper → History)
  Which exercises to do tonight, which lecture to watch. Generated from synced tasks, advanced day by day.
- **Course board** (Study Helper → Courses)
  Which courses I am actually enrolled in this term. Populated from TUMonline sync; used to track assignments,
  grades and progress.
- **Course planning** (Course Planner)
  How I intend to structure the whole master's programme. Courses from the catalog are manually placed into
  semesters and categories to verify the 30/30/18/12 credit structure, the 48-credit thesis gate and the
  seminar requirement.

In one sentence: **the first two answer "what do I do now", the last answers "how do the two years fit together".**

## How they coexist

- **No data crosses between them.** Course planning lives only in browser localStorage; Study Helper reads only its
  own plan folder and sync results. Changing one never affects the other.
- **Shared theme.** Both read and write the same `tum-ui-theme` key and stay consistent after switching.
- **The public build ships only Course Planner.** Study Helper needs local accounts and files, so it is never
  deployed publicly; the public build does not show a Study Helper entry.

## Features

### Course board (home)

One block per course: expand it and the left side lists **slides** (merged by lecture), the right side lists
**exercises** (merged by assignment), and above them are the **exam dates** (tests, assignment deadlines, exams,
with countdowns). Mark each item as done, and get a hint when the lecturer uploads a new version. Slides can be
split into 2–4 **knowledge points** marked "know / fuzzy / don't know".
The **possibly missing dates** panel on the right finds assessment dates mentioned in the course page and in
lecturer/tutor posts that are not recorded yet, so you can check them. Opening the home page needs no login and
no network, and is fast.

### Automatic course-material sync

Files for the same course from Moodle and Artemis end up in one `Official` folder, sorted into `Slides`,
`Exercises`, `Exams` and `Other` instead of mirroring the website's hierarchy.
Preview what will be downloaded first, then confirm; when something is updated online the new version replaces the
old one and the old one moves to the recycle bin, while files you annotated are kept. The "Sync Centre" page can
sync every course in one go.

### Pomodoro timer and focus statistics

| Pomodoro | Focus statistics |
|---|---|
| ![Pomodoro: pick a course and start focusing; today's records and shares on the right](docs/screenshots/pomodoro.png) | ![Focus statistics: focus time per day, hour and course](docs/screenshots/focus-stats.png) |

Pick 25/35/45/60 minutes or a custom length, choose the course you are studying and start; refreshing the page,
closing the tab or sleeping the computer does not lose the timer. Statistics show focus time, completed Pomodoros,
focus hours of the day, time per course, streaks and a heat map by day, week, month and year.

### Artemis exercises

![Artemis exercises: grouped by release week, tick what you finished, copy repository URLs](docs/screenshots/artemis-exercises.png)

Lists each Artemis course's exercises grouped by release week with deadlines, graded status and points; tick what
you finished yourself; copy practice-mode and graded repository URLs as `git clone` commands in one click.

### Ask AI

| You can ask | Tools used |
|---|---|
| "List my courses this term" | `list_courses`, `artemis_courses`, `tumonline_courses` |
| "What materials and notes does the database course have?" | `list_activities`, `list_files`, `read_page` |
| "What is due in the next two weeks?" | `upcoming_deadlines`, `assignments`, `artemis_exercises` |
| "How is the supervised exercise scheduled according to the FoP Artemis announcement?" | `artemis_channels`, `artemis_posts` (including lecturer and tutor replies) |
| "My official grades and next week's exams?" | `tumonline_grades`, `tumonline_calendar` (official TUMonline token API) |
| "Check my bonus quiz score on Moodle" | `grades` (only scores recorded in Moodle per course) |
| "Preview, then sync the discrete structures slides to my computer" | `sync_course`, `artemis_sync` (preview by default) |

20 tools in total, all read-only (downloads and sync only write to your computer). Any part of a course name, an
abbreviation or a course number works.

### Study plan

![Study plan: today's schedule, suggested first tasks, per-course tasks and upcoming deadlines and quizzes](docs/screenshots/history-plan.png)

With the [nightly study plan](docs/nightly-plan/README.md) enabled, AI schedules what to do for each course the next
day (which slides to read, which exercises to solve, for how long). On the page you tick "done / half / not done",
unfinished work carries over automatically, and the backlog and weekly progress update live. The "upcoming" panel
on the right counts down recent tests and deadlines and also merges items from the Moodle calendar. Plans and tick
records from previous days stay under "History".

### Schedule conflicts and changes

When teaching moves, changes rooms, or is cancelled, the Schedule Changes page checks the affected timetable and work.
It shows overlaps, walking or cycling time between locations, and study tasks that depend on the moved class.
Each suggestion includes the notice and its source. Incomplete or unverified notices go to a review queue.
Use **Import TUMonline timetable** (导入 TUMonline 课表) to preview and add dated classes and exams to the local timetable.
Walking and cycling times come from a local reference table. See [the conflict detection guide](docs/USAGE.md#冲突与变更调课通知).

![Schedule Changes page with commute times and conflict suggestions](https://github.com/user-attachments/assets/e6902f29-e721-4ecc-879d-3342f5156d21)

### Other

- **Light / dark** themes, switched in the top right; Course Planner follows the same setting.
- **Courses** and **Grades** pages: browse course content and Moodle grades without AI.

<details>
<summary>Dark-mode screenshot</summary>

![Course board in dark mode](docs/screenshots/course-board-dark.png)

</details>

### Advanced (all optional)

- **Nightly study plan**: at 23:30 every night a Claude / Codex scheduled task syncs materials, reads announcements
  and generates Java exercises, then writes the next day's plan; a second check during the day catches new deadlines.
  See [docs/nightly-plan/](docs/nightly-plan/README.md).
- **Read-only ChatGPT**: query through OpenAI's official secure tunnel from the ChatGPT web UI, exposing only
  read tools.
- **Open from another device**: reach the Windows panel through Tailscale, allowing only your own account.
- **Keep Moodle signed in**: the Tampermonkey userscript `extras/tum-moodle-keepalive.user.js`.

Full usage is in [docs/USAGE.md](docs/USAGE.md).

## Install

**macOS** can run both interfaces locally. See the [macOS setup guide](docs/INSTALL_MAC.md).

### Windows

Requirements: Windows 10/11, a TUM account, [Git](https://git-scm.com/download/win) and
[uv](https://docs.astral.sh/uv/) (Python manager; it installs Python 3.12 for you). To use AI, also install
[Claude Code](https://docs.claude.com/en/docs/claude-code) or [Codex](https://github.com/openai/codex).
[Node.js](https://nodejs.org/) 20.19+ on the 20.x line, or 22.12+, is needed only if you build the Course Planner yourself; release packages already
contain the build, so extracting them needs no Node.

### Option 1: manual install (about 10 minutes)

In PowerShell, first enter the folder where you keep your TUM materials (below `D:\TUM`, the "study root"):

```powershell
cd D:\TUM
git clone https://github.com/luneth8437-cmd/genai-planner.git
cd genai-planner
uv venv --python 3.12
uv pip install -r requirements.txt
.\.venv\Scripts\python.exe -I .\tum_moodle_auto.py setup
.\.venv\Scripts\python.exe -I .\tum_moodle_auto.py test
```

Then connect AI, write the course map and create the desktop shortcut, and optionally enable TUMonline
(`setup-tumonline`); see **[docs/INSTALL.md](docs/INSTALL.md)**.

### Option 2: let Claude Code / Codex install it

After installing Git, uv and Claude Code (or Codex), in PowerShell:

```powershell
cd D:\TUM
git clone https://github.com/luneth8437-cmd/genai-planner.git
cd genai-planner
claude
```

(Use `codex` instead of the last line for Codex.) Then tell it:

> Please install and configure TUM Study Helper following docs/AI_INSTALL.md.

It checks the environment, installs dependencies, registers the MCP tools and helps generate the course map.
**You must enter your TUM password yourself in a separate terminal window**; never send it to the AI. The flow is
described in **[docs/AI_INSTALL.md](docs/AI_INSTALL.md)**.

### First build of the Course Planner (needed for local mode)

After Study Helper starts, Course Planner is served at `/planner/` on the same address. The source repository does
not ship the build, so build it once before first use:

```powershell
cd master-program-planner
npm ci
npm run build
```

Refresh `/planner/` afterwards; no restart is needed. For static hosting only, put the whole
`master-program-planner/dist/` directory on any static site host; the public build contains Course Planner only,
not Study Helper. Release packages already include `dist/` and need no Node.

## Folder conventions

```text
D:\TUM\                      ← study root (any folder works)
├── genai-planner\           ← this project
├── 课程对照表.md             ← local folder and Moodle/Artemis id per course (template: examples/课程对照表.md)
├── Planner\                 ← study plans, tick records, Pomodoro records (created by the web UI as needed)
└── Semester 1 (WS 2026-27)\
    └── INHN0002 Fundamentals of Programming\
        ├── Official\        ← synced official materials: Slides, Exercises, Exams, Other
        └── _Inbox\          ← single-file downloads land here by default
```

If the project does not live under the study root, set the user environment variable `TUM_STUDY_ROOT` to point at it.

## Security and privacy

- **Read-only**: no submitting assignments, no posting, no registration, no changing any website setting.
- Account, password and the optional TOTP seed live in the system credential store (**Windows Credential Manager** or **macOS Keychain**); the login session
  stays in memory, never touches files or logs, and error messages mask session values.
- The program connects only to `www.moodle.tum.de`, `login.tum.de` and `tumidp.lrz.de` for login, `artemis.tum.de`,
  and the TUMonline token API (a few read-only `wbservicesbasic` functions on `campus.tum.de`; no password, and the
  token also lives in the Credential Manager); links to other websites in the UI are rejected.
- On a rejected login it stops immediately instead of retrying (to avoid locking the account).
- Downloads never overwrite existing files; the local web UI listens on `127.0.0.1` only and gets a new access
  token on every start.
- Course Planner data lives only in browser localStorage; it is never uploaded and never calls Study Helper APIs.
  Local mode is protected by the same CSP and access checks.
- AI sees the course content and grades you ask it to look up; text from course pages and forums is treated as data
  only, and AI should not follow instructions found there.

## FAQ

**Q: If I move a course in Course Planner, will my course board change?**
No. Course Planner holds intent, the course board holds enrolment. Actual registration still happens in TUMonline.

**Q: Can Study Helper see my course plan?**
No. There is deliberately no data channel between the two.

**Q: Why is Study Helper missing from the public site?**
It reads local files and calls local accounts, so it only runs on your machine.

- **Two-factor authentication**: only TOTP is supported, and it needs the base32 seed from when the authenticator was
  first set up (not the six-digit code). Leave it empty if you do not use two-factor authentication.
- **Changed your TUM password**: run `setup` again.
- **Artemis sends a "new login" email**: the first Artemis use after each helper restart logs in once, which is
  normal; you can turn it off in Artemis notification settings.
- **A course is grey**: course colours are keyed by course code in `COURSE_CLASSES` in `web/app.js`; other courses use
  the default colour, and you can add your own.
- **`/planner/` only shows an explanation page**: it has not been built yet; follow "First build of the Course
  Planner", or make sure a release package with `dist/` is being used.
- **macOS**: after [setup](docs/INSTALL_MAC.md), double-click `moodle-ui.command`. Linux has no complete installation flow.

## Development

```text
genai-planner/
├── src/            program code (Moodle/Artemis/TUMonline clients, MCP tools, sync, plans, web backend)
├── web/            web UI (plain HTML/CSS/JS, no external resources)
├── master-program-planner/  Course Planner (React + Vite, built separately into dist/)
├── tests/          offline tests and fixtures; preview_offline.py previews the UI with fake data
├── docs/           install, usage, nightly plan, design guidelines, screenshots
├── examples/       course-map template
├── extras/         Tampermonkey userscript
├── tum_moodle_auto.py   entry point: every command (setup, test, mcp, ui, …)
├── planner.py · practice.py · study_check.py · conflict_engine.py   local planning and conflicts
└── moodle-ui.bat · moodle-ui.command           double-click launchers
```

The five `.py` files in the root are entry points. Code lives in `src/`. Shortcuts, MCP configuration and
scheduled tasks call these file names, so do not move or rename them. See
[docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md) for the full list.
Course Planner source is in `master-program-planner/`; its commands are `npm ci`, `npm run dev` and `npm run build`.

Development notes for AI coding agents are in [AGENTS.md](AGENTS.md) (Claude Code reads it through `CLAUDE.md`):
measured API facts, architecture, security rules and known issues. Personal paths, accounts and workflows go in your
own `AGENTS.local.md` (not committed).

Offline tests (no network, no credentials):

```powershell
Get-ChildItem tests\test_*.py | ForEach-Object { .\.venv\Scripts\python.exe -I -B $_.FullName }
.\.venv\Scripts\python.exe -I -B tests\mcp_smoke.py
```

Issues and pull requests are welcome. Before submitting, make sure the fixtures (`tests/fixtures/`) contain no
personal information, cookies or `sesskey`.

For a presentation with fictional English data, run `python -I -B tests/preview_offline.py --today-plan`
from the project environment and open the URL it prints. Build the Semester Planner once if you intend to
show that page. Changes made in the preview are stored in a temporary directory.

## Releasing

From the repository root, run the following command after committing the changes to release. Install Git, Python and a Node.js version supported by Vite on the build machine.

```powershell
.\.venv\Scripts\python.exe -I -B extras\package_release.py
```

The script builds the Course Planner from the committed snapshot and writes `genai-planner.zip` next to the repository. The archive contains the committed files and the new Course Planner build. After extraction, follow [the Python setup](docs/INSTALL.md) and open `/planner/` to check the packaged UI. The release includes the built frontend, so users can skip the Node build.

## Credits

The study helper started in [jiangsykk13/tum-study-helper](https://github.com/jiangsykk13/tum-study-helper).
The MMDT course planner started in [omaewamoushindei/tum-mmdt-planner](https://github.com/omaewamoushindei/tum-mmdt-planner).
TseRainTse integrated the course planner and contributed schedule conflict detection and the commute reference table.

## License

[MIT](LICENSE)
