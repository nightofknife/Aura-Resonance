# 识海深潜完整循环

入口：`tasks:consciousness_deep_dive_loop_pc.yaml:consciousness_deep_dive_loop_pc`，方案 `resonance_pc`。

在 WPF 的「独立功能 → 识海深潜 → 完整循环」选择下潜深度、开局策略、运行打法和循环次数，再点「开始深潜循环」。每局都使用本次启动时的选择。运行打法会保留至下次使用，也适用于「运行当前关卡」。

| 任务输入 | 可选值 | 默认值 |
| --- | --- | --- |
| `loop_count` | 正整数表示要计入的局数。`0` 持续循环，直到取消或任务阻塞。 | `1` |
| `count_failed_runs` | 是否把已结算并返回首页的失败局也计入循环次数。 | `false` |
| `dive_depth` | 整数 `1`～`7` 对应深度Ⅰ～Ⅶ。是否解锁由游戏当前账号决定。 | `1` |
| `opening_strategy` | 源流之策 `source`、盈缺之策 `waxing_waning`、回生之策 `revival`、捍卫之策 `defense` | `source` |
| `strategy` | 刷灵感 `encounter_then_inspiration`、刷分 `score`、速通 `speedrun` | `encounter_then_inspiration` |

启动时必须在识海深潜活动首页，连续两次读取客户端页面确认。通过桥接进入「开始下潜」后，如果游戏打开上次未提交的策略或编队草稿，确认页面后返回深度页并应用本轮设置。

开局推力和局内获取推力时，桥接读取对应流派和本局策略，沿用游戏的推荐标记。有多张推荐卡时从中随机选一张。没有推荐卡时，三张选中间，两张选左边。

## 三段顺序与计数

外层 `aura.run_task` 调用逐局编排子任务，每局依次：

1. `consciousness_deep_dive_pc` 从活动首页进入深度选择页，确认目标深度和开局策略，完成编队与祝福选择，并确认进入棋盘。遇到锁定深度或无法确认的选择时，循环停在当前页面。
2. `consciousness_deep_dive_planned_run_pc` 通过桥接器规划和执行，单次实时求解预算为 350 毫秒。`terminal_reached` 为真且 `terminal` 为 `settlement` 时进入收尾。探索完成和探索中断都可进入收尾，胜负单独记录。
3. `consciousness_deep_dive_cleanup_pc` 按结算页面依次继续和确认，直到活动首页连续识别成功。

如果结算后弹出要求滑动开启的识海卡包，连续两次读取客户端状态确认后结束任务并保存画面。卡包留在游戏中供手动开启。

收尾确认回到首页后，成功局计入 `completed_runs`。勾选「失败局是否记录」时，已确认战败、无法维持固定阵容或缺员而提前结算的局也计入。胜负未确认的普通结算继续下一局，循环次数保持原值。达到目标局数后停在活动首页。

「位面间隙设置」随完整循环传给每次关卡内运行。入口、候选、价格和付费结果都由桥接读取或确认。补员使用本局已有的存活候补，出战编队打开后按稀有度补位。

检查点读取 `aura.run_task` 返回的子任务业务结果。阶段阻塞时保留可用的失败原因、原因码和最后截图，并结束循环。`deep_dive_loop` 返回本轮设置，`last_result` 记录最后一局实选的深度和策略，以及胜负、结算截图和报告路径。

## 长时间运行与取消

引擎while循环新增显式 max_iterations=-1（无限）和 retain_last=1（只保留最后一次输出）。现有任务默认1000及保留全部结果不变。循环每次迭代响应取消并让出事件循环。外层及三次run_task节点使用timeout=-1，GUI派发timeout=0，不受GUI单次等待超时截断；各子任务本身的页面、点击和安全限制不变。

每局创建新的规划与收尾会话。外层记录对应结果后释放子会话，任务结束后释放循环会话。磁盘保留各局报告和截图。

进度事件 `task.resonance_pc_deep_dive_loop_progress`，schema= `resonance_pc.deep_dive_loop.v1`，携带外层cid和递增sequence。GUI按cid/任务/schema/sequence过滤，显示当前局、阶段和已完成局数。取消不会自动收尾或关闭游戏，当前未完整收尾的一局不计数。

