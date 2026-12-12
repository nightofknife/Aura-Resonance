# WPF 核心交互回归

在 Windows 仓库根目录运行。检查会创建 WPF 窗口并通过真实的 `DesktopSession` 标准输入输出连接专用测试进程。测试进程记录请求并发送预设回执，不会执行游戏任务。请求记录保存在 `.pytest_tmp/desktop-parity`。

```powershell
$scope = (New-Item -ItemType Directory -Force .pytest_tmp/desktop-parity/os).FullName
$env:TEMP = $scope
$env:TMP = $scope
$env:TMPDIR = $scope
dotnet run --project tests/smoke/DesktopParityChecks/DesktopParityChecks.csproj
```

| 入口 | 验证行为 |
| --- | --- |
| 设置 | 加载指定 EXE，拦截超范围数值，保存失败时保留修改并支持重试，放弃编辑恢复上次已保存值 |
| 工作流程 | 按已启用步骤及其顺序提交，保留奖励组件和货运城市，奖励交接至货运后仍能取消，收到终态后可再次运行 |
| 单独货运试算 | 提交试算模式与始发城市，忽略其他任务 ID 的终态，取消后等待本次终态 |
| 小工具 | 工作流占用时禁止启动，工具占用时禁止启动工作流，结束试算后能从界面启动深潜循环 |
| 书林迷津 | 默认只读，巡游局数和策略分别保存，跨局进度与跟随决策重置，结算后防止误启动 |
| 监狱经营编辑器 | 逐一从 WPF 选择器添加全部 16 种环节，核对执行顺序、抓捕置顶和生产参数 |

货运任务树的实际业务回放、重复访问和响应式布局由相邻的 `FreightProgressTreeChecks` 覆盖。Python 单元测试验证配置归一化、执行器取消与工作线程退出、原生停止确认以及无 Qt 宿主协议。本项目验证从界面操作到协议边界的行为，不包含真机游戏、系统级全局热键或升级安装。
