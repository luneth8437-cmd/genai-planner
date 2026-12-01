# macOS 安装与启动

学习助手和 MMDT 选课规划都可以在 Mac 浏览器里打开。学习助手服务在这台 Mac 上运行，凭据存入 macOS 钥匙串，学习记录和课件保存在本机。

## 1. 下载并安装

打开「终端」。先安装 Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。下面用 `~/TUM` 放课程资料。这个目录可以换成你自己的资料目录。

```bash
mkdir -p "$HOME/TUM"
cd "$HOME/TUM"
git clone https://github.com/luneth8437-cmd/genai-planner.git
cd genai-planner

uv venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -I -B tests/mcp_smoke.py
```

最后一行只检查 MCP 是否能启动。完整服务应显示 `OK: 20 tools`，只读服务应显示 `OK: 15 tools`。

## 2. 配置账号与课程

在终端完成首次账号配置和登录检查。

```bash
.venv/bin/python -I -B tum_moodle_auto.py setup
.venv/bin/python -I -B tum_moodle_auto.py test
.venv/bin/python -I -B tum_moodle_auto.py test-artemis
```

`setup` 保存 TUM ID、密码和可选的 TOTP 种子。若系统提示 Python 访问钥匙串，确认是刚才启动的程序。后两条各登录一次，显示账号可见的课程数。

同步中心读取资料目录中的「课程对照表」。第一次配置时可以复制模板，然后填上自己的课程名称和平台编号。

```bash
cp -n examples/课程对照表.md ../课程对照表.md
open -e ../课程对照表.md
```

如需课表、考试时间和正式成绩，运行 `.venv/bin/python -I -B tum_moodle_auto.py setup-tumonline`，然后按提示在 TUMonline 激活令牌并勾选所需权限。

## 3. 启动界面

在访达中双击仓库里的 **moodle-ui.command**，或在终端运行以下命令。

```bash
./moodle-ui.command
```

页面会在默认浏览器打开。关闭启动用的终端窗口，或在窗口中按 Control+C，即可停止服务。
选课计划由浏览器按网址保存。默认地址是 `http://127.0.0.1:47823/planner/`。如果重复启动后换了端口，回到原本的浏览器和网址就能看到此前保存的选课计划。

首次使用 **选课规划** 前，用 [Node.js](https://nodejs.org/) 22.12 或更新的受支持版本构建一次。

```bash
cd master-program-planner
npm ci
npm run build
cd ..
```

构建后在学习助手顶部点击「选课规划」。课程文件更新时，旧版会移到 macOS 废纸篓。打开文件夹会在本机访达中显示。

如果使用 Java 练习，可以运行 `.venv/bin/python -I -B practice.py "<练习文件夹>" --init-runner`，为该题生成可双击运行的 `运行测试.command`。Java 测试需要 JDK 17 或以上及对应的 JUnit 文件。

## 可选配置

PDF 索引和本地语义模型见 [本地资料检索](LOCAL_RETRIEVAL.md)。如果从终端设置了 `TUM_RETRIEVAL_MODEL` 或 `TUM_STUDY_ROOT`，就在同一个终端运行 `./moodle-ui.command`。

使用 Codex 或 Claude Code 时，可以在项目目录运行相应的命令。

```bash
codex mcp add moodle -- "$PWD/.venv/bin/python" -I -B "$PWD/tum_moodle_auto.py" mcp
claude mcp add moodle -s project -- "$PWD/.venv/bin/python" -I -B "$PWD/tum_moodle_auto.py" mcp
```
