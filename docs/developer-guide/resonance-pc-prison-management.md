# PC 整顿中心经营

桌面工作流提供一个默认关闭的「整顿中心自动经营」开关。独立工具保留原有日常经营和自定义环节，旧设置不会自动启用新的付费操作。货运、货运试算和恢复任务不会代为启动自动经营。

## 开启自动经营

1. 在「设置 → 游戏与启动」启用「使用桥接输入器」。让列车停靠在车站，回到列车主界面。
2. 在「工作流」勾选「整顿中心自动经营」，按需要调整步骤顺序。关闭该项保留已保存的进度。
3. 运行工作流。在历史记录查看等级、经验、疲劳、铁盟币净额、费用、在产事项和预计复查时间。

未满级时优先推进升级。达到当前客户端的 60 级后，目标切换为当前可用疲劳内的税后铁盟币净收益。程序按可核实的普通资源预算选择行动，可能行车、建设、消耗铁盟币、工票、库存货物、疲劳、澄明度和逮捕令。**正式任务按角色当前资源规划，开发实测的临时额度不会应用到用户账号。** 不使用桦石、付费刷新、疲劳药或订单请求书，不确认丢货。未签约的角色需要先在云岫桥基地确认首次合同并完成游戏引导。

每次只执行已重新核对的下一步。等待计时期间会保存进度并返回主界面，下一轮运行时再核对。任务不会自行创建定时器。为避免日结和交付回执混在一起，即将跨过国服 05:00 日结时会推迟可能跨日的一步。工作流只有在已返回主界面、没有未决写入和账本差额时才继续。

**进度位置**为运行目录下的 `user-data/prison/pc-<角色摘要>/state.json` 及同目录归档。账本按角色隔离。换包时一起迁移整个 `user-data`。中断后再次运行会先核实是否已提交。发现同一目标尚未对账时不会重发，也不要通过清空存档消除提示。现有旧库存如果无法确认历史成本，界面会列出待核实项目。预计收入、未交货品、预存款和实际收入分别核算。

自动任务引用为 `tasks:auto_prison_management_pc.yaml:auto_prison_management_pc`，输入为空。桌面派发前会复查开关和桥接状态。直接运行 CLI 即明确启动一次经营，也要求输入模式为 `bridge`。无须提供货物名单、执行阶段或预算参数。

[机制和规划依据](./resonance-pc-prison-auto-plan.md) · [目录与试算](./resonance-pc-prison-data.html) · [实现及验证记录](./resonance-pc-prison-acceptance.md)

## 独立工具和旧版参数

WPF 的「独立功能 → 整顿中心经营」及原 CLI 调用 `tasks:run_prison_management_pc.yaml:run_prison_management_pc`。以下手动参数只适用于这个入口。日常模式巡视开放车间并领取成品、查普通订单、盘点成品。交付上限默认是 0。要自动交付时，勾选可交商品、填写各自的保留量，并设置本轮交付上限。脚本会重新打开订单，核对当前拥有量减去需求量仍达到保留量后再交付。同名但数量不同的订单分别读取。

需要抓捕、采购、周订单、排产或设施管理时，在独立功能选择自定义环节，按下表配置有序的 `stages` 列表。两种模式都可独立保存配置。自定义环节遇到未完成的必需操作会保留此前结果，返回已能确认的起点并停止队列。

CLI 传入相同的 `management` 配置即可运行。以下配置允许交付至多一张尼龙晴雨伞订单，交完须至少保留 10 把。

```json
{
  "start_page": "main",
  "management": {
    "collect_products": true,
    "read_orders": true,
    "inventory": true,
    "allowed_products": ["尼龙晴雨伞"],
    "reserve_quantities": {"尼龙晴雨伞": 10},
    "max_deliveries": 1
  }
}
```

成品领取遇到仓满丢弃提示时，先取消并确认回到总览。如果本轮有符合条件的订单，脚本核对交付前后的成品仓占用量。仓容上限相同且占用确实下降时，才从被挡住的车间续领一次，随后巡完剩余车间。订单也可能消耗列车库存，此时成品仓占用并未下降，脚本记录部分完成；若已确认回到列车主界面，工作流可以继续。未确认的交付、未知页面或未能返回都会停止队列。

普通订单在点击交付前保存订单、库存、铁盟币和已占用额度。若进程中断，下次查单时会尝试同时核对订单变化、同商品库存和铁盟币奖励。若仍需人工核对，只读巡检可继续，配置了交付的工作流会暂停。在查单结果的 `delivery_recovery.pending.record_id` 取得记录 ID，玩家查实后可运行 `tasks:resolve_reforming_order_delivery_pc.yaml:resolve_reforming_order_delivery_pc`，传入 `record_id` 和 `outcome`（`delivered` 或 `not_delivered`）。这会结束中断的那一轮，下一轮按新额度开始。

## 用子任务组合一轮经营

`start_page` 可选 `main`（列车主界面）、`base_city`（云岫桥建筑页）、`overview`（普通监狱总览）、`profile`（头像菜单）。总任务会确认起点，每个经营阶段结束时检查是否回到总览，最后回到起点。抓捕从主界面开始，必须放第一项。包含取货时从主界面或云岫桥建筑页启动。由主界面启动时识别实际停靠站，在其他城市会跳过需停靠云岫桥的入住和取货，继续其余已配置环节。

`stages` 是有序列表，与 `management` 两者择一。每项的 `operation` 选择任务，`inputs` 对应子任务参数。相同操作可以重复列出，例如给两个不同房间安排生产。旧调用同时省略这两个字段时沿用入住、领取成品和盘点的顺序。下例先收成品、读取普通订单，再给已有人手的空工位排产。可以在独立工具页面编辑列表，或把整个对象保存为 CLI 的输入文件。

```json
{
  "start_page": "main",
  "stages": [
    {"operation": "collect_products"},
    {"operation": "read_orders"},
    {"operation": "schedule", "inputs": {"room_name": "1号生产车间", "recipe": "牛仔布", "duration_hours": 8}},
    {"operation": "inventory"}
  ]
}
```

在仓库根目录运行 `python cli.py run resonance_pc tasks:run_prison_management_pc.yaml:run_prison_management_pc --inputs-file prison-inputs.json`。分辨率沿用模板标定的 1280×720 客户区。

## 可调用环节

下表任务的标准引用是 `tasks:<任务键>.yaml:<任务键>`。从总览盘点成品使用 `tasks:prison_visit_pc.yaml:prison_visit_inventory_pc`。

| operation | 任务键 | 输入和完成条件 |
| --- | --- | --- |
| capture | capture_prisoners_visual_pc | 指定行动汇总 `route_id`、`max_sweeps`、`warrant_budget`，可设 `warrants_per_sweep`。按当前难度扫荡，分别记录逮捕令提交数和画面确认的抓获人数。 |
| inspect_people | inspect_prison_admission_pc（在 admit_prisoners_pc.yaml 内） | 查看在监人数、床位、候补总数和当前可见候补的姓名、特长，然后返回总览。 |
| admit | admit_prisoners_pc | 将已有候补囚犯办至容量上限。人数以选择页增减、入住反馈及最终画面核对。 |
| maintain_raw | maintain_raw_material_workshops_pc | 四类原料车间依次维护。空闲时按游戏最大额预存、补岗、沿用当前配方开工，生产中补替补。 |
| collect_raw | collect_prison_raw_pc | 指定原料 `room_name`。先读本批普通及额外产量、原料仓占用和上限。空间不足或读数不明确时保留待领产物。成功领取后核对剩余数量，仓满丢失提示只取消。 |
| staff | fill_product_workshop_staff_pc | `room_name` 支持 1、2 号生产车间。查看现有人员后用快速编队补工，保存后逐岗核对人数和位置。在产时只巡检，保留运行中的计划。 |
| collect_products | collect_product_workshops_pc | 识别 1～6 号的实际开放状态，领取各开放车间的成品。 |
| schedule | schedule_prison_product_pc | 指定 `room_name`、成品或配方名 `recipe`、游戏支持的 `duration_hours`。选择一处已配人且空闲的工位，回读产物图标和运行倒计时。 |
| verify_production | inspect_prison_production_receipts_pc | 指定与排产相同的房间、配方、时长，以及待核对的 `slots`。每岗用从 1 开始的 `row`、`column` 表示。连续读到目标产物和递减的倒计时后返回总览；回执保留每岗两次读数。 |
| read_orders | read_reforming_normal_orders_pc | 读取普通黑月订单的品名、需求量、拥有量及状态。 |
| deliver_orders | deliver_reforming_normal_orders_pc | `allowed_products` 选可交品名；`reserve_quantities` 为各品名保留数量；`max_deliveries` 限定本轮单数。 |
| weekly_orders | maintain_reforming_weekly_orders_pc | 按 `target_products` 定位，`accept_orders` 控制不可撤销的接单，`deliver_batches` 控制本轮总交付批数，`claim_rewards` 控制总奖励。可设置按品名的保留量。 |
| procurement | maintain_reforming_procurement_pc | `target_products` 指定产物，`max_starts` 和 `max_claims` 分别限制发起与领取次数。保留量按用于换购的材料名设置。 |
| facility | manage_prison_facility_pc | `room_name` 指定设施，默认 `operation: inspect`。财务中心可选 `top_up`、`auto_on`、`auto_off`。补款至上限，先比较 `coin_budget` 再核对确认框金额。电力、安保、餐厅、放风、探视可用 `upgrade`，设置 `target_level` 和 `coin_budget`，每次调用最多启动一级建设。研发、医务、禁闭、假释、转运支持查看当前页。 |
| inventory | prison_visit_inventory_pc | 可用 `goods` 筛选。只读取视口中完整显示的成品，不可见商品的数量保留为未知。 |
| withdraw | withdraw_product_warehouse_to_train_pc | 可用 `goods` 和 `quantity_threshold` 筛选当前可见成品。返回本轮实际取到的品名和数量。 |

任务返回的 `results` 按实际执行顺序保存各环节结果。`stopped_at` 指出中断环节，`page_after` 和 `returned_to_start` 记录最后确认的页面。遇到无法确认的提交或画面时不重复提交，已完成的阶段保留。对仅开始计时的建设，设施结果为 `building`。

## 从入住或开工的中断处继续

如果入住阶段在游戏签发凭证后中断、画面仍停留在凭证上，可调用 `tasks:admit_prisoners_pc.yaml:confirm_prison_admission_receipt_pc`。传入办理前记录的 `initial_count`（在监人数）、`capacity`（床位）、`available_count`（候补人数）和 `expected_admissions`（预计入住人数）。任务会核对凭证人数，再回读名册与总览。确认后可从配工环节续跑。

排产一旦返回 `submission_attempted=true` 但产物未确认，先用 `verify_production` 检查原工位，再决定后续空闲工位的任务。两个工人分别安排同一配方时，可配置两个 `schedule` 环节，每次只选一个已配人且空闲的工位。

本次两名候补实际分到 1 号车间左列的前两行。相同编制可用下面的自定义环节从入住跑到开工验收。若编制不同，按 `staff` 回读的位置调整最后一步的工位。

```json
[
  {"operation": "admit"},
  {"operation": "staff", "inputs": {"room_name": "1号生产车间"}},
  {"operation": "schedule", "inputs": {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2}},
  {"operation": "schedule", "inputs": {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2}},
  {"operation": "verify_production", "inputs": {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2,
    "slots": [{"row": 1, "column": 1}, {"row": 2, "column": 1}]}}
]
```

## 验证范围

2026-12-02 通过 CLI 和桌面工作流宿主在云岫桥账号分别运行日常经营，确认 1、2 号生产车间开放、其余四间锁定，本次可领成品为零。四张普通订单均缺货，其中两张尼龙晴雨伞分别需要 180 和 120。成品仓盘点为涤纶 20 件，仓容 20/50，随后返回列车主界面。分项实测读到了两名织造候补、四张采购卡，以及 20 级解锁周订单的提示。缝纫工具原料车间有 19,566 单位绣线待领，仓容 0/50，脚本在领取前停止并回到了列车主界面。

在 1 号车间申请 8 小时牛仔布排产时，脚本确认没有已配人员的工位，记录 `no_staff_assigned`，返回列车主界面。电力中心巡检读到设施 9 级、总电力 17,400、已用 7,950、额外供电 0。10 级建设费用显示为 `55k`，当前版本仅在界面显示精确费用且与等级配置、预算均吻合时提交建设。

随后在同一账号办理两名候补入住，实读名册、总览从 0/24 变为 2/24。1 号生产车间快速编队将两人分到左列第 1、2 行的缝纫机。选用已解锁的牛仔裤缝制法，每岗 2 小时，材料栏显示每岗需要牛仔布 2 份和绣线 2 份。首岗开工后从实机回执恢复流程，再派第二岗。独立复核读到两个工位的产物都是牛仔裤，剩余时间分别从 6,604 秒减至 6,601 秒、从 7,170 秒减至 7,167 秒。验收到开工，成品待计时结束后领取。

订单实际扣货发奖、交付腾仓后的续领、使用逮捕令、发起采购和设施升级仍需在相应账号状态下实测。回归使用实机截图、模拟输入和子进程硬退出验证相应分支。
