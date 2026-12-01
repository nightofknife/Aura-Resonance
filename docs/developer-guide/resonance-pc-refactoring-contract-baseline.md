# PC 重构契约基线

冻结源提交为 `7768315470ad7858b2f6d82a5233aa04b4dd6ff3`。评审后续重构时，按同一入口比较任务声明、业务返回、页面确认、取消和输入归还。批次 0 只记录现有契约。

## 契约来源

- **完整任务索引。** PC 清单的 `exports.tasks` 将任务 ID 对到源文件，覆盖 40 份 YAML、64 个任务定义。规范引用是 `tasks:<文件>.yaml:<任务键>`，单定义文件也可使用收录在解析器中的省略形式。角色与任务的 `entry_point` 由 Task 元数据提供。入口索引见下表，其他任务以冻结清单及对应 YAML 为准。[PC 清单](../../plans/resonance_pc/manifest.yaml) · [引用解析](../../packages/aura_core/types/task_ref_resolver.py) · [角色与入口](../../packages/aura_core/packaging/core/task_catalog.py)
- **完整 Action 和 Service 索引。** 同一冻结提交的 PC 与 Aura Base 清单分别注册 140 和 131 个 Action、8 和 13 个 Service。Action 的注册名、模块、函数、公开范围和 `read_only` 由清单索引。YAML 的 `inputs` 和 `returns` 是任务契约，Python 函数签名是直接调用的默认值来源。区分 Task 的入口可见性和 Action 的 `public`，两者独立。[PC 清单](../../plans/resonance_pc/manifest.yaml) · [Aura Base 清单](../../plans/aura_base/manifest.yaml)
- **运行时约定。** YAML 节点负责依赖、条件、超时和返回映射。Python 经 `ExecutionFacade.call_action` 使用注入链，经 `run_task` 或 YAML `aura.run_task` 调用有完整记录的子任务。根任务与子任务分别携带 CID，子任务结果从声明的 `user_data` 取得。任务元数据未指定并发模式时，资源标记的默认模式为 `exclusive`。Bridge 的 `app`、`controller`、`target_runtime` 替换依计划清单解析。[执行接口](./execution-facade.md) · [任务资源标记](../../packages/aura_core/scheduler/tasklet_identity.py)
- **运行结果和收尾。** CLI 默认嵌入 Runner，等待模式返回派发及运行摘要与详情。Qt 默认子进程 Runner，以当前 CID 轮询记录，正式结果从 `final_result.user_data` 取得。框架结果还含 `status`、`framework_data` 和可用的失败证据。运行状态、`execution_pending` 与收尾适配的确认各有独立含义。启用 Bridge 的 Qt 任务和 Runner 的 PC 根任务等待路径都按现有约定检查输入归还。CLI 等待超时与 GUI 发出取消是两条不同的路径。[Runner](../../packages/aura_game/runner.py) · [Core 结果](../../packages/aura_core/scheduler/orchestrator.py) · [Qt 轮询](../../packages/resonance_gui/bridge.py)

查看历史契约时，从仓库根目录读取固定提交，例如 `git show 77683154:plans/resonance_pc/manifest.yaml`。清单索引保留声明位置，完整默认值以对应 YAML 或 Python 定义为准。下面的行为条目记录跨层调用者依赖的部分。

## PC 用户入口索引

表内任务引用均为 `tasks:<链接文件名>:<任务键>`。这 21 个定义均有 `entry_point: true`。GUI 还按自身目录展示其中的流程、小任务和工具。

| YAML | 任务键及角色 |
| --- | --- |
| [游戏启停](../../plans/resonance_pc/tasks/game_startup_pc.yaml) | `enter_main`、`close_game` · `lifecycle` |
| [货运执行](../../plans/resonance_pc/tasks/auto_cycle_trade_pc.yaml) | `auto_cycle_trade_pc` · `user_task` |
| [货运试算](../../plans/resonance_pc/tasks/preview_trade_plan_pc.yaml) | `preview_trade_plan_pc` · `user_tool` |
| [战斗调度](../../plans/resonance_pc/tasks/auto_battle_dispatch_pc.yaml) | `auto_battle_dispatch_pc` · `user_task` |
| [奖励领取](../../plans/resonance_pc/tasks/daily_rewards_pc.yaml) | `collect_rewards_pc` · `orchestration`。 `collect_daily_mission_rewards_pc`、`collect_battle_pass_rewards_pc` · `user_task` |
| [玩家数据](../../plans/resonance_pc/tasks/player_data_pc.yaml) | `player_data_refresh` · `user_tool` |
| [配队推荐](../../plans/resonance_pc/tasks/team_recommendation_pc.yaml) | `team_recommendation_pc` · `user_tool` |
| [整顿中心收容](../../plans/resonance_pc/tasks/admit_prisoners_pc.yaml) | `admit_prisoners_pc` · `user_task` |
| [原料车间维护](../../plans/resonance_pc/tasks/maintain_raw_material_workshops_pc.yaml) | `maintain_raw_material_workshops_pc` · `user_task` |
| [生产补员](../../plans/resonance_pc/tasks/fill_product_workshop_staff_pc.yaml) | `fill_product_workshop_staff_pc` · `user_task` |
| [成品领取](../../plans/resonance_pc/tasks/collect_product_workshops_pc.yaml) | `collect_product_workshops_pc` · `user_task` |
| [成品取货](../../plans/resonance_pc/tasks/withdraw_product_warehouse_to_train_pc.yaml) | `withdraw_product_warehouse_to_train_pc` · `user_task` |
| [领取并取货](../../plans/resonance_pc/tasks/collect_and_withdraw_products_pc.yaml) | `collect_and_withdraw_products_pc` · `user_task` |
| [识海深潜循环](../../plans/resonance_pc/tasks/consciousness_deep_dive_loop_pc.yaml) | `consciousness_deep_dive_loop_pc` · `user_task` |
| [识海深潜计划运行](../../plans/resonance_pc/tasks/consciousness_deep_dive_planned_run_pc.yaml) | `consciousness_deep_dive_planned_run_pc` · `user_task` |
| [无垠乱斗](../../plans/resonance_pc/tasks/eternal_scuffle_pc.yaml) | `eternal_scuffle_pc` · `user_task` |
| [虚演刻录](../../plans/resonance_pc/tasks/calculation_recording_pc.yaml) | `calculation_recording_pc` · `user_task` |
| [词缀刷新](../../plans/resonance_pc/tasks/affix_refresh_pc.yaml) | `affix_refresh_pc` · `user_task` |

## 关键调用链对照

| Task 或 Action | 输入、返回与消费方 | 执行和收尾约定 |
| --- | --- | --- |
| **独立垃圾回收** `tasks:rubbish_recycling_pc.yaml:rubbish_recycling_pc`，`resonance_pc.execute_rubbish_recycling_from_city_panel` | Task 为内部入口，`city_name` 必填。Action 为公开可写操作，Python 的 `location_file_path` 默认为 `data/meta/location_pc.json`。Task 返回 `success`、`status`、`reason`、城市 ID 与名称、初末状态、奖励遮罩、耗时和最终页面。 | YAML 先检查分辨率。独立 Action 自行确认城市面板。合格站点为荒原站与远星大桥，坐标从城市商店数据解析。原操作验证清空并返回城市面板。失败携带 `RubbishRecyclingError` 的 code／detail，取消使用 `CancelledError`。[任务](../../plans/resonance_pc/tasks/rubbish_recycling_pc.yaml) · [站点配置](../../plans/resonance_pc/data/meta/rubbish_recycling_pc.json) |
| **到站回收** `resonance_pc.auto_cycle_trade_flow` 的货运到站分支 | 货运的 `auto_rubbish_recycling` 默认开启，编排负责在符合条件的实到路段每条路线至多尝试一次。货运读取底层完整结果，包括 `returned_city_panel.confirmation == "observed"`。 | 同一货运 CID 下由 tracked worker 执行回收。货运先开城市面板，只在开启结果确认后传 `city_panel_confirmed`。必须同时确认 `success is True`、`final_state == "empty"` 和 `page_state == "city_panel"` 才交接。当前 YAML 返回是独立入口的投影，货运使用的是底层回执。[到站分支](../../plans/resonance_pc/src/actions/city_trade_flow_pc_actions.py) · [回收流程](../../plans/resonance_pc/src/actions/_rubbish_recycling_flow.py) |
| **货运和试算** `resonance_pc.auto_cycle_trade_flow`、`resonance_pc.finish_auto_cycle_trade`、`resonance_pc.preview_trade_plan_flow` | 执行的 `trade_mode` 默认 `free`。气泡水、便当、疲劳药、拖车、附加客运分别默认关闭。前端读取公开 `route`、`city_visits`、`status`、`reason`，实跑另读 `execution`。进度使用 `task.resonance_pc_trade_progress` 与 `resonance_pc.trade_progress.v1`。 | 实跑 Root 用子任务预检，再执行与收尾。试算走独立入口并保留只读语义。执行维护路线账本和结算证据。商品购买、用药、投资及其他资源消耗按照各业务回执划分一次提交边界。[执行 YAML](../../plans/resonance_pc/tasks/auto_cycle_trade_pc.yaml) · [试算 YAML](../../plans/resonance_pc/tasks/preview_trade_plan_pc.yaml) |
| **玩家数据与货运准备** `resonance_pc.player_data_refresh`、`resonance_pc.player_data_get_latest` | 默认 stages 为 `location/profile/inventory/characters`，个人页为 `cargo/clarity/fatigue`，库存分类默认 `items`。返回 `player_data`。使用计划持久化的 `user-info.json`。GUI 货运准备读取本次选定项目、保存证据及恢复资源，裁剪后作为可选 `recovery_snapshot` 传入货运。 | 刷新任务声明独占，刷新节点上限 900 秒。各已读分项与旧档合并，部分恢复分项在同一轮中提前保存，回主界面遵守原页面确认。当前 GUI 刷新和货运是两个根任务。显式快照的首站疲劳复用核对窗口相同且观测年龄在 0–120 秒内。[刷新任务](../../plans/resonance_pc/tasks/player_data_pc.yaml) · [GUI 准备](../../packages/resonance_gui/main_window.py) · [快照实现](../../plans/resonance_pc/src/actions/city_trade_flow_pc_actions.py) |
| **战斗和奖励** `resonance_pc.execute_battle_plan`、`resonance_pc.collect_daily_mission_rewards`、`resonance_pc.collect_battle_pass_rewards` | 战斗声明 `resonance_pc.battle_plan_result.v1`、`status`、`stop_reason`、`counts`、`cleanup`、`continue_workflow`，支持周计划或显式任务单。奖励编排的 `daily_mission` 与 `battle_pass` 都默认开启，返回各项回执。 | 战斗根持有软停标记，原生停止与回主界面证据分别保留。奖励任务独占，双选时每日成功并确认回主界面才进入通行证。GUI 继续基于正式业务结果校验组合流程交接，部分进度快照用于诊断和关窗。[战斗任务](../../plans/resonance_pc/tasks/auto_battle_dispatch_pc.yaml) · [奖励任务](../../plans/resonance_pc/tasks/daily_rewards_pc.yaml) · [当前 GUI 判定](../../packages/resonance_gui/logic.py) |
| **工坊与仓库** `resonance_pc.product_workflow_prepare`、`resonance_pc.product_workflow_finish`、`resonance_pc.read_visible_prison_products` | 组合默认 `collect_products` 和 `withdraw_products`，`goods` 与 `quantity_threshold` 默认空。可见成品读取是玩家数据依赖的内部入口。 | 组合声明独占，按城市判断、入场、领取／取货子任务、返回城市主界面编排。可见成品读取做有限页面导航，从头像菜单进入并回到头像菜单，范围为当前可见项。仓库取货另有提交和回执。保留快照及取货现有操作作用域的取消回调。[组合任务](../../plans/resonance_pc/tasks/collect_and_withdraw_products_pc.yaml) · [快照入口](../../plans/resonance_pc/tasks/read_visible_prison_products_pc.yaml) |
| **深潜循环和计划运行** `resonance_pc.deep_dive_loop_initialize`、`resonance_pc.deep_dive_planned_run_advance`、`resonance_pc.deep_dive_planned_run_finish` | 循环次数默认 1，`-1` 连续运行，深度默认 1，开局策略默认 `source`。计划默认 `encounter_then_inspiration`、100 轮上限、300 秒扫描预算、30 秒求解预算与 `cells` 路线。顶层返回 `deep_dive_loop` 或 `deep_dive_planned_run`。 | 检查 Bridge 能力。循环通过子任务组合入场、规划运行、结算清理。计划内部用同一 session 反复推进。节点无界配置、扫描预算、帧来源、输入确认、取消和回收独立保留。[循环](../../plans/resonance_pc/tasks/consciousness_deep_dive_loop_pc.yaml) · [计划运行](../../plans/resonance_pc/tasks/consciousness_deep_dive_planned_run_pc.yaml) |
| **启动和关闭** `resonance_pc.enter_main`、`resonance_pc.close_game` | 启动默认允许拉起游戏，窗口预算 90 秒。关闭默认优雅等待 10 秒，`force_after_timeout` 默认开启。 | 启动返回主界面确认与目标信息。关闭按探测到的目标窗口和进程推进，保留优雅等待、是否强制和最终退出的证据。[生命周期任务](../../plans/resonance_pc/tasks/game_startup_pc.yaml) |

## 首轮提取的兼容边界

- **1A 回收。** 两个入口共用站点选择、坐标查找和页面操作。操作总预算 90 秒、单阶段上限 12 秒，开启站点至多两次、其余一般阶段至多三次，补点仍依靠来源观察和已有冷却。识别无垃圾时返回 `empty` 与 `no_rubbish`，有垃圾时以实际清空和返回城市面板结案。维持独立 Action 的注册、两条入口的入参及 worker 调用方式。
- **9C 深潜纯识别。** 回生空洞与莫测漩涡分别保有模板目录与缓存。在各自读取器中保持原 `text_score(roi, name)`、`cards(gray)` 调用形状，保留得分、无效值处理、卡片坐标、选中状态、去重及排序。识别输出仍交给原事件和漩涡主流程处理。[事件视觉](../../plans/resonance_pc/src/actions/_deep_dive_event_vision.py) · [漩涡视觉](../../plans/resonance_pc/src/actions/_deep_dive_vortex_vision.py)

后续结构提取以相同输入、输出、页面确认及提交次数为对照。改动公开语义、事件或执行／取消行为时，在对应批次单列前后差异及消费方。
