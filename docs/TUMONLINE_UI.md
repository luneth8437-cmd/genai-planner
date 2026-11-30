# 在 Planner 读取 TUMonline

打开本机 Planner，点击左侧 **TUMonline**。三个标签分别读取个人日历（含考试和教学安排）、我的课程和正式成绩。通过 **刷新数据** 重新读取当前标签。日历显示柏林当地时间，并筛选过去 7 天至未来 120 天的可用事项。

首次连接时，在项目目录运行一次：

```powershell
.\.venv\Scripts\python.exe -I -B tum_moodle_auto.py setup-tumonline
```

若提示缺少 TUM ID，先运行项目的 `setup`。然后通过网页上的 **打开 TUMonline 门户** 按钮登录学校网站，在头像菜单的 **令牌管理（Token Management）** 中激活 **TUM Study Helper**，并启用需要的日历、我的课程或成绩权限。令牌由现有命令保存到系统凭据管理器。回到 Planner，点击 **刷新数据**。

可运行 `tum_moodle_auto.py test-tumonline` 检查令牌和各项权限。学校接口暂时出错时，页面会显示错误，可切换到其他标签。考试报名和退选截止日仍在学校门户查看。
