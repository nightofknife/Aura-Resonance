"""Exercise the shipped bridge's fixed UI programs with an offline Lua 5.3 fixture.

Optional development dependency: lupa. No client, user-data or native loader.
"""
from pathlib import Path
import re

import pytest

from plans.resonance_pc.src.services.prison import controls


lua53 = pytest.importorskip("lupa.lua53")
HOST = Path(__file__).resolve().parents[2] / "plans/resonance_pc/bridge/host"


def _programs():
    """Reassemble the literal fragments in the order used by the C++ host."""
    includes = {}
    for path in HOST.glob("prison_*.hpp"):
        includes.update(re.findall(r'inline constexpr auto (\w+) = R"lua\((.*?)\)lua";',
                                    path.read_text(encoding="utf8"), re.S))
    source = (HOST / "prison_scripts.cpp").read_text(encoding="utf8")
    for name in ("snapshot", "action"):
        body = source.split(f"const std::string prison_{name}_script = ", 1)[1].split(')lua";', 1)[0] + ')lua"'
        parts = re.findall(r'R"lua\((.*?)\)lua"|(\bprison_\w+)', body, re.S)
        yield "".join(includes[key] if key else text for text, key in parts)


SNAPSHOT, COMMAND = _programs()


class Scene:
    def __init__(self, panel):
        self.lua = lua53.LuaRuntime(register_eval=False, register_builtins=False)
        self.command = self.lua.compile(COMMAND)
        self.snapshot = self.lua.compile(SNAPSHOT)
        self.execute = self.lua.execute
        self.g = self.lua.globals()
        self.g.panel = self.panel = panel
        self.execute("""
            os, io, debug, require, loadfile, dofile, python = nil, nil, nil, nil, nil, nil, nil
            local function identity(x) return x end
            Json = {decode=identity, encode=identity}
            function table.count(t) local n=0;for _ in pairs(t) do n=n+1 end;return n end
            user={uid=7, server_id=3, gold=3000000}
            prison={lv=20, exp=0, margin=1900000}
            server={user_info=user,user_prison_info=prison}
            PlayerData={ServerData=server,GetFactoryData=function(_,id,type) return config[id] end}
            config={}
            PrisonData={roomIndex=1,GetPrisonCA=function()return {weekOrdercompleteNum=3}end}
            state={user=user,uid="7",realm="3",generation=1}
            TimeUtil={GetServerTimeStamp=function()return 100 end,GetNextWeekTime=function()return 200 end}
            UIManager={GetCurrentPanelURL=function()return panel end}
            function active(name)
                local view={self={IsNull=function()return false end,gameObject={activeInHierarchy=true}}}
                package.loaded[name..'/'..name..'View']=view
                return view
            end
            clicks={}
            function record(name) return function()table.insert(clicks,name)end end
        """)
        self.n = 0

    def send(self, cmd, **kwargs):
        self.n += 1
        req = dict(panel=self.panel, generation=1, request_id=f"{self.n:032x}", command=cmd)
        req.update(kwargs)
        result = self.command(self.lua.table_from(req, recursive=True), self.g.state)
        assert result["request_id"] == req["request_id"]
        if result["status"] == "sent":
            return "sent"
        assert result["status"] == "blocked" and result["reason"]
        return result["reason"]

    def read(self, section="panel"):
        data = self.snapshot(self.lua.table_from({"section": section}), self.g.state)
        assert data["status"] == "ready" and data["section"] == section
        return data

    @property
    def clicked(self):
        return list(self.g.clicks.values())


def test_order_slot_and_time_checked_inside_game_before_one_delivery():
    scene = Scene(controls.ORDER)
    scene.execute("""
        active('UIHYOrderStation')
        package.loaded['UIHYOrderStation/UIHYOrderStationDataModel']={curMenuTab=1}
        package.loaded['UIHYOrderStation/UIHYOrderStationController']={DeliverOrderClick=record("deliver")}
        package.loaded['UIHYOrderStation/PrisonHyOrderData']={orderIndex=4, IsOrderCanDeliver=function()return true end,
            orders={[4]={data={oid=86900097,refresh_ts=90},serverIndex=2}}}
        prices={{id=11400001,num=121257},{id=11400114,num=18},{id=11400119,num=900}}
        config[86900097]={requireItemList={{id=82900165,num=180}},rewardsList=prices}
        PrisonData.GetGoodsById=function()return 180 end
    """)
    params = dict(index=4, order_id=86900097, server_index="2", refresh_ts=90, goods_id=82900165, quantity=180,
                  terms={"coins": 121257, "xp": 18, "tickets": 900})
    scene.execute("prices[1].num=121256")
    assert scene.send("deliver", **params) == "order_rewards_changed"
    scene.execute("prices[1].num=121257;prices[4]={id=9999,num=1}")
    assert scene.send("deliver", **params) == "order_rewards_changed"
    scene.execute("prices[4]=nil")
    for k, v, expected in (("quantity", 60, "order_quantity_changed"), ("server_index", "0", "order_instance_changed"),
                           ("refresh_ts", 91, "order_instance_changed"), ("generation", 3, "account_changed"),
                           ("panel", controls.MAIN, "panel_changed")):
        assert scene.send("deliver", **{**params, k: v}) == expected
    assert scene.clicked == []
    for _ in range(2):
        outcome = scene.send("deliver", request_id="1" * 32, **params)
    assert outcome == "duplicate_request" and scene.clicked == ["deliver"]


def test_weekly_supply_deadline_and_quantity_before_confirmation():
    scene = Scene(controls.ORDER)
    scene.execute("""
        active('UIHYOrderStation')
        package.loaded['UIHYOrderStation/UIHYOrderStationDataModel']={curMenuTab=2}
        week={orderIndex=2,orders={[2]=86900006},deliverRecordOrders={},totalRewardCanGet=1,
              IsOrderLock=function()return false end,IsOrderCanDeliver=function()return true end,
              GetCompletedOrderNum=function()return 3 end}
        package.loaded['UIHYOrderStation/PrisonHyWeekOrderData']=week
        package.loaded['UIHYOrderStation/UIHYOrderStationController']={
            ClickWeekOrderSelect=record("accept preview"),ClickWeekOrderDeliver=record("batch preview"),
            ClickDeliverConfirm=record("batch submit"),ClickWeekOrderTotalReward=record("bonus")}
        config[86900006]={weekRequireProduction=1,weekRequireItemList={{id=82900232,totalNum=1200,perNum=60}},
            weekPerRewardsList={{id=11400001,num=77844},{id=11400114,num=15},{id=11400119,num=750}},
            weekTotalRewardsList={{id=11400001,num=59880},{id=11400114,num=75},{id=11400119,num=3750}}}
        config[1]={unlock=0}
        qty=1199
        PrisonData.GetGoodsById=function()return qty end
        GetText=function()return "order check" end
    """)
    order = dict(index=2, order_id=86900006, goods_id=82900232, total=1200, quantity=60,
                 terms={"coins": 77844, "xp": 15, "tickets": 750},
                 tail={"coins": 59880, "xp": 75, "tickets": 3750})
    for deadline in (200, 201):
        assert scene.send("weekly_accept", deadline=deadline, reserved_quantity=1200, **order) == "weekly_supply_changed"
        scene.g.qty = 1200
    assert not scene.clicked
    assert scene.send("weekly_accept", deadline=200, reserved_quantity=1200, **order) == "sent"
    scene.execute("week.deliverRecordOrders['86900006']=0;week.maxDeliverNum=1200;week.deliverNum=1200")
    params = dict(**order, batches=1, deadline=200)
    assert scene.send("weekly_deliver", progress=0, **dict(params, deadline=201)) == "weekly_supply_changed"
    assert scene.send("weekly_deliver", progress=0, **dict(params, tail={})) == "weekly_rewards_changed"
    assert scene.send("weekly_deliver", progress=60, **params) == "weekly_short"
    assert scene.send("weekly_deliver", progress=0, **params) == "weekly_quantity_changed"
    scene.execute("week.deliverNum=60")
    assert scene.send("weekly_deliver", progress=0, **params) == "sent"
    assert scene.send("weekly_bonus") == "sent"
    assert scene.clicked == ["accept preview", "batch preview", "batch preview", "batch submit", "bonus"]


def test_workshop_uses_upper_bound_when_actual_bonus_is_unknown():
    scene = Scene(controls.WORKSHOP)
    scene.execute("""
        active('UIPrisonMain')
        package.loaded['UIPrisonMain/UIPrisonMainViewFunction']={
            PrisonMain_Group_ProductionBtn_Btn_BatchGet_Click=record("collect")}
        config[84900040]={product=82900165,perNum=4}
        PrisonData.GetRoomProducts=function()return {['1']={formula_group_id=84900040,count=2}}end
        PrisonData.IsProductCanReceive=function()return true end
        PrisonData.GetProductWarehouseCapacity=function()return 32 end
        capacity=47
        PrisonData.GetProductWarehouseMaxCapacity=function()return capacity end
    """)
    params = dict(workshop=1, outputs={"82900165": 8})
    assert scene.send("collect_products", **params) == "storage_full"
    scene.g.capacity = 48
    assert scene.send("collect_products", workshop=1, outputs={"82900165": 7}) == "stock_changed"
    assert scene.send("collect_products", **params) == "sent"
    assert scene.clicked == ["collect"]


def test_only_safe_single_event_and_no_other_command_behind_its_modal():
    from plans.resonance_pc.src.services.prison.incidents import EVENT

    scene = Scene(controls.WORKSHOP)
    scene.execute("""
        active('UIPrisonMain')
        function UIManager:Open(k,p) active('UIPrisonerEvent');record("view")()end
        package.loaded['UIPrisonerEvent/UIPrisonerEventViewFunction']={
            PrisonerEvent_Btn_Dispose_Click=record("resolve"),PrisonerEvent_Btn_BG_Click=record("close")}
        event={eventType='Stop',fetterNum=37,prisonerId=12601139,healthNum=0,isPunish=false}
        package.loaded['UIPrisonerEvent/UIPrisonerEventDataModel']={eventCfg=event,cellIndex=1,roomIndex=1}
        person={personality_id=12601139}
        product={event_halo={},u_pid='pilot'}
        PrisonData.GetPrisoner=function()return person end
        PrisonData.GetCellProduct=function()return product end
        PrisonData.GetAccidentCfg=function()return event end
        PrisonData.IsAccidentHappen=function()return true end
        PrisonData.IsIllHappen=function()return false end
    """)
    params = dict(workshop=1, row=1, column=1, uid="pilot", event_id=37, single_event=True)
    assert scene.send("view_incident", **params) == "sent"
    # Engine still reports PrisonMain, but the visible event must take precedence.
    shown = scene.read()
    assert (shown.panel, shown.event_id, shown.event_position, shown.event_workshop) == (EVENT, 37, 1, 1)
    assert scene.send("back") == "panel_changed"
    params["panel"] = EVENT
    for obj, field, wrong in [(scene.g.event, "isPunish", True), (scene.g.event, "healthNum", -10),
                              (scene.g.person, "personality_id", 9), (scene.g.product, "u_pid", "someone-else")]:
        original = obj[field]
        obj[field] = wrong
        assert scene.send("resolve_event", **params) == "event_unsafe"
        obj[field] = original
    assert scene.send("resolve_event", **params) == "sent"
    assert scene.send("close_incident", panel=EVENT) == "sent"
    assert scene.clicked == ["view", "resolve", "close"]


def test_automatic_deposit_requires_exact_observed_transfer_before_opening_profile():
    scene = Scene(controls.PROFILE)
    scene.execute("""
        active('UIESC')
        prison.margin=1400000;prison.margin_switch=1
        PrisonData.GetPrisonCA=function()return {prisonCostPrice={{id=11400001,num=2000000}}}end
        package.loaded['UIESC/UIESCDataModel']={FuncShowList={{prefab='UI/Prison/Overview/Prison'}}}
        package.loaded['UIESC/UIESCViewFunction']={ESC_NewScrollGrid_BtnList_Group_Item_Btn_Func_Click=record("open")}
    """)
    for q in (0, 300000, 599999, 600001, 2000000):
        assert scene.send("open_overview", quantity=q) == "margin_change"
    assert scene.send("open_overview", quantity=600000) == "sent"
    scene.execute("prison.margin=1600000")
    assert scene.send("open_overview", quantity=600000) == "margin_change"
    assert scene.send("open_overview") == "sent"
    assert scene.clicked == ["open", "open"]


def test_schedule_rechecks_each_material_worker_programme_and_power_before_submit():
    scene = Scene(controls.PRODUCTION)
    scene.execute("""
        active('UIPrisonProductionEdit')
        prison.prison_backpack={crew={}}
        worker='crew'
        amount=2
        power=50
        model={CurRoomIndex=1,CurSelectFormulaId=84900040,CurSelectTimeIdx=1,SelectPosIndex={['1']=true},
               CheckUnlockFormula=function()return true end,GetWorkPrisonerUid=function()return worker end,
               IsWorkPlaceHasPlant=function()return busy end,GetGoodsNumById=function()return amount end}
        package.loaded['UIPrisonProductionEdit/UIPrisonProductionEditDataModel']=model
        package.loaded['UIPrisonProductionEdit/UIPrisonProductionEditViewFunction']={
          PrisonProductionEdit_Group_Bottom_Group_Programme_Group_Programme_Btn_Confirm_Click=record("schedule")}
        config[84900040]={perTime=60,perNum=4,electricityOccupation=50,programmeList={{count=2},{count=4}},
                         costList={{id=82900228,num=1},{id=82900244,num=1}}}
        PrisonData.GetCellProduct=function()return job end
        PrisonData.IsIllHappen=function()return ill end
        PrisonData.GetUsePower=function()return 8700 end
        PrisonData.GetCurPower=function()return 8700+power end
        PrisonData.GetProductWarehouseCapacity=function()return 42 end
        PrisonData.GetProductWarehouseMaxCapacity=function()return 100 end
    """)
    params = dict(workshop=1, row=1, column=1, uid="crew", recipe_id=84900040, duration_seconds=7200,
                  inputs={"82900228": 2, "82900244": 2}, reserve_quantity=16, power=50)
    for key, value, expected in [
        ("busy", True, "schedule_slot_changed"), ("ill", True, "schedule_slot_changed"),
        ("worker", "other", "schedule_slot_changed"), ("power", 49, "schedule_changed"),
        ("amount", 1, "materials_changed"),
    ]:
        original = scene.g[key]
        scene.g[key] = value
        assert scene.send("schedule", **params) == expected
        scene.g[key] = original
    for key, value, reason in [
        ("inputs", {"82900244": 2}, "materials_changed"), ("reserve_quantity", 60, "storage_full"),
        ("duration_seconds", 14400, "schedule_changed"),
    ]:
        assert scene.send("schedule", **{**params, key: value}) == reason
    assert scene.send("schedule", **params) == "sent"
    assert scene.clicked == ["schedule"]


def test_build_requires_configuration_power_and_only_the_exact_permitted_price_rows():
    scene = Scene(controls.BUILD)
    scene.execute("""
        active('UIPrisonBuildingUpgrade')
        prison.rooms={['87500018']={lv=1}}
        model={buildType=87500018,roomLvData={{config=87400098}},selectRoomId=87400098,
               UpgradeState={CanUpgrade=1},GetUpgradeState=function()return 1 end}
        package.loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeDataModel']=model
        package.loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeViewFunction']={
            PrisonBuildingUpgrade_Group_Right_Group_Upgrade_Group_CanBuild_Btn_Build_Click=record("upgrade")}
        config[87500018]={roomList={[2]={config=87400098}}}
        cost={{id=11400001,num=300000}}
        config[87400098]={roomLevel=2,lvUpCost=cost}
        power=true
        PrisonData.IsPowerEnoughToUpgrade=function()return power end
    """)
    params = dict(room_id=87500018, target_level=2, config_id=87400098, coins=300000, tickets=0)
    for setup, reason in [
        ("power=false", "cost_or_power_changed"),
        ("power=true;cost[1].num=300001", "cost_or_power_changed"),
        ("cost[1].num=300000;cost[2]={id=1001,num=1}", "unapproved_resource"),
        ("cost[2]=nil;model.selectRoomId=87400099", "selection_changed"),
        ("model.selectRoomId=87400098;prison.rooms['87500018'].lv=2", "upgrade_unavailable"),
    ]:
        scene.execute(setup)
        assert scene.send("upgrade", **params) == reason
    scene.execute("prison.rooms['87500018'].lv=1")
    assert scene.send("upgrade", **params) == "sent"
    assert scene.clicked == ["upgrade"]


def test_quest_receipt_requires_visible_and_claimable_instance():
    scene = Scene(controls.TASKS)
    scene.execute("""
        active('UIPrisonTask')
        package.loaded['UIPrisonTask/UIPrisonTaskDataModel']={questList={81001582},ReceiveReward=record("receive")}
        EnumDefine={EQuestState={Finish=2}}
        PlayerData.GetQuestState=function()return status end
        status=1
    """)
    assert scene.send("claim_task", quest_id=81001582) == "task_not_claimable"
    scene.g.status = 2
    assert scene.send("claim_task", quest_id=81001583) == "task_not_claimable"
    assert scene.send("claim_task", quest_id=81001582) == "sent"
    assert scene.clicked == ["receive"]


def test_transfer_selects_only_the_measured_two_pieces_at_the_base():
    scene = Scene(controls.WAREHOUSE)
    scene.execute("""
        active('UIPrisonWarehouse')
        server.user_home_info={station_info={is_arrived=2}}
        available=2
        items={{info={id=82900165},num=10}}
        m={ChangeGoods={{},{}},CurStation=83000017,GoodsPlaceType={Train=1,Product=2,Material=3},
           CurExchangeType=2,ExchangeType={MaterialAndTrain=1,ProductAndTrain=2},
           GetGoodsDataByType=function(src)assert(src==2);return items end,
           GetRemainSpaceByType=function(dest)assert(dest==1);return available end}
        package.loaded['UIPrisonWarehouse/UIPrisonWarehouseDataModel']=m
        package.loaded['UIPrisonWarehouse/UIPrisonWarehouseController']={
           ExchangeGoods=function(self,src,dest,idx,n)
               assert(idx==1 and n==2 and src==2 and dest==1)
               m.ChangeGoods[2]["82900165"]=-n;record("preview")()
           end,
           ReturnToMain=record("apply")}
    """)
    args = dict(source="product", destination="train", goods_id=82900165, quantity=2)
    for setup, expected in [
        ("m.InTravel=true", "transfer_unavailable"),
        ("m.InTravel=false;m.ChangeGoods[1].old=1", "warehouse_dirty"),
        ("m.ChangeGoods[1]={};available=1", "stock_changed"),
        ("available=2;items[2]=items[1]", "goods_ambiguous"),
    ]:
        scene.execute(setup)
        assert scene.send("withdraw", **args) == expected
    scene.execute("items[2]=nil")
    assert scene.send("withdraw", **args) == "sent"
    assert scene.send("withdraw", **args) == "warehouse_dirty"
    assert scene.clicked == ["preview", "apply"]


def test_snapshot_maps_real_order_fields_and_marks_unrecognized_rewards_as_unusable():
    scene = Scene(controls.ORDER)
    scene.execute("""
        active('UIHYOrderStation')
        package.loaded['UIHYOrderStation/UIHYOrderStationDataModel']={curMenuTab=1}
        package.loaded['UIHYOrderStation/PrisonHyOrderData']={orderIndex=1, GetRemainRefreshTime=function()return 0 end,
            orders={{data={oid=86900097,refresh_ts=90},serverIndex=2}}}
        prices={{id=11400001,num=121257},{id=11400114,num=18},{id=11400119,num=900}}
        config[86900097]={requireItemList={{id=82900165,num=180}},rewardsList=prices}
        PrisonData.GetGoodsById=function()return 180 end
    """)
    data = scene.read()
    item = data.orders[1]
    assert (item.uid, item.required, item.state) == ("2/90", 180, "deliverable")
    assert dict(item.terms) == {"coins": 121257, "tickets": 900, "xp": 18}
    scene.execute("prices[2].id=999")
    assert scene.read().orders[1].terms is False
    scene.execute("prices[2].id=11400114; prices[1].num=0")
    assert scene.read().orders[1].terms is False
    assert not scene.clicked


def test_snapshot_and_action_verify_the_same_role_and_generation_during_an_overlay():
    scene = Scene(controls.MAIN)
    scene.execute("""
        active('UIShowItem')
        package.loaded['UIShowItem/UIShowItemDataModel']={Data={{id=82900165,num=10}}}
        package.loaded['UIShowItem/UIShowItemViewFunction']={ShowItem_Btn_OK_Click=record('dismiss')}
    """)
    before = scene.read()
    assert before.reward_visible and before.rewards[1].num == 10
    assert scene.send("back") == "reward_open"
    assert scene.send("dismiss_reward", rewards=[{"id": 82900165, "num": 8}]) == "reward_changed"
    scene.execute("server.user_info={uid=8, server_id=3, gold=3000000}")
    assert scene.send("dismiss_reward", rewards=[{"id": 82900165, "num": 10}]) == "account_changed"
    after = scene.read()
    assert after.generation == before.generation + 1
    assert scene.send("dismiss_reward", rewards=[{"id": 82900165, "num": 10}]) == "account_changed"
    assert not scene.clicked


def test_real_sweep_stage_revalidates_clarity_limit_and_arrest_prompt_token():
    sweep, confirm = "UI/Common/BattleSkipTips", "UI/Prison/ArrestPrisoner/ArrestTips"
    scene = Scene(sweep)
    scene.execute("""
        active('UIBattleSkipTips')
        user.energy=40
        PlayerData.GetLevelPassBySelf=function()return true end
        PlayerData.BattleInfo={battleStageId=20101632}
        PlayerData.GetGoodsById=function()return {num=5}end
        config[20101632]={isSkipWin=true,energyEnd=40}
        package.loaded['UIBattle_Material/UIBattle_MaterialDataModel']={
            LevelConfig={id=60900004},LevelList={{levelId=20101632}},LeftIndex=1,
            CurrentNum=0,maxNum=32,CheckIsActive=function()return true end}
        package.loaded['UIBattleSkipTips/UIBattleSkipTipsViewFunction']={BattleSkipTips_Btn_Confirm_Click=record('sweep')}
        package.loaded['UIBattleSkipTips/UIBattleSkipTipsController']={
            CheckCanArrest=function()return true,3 end,GetPrisonerCellNum=function()return 3 end}
    """)
    args = dict(level_id=20101632, clarity=40, warrants=3)
    token = "4" * 32
    assert scene.send("capture", **dict(args, warrants=4)) == "sweep_changed"
    assert scene.send("capture", **dict(args, clarity=20)) == "sweep_changed"
    scene.g.user.energy = 39
    assert scene.send("capture", **args) == "sweep_changed"
    scene.g.user.energy = 40
    assert scene.send("capture", request_id=token, **args) == "sent"
    scene.g.panel = scene.panel = confirm
    scene.execute("""
        active('UIArrestTips')
        arrest={isSkip=true,arrestItem=11400265,maxNum=5,SetSelectNum=function(self,n)self.curSelectNum=n end}
        package.loaded['UIArrestTips/UIArrestTipsDataModel']=arrest
        package.loaded['UIArrestTips/UIArrestTipsViewFunction']={ArrestTips_Btn_Sale_Click=record("spend")}
    """)
    assert scene.send("confirm_capture", sweep_token="0" * 32, warrants=3) == "arrest_changed"
    assert scene.send("pick_warrants", sweep_token=token, warrants=4) == "arrest_changed"
    assert scene.send("pick_warrants", sweep_token=token, warrants=3) == "sent"
    scene.g.arrest.arrestItem = 11400001
    assert scene.send("confirm_capture", sweep_token=token, warrants=3) == "arrest_changed"
    scene.g.arrest.arrestItem = 11400265
    assert scene.send("confirm_capture", sweep_token=token, warrants=3) == "sent"
    assert scene.clicked == ["sweep", "spend"]


def test_procurement_needs_the_same_uid_goods_requirements_and_completion_time():
    scene = Scene(controls.resources.CARDS)
    scene.execute("""
        active("UIPurchaseOrder")
        prison.orders={x={purchase_ts=0,prison_oid=86900001}}
        package.loaded['UIPurchaseOrder/UIPurchaseOrderDataModel']={
            orderList={{uid='other',prison_oid=86900001},{uid='x',prison_oid=86900001}}}
        package.loaded['UIPurchaseOrder/UIPurchaseOrderViewFunction']={
            PurchaseOrder_NewScrollGrid_Order_Group_Item_Group_Show_Group_Defult_Btn_Buy_Click=record("start"),
            PurchaseOrder_NewScrollGrid_Order_Group_Item_Group_Show_Group_Finished_Btn_Get_Click=record("receive")}
        cfg={target=82900228,targetNum=150,costTime=7200,costList={{id=82900204,num=60}}}
        config[86900001]=cfg
        capacity=150
        PrisonData.GetGoodsById=function()return 60 end
        PrisonData.GetRawMaterialWarehouseCapacity=function()return 0 end
        PrisonData.GetRawMaterialWarehouseMaxCapacity=function()return capacity end
    """)
    data = scene.read()
    assert data.cards[2].uid == "x" and data.cards[1].order_id == data.cards[2].order_id
    params = dict(uid="x", index=2, order_id=86900001, goods_id=82900228, quantity=150,
                  duration_seconds=7200, inputs={"82900204": 60})
    assert scene.send("procurement_start", **dict(params, index=1)) == "card_changed"
    scene.g.capacity = 149
    assert scene.send("procurement_start", **params) == "procurement_capacity_changed"
    scene.g.capacity = 150
    scene.execute("cfg.costList[1].id=11400001")
    assert scene.send("procurement_start", **params) == "procurement_inputs_changed"
    scene.execute("cfg.costList[1].id=82900204")
    assert scene.send("procurement_start", **params) == "sent"
    scene.execute("prison.orders.x.purchase_ts=100")
    assert scene.send("procurement_claim", **params) == "procurement_not_ready"
    scene.execute("TimeUtil.GetServerTimeStamp=function()return 7300 end")
    assert scene.send("procurement_claim", **params) == "sent"
    assert scene.clicked == ["start", "receive"]


def test_raw_room_requires_exact_deposit_and_production_seconds_and_never_discards():
    scene = Scene(controls.resources.RAW)
    scene.execute("""
        active('UIMaterialProductionEdit')
        room={start_ts=0,formula_group_id=84900001}
        balance=10
        qty=4
        duration=3600
        m={RoomTypeId=87500017,RoomLevelCfg={prisonerNum=1},PlacedPrisonerList={'worker'},SelectFormulaId=84900001,
            FormulaList={{id=84900001}},IsInProduct=false,GetRoomData=function()return room end,
            CheckFormulaUnlock=function()return true end,CalPrisonerCost=function()return 75 end,
            GetStorageCoin=function()return balance end,CalExpectProductCountAndTime=function()return qty,duration end}
        package.loaded['UIMaterialProductionEdit/UIMaterialProductionEditDataModel']=m
        package.loaded['UIMaterialProductionEdit/UIMaterialProductionEditController']={OpenBatchPanel=record('preview'),
            TryStartProduct=record('start'),TryGetProduction=record('collect')}
        package.loaded['UIMaterialProductionEdit/UIMaterialProductionEditViewFunction']={
            MaterialProductionEdit_BuyTips_Group_Slider_Slider_Value_Slider=function(_,n)m.BatchNum=n end,
            MaterialProductionEdit_BuyTips_Btn_Sale_Click=record('deposit')}
        PrisonData.GetPrisonCA=function()return {prestoreCost={{id=11400001,num=2500000}}}end
        PrisonData.GetUsePower=function()return 0 end
        PrisonData.GetCurPower=function()return 100 end
        PrisonData.GetRawMaterialWarehouseCapacity=function()return 0 end
        PrisonData.GetRawMaterialWarehouseMaxCapacity=function()return 50 end
    """)
    params = dict(room_id=87500017, recipe_id=84900001, workers=1, cycle_cost=75, cycles=2,
                  duration_seconds=3600, power=100, reserve_quantity=8, quantity=4)
    assert scene.send("raw_deposit", amount=141, **params) == "prepayment_changed"
    assert scene.send("raw_deposit", amount=140, **params) == "sent"
    assert scene.read().raw_amount == 140
    assert scene.send("prepay_raw", amount=140, **params) == "sent"
    scene.g.balance = 150
    assert scene.send("prepay_raw", amount=140, **params) == "prepayment_changed"
    scene.g.qty = 5
    assert scene.send("maintain_raw", amount=0, **params) == "raw_duration_changed"
    scene.g.qty = 4
    assert scene.send("maintain_raw", amount=0, **params) == "sent"
    scene.execute("room.product_detail={normal=19566,extra=0}")
    assert scene.send("collect_raw", **dict(params, quantity=19566)) == "raw_capacity_changed"
    scene.execute("room.product_detail={normal=3,extra=1}")
    assert scene.send("collect_raw", **params) == "sent"
    assert scene.clicked == ["preview", "deposit", "start", "collect"]


def test_train_production_checks_machine_formula_maximum_batches_inventory_and_fatigue():
    scene = Scene(controls.SEWING)
    scene.execute("""
        active('UIHome_SewingMachine')
        user.move_energy=61
        user.space_info={now_train_goods_num=62}
        limit=300
        PlayerData.GetMaxTrainGoodsNum=function()return limit end
        PlayerData.GetGoodsById=function()return {num=17}end
        package.loaded['Common/HomeCommon']={GetMaxHomeEnergy=function()return 100 end}
        config[84900040]={condition={{id=85400146}}}
        config[85400146]={composeCondition={{id=11400039,num=2}},drawForm={{id=82900228,num=1},{id=82900244,num=1}},
                          draw={{id=82900165,numMin=8,numMax=8}},added={{id=82900165,numMax=6}}}
        package.loaded['UIHome_MachiningLathe/HomeMakeFurModel']={formulaGroupList={{id=84900040,isOwn=true}},
            FormulaIsUnLock=function()return true end,MaterialIsEnough=function()return true end,
            nowPormulaId=85400146,selectNum=17,maxCompoundNum=20,GetItemNumInPrisonMaterial=function()return 0 end}
        package.loaded['UIHome_SewingMachine/UIHome_SewingMachineViewFunction']={
            Home_SewingMachine_Img_Right_Group_Make_Btn_Start_Click=record("manufacture")}
    """)
    params = dict(index=1, formula_id=85400146, batches=17, fatigue=34, reserve_quantity=238,
                  inputs={"82900228": 17, "82900244": 17}, goods_id=82900165, quantity=136,
                  input_split={"82900228": {"train": 17}, "82900244": {"train": 17}})
    for key, value, expected in [
        ("batches", 21, "formula_locked"), ("formula_id", 85400145, "formula_locked"),
        ("fatigue", 33, "manufacture_changed"), ("reserve_quantity", 237, "train_output_changed"),
        ("inputs", {"82900228": 17}, "train_materials_changed"),
    ]:
        assert scene.send("manufacture", **{**params, key: value}) == expected
    scene.g.user.move_energy = 67
    assert scene.send("manufacture", **params) == "manufacture_changed"
    scene.g.user.move_energy = 61
    scene.g.limit = 265
    assert scene.send("manufacture", **params) == "train_storage_full"
    scene.g.limit = 266
    assert scene.send("manufacture", **params) == "sent"
    scene.execute("""
        server.user_home_info={station_info={sid=83000017,status=-1,is_arrived=2}}
        prison.raw_material={['82900228']={num=7}}
        local model=package.loaded['UIHome_MachiningLathe/HomeMakeFurModel']
        model.GetItemNumInPrisonMaterial=function(id)return id==82900228 and 7 or 0 end
        PlayerData.GetGoodsById=function(_,id)return {num=id==82900228 and 10 or 17}end
    """)
    assert scene.send("manufacture", **params) == "train_sources_changed"
    params["input_split"]["82900228"] = {"raw": 7, "train": 10}
    assert scene.send("manufacture", **params) == "train_storage_full"
    scene.g.limit = 273
    assert scene.send("manufacture", **params) == "sent"
    assert scene.clicked == ["manufacture", "manufacture"]


def test_market_confirmation_uses_exact_tray_tax_price_and_expiration():
    scene = Scene(controls.MARKET)
    scene.execute("""
        local view=active('UIHomeTrade')
        view.Group_Trade={self={IsActive=true}}
        config[83000017]={isExCity=false}
        server.user_home_info={station_info={sid=83000017}}
        offer={id=811,goodsId=82900165,newPrice=597,num=156,isActive=true,isLocal=false}
        m={StationId=83000017,TradeType={Buy=1},CurTradeType=2,TempGoodsList={},CurAcquisitionList={offer},
           GetMoney=function()return user.gold end,GetActivityGoodsTax=function()return 0 end,
           GetCanBuyOrSaleMaxNum=function()return 156 end,GetTax=function()return 0.07 end}
        package.loaded['UIHomeTrade/UITradeDataModel']=m
        package.loaded['UIHomeTrade/UITradeController']={
           SaleToTemp=function(self,row,n)
              m.TempGoodsList={{id=row.id,num=n}};m.TempCurTotalSalePrice=n*row.newPrice
              m.TempCurProfit=n*(row.newPrice-109);record('select')()
           end,ClearSale=function()m.TempGoodsList={};record('undo')()end}
        package.loaded['UIHomeTrade/UIHomeTradeViewFunction']={
           HomeTrade_Group_Trade_Group_Sell_Btn_Confirm_Click=record('sell')}
    """)
    args = dict(station_id=83000017, side="sell", goods_id=82900165, unit_price=597, quantity=8,
                amount=4503, listing_id=811, expires_at=110, selection="a" * 32)
    assert scene.send("select_goods", **dict(args, expires_at=100)) == "market_changed"
    scene.execute("config[83000017].isExCity=true")
    assert scene.send("select_goods", **args) == "foreign_currency_or_extra_tax"
    scene.execute("config[83000017].isExCity=false")
    assert scene.send("select_goods", **dict(args, unit_price=598)) == "market_offer_changed"
    assert scene.send("select_goods", **args) == "sent"
    assert scene.send("clear_selection", selection="b" * 32) == "market_cart_changed"
    assert scene.send("clear_selection", selection="a" * 32) == "sent"
    assert scene.send("select_goods", **args) == "sent"
    assert scene.send("sell", **dict(args, amount=4776)) == "sale_price_changed"
    assert scene.send("sell", **dict(args, quantity=9)) == "market_cart_changed"
    assert scene.send("sell", **args) == "sent"
    assert scene.send("sell", **args) == "market_cart_changed"
    assert scene.clicked == ["select", "undo", "select", "sell"]


def test_equipment_requires_same_machine_and_two_independent_bills():
    scene = Scene(controls.equipment.PANEL)
    scene.execute("""
        active('UIHomeUpgrade')
        state.upgrade={user=user,uid="owned",id=81300331}
        function parts()
            return {{id=11400001,num=500000},{id=11700001,num=2},{id=11700002,num=2},
                    {id=11700003,num=2},{id=11700004,num=2}}
        end
        m={curFurId=81300331,curFurUfid='owned',CostItems=parts()}
        package.loaded['UIHomeUpgrade/UIHomeUpgradeDataModel']=m
        package.loaded['UIHomeUpgrade/UIHomeUpgradeViewFunction']={
            HomeUpgrade_Img_UpgradeBG_Group_Btn_Btn_Upgrade_Click=record('upgrade')}
        config[81300331]={upgrade=81300381,upgradeCostList=parts()}
        PlayerData.GetGoodsById=function(_,id)return {num=id==11400001 and user.gold or 2}end
    """)
    args = dict(sewing_id=81300331, machine_id=81300381, coins=500000,
                materials={str(11700000 + i): 2 for i in range(1, 5)})
    for setup, error in [
        ("m.curFurUfid='other'", "machine_selection_changed"),
        ("m.curFurUfid='owned';m.CostItems[5].num=3", "machine_materials_changed"),
        ("m.CostItems=parts();config[81300331].upgradeCostList[4].num=1", "machine_materials_changed"),
        ("config[81300331].upgradeCostList=parts();m.CostItems[6]={id=1001,num=1}", "machine_materials_changed"),
    ]:
        scene.execute(setup)
        assert scene.send("upgrade_train", **args) == error
    scene.execute("m.CostItems=parts()")
    assert scene.send("upgrade_train", **args) == "sent"
    assert scene.send("upgrade_train", **args) == "machine_selection_changed"
    assert scene.clicked == ["upgrade"]


def test_fleet_shipment_checks_quantity_destination_formula_and_exact_confirmation():
    scene = Scene(controls.transit.PANEL)
    scene.execute("""
        active('UITransitCenter')
        config[11400001]={textIcon="coin"}
        config[83000001]={name="destination"}
        m={RouteList={{unlock=true,id=83000001,maxSpace=60,curSpace=0}},
           GetCanUseFleet=function()return 1 end,IsFleetFree=function(id)return id==1 end,
           ProductGoods={{info={id=82900165},num=60}},SelectMaterialGoodsSpace=0,SelectProductGoodsSpace=0,
           SelectRouteDistance=276,TransitGoodsCost=4,TransitTime=120}
        package.loaded['UITransitCenter/UITransitCenterDataModel']=m
        package.loaded['UITransitCenter/UITransitCenterController']={
            EnterTransGoods=function()end, SelectPickRoute=function(self,idx)m.CurSelectRouteId=m.RouteList[idx].id end,
            SwitchWarehouseTab=function(self,i)assert(i==2)end,
            ChooseTransGoods=function(self,idx,n)
                m.SelectProductGoodsSpace=n;m.SelectProductGoods={['82900165']={num=n}}
            end,ConfirmTransit=record('preview')}
        GetText=function()return '%s %d %d %s' end
    """)
    params = dict(index=1, source="product", route_id=83000001, fleet_uid="1", goods_id=82900165, quantity=60,
                  distance=276, seconds_per_100km=120, coins=662)
    assert scene.send("shipment_preview", **dict(params, fleet_uid="2")) == "fleet_unavailable"
    assert scene.send("shipment_preview", **dict(params, quantity=61)) == "fleet_unavailable"
    assert scene.send("shipment_preview", **params) == "sent"
    assert scene.send("transfer", **dict(params, coins=663)) == "transfer_cost_changed"
    assert scene.send("transfer", **dict(params, distance=275)) == "transfer_cost_changed"
    assert scene.send("transfer", request_id="a" * 32, **params) == "sent"
    scene.g.panel = scene.panel = "UI/Common/Prompt/Prompt"
    scene.execute("""
        local view=active('UIPrompt')
        text={text='other'}
        view.Group_Prompt={TextIcon_Prompt={gameObject={GetComponent=function()return text end}}}
        package.loaded['UIPrompt/UIPromptViewFunction']={Prompt_Btn_Confirm_Click=record('confirm')}
    """)
    assert scene.send("confirm_transfer", confirm_token="a" * 32) == "transit_prompt_changed"
    scene.execute("text.text='coin 662 60 destination'")
    assert scene.send("confirm_transfer", confirm_token="b" * 32) == "transit_prompt_changed"
    assert scene.send("confirm_transfer", confirm_token="a" * 32) == "sent"
    assert scene.clicked == ["preview", "confirm"]


def test_full_roster_and_waiting_list_fit_the_native_panel_limit():
    import json

    scene = Scene(controls.MAIN)
    scene.execute("""
        prison.prison_backpack={};prison.carrying_backpack={};prison.cell_front={['1']={}}
        local sick={}
        for i=1,248 do
            local uid=string.format("100000000000000000000%03d",i)
            local bag=i<=216 and prison.prison_backpack or prison.carrying_backpack
            bag[uid]={prisoner_id=86700041,personality_id=12601139,speciality_id=12601198,healthy=100,
                      imprisonment_ts=1798551805,days=10}
            if i<=216 then table.insert(sick,{u_pid=uid})end
        end
        PrisonData.GetIllPrisonerInCell=function()return sick end
        PrisonData.IsIllHappen=function()return true end
    """)
    data = scene.read("people")
    assert data.population == len(data.people) == len(data.sick_residents) == 216
    assert data.waiting_count == len(data.candidates) == 32

    def unpack(obj):
        if lua53.lua_type(obj) != "table":
            return obj
        if len(obj):
            return [unpack(obj[i]) for i in range(1, len(obj) + 1)]
        return {k: unpack(v) for k, v in obj.items()}

    payload = json.dumps(unpack(data), ensure_ascii=False, separators=(",", ":")).encode("utf8")
    assert len(payload) < 60 * 1024
