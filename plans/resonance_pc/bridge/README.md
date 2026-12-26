# Resonance input and capture bridge

This plan-owned Windows x64 bridge preserves the existing `app`/`controller` API.
It uses a native host and local named pipes; Frida is not a runtime dependency.

## Enable

The default remains system input. In `plans/resonance_pc/config.yaml` set:

```yaml
resonance_pc:
  input:
    mode: bridge
    stop_inertia: true
```

Start the game normally, then run an existing task. The first bridge operation
stages the packaged bootstrap and Unity profiles in the per-user cache and
starts it with the adjacent loader. The loader verifies the staged bootstrap against its
embedded SHA-256 and checks the target against the project's compiled game profiles.
The bootstrap loads the requested host SHA-256 from its content-addressed cache
and checks the host ABI. The local client requesting a host load must run at the
same Windows integrity level as the game, with one exception. An elevated client
(High) can load the host in a standard game process (Medium). A standard client
cannot load the host in an elevated game. Both file checks keep the verified file
locked until loading completes. A staged copy can
reside in the per-user cache or a relocated installation. Bridge tasks use Unity's
1280×720 render viewport for both input and capture, including while minimized.
Frames are read at the end of Unity's render loop and published to a local
shared-memory buffer at up to 30 FPS. The same stream continues across window
minimize and restore. System mode uses the configured WGC capture path.
The reconnect observer borrows an existing task stream. For a data-only
task such as Winter Tower it takes a single sample and stops the temporary
stream, leaving the input session open between observations.

Switch modes only with no held buttons/keys or running gestures. Bridge mode's
`app.focus()` and `focus_with_input()` check logical input readiness. Restart
the game once when migrating from the original single-DLL bridge.

## Operations

- `click`, `move_to`, `move_relative`, `mouse_down`, `mouse_up`, `scroll`.
- `app.drag` and `controller.drag_to`, including async forms, are complete
  gestures. Targets are resolved from raycasts, handlers and viewport geometry;
  no scene names or fixed object paths are used.
- `stop_inertia=False` on a complete drag preserves ScrollRect inertia. Default
  `None` follows plan configuration. Existing endpoint hold time is still honored.
- `cancel_input()` cancels and cleans up a gesture; `release_all()` releases held
  input. These are different operations.
- `deep_dive_board` reads the currently loaded Deep Dive Lua model on Unity's
  main thread. It returns the actual board size, six faces of typed cells, and
  player, singularity and item positions. The RPC uses the existing bridge
  session and leaves the Lua stack and virtual input state as it found them.
- Keyboard, text and relative look commands are deliberately unsupported in v1.

### 角色和普通仓库直读

确认游戏主界面后，用户数据任务通过 `player_characters` 读取已拥有角色，返回
`resonance_pc.player_characters.v1`。每条记录包含配置编号、配置名称和点亮星数。
只刷新角色时不打开个人菜单和角色页。未加载玩家数据或处于访客模式时不返回角色。

打开普通仓库后，任务调用 `warehouse_inventory`，用 `items`、`materials`、`equipment`
三个布尔参数指定所需分类，返回 `resonance_pc.warehouse_inventory.v1`。道具使用游戏已生成的
完整列表，按配置编号统计堆数和数量。若游戏记住了其他页签，任务会确认仓库后选中道具页。
材料和装备不需要切换页签。装备合并重复件并附带总件数 `instances`，不返回装备实例编号。
两个接口都不滚动页面，桥接日志省略角色和仓库明细。

桌面端关闭桥接时角色与三类仓库都走原来的逐页识别。
详见[用户数据刷新](../../../docs/developer-guide/resonance-pc-player-refresh.md)。

### 冬之塔 · 读取与自动爬塔

任务引用为 `tasks:bstower_pc.yaml:bstower_pc`，需要宿主同时提供 `bstower` 和 `bstower_action`。
**运行任务会实际操作游戏**。`run_count` 默认 1，填 0 持续运行。高级设置包括新局难度 `difficulty`、探索策略 `strategy`、保留澄明度 `clarity_reserve` 和观测者之魂目标 `soul_target`。从冬之塔活动页进入，已有对局优先接续。
一局以游戏完成结算为准，进入新局会消耗界面标明的澄明度。任务不会购入澄明度、覆盖未完成的对局或操作局外兑换。

仅需查看时单独调用只读动作 `resonance_pc.inspect_bstower`，其返回值的 `snapshot` 为本次观察。
Python 服务 `read_bstower_snapshot(run_id, include_map=True, include_preview=True)` 可分别关闭地图和预测。
传入的任务标识是 32 位小写十六进制，返回的 `run_id` 来自游戏存档，二者相互独立。

- `status` 为 `ready` 时快照可用。等待加载、同步或演出时返回 `waiting`。
  同步、行走和战斗回放期间只返回进度、界面和基础面板，不展开格子、装备及配方。
  无法取得活跃实例时返回 `unavailable`。详见 `wait_reason`，不要沿用上一局的地图。
- `ui.controls` 来自塔内界面命中列表。新局菜单提供 `record_status`、`can_start`、
  `start_clarity_cost` 和当前 `clarity`。在存档状态为 `empty` 时没有地图。
- `floor` 为游戏原始零基索引。当前层 `map.tiles` 按位置 0～63 排列，格子坐标为
  `x = p % 8`、`y = p // 8`。`kind` 来自显示格，`interaction` 是交互类型，
  `anchor` 是多格目标的锚点，`can_transit` 不保证移动不会触发事件。缺失字段表示未知。
- `player` 包含基础属性、继承、钥匙、补给和装备等。`player.stats` 提供包含装备的面板攻防及暴击率，
  `item.statBonus` 表示相对空槽的属性增量。读到恢复规则时返回 `tonic_heal`、`large_tonic_heal`、
  `potion_heal`、休整费用和剩余次数。背包单组最多 64 项，超出返回预算时标记 `inventory_truncated`。
- `player.outsiderSouls` 为外来者之魂持有数。第 27 层 `mabelMystery` 对话中，
  `ui.outsider_soul_claimed` 标记当前难度已有领取记录，`ui.outsider_soul_receipt` 标记当前对白显示该物品的回执。
  `progress.mabelGiftOffered` 只表示游戏已处理赠礼，单独收到头盔时也会置位。
- 地图格子仅覆盖当前层。静止时 `gem_gain` 来自游戏的宝石数值计算器。`drop_kind`、`drop_color` 和
  `drop_gain` 表示普通胜利后可能出现的宝石，剧情可以覆盖掉落。`counter_floor` 是敌人普通反击的
  基础伤害下限，未计技能、装备减伤和回血，实际选招以回合预览为准。
- `map.camps` 和 `map.shops` 列出到过且已点亮的营火及商人。站在营火上时
  `camp_destinations` 才能反映可传送楼层。点亮当前营火后，`vendor_stock` 按商人种类返回
  共享的补给库存、锁定状态及白鸦盾的售价和解锁深度。战斗和移动期间这些辅助字段可能省略。
- `player.rabbitKey` 表示当前持有兔子钥匙。已点亮的营火有可开的怀表宝箱或可拾取的怀表时，
  `map.watch` 返回零基的 `floor` 和 `p`。开箱和拾取是两次交互，钥匙消耗后仍需确认掉落。
- 关闭相关线索后，酒瓶出现的前 1750 毫秒内游戏忽略点击。桥接器把这段 `wineRise` 计入
  `ui.animation`，避免误用两次重试。战斗中切换召唤物时，酒和怀表的剩余次数取自本场持有者。
- 地图或剧情状态下，同时请求地图与预测可读取普通敌人的战前估算。每个目标的
  `tile.preview.modes` 包含 `slash`、`break`、`defend`、`evade`，使用当前属性、空选球和目标原始状态。
  `preview.estimated_enemies` 是至少获得一项有效预测的敌人数。特殊敌人可能缺少战前预测。
- 地图可操作且未锁定目标时，`tile.preview.finishers` 可选地给出最多三套首回合可安全击杀普通敌人的配方。
  从已学攻击法术中选取二至四球组合，用 `recipeOrbs` 核对槽位，要求使用后至少剩五球。
  每张地图最多追加 32 次只读 `displayPreview`。返回零基 `slots`、输出 `total` 与我方剩余生命
  `remainingHp`。这只是寻路估算，不改变选球。未返回时按物理攻击估算，进战后重新读取可用招式。
  快照超过 60 KiB 时先省略 `finishers`，仍超限则省略战前估算并返回 `preview.reason=prediction_budget`。
- 战斗输入稳定时调用游戏界面使用的 `Session:preview`，保留当前法球选择。
  `preview.modes` 包含 `slash` 或 `enchanted` 以及 `break`、`defend`、`evade`。
  `total` 是输出，`loss` 是扣血量，`remainingHp` 和 `lethal` 描述玩家本回合的生存风险。
  破防预览有值时透传 `breakChance`（百分数）和 `breakResisted`。游戏在实际出招时判定抵抗，
  即使预览里 `interrupt=true`，破防失败后也可能额外受到反击和附加伤害。
  `error` 或 `unavailable` 表示该项没有有效预测。预测不保证按钮可用、实际暴击或闪避结果，也不代表整场战损。
- 已选球时可用 `battle.slash_preview` 与空选球斩击比较。`battle.orb_previews` 另外列出单球、同色和混色组合、已学法术的预测。相同颜色的单球只取一个代表，
  组合保留实际的零基槽位数组 `slots`。最多保留 64 组。若超出传输上限，优先保留当前回合和道具预测。
- 已学配方的 `item` 和 `battle.enemy` 可分别给出施法后获得与当前剩余的增益。
  `doubleUses` 按普攻次数消耗，`doubleTurns` 与 `spearTurns` 按回合计算。第 27 层切换目标时，
  共享的增伤、持续回复和道具次数取自梅贝尔，易伤与地面效果取自当前召唤物。
- 面板 `player.stats` 和装备 `statBonus` 可读取 `critDamage`。敌人的 `crit_resistance` 来自
  原生战斗模块。守卫地图格还可提供 `crit_resistance_below` 和 `crit_resistance_late`，
  分别表示阶段切换时的剩余生命百分比和切换后的暴击抗性。字段缺失时保留常规装备评分。
- 等待战斗演出时，`ui.playback_remaining_ms` 取自游戏播放进度。等待回执或缺少计时时可省略。
  任务根据倒计时的下降速度安排下一次读取，同一观察令牌下只有更低的剩余时间才算演出有进展。
  即使已归零，也要等新的可操作快照。移动、开箱和回血回执期间同样暂停输入。
- `ui.sound_suspended`、`ui.sound_voices`、`ui.sound_idle` 分别记录冬之塔音效的挂起状态、已分配到播放队列和空闲的声音实例数。
  当前实例由任务接管且音效挂起时，跳过新增短音效，避免切回前台时集中补播。`ui.background_cues_skipped` 是本次接管期间跳过的次数。
  回前台、释放、超时或切换活动时恢复原方法。此处理不修改全局音量、静音设置或背景音乐。
- 冬之塔脚本按 Lua 状态和源码缓存编译结果。每次观察重新读取游戏数据，续期只校验当前活动和接管身份，不展开地图或战斗预测。

`execute_bstower_action(run_id, snapshot, button, request_id)` 只向同一桥接会话提交单次操作。
宿主在游戏主线程重新核对界面、对局与观察令牌，响应 `submitted`、`changed` 或 `waiting`。
收到 `submitted` 后必须重读状态，不能据此增加已结算轮数。新局提交后需确认存档标识变化，结果不明时不重发。
地图选择和按钮调用塔内原有交互，选球走宝珠面板的点按逻辑。无需前台窗口、桌面鼠标或键盘输入。
开局前读取 `difficulty_limit`，把实际选择的难度 `start_difficulty` 和 `clarity_reserve` 随 `start` 交给宿主。提交时再次核对难度、费用与剩余澄明度。
自动爬塔只为当前塔内实例维持后台更新。前台沿用游戏原有逻辑，切回后台时保留原有存档与输入清理。正常停止时恢复原更新逻辑，异常断开超过三秒后在下一次界面更新时自动恢复。

### 书林迷津 · 奇妙巡游

在桌面端「独立功能 → 活动与养成 → 书林迷津」打开任务。游戏需停在活动首页或未完成的对局中，
并启用桥接输入器。任务引用为 `tasks:witches_pc.yaml:witches_pc`。

- `mode: inspect` 是默认模式。读取当前页面、两种许可的库存和对局进度，不触发游戏按钮。
- `mode: run` 按 `run_count` 指定的局数巡游，默认 1，范围 1～9999。已有对局优先接续并计入总数。
  每新开一局使用一张现有许可，先用赠送许可，再用已购许可。只选免费的 100 点行动点，不购票、不购买精力、不付费复活。
- 战斗沿用当前编队和游戏内自动战斗，普通战斗会消耗精力。请预先开启自动战斗。
  在首领结算页，若最高伤害不足 100 亿、挑战次数有余且重试不消耗精力，最多重试两次。
- 移动只提交当前地图可点击的下一层格子。规划计入普通战、限时战、五连战和门战的精力消耗。
  精力紧张时，普通战和五连战可以使用背包已有的不可读典籍，不购买快通道具。
- 任务可以使用恢复道具、追踪道具、万花筒、烙印、提灯和失落之匣。自动选书、免费换书、
  尝试旋转新书填补空位，并可用本局书页装帧或操作哲人釜。跳过商店购买和随机传送。
- 仅在胜利结算并确认活动首页无未完成对局后计数。未达目标且仍有许可时，下一局使用独立的 `run_id`。
  许可不足、未通关或桥接会话变化时停止。未知页面、需要复活或退出、无法确认用票时保留现场。
  如果停在许可确认弹窗，重启任务不会接管这个弹窗。

`witches_snapshot` 返回当前页面、可用操作和页面版本。首次进入地图时，
`include_map` 可附带紧凑的格子列表。提交 `witches_action` 时，宿主重新读取页面，
核对版本、动作、索引和目标 ID。收到 `submitted` 仅表示已调用游戏按钮，
后续通过独立快照确认许可、位置、道具和书籍装配。未确认的用票记录保存在当前游戏的 Lua 会话中。

实时事件为 `task.resonance_pc_witches_progress`。按本次任务的 `cid` 筛选
`witches.progress`、`witches.route` 和 `witches.action` 日志可以跟踪页面变化、路线、上次请求和停止原因。
详见[首局复盘与事件覆盖](../../../docs/developer-guide/resonance-pc-witches.md)。
战斗等待期间每 12 秒刷新一次进度。停止任务只停止后续操作，已提交的游戏行为仍可能完成。

### Island inventory and placement

Read `island_inventory` in the island editor for counts across the island bag, the
unlocked rooms and saved positions in the active room. Instance and room IDs are
strings. Use the returned room ID and revision with `island_placement` and
`command: place`, a furniture configuration ID, and the floor coordinates `x`
and `y`. The bridge places one available floor item, checks the game's tile
validation and submits the normal Apply operation. `command: store` undoes the
last bridge placement by its instance ID and saves the restored room.
Use `command: status` with the operation ID until the save and its readback are
confirmed.
The `summary_only` form of `island_inventory` reads owned counts, stored counts,
placed counts per room ID, and unlocked rooms without entering the editor.
Use `open_editor` with an unlocked room ID, then read that room's revision with
`island_inventory`. `arrange` applies a list of floor placements to that room in
one save, returning unplaced entries with their reasons. Entries with a stored
furniture configuration ID choose an available instance. Entries carrying an
`instance_id` move an existing, movable built-in facility within the same room.
For island stackable aquariums, send the base at layer 0 and the upper units at
layers 1 and 2 in order at the same coordinates. The bridge checks the native
stack before saving and reports layer and stack size in the editor snapshot.
The arrangement returns unlisted storable furniture to the inventory. An
explicit empty list clears storable furniture from the selected room.
The editor snapshot reports the usable grid dimensions, the world size of each
cell, and missing floor cells. Placement validation checks the full furniture
footprint against the native editor limit and live tile map before applying.
Read the operation status to confirm the saved positions and the disposition of
furniture returned to inventory.

### Island decoration shop

With the decoration shop open, `buy_island_commodity(commodity_id=..., quantity=...)`
buys the exact number of units of a shop commodity. A shop commodity ID differs
from the furniture configuration ID returned by `read_island_inventory`.
`read_island_stored_instances(furniture_id)` returns the stored instance IDs for
that furniture type. Pass one of those strings to `sell_island_instance(instance_id=...)`
to recycle that exact instance if the shop offers it for recycling.

Both methods return a receipt with a `request_id`. `confirmed` means the expected
instances and both wallet balances were observed. The receipt includes the stock
count and wallet before and after, expected wallet deltas, and the added or removed
instance IDs. `blocked` means the request did not submit a trade. When the receipt
reports `quantity_unavailable`, it also gives the current `max_quantity`.
`pending` and `unknown` require `read_island_shop_trade(request_id)` before the
caller can continue. `operation_not_found` from a status lookup alone does not
confirm that a timed-out request had no effect. A caller can supply its own
`request_id` (1–64 ASCII letters, digits, underscores or hyphens). The game Lua
session records submitted IDs across bridge reconnects and host reloads to prevent
duplicate submissions and blocks a new trade while a previous one is unresolved.

The `island_shop` RPC supports `command: buy` (`commodity_id`, `quantity`) and
`command: sell` (`instance_id`). Both take `request_id` and run `phase: prepare`
followed by `phase: commit` with the same parameters. `command: status` takes
`request_id`; `command: instances` takes `furniture_id`. The Python methods handle
the phases and poll the readback. The RPC returns the receipt under `result.island_shop`.
`command: page` identifies the player's island overview or decoration shop, and
`command: open` opens the shop from the island overview.

See `../docs/input-bridge-contract.md` for defaults and exact parameter semantics.
Long physical-style holds can invoke the game's own long-press handling; they are
not guaranteed to become a short click when released.

### Task bridge logs

The application session log contains `[BridgeRPC]` records. Match a request by
`connection` and `seq`. Each gesture, cancel and other command has a `send`
record before dispatch and a `reply` with the outcome. Replies may arrive out of
order when cancellation overlaps a gesture. A send with no reply has an unknown outcome.

For queries, the first `read` stores the observed game data. Later reads may
refer to `base_seq` and list the changed paths. A `repeat` refers to the same
arguments and observation at `same_as`; each sequence in the range has its own
start offset, duration, activity ID and frame counters in `samples`. Changes to
options, hand cards, turn counters and board cells are retained. The application
records these events during normal runs. Routine status probes from the settings
page do not join a task session.

Pending repeat samples are flushed on a different request, a failure, task
bridge close, or in batches of 32 or five seconds of active polling. An abrupt
process exit can lose the buffered tail. Raw pixels still travel in shared
memory, and the wire session credential stays out of the log.

### Deep Dive board snapshot

Call `resonance_pc.read_consciousness_deep_dive_board` from a PC Deep Dive task,
or run `tasks:consciousness_deep_dive_read_board_pc.yaml:consciousness_deep_dive_read_board_pc`
with bridge mode enabled and a board open. The returned schema is
`resonance_pc.deep_dive_board.v1`. `faces[n].rows[r][c]` uses JSON array offsets,
and the explicit `face`, `row` and `col` of objects use the client's 1-based
coordinates. Each face has `size` rows of `size` cells. A cell provides `type`
and, when present, its `event_template_id`, `type_id` and `event_id`.
`node_types` provides the client label for each observed type ID. Unknown event
types keep the raw event template ID. While the board is in transition, the
reader reports `deep_dive_board_busy`.

`turn` is captured with the board and includes the current plane index from the
client's `cfg.faceIndex`, plus used, total and remaining counts for rounds,
moves and rotations. The totals include the client's active action
bonuses. The move distance combines `cfg.initialDistance` and the current
`StepDistanceItem` bonus. The snapshot includes the baseline player quotas
and distance for later rounds, and the current enemy quotas after applying
`DecMonsterStepNum` and `DecMonsterSpinNum`. Remaining rounds follow the on-screen calculation
`GetMaxRoundNum() - stepNum`, bounded at zero for an exhausted deadline.
Pass `turn_only: true` to the same RPC for counters alone during a board
transition or a rotation preview.

Pass `controls_only: true` for `resonance_pc.deep_dive_controls.v1`. It returns
the player slot, active move destinations, rotation button names and their
resulting player faces, with camera-projected client pixel coordinates. Pending
selection is reported as `selected` for a move or `preview_face` for a rotation.
This reader is available for inspecting the visible controls.

`deep_dive_action` runs the current client's UI handlers for movement and layer
rotation on the Unity thread. It checks the map, player slot, plane and quotas
before selection and confirmation. Move selection uses the live move list, and
rotation confirmation checks the client's pending preview. The game handles the
confirmation and outcome normally.

`deep_dive_choice` reads the active event option, reward card or full-inventory
panel. The snapshot returns ordered IDs, availability, selected state and a
panel revision. Buff acquisition rows expose `recommended` from the same
strategy match that controls `Img_Recommend` in the client. Selection, confirmation and discarding an incoming item use
the original UI handlers. The host checks the panel revision and target before
input and accepts at most one confirmation or discard per panel instance.

The `deep_dive_interval` capability adds the plane interval, its four service
pages and their confirmation overlays. The bridge reports live dust balance,
eligibility, prices, recommendation flags and roster IDs. Each purchase uses
the game's own UI handlers. A change in the balance or candidate list changes
the revision. The runner checks the resulting balance and candidate state
before authorizing another purchase. Formation reads and commands carry the
same optional fixed roster and reserve-filling policy.

The `deep_dive_battle_retry` capability exposes the Deep Dive defeat page's
retry button and the confirmation prompt opened by that button. Both controls
are bound to the battle level and the current result. After confirmation the
bridge waits for a different result from the same battle after leaving the
settlement view.

The `deep_dive_shop` capability reads shop rows, recommendation flags and
purchase feedback. The runner confirms each purchase from the changed shop
state before selecting another item.

Deep Dive polls `cube.move` and `cube.event` when a task needs to identify the
event at a destination. Set `AURA_DEEP_DIVE_EVENT_TRACE=1` to also sample and
log protocol stages during ordinary choice reads. The diagnostic log includes
request coordinates, response codes, callback stages, event IDs and changes
to the turn, animation, reward and option panel state. The runner detaches
the trace when the bridge closes.

### Deep Dive native screens

The `deep_dive_screen` capability extends `deep_dive_choice` reads with
`include_screen: true`. It reports the active scene, selected node type and
player-turn flag. On the player board it also returns the current map ID and
turn counters, including the same inspiration count used by the client.

Opening, ordinary item feedback, event endings and final settlement expose
revision-checked choices. Final settlement includes its native outcome.
Deep Dive tasks save screenshots as diagnostic evidence.

## Build

Use PowerShell 7 from the repository root with CMake, Ninja and an x64 C++17
Windows compiler. LLVM-MinGW is supported:

```powershell
./plans/resonance_pc/bridge/tools/build.ps1 `
  -CMake 'C:/tools/cmake/bin/cmake.exe' `
  -Ninja 'C:/tools/ninja.exe' `
  -ToolchainBin 'C:/tools/llvm-mingw/bin'
```

For MSVC, run from its configured development environment and omit ToolchainBin.
Build and temporary output stay under repository `.pytest_tmp`. Installed runtime
files and third-party licenses go to `assets/input_bridge`, which the existing
release-plan assembler includes. CMake fetches pinned MinHook and nlohmann/json
versions during development; the installed runtime needs no network download.

## Version and lifecycle

Profiles match SHA256 of GameAssembly, UnityPlayer and IL2CPP metadata. Unsupported
updates fail closed. Adding a profile requires reviewing the native interfaces
behind its capability flags. The loader and bootstrap both embed these profiles
and must be rebuilt when a profile changes.

The `resonance-pc-3a658c13` and `resonance-pc-6b6f9189` profiles reuse the original
UnityPlayer binary. Static comparison found the same bridge-facing IL2CPP
exports, input wrappers and PlayerLoop layout in both builds. The existing
runtime checks still apply. The input and frame stream flags are enabled for
these builds based on that comparison. In-game input, frame capture and
game-specific features have yet to be verified.
The supplied files don't establish the game executable name or window title.
If either differs from the defaults, set the process name and title for the
installed client under `runtime.target` in the plan configuration.

The bootstrap owns the Unity hook entry points and the pipe server. The host
owns a frame snapshot and executes Unity operations on the main thread.
Pipe replies are bounded, session/sequence checked and pinned to the process
creation identity and host instance. Unknown outcomes are never replayed. Client process death
cancels owned input and restores background/focus behavior. Once a root task
and its readers finish, Aura stops frame production and closes the session and
the shared buffer. The host unloads after 30 seconds without a session. A
request for another host version drains an idle host before loading the new one.
A reinstall also reloads the same version on demand.
The bootstrap stops admitting calls and waits for every admitted call to return
before releasing the host module. The next bridge task loads the approved host.
The bootstrap remains mapped for the game's lifetime. Restart the game once
when migrating from a previously pinned bootstrap. Later host updates with the
same ABI take effect in the same game process.

The cache defaults to `%LOCALAPPDATA%/AuraResonance/input_bridge`.
`AURA_INPUT_BRIDGE_CACHE` can set the cache for the next bootstrap load.
`status` reports `host_state`, `host_hash`, `host_abi`, `host_instance` and
`lifecycle_error`. Future incompatible bootstrap changes require a game restart.

Current live qualification and limitations are in `../docs/input-bridge-native-results.md`.


### Internal combat bridge

The Plan's private combat actions can read the battle phase, energy, active hand,
captain, teams and optional piles, and submit supported native actions. A
submission is checked against subsequent game state or the native action log
before the scheme runner advances. A changed battle or active game autoplay
stops the runner.

This is internal Plan code. It has no task YAML or public action exports. The
shared buff budget can truncate detail. Check each unit's `buffs_complete`
when comparing its list with `buff_count`.
