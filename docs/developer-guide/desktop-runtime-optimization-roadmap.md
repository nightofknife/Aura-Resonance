# Aura 桌面端与运行时优化方案

2026-12-12 已按第 0 至 4 批推进桌面启动、计划加载、运行时查询、识别和结构拆分。当前实现、CPU 包离线对照、首次打开页面的开销，以及尚未覆盖的环境见[优化实测与回归范围](./desktop-runtime-optimization-results.md)。

下文保留实施前的分析与验收目标。源码基线为 `main` 的 `b27fb777`，行号和文件数量指向当时的内容。启动计时采用本地 `v1.12.2-E.26` CPU 包的 83 个任务作同口径对比，另测当前工作区构建的 84 个任务。源码计数、发行目录计数及实测毫秒数要分开看。

## 1. 从桌面到任务

```mermaid
flowchart TD
    L["根目录启动器"] --> W["WPF 窗口、编辑器和运行状态"]
    W <-->|"标准输入输出，逐行 JSON"| H["Python DesktopHost"]
    H --> D["桌面配置、工作流编排和结果判定"]
    H <-->|"RunnerBridge 和进程管道"| R["Worker 内的 EmbeddedGameRunner"]
    R --> S["Scheduler 和 PlanRegistry"]
    S --> T["Orchestrator 读取任务 YAML"]
    T --> E["NodeExecutor 和 ActionInjector"]
    E --> P["resonance_pc 业务动作与服务"]
    P --> B["aura_base 观察、交互、识别和窗口适配"]
    P --> X["PC 计划提供的桥接适配"]
    D --> C["resonance_shared 共用业务规则"]
    P --> C
    S --> O["运行事件、执行活动和 SQLite 历史"]
    R --> O
```

| 位置 | 当前职责与优化边界 |
| --- | --- |
| [desktop/Aura.Wpf](../../desktop/Aura.Wpf) | 主界面、工作流编辑、工具页、进度呈现、热键及更新交接。桌面页面会参与运行状态计算。 |
| [resonance_desktop_host](../../packages/resonance_desktop_host) | 处理请求、串联工作流步骤、关联任务 ID、控制取消和退出。Host 到 Worker 共用一条请求管道。 |
| [resonance_desktop](../../packages/resonance_desktop) 和 [resonance_shared](../../packages/resonance_shared) | 前者负责便携设置、展示和工作流规则，后者承载编辑与执行都要遵守的规则，如作战周计划、货运参数、书林策略。 |
| [aura_game](../../packages/aura_game) 和 [aura_core](../../packages/aura_core) | Runner 封装进程边界，Core 管理包发现、注入、调度、执行、追踪和历史。CLI 也使用 Runner，通用详情接口要保持兼容。 |
| [aura_base](../../plans/aura_base) 和 [resonance_pc](../../plans/resonance_pc) | 公共 Windows 能力与游戏逻辑分开。PC 清单可替换 `app`、`controller` 和 `target_runtime`，优化时须区分系统与桥接路径。 |
| [打包脚本](../../scripts/build_release.ps1#L780-L795) 和 [更新器](../../updater/aura_updater.py#L73-L85) | 发布包包含 WPF、冻结的 Python Host、外置计划和模型。更新器管理 `runtime`、`plans`、`models` 和根配置，跨版本缓存必须失效。 |

当前 Git 跟踪的 WPF 源码有 90 份 C# / XAML 文件，约 2.77 万行。PC 计划的 `src` Python 与 `tasks` YAML 合计约 10 万行。[PC 清单](../../plans/resonance_pc/manifest.yaml#L4091) 登记了 165 个动作和 9 个服务。56 份任务 YAML 对应 87 个任务导出，其中有 54 个内部任务、3 个开发者任务。[发布组装](../../scripts/release/assemble_release_plans.py#L113-L151) 会移除开发者任务及对应导出。清单总数与用户入口数应分开统计。

## 2. 启动时具体在等什么

| 阶段 | 当前路径 | 对用户的影响 |
| --- | --- | --- |
| 窗口显示前 | [启动器](../../packaging/launcher/Launcher.cs#L31-L51) 拉起 WPF。[App](../../desktop/Aura.Wpf/App.xaml.cs#L32-L79) 先构造 [MainWindow](../../desktop/Aura.Wpf/MainWindow.xaml.cs#L75-L106)，再调用 `Show()`。六个页面对象和[工作流的六个步骤编辑器](../../desktop/Aura.Wpf/Views/WorkflowView.xaml.cs#L78-L99) 都已创建。 | 这部分直接影响窗口出现。独立工具的 12 个编辑器在[首次打开工具页](../../desktop/Aura.Wpf/Views/ToolsView.xaml.cs#L229-L268)才集中构建，需单独计时。 |
| 首次获取状态 | [DesktopSession](../../desktop/Aura.Wpf/DesktopSession.cs#L107-L159) 复用同一个启动任务。首次 `get_state` 经 [Host](../../packages/resonance_desktop_host/host.py#L176-L201) 调用 `list_tasks`，启动 Worker，构造 [Scheduler](../../packages/aura_core/scheduler/core.py#L179-L190) 并加载计划和任务索引。 | `CallAsync` 先等启动任务完成，因此读取工作流配置、快捷键也依赖首次任务目录。后续成功命中 Host 目录缓存，重复 `get_state` 仍会复制并分发数据。 |
| 加载配置与刷新目标 | [WindowLoaded](../../desktop/Aura.Wpf/MainWindow.xaml.cs#L131-L174) 在握手后发起目标、历史及设置请求。[工作流初始化](../../desktop/Aura.Wpf/Views/WorkflowView.xaml.cs#L145-L161) 还要取工作流、游戏、状态、货运和战斗参数。 | 请求在 WPF 可以异步发出，但 [Host 命令处理](../../packages/resonance_desktop_host/host.py#L111-L132) 会同步等 [Runner 响应](../../packages/aura_game/runner.py#L699-L718)。排在慢请求之后的配置仍要等。 |
| 执行端就绪与窗口识别 | 首次 [target_status](../../packages/aura_game/runner.py#L293-L313) 要启动调度循环。[调度器](../../packages/aura_core/scheduler/runtime_lifecycle.py#L44-L65) 等待[必需服务预热](../../packages/aura_core/scheduler/lifecycle.py#L236-L303)，包含 [OCR 会话初始化与预热](../../plans/aura_base/src/services/ocr_service.py#L186-L223)，随后才查询目标窗口。 | 任务目录可读、执行端可运行、已找到游戏窗口是三个状态。游戏未开启时，也应允许编辑设置和准备启动游戏的工作流。 |

### 发布配置会触发额外扫描

[发布配置](../../packaging/templates/config.yaml#L1-L25) 默认开启 `auto_sync_manifest_on_startup`，构建脚本[仅替换 OCR 执行提供程序](../../scripts/build_release.ps1#L250-L278)。源码工作区未放根配置时，[包管理器](../../packages/aura_core/packaging/core/package_manager.py#L28-L45) 的该项默认关闭。只分析源码启动会漏掉以下成本。

1. [PackageManager](../../packages/aura_core/packaging/core/package_manager.py#L73-L128) 在发现包之前重新生成清单。[ExportScanner](../../packages/aura_core/packaging/manifest/scanner.py#L54-L162) 先校验全部源码，再分别提取服务和动作。按两个发行计划当前受版本管理的文件计，排除 `__init__.py` 后，全部源码为 57 + 280 = 337 份，服务与动作为 39 + 276 = 315 份。正常完整生成会执行 **337 + 315 = 652 次** `ast.parse`。
2. [ManifestGenerator](../../packages/aura_core/packaging/manifest/generator.py#L98-L176) 读取任务 YAML，序列化清单并比较内容。内容一致会跳过写盘，但仍完成扫描和序列化。随后包发现重新读取清单，注册时[导入动作和服务模块](../../packages/aura_core/packaging/core/package_manager.py#L399-L460)，[任务索引](../../packages/aura_core/packaging/core/plan_registry.py#L54-L97) 再解析任务文件。模块导入、服务实例化、模型预热应分别计时。

### 源码与发布包共有的开销

- Host 经 [Runner](../../packages/aura_game/runner.py#L13-L22) → [bootstrap](../../packages/aura_core/runtime/bootstrap.py#L9) → [Scheduler](../../packages/aura_core/scheduler/core.py#L45) → [YoloService](../../packages/aura_core/services/yolo_service.py#L10-L11) 提前导入 OpenCV、NumPy，Worker 会再走这条链。这只能说明两个进程都导入了库，不能推断两者都加载了模型。
- [PlanManager](../../packages/aura_core/packaging/core/plan_manager.py#L57-L60) 读取计划配置后丢弃返回值，[PlanRegistry](../../packages/aura_core/packaging/core/plan_registry.py#L36-L45) 随后再读并注册。[首次初始化计划上下文](../../packages/aura_core/scheduler/orchestrator.py#L116-L145)还会读取一次。这次读取发生在执行阶段，需要保留对最新计划配置的处理。

还有一个需要单独确认的配置问题。[Runner 的启动超时](../../packages/aura_game/runner.py#L31-L37) 未传入运行根目录，[配置加载器](../../packages/aura_core/config/loader.py#L10-L21) 默认取自身路径的 `parents[2]`，源码中指向 `packages`。应先记录生效路径和等待值，再判断发布模板的 30 秒是否覆盖了代码回退值 10 秒。管道请求超时和调度器就绪超时也应分开看。

## 3. 运行中有哪些重复开销

### 任务越长，单次状态查询可能越重

[RunnerBridge](../../packages/resonance_desktop_host/bridge.py#L331-L403) 在活跃任务的上一轮结束后[等 0.5 秒](../../packages/resonance_desktop_host/bridge.py#L826-L839)再发起下一轮。普通一轮先取最多 200 条事件，再取当前任务详情。这里有三层放大。

- **读取。** [get_run](../../packages/aura_game/runner.py#L367-L381) 通过[观测服务](../../packages/aura_core/observability/service.py#L941-L956) 优先查询 SQLite。只要记录存在，[RunStore](../../packages/aura_core/observability/run_store.py#L509-L530) 就读取该 CID 的全部已结束节点，按时间排序并转换，随后通过管道返回。已有的 `get_batch_task_status` 也调用同一详情路径。
- **传输。** [执行活动](../../packages/aura_core/observability/runtime_trace.py#L217-L221) 的 `elapsed_ms` 持续变化，导致 [Host 的整包相等判断](../../packages/resonance_desktop_host/host.py#L416-L425) 很难过滤仅耗时改变的更新。快照同时将字段放在顶层和 `payload` 内。即使过滤成功，读库和 Worker 到 Host 传输已经发生。
- **显示。** [DesktopSession](../../desktop/Aura.Wpf/DesktopSession.cs#L280-L359) 逐条等待 UI 线程处理，并给普通窗口当前的 7 个事件订阅者各复制一份 JSON。货运进度更新还会[遍历路线、城市和操作](../../desktop/Aura.Wpf/Views/WorkflowRuntime.cs#L587-L688)。应分别统计读取行数、消息字节和 UI 处理耗时，避免只降低界面刷新率。

工作流步骤之间也存在等待。正常收尾时，[RunnerBridge](../../packages/resonance_desktop_host/bridge.py#L733-L784) 发出结果后先刷新最近 50 条历史和目标状态，才解除忙碌。[Host](../../packages/resonance_desktop_host/host.py#L654-L670) 收到空闲通知才安排下一步。即使历史页没有打开，[历史行转换](../../packages/resonance_desktop_host/tasks.py#L336-L347)和目标查询仍可能延长步骤间隔。

### 同一份任务定义和参数被多次处理

- [TaskLoader](../../packages/aura_core/packaging/core/task_loader.py#L123-L154) 已缓存目录解析结果，但 [Orchestrator](../../packages/aura_core/scheduler/orchestrator.py#L149-L193) 在[每次执行](../../packages/aura_core/scheduler/orchestrator.py#L320-L341)又读取整份 YAML，读取可异步，`yaml.safe_load` 仍在事件循环内。一个文件包含多个循环调用的子任务时尤其值得关注，如[战斗调度](../../plans/resonance_pc/tasks/auto_battle_dispatch_pc.yaml#L229-L235)。
- 按 PC 的 56 份任务 YAML 字段行统计，`action` 有 308 处，`when` 有 113 处，`step_note` 为 0 处。[NodeExecutor](../../packages/aura_core/engine/node_executor.py#L123-L148) 在判断条件前无条件调用[备注渲染](../../packages/aura_core/engine/node_executor.py#L363-L398)，创建渲染器、取状态并渲染参数，最后才检查备注是否存在。实际执行时 [ActionInjector](../../packages/aura_core/engine/action_injector.py#L62-L74) 重新求值。可以先跳过无备注节点的前一次渲染。

### 截图、识别和业务计算要分开看

- 系统截图路径中，[目标会话](../../plans/aura_base/src/services/target_runtime_service.py#L368-L383) 即使复用成功，仍有配置解析和[按键排序的 JSON 序列化](../../plans/aura_base/src/services/target_runtime_service.py#L482-L487)。[WGC 局部截图](../../plans/aura_base/src/platform/windows/capture_backends.py#L351-L392) 会先取得整帧，转 RGB、映射客户区，再拷贝所需区域。先区分等比例、缩放和 HDR，量出每步耗时和分配量。
- 已有[模板图片缓存](../../plans/aura_base/src/services/_template_image_cache.py#L29-L50)默认限制为 128 项和 64 MiB，OCR 按引擎复用预热结果。[批量匹配](../../plans/aura_base/src/services/vision_service.py#L794-L798) 有按批创建线程池的路径。先观察实际批次分布、排队和 CPU 占用，再决定是否复用线程池。
- [货运规划](../../plans/resonance_pc/src/services/resonance_pc_trade_planner_service.py#L418-L503) 已有路线和曲线缓存，[求解结果](../../plans/resonance_pc/src/services/resonance_pc_trade_exact_solver.py#L733-L734) 有 `solver_backend` 和 `solver_stats`。行情请求、求解、界面等待、识别应拆开记录。缓存命中率要按是否换厢、行情和参数变化分组。

## 4. 分批实施与验收

以下为后续实施建议。计时、离线测试、打包和实机验证均未执行，待明确要求后开展。每项只改变一个主要变量，按同一场景比较。首轮建议优先看 Windows CPU 发布包，再用源码环境解释差异，GPU 另列。

### 第 0 批　建立用户能感知的基线

| 指标 | 起止点和记录方式 |
| --- | --- |
| 窗口首次显示 | 从启动器创建 WPF 进程到主窗口首次 `ContentRendered`，另记窗口构造耗时。 |
| 配置可编辑 | 从同一起点到工作流可操作，另记货运、战斗参数完成或失败的时刻和热键注册结果。仅看 `loadedConfig` 会漏掉后两组参数。 |
| 执行端就绪 | 记录 Host 启动、Worker 创建、包扫描、注册、任务索引、首个 `get_state`、OCR 初始化与预热、调度器就绪、首次目标查询返回。窗口未找到要独立标记。 |
| 首次操作 | 首次打开工具、运行状态、教程、历史各自耗时，以及首次提交到派发的耗时，防止把启动等待挪到第一次点击。 |
| 长任务 | 按进程记录 CPU、私有内存趋势、每轮查询节点行数、IPC 字节、UI 回调耗时和停止请求响应时间。单列等待游戏确认和输入归还的时间。 |

使用同一会话 ID 串联阶段，进程内用单调时钟，跨进程往返由请求方计时。复用 `WorkerLifecycle`、包加载、任务索引和 OCR 日志，新增日志仅记录阶段、耗时、计数和失败类别。协议标准输出保留给 JSON。冷启动、连续重启、游戏已开和未开分别记录，固定配置、机器与历史量，记录样本数和中位数，样本充足时再比较 P95。[现有自检](../../desktop/Aura.Wpf/App.xaml.cs#L46-L67) 未显示窗口，也未经过正常启动时的目标请求，不能代替这组数据。

### 第 1 批　消除重复工作

| 建议顺序 | 最小改动 | 可直接核对的结果 |
| --- | --- | --- |
| 1A　计划扫描 | 将校验、提取合并为逐文件一次解析，提取后释放语法树，保持原导出顺序、重复检测与异常处理。 | 同样的源文件集合，正常完整扫描从 652 次解析降至 337 次。清单内容、任务角色和服务替换一致，外置计划仍能被发现。 |
| 1B　首屏减负 | 首次导航才创建教程和运行状态视图，保留 `RunStatusModel`。去掉启动时的历史请求，保留[进入页面刷新](../../desktop/Aura.Wpf/MainWindow.xaml.cs#L291-L292)和[最近结果订阅](../../desktop/Aura.Wpf/Views/HistoryView.xaml.cs#L73-L100)。 | 未打开历史时没有启动历史查询。首次进入仍显示最新结果，F1、状态页、停止按钮可用。 |
| 1C　Host 依赖 | 将 Scheduler 实际导入移到首次构造运行时的位置，保留公开 Runner 接口。 | Host 单独读取设置时不再经该导入链加载视觉依赖。Worker 和 CLI 仍可构造运行时。 |
| 1D　节点执行 | 仅在存在 `step_note` 时进入备注渲染。与启动优化分开提交。 | 无备注节点不触发备注参数渲染。有备注节点、条件跳过、循环、重试和执行时求值顺序保持原义。 |

### 第 2 批　让配置编辑独立于模型预热

1. 先复用成功握手的状态，避免工作流初始化再次请求同一状态。保留任务加载失败后的重试、显式刷新和运行中重新获取快照。[Host 首次加载会主动发送状态](../../packages/resonance_desktop_host/host.py#L198-L201)，WPF 又会把请求响应转成事件，收敛前要区分部分状态与完整状态。
2. 首屏配置按一次读取组织，优先提供工作流、游戏和热键。当前 [settings 和 game](../../packages/resonance_desktop_host/settings.py#L244-L262) 都会[读取完整货运参数](../../packages/resonance_desktop_host/settings.py#L160-L164)来取得到站超时。只在同一次读取中复用规范化结果，保存后重新读取，保留设置迁移、失败回滚及试算参数隔离。计划配置另行合并启动时的重复读取，保留首个任务初始化时的配置语义。
3. 若配置仍被阻塞，再将 Host 可应答、任务目录可用、调度器就绪、目标连接结果分开发布。用单个串行执行通道管理 Worker 请求，Host 在自己的事件循环更新状态。同一管道没有请求编号，不能并发执行多组 `send/recv`。保留 OCR 必需预热，预热失败可见，禁用未就绪的执行入口，关窗能回收正在初始化的进程。
4. 若 1A 后扫描仍占主要时间，再考虑构建时为发行计划生成内容指纹。应覆盖文件增删、源码、任务、清单、扫描规则版本和发布过滤结果，缺失或不匹配回到完整扫描。先比较指纹读取本身的成本，保留开发模式和外置计划变更能力。

### 第 3 批　长任务只传当前需要的数据

- 增加桌面专用的运行摘要。先保留轮询节奏，让进行中的普通查询只读状态、任务标识、暂停和待收尾信息。保持现有详情接口供 CLI、历史、终态与故障诊断使用。稳定后再评估合并事件和摘要请求。
- 仅耗时改变的快照交给界面计时或低频心跳。业务事件仍按 CID、序号和任务类型顺序处理。按事件名筛选 WPF 订阅者后再复制，保留可变 JSON 之间的隔离。不要用无界队列缓冲 UI 延迟。
- [词缀日志](../../desktop/Aura.Wpf/Views/ToolsView.Combat.cs#L565-L625) 无新增时跳过分配，有匹配行再重绘，保留半行、文件截断、滚动位置和末次读取。货运树隐藏时先更新模型，重新显示时补绘。
- 单独记录上一步结果到下一步派发的间隔。若历史转换占时明显，隐藏页只标记历史有变化，打开时刷新，继续实时保留最近结果。目标状态展示与执行前的目标身份确认分开处理。

**验收重点**是普通轮询不再读取已结束节点列表，消息大小不随已完成节点数持续增长。终态仍要取得完整结果，确认 `execution_pending` 已清除、末批事件已处理、需要时已归还输入，再交接下一步。轮询失败继续保留当前任务身份和忙碌状态。不能把暂停、取消请求、战斗软停或通信中断直接当成结束。

### 第 4 批　按数据选择执行和识别优化

| 触发条件 | 优先尝试 | 保留边界 |
| --- | --- | --- |
| 同一任务文件反复解析占时明显 | 在 TaskLoader 与 Orchestrator 下共享按文件版本失效的原始解析结果。 | 目录会注入元数据和默认值。执行使用独立数据，保留热重载、删除、解析失败、跨任务隔离。 |
| 小区域截图主要耗在转换和复制 | 从 WGC 等比例、无需缩放的路径开始，提前裁剪。单独评估复用静态配置和会话键。 | 保留锁内快照、窗口身份、帧代次、新鲜度、重绑、DPI 与 HDR 处理。拒绝复用跨操作的旧画面。 |
| 模板匹配频繁创建线程 | 比较服务级有界线程池的占用与延迟，记录不同批量和 OpenCV 并行度。 | 保留取消、顺序与退出回收。收益小于波动时沿用现状。 |
| 首次进入工具目录慢 | 先将词缀页改为按需创建，再逐项延迟其他编辑器。 | 保留未保存参数、跨页进度、开发者入口过滤和只读操作模式。 |

## 5. 结构拆分从三个具体位置入手

1. **运行状态脱离控件。** [工作流快照](../../desktop/Aura.Wpf/Views/WorkflowView.RuntimeSnapshot.cs#L44-L117) 会从文本和树节点提示判断详情及未运行原因。[RunStatusModel](../../desktop/Aura.Wpf/RunStatusModel.cs#L54-L108) 又依赖工作流和工具页提供快照与停止入口。先把状态、原因、进度和可停止条件移入独立模型，保留工作流 ID、步骤 CID 和停止时的身份核对，再继续延迟创建编辑器。
2. **集中工具的共用声明。** E.26 的书林迷津同时涉及 [tasks](../../packages/resonance_desktop_host/tasks.py#L246-L280)、[settings](../../packages/resonance_desktop_host/settings.py#L217-L242)、[bridge](../../packages/resonance_desktop_host/bridge.py#L557-L568) 和 [host](../../packages/resonance_desktop_host/host.py#L82-L86)。在现有 [Tool 定义表](../../packages/resonance_desktop_host/tasks.py#L41-L70)中集中声明重复的模式、事件和结果映射。书林的只读查看与单局巡游共用任务引用，选择必须依据工具和模式，策略参数不能切换模式。专用业务判断留在各自处理器。
3. **先拆纯逻辑，再动执行流程。** [桌面 logic.py](../../packages/resonance_desktop/logic.py) 共 1,983 行，可按流程继续条件、进度计算、结果展示分开。[货运动作](../../plans/resonance_pc/src/actions/city_trade_flow_pc_actions.py) 共 4,727 行，先提取结算摘要、进度格式化等无输入操作的逻辑，再处理到站、恢复和路段执行。保持原导入入口、动作注册名、任务引用、业务回执和一次性提交边界。深潜和战斗的执行与收尾独立安排。

每批独立提交和回退。出现进度串到其他任务、停止失效、配置丢失、终态缺失或重复操作时，应先回退对应批次。只有后续测量显示明确收益，才扩大缓存或改变跨进程协议。历史业务约定可对照[重构契约基线](./resonance-pc-refactoring-contract-baseline.md)，桌面行为以当前 WPF 和 Host 代码为准。
