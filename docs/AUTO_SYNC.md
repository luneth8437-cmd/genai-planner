# 自动检查 Moodle、Gmail 和 Outlook

**Moodle**：设置好项目原有的登录和课程对照表后，可运行：

```powershell
.\.venv\Scripts\python.exe -I -B study_check.py watch
```

它启动后先检查一轮，之后默认每轮结束等待 5 分钟。可用 `--interval 180` 改成 3 分钟，或用 `--once` 只运行一轮。快速检查读取已配置课程的作业页面和未来 21 天的 Moodle 日历。课程论坛与资料下载仍由原来的完整检查处理。保持电脑联网并让进程运行。想在 Windows 登录后自动启动，可在任务计划程序中用同一 Windows 用户运行此命令，并把工作目录设为仓库。

**Gmail**：先在 Gmail 创建 `TUM-Planner` 标签，再建一条过滤规则，让学校课程邮件自动进入标签。使用其他邮箱时，可按该邮箱的权限规则将课程邮件转发到已配置的 Gmail。首次使用需要在 Google Cloud 启用 Gmail API，创建 Desktop app 类型的 OAuth 客户端并下载配置 JSON。该配置应放在仓库外。运行下列命令并在 Google 打开的授权页同意只读权限：

```powershell
.\.venv\Scripts\python.exe -I -B study_check.py gmail-setup --client "C:\path\to\google-client.json"
.\.venv\Scripts\python.exe -I -B study_check.py watch --gmail
```

OAuth 凭据保存在系统凭据管理器。邮件查询只针对选定标签，首次读取最近 14 天，后续跳过已经处理的消息。需要别的标签时，在 `gmail-setup` 加 `--label 标签名`。程序只保留提取后的任务字段、日期原文和邮件链接。

### Outlook / Microsoft 365

在 Outlook 网页端创建顶层邮件文件夹 `TUM-Planner`，用 Outlook 收件规则把课程邮件放进该文件夹。也可以用 `--folder` 指定另一个现有的顶层文件夹。

在 Microsoft Entra 注册应用，复制 **Application (client) ID**，启用 **Allow public client flows**，添加 Microsoft Graph 的 **委派权限 Mail.Read**。应用支持的账户类型须涵盖所用邮箱。学校单租户应用可在授权时传入学校的租户 ID。个人账号可用 `--tenant consumers`。学校管理员禁用设备代码或第三方授权时，需要学校批准。

```powershell
.\.venv\Scripts\python.exe -I -B study_check.py outlook-setup --client-id "<应用客户端 ID>" --folder TUM-Planner
.\.venv\Scripts\python.exe -I -B study_check.py watch --outlook
```

根据终端提示在 Microsoft 授权页面登录。授权后，程序通过 Microsoft Graph 读取所选文件夹最近 14 天的邮件。可以同时使用 `watch --gmail --outlook`，两种邮箱一起归一化，并在「日期核对」显示各自来源和原邮件链接。

当前邮件规则支持标题里含有对照表中的课程代码或课程名，以及 **Assignment 7**、**Quiz 2** 这类带编号的事项。邮件还需要有明确的日期句，例如 `Deadline: 2030-12-02 23:59`。需要核对的日期会出现在 **日期核对**，可确认或修改。只有唯一可能对应的 Moodle 项时才并列展示日期。源间日期冲突保留双方日期，交给用户核对。仅在附件、复杂正文或 Moodle 公告里写出的变更仍需打开原文检查。
