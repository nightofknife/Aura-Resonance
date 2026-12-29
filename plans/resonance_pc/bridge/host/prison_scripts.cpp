#include "prison.hpp"

#include "prison_work.hpp"
#include "prison_equipment.hpp"
#include "prison_incidents.hpp"
#include "prison_areas.hpp"
#include "prison_transit.hpp"
#include "prison_resources.hpp"
#include "prison_warehouse.hpp"
#include "prison_personnel.hpp"
#include "prison_sewing.hpp"
#include "prison_market.hpp"
#include "prison_orders.hpp"

namespace bridge {
// Game UI data only. The request selects a fixed projection, never a script or a path.
const std::string prison_snapshot_script = std::string(prison_panel) + prison_order_rewards + std::string(R"lua(
local request, state = ...
local section = Json.decode(request).section
local out = {schema='resonance_pc.prison_snapshot.v1', status='waiting', section=section}
local server = PlayerData and not PlayerData.visitMode and PlayerData.ServerData
local user = server and server.user_info
local prison = server and server.user_prison_info
local home = server and server.user_home_info
if type(user) ~= 'table' or not UIManager then return Json.encode(out) end
local uid = tostring(user.uid or '')
if not uid:match('^%d+$') or uid:match('^0+$') then return Json.encode(out) end
local function safe(f,...)
    if type(f) ~= 'function' then return nil end
    local ok,v=pcall(f,...)
    if ok then return v end
    return nil
end
local function count(t)
    if type(t)~='table' then return nil end
    local n=0
    for _ in pairs(t) do n=n+1 end
    return n
end
local function goods(id)
    local v=safe(PlayerData.GetGoodsById,PlayerData,id)
    return v and tonumber(v.num) or nil
end
out.account_id=uid
out.realm=tostring(user.server_id or user.server or '')
if state.user~=user or state.uid~=uid or state.realm~=out.realm then
    state.realm=out.realm
    state.user=user;state.uid=uid;state.generation=(state.generation or 0)+1
    state.requests={};state.cart=nil;state.departure=nil;state.topup=nil;state.shipment=nil;state.week=nil;state.contract=nil;state.fleet=nil;state.upgrade=nil
end
out.generation=state.generation
out.now=math.floor(TimeUtil:GetServerTimeStamp())
out.panel=prisonPanel() or ''
out.status='ready'
out.fatigue_max=safe((package.loaded['Common/HomeCommon'] or {}).GetMaxHomeEnergy)
out.train_limit=safe(PlayerData.GetMaxTrainGoodsNum,PlayerData)
out.train_used=(user.space_info or {}).now_train_goods_num
out.coins=tonumber(user.gold)
out.tickets=goods(11400119)
out.warrants=goods(11400265)
out.fatigue=tonumber(user.move_energy)
out.clarity=goods(11400006)
if type(prison)~='table' or not tonumber(prison.lv) or tonumber(prison.lv)<1 then
    out.reason='center_unavailable';return Json.encode(out)
end
out.contracted=true
local pd=PrisonData or package.loaded['UIPrisonMain/PrisonData'] or {}
out.level=tonumber(prison.lv)
out.xp=tonumber(prison.exp)
out.balance=tonumber(prison.margin)
out.population=count(prison.prison_backpack)
out.waiting_count=count(prison.carrying_backpack)
local station=home and home.station_info or {}
out.city_id=tonumber(station.sid)
out.arrived=station.is_arrived
out.station_status=station.status
local stationCA=out.city_id and safe(PlayerData.GetFactoryData,PlayerData,out.city_id,'HomeStationFactory')
out.city=stationCA and stationCA.name
out.at_base=out.city_id==83000017
local function config(id,t)
    if tonumber(id) then return safe(PlayerData.GetFactoryData,PlayerData,tonumber(id),t) end
end
local function owned(t,id)
    return type(t)=='table' and t[tostring(id)] or nil
end
local function collectMap(t)
    if type(t)~='table' then return nil end
    local m={}
    for k,v in pairs(t) do
        local id=tonumber(k)
        if id and id>=82900000 and id<83000000 then
            local n=type(v)=='table' and tonumber(v.num) or tonumber(v)
            if n==nil or n<0 then return nil end
            if n>0 then m[tostring(id)]=n end
        end
    end
    return m
end
-- Generated from the catalog's production, procurement and market inputs.
-- Keep remote station and market projections inside the 60 KiB per-panel limit.
local prisonGoods={
    [82900015]=true,[82900018]=true,[82900164]=true,[82900165]=true,[82900173]=true,
    [82900174]=true,[82900181]=true,[82900193]=true,[82900194]=true,[82900201]=true,
    [82900204]=true,[82900214]=true,[82900215]=true,[82900216]=true,[82900217]=true,
    [82900219]=true,[82900220]=true,[82900222]=true,[82900223]=true,[82900224]=true,
    [82900225]=true,[82900226]=true,[82900227]=true,[82900228]=true,[82900229]=true,
    [82900230]=true,[82900231]=true,[82900232]=true,[82900233]=true,[82900234]=true,
    [82900239]=true,[82900241]=true,[82900242]=true,[82900243]=true,[82900244]=true,
    [82900245]=true,[82900246]=true,[82900247]=true,[82900248]=true,[82900249]=true,
    [82900251]=true,[82900252]=true,[82900253]=true,[82900254]=true,[82900255]=true,
    [82900256]=true,[82900257]=true,[82900261]=true,[82900262]=true,[82900263]=true,
    [82900264]=true,[82900266]=true,[82900267]=true,[82900268]=true,[82900269]=true,
    [82900270]=true,[82900272]=true,[82900273]=true,[82900275]=true,[82900303]=true,
    [82900304]=true,[82900305]=true,[82900308]=true,
}
local function orderState()
    local normal=package.loaded['UIHYOrderStation/PrisonHyOrderData']
    local weekly=package.loaded['UIHYOrderStation/PrisonHyWeekOrderData']
    if normal and normal.orders then
        out.orders={}
        for index,r in ipairs(normal.orders) do
            local info=r.data
            local cfg=info and config(info.oid,'PrisonProcurementFactory')
            local req=cfg and cfg.requireItemList and cfg.requireItemList[1]
            local wait=tonumber(safe(normal.GetRemainRefreshTime,index))
            if req then
                local have=safe(pd.GetGoodsById,req.id)
                out.orders[#out.orders+1]={id=tonumber(info.oid),index=index,server_index=tostring(r.serverIndex),uid=tostring(r.serverIndex)..'/'..tostring(info.refresh_ts or 0),
                    goods_id=tonumber(req.id),required=req.num,owned=have,refresh_ts=tonumber(info.refresh_ts),
                    terms=orderRewards(cfg.rewardsList) or false,
                    refresh_at=wait and wait>0 and out.now+math.ceil(wait) or nil,
                    state=(wait and wait>0) and 'refreshing' or (have and have>=req.num) and 'deliverable' or 'insufficient'}
            end
        end
        out.order_index=normal.orderIndex
    end
    if weekly and weekly.orders and next(weekly.orders) then
        out.weekly={}
        for j,v in ipairs(weekly.orders) do
            local id=tonumber(v)
            local cfg=config(id,'PrisonProcurementFactory')
            local req=cfg and cfg.weekRequireItemList and cfg.weekRequireItemList[1]
            if req then
                local n=tonumber((weekly.deliverRecordOrders or {})[tostring(id)])
                local finished=n and n>=req.totalNum
                out.weekly[#out.weekly+1]={index=j,id=id,goods_id=tonumber(req.id),batch=req.perNum,total=req.totalNum,
                    terms=orderRewards(cfg.weekPerRewardsList) or false,tail=orderRewards(cfg.weekTotalRewardsList) or false,
                    progress=n or 0,owned=safe(pd.GetGoodsById,req.id),state=finished and 'complete' or n and 'accepted' or 'unaccepted'}
            end
        end
        out.weekly_index=weekly.orderIndex
        out.weekly_completed=safe(weekly.GetCompletedOrderNum)
        out.weekly_bonus_claimable=weekly.totalRewardCanGet==1
        out.weekly_tail_combined=true
        local clock=safe(TimeUtil.GetNextWeekTime,TimeUtil,1,5)
        if clock and clock>out.now and clock<=out.now+604800 then out.weekly_deadline=math.floor(clock) end
    end
end
if section=='production' then
    out.prepaid={};out.raw_rooms={};out.workshops={}
    for k,v in pairs(prison.raw_material_workshops or {}) do
        local product=v.product_detail or {}
        out.prepaid[tostring(k)]=v.gold
        out.raw_rooms[tostring(k)]={recipe_id=tonumber(v.formula_group_id),workers=count(v.u_pid_list),
            backups=count(v.pre_u_pid_list),collectable=(product.normal or 0)+(product.extra or 0)+(product.buff or 0),
            cost=product.cost_gold,start_ts=v.start_ts,initial_gold=v.start_gold,pre_receive_ts=v.pre_receive_ts,
            worker_ids=v.u_pid_list,backup_ids=v.pre_u_pid_list}
    end
    for k,v in pairs(prison.workshops_front or {}) do
        local workers={index=tonumber(k),slots={},leader=owned(prison.workshops_master,k)}
        local plant=owned(prison.workshops_product_plant,k) or {}
        local machine=owned(prison.workshops_furniture,k) or {}
        local plan=tostring(owned(prison.workshops_programme,k) or 1)
        for j,word in pairs(v) do
            local pos=tonumber(j)
            if pos and pos>=1 and pos<=18 then
                local mid=owned(owned(machine,j),plan)
                local fid=mid and owned(prison.furniture,mid)
                local furniture=fid and config(fid.id,'HomeFurnitureFactory')
                local prod=owned(plant,j)
                local uid=tostring(word or '')
                local s={column=math.floor((pos-1)/3)+1,row=(pos-1)%3+1,uid=uid,level=furniture and furniture.Level,
                         state=uid=='' and 'empty' or 'idle'}
                if prod then
                    s.recipe_id=tonumber(prod.formula_group_id)
                    s.finish_at=safe(pd.GetProductFinishTime,tonumber(k),pos)
                    s.count=prod.count
                    s.start_ts=prod.start_ts
                    s.event=safe(pd.IsAccidentHappen,tonumber(k),pos)
                    s.ill=safe(pd.IsIllHappenInProduct,tonumber(k),pos)
                    local ready=safe(pd.IsProductCanReceive,tonumber(k),pos)
                    s.state=s.event and 'event' or ready and 'ready' or 'running'
                    local cfg=config(s.recipe_id,'ProductionFactory')
                    if ready and cfg and prod.count then
                        local detail=prod.product_detail
                        local n=detail and ((detail.normal or 0)+(detail.extra or 0)+(detail.buff or 0)) or 0
                        s.collectable=n>0 and n or cfg.perNum*prod.count
                        s.exact=n>0
                    end
                end
                workers.slots[#workers.slots+1]=s
            end
        end
        table.sort(workers.slots,function(a,b) return (a.column*3+a.row)<(b.column*3+b.row) end)
        out.workshops[#out.workshops+1]=workers
    end
    table.sort(out.workshops,function(a,b) return a.index<b.index end)
end
if section=='people' then
    local function list(bag)
        local rows={}
        for k,v in pairs(bag or {}) do
            local uid=tostring(k)
            local leave=v.imprisonment_ts and v.days and v.imprisonment_ts+v.days*86400
            local state='idle'
            if safe(pd.IsPrisonerInMedicalRoom,uid) or safe(pd.IsIllHappen,uid) then state='sick'
            elseif safe(pd.IsPrisonerInDetentionRoom,uid) then state='detained'
            elseif safe(pd.IsPrisonerInProductRoom,uid) or safe(pd.IsPrisonerInMaterialRoom,uid)
                or safe(pd.IsPrisonerInMaterialRoomPreList,uid) then state='working' end
            rows[#rows+1]={uid=uid,id=tonumber(v.prisoner_id),speciality=tonumber(v.speciality_id),
                 personality=tonumber(v.personality_id),health=v.healthy,state=state,leave_at=leave,days=v.days}
        end
        table.sort(rows,function(a,b) return a.uid<b.uid end)
        return rows
    end
    out.people=list(prison.prison_backpack)
    out.candidates=list(prison.carrying_backpack)
end
if section=='supply' then
    out.stock={raw=collectMap(prison.raw_material),product=collectMap(prison.product),train=collectMap(home and home.warehouse)}
    out.formulas={}
    for _,v in pairs(server.formula_items or {}) do
        local n=tonumber(v)
        if n and n>=11400270 and n<11400400 then out.formulas[#out.formulas+1]=n end
    end
    out.procurement={}
    for uid,v in pairs(prison.orders or {}) do
        local cfg=config(v.prison_oid,'PrisonProcurementFactory')
        local finish=(v.purchase_ts or 0)>0 and cfg and v.purchase_ts+cfg.costTime or 0
        out.procurement[#out.procurement+1]={uid=tostring(uid),id=tonumber(v.prison_oid),finish_at=finish,
            state=finish==0 and 'available' or finish>out.now and 'working' or 'claimable'}
    end
    table.sort(out.procurement,function(a,b) return a.uid<b.uid end)
    orderState()
    local sewing={['81300331']=1,['81300381']=2,['81300382']=3}
    for _,v in pairs(home and home.furniture or {}) do
        local l=sewing[tostring(v.id)]
        if l then out.train_level=math.max(out.train_level or 0,l) end
    end
    out.compound_level=home and home.compound_lv
    out.train_basis={}
    for k,item in pairs(home and home.warehouse or {}) do
        if type(item)=='table' and tonumber(k) and item.avg_price~=nil and item.num and item.num>0 then
            out.train_basis[tostring(k)]=tonumber(item.avg_price)
        end
    end
end
local reward=package.loaded['UIShowItem/UIShowItemView']
local root=reward and reward.self
out.reward_visible=root and not root:IsNull() and root.gameObject.activeInHierarchy or false
)lua") + prison_work_snapshot + prison_orders_snapshot + prison_equipment_snapshot + prison_incidents_snapshot + prison_areas_snapshot + prison_transit_snapshot + prison_resources_snapshot + prison_warehouse_snapshot + prison_personnel_snapshot + prison_sewing_snapshot + prison_market_snapshot + R"lua(
if section=='panel' then
    if out.reward_visible then
        out.rewards={}
        for _,q in ipairs((package.loaded['UIShowItem/UIShowItemDataModel'] or {}).Data or {}) do
            out.rewards[#out.rewards+1]={id=tonumber(q.id),num=tonumber(q.num)}
        end
    end
    local edit=package.loaded['UIPrisonEdit/UIPrisonEditDataModel']
    if edit and out.panel=='UI/Prison/Manage/PrisonEdit' then
        local c=package.loaded['UIPrisonEdit/UIPrisonEditController']
        local j=edit.CurSelectWorkerIndex
        local machine=j and safe(edit.GetWorkMachineInfo,edit.CurRoomIndex,j)
        local ca=machine and config(machine.id,'HomeFurnitureFactory')
        out.edit_dirty=next(edit.roomEditDirty or {})~=nil
        out.selected_slot=tonumber(j)
        out.machine_level=ca and tonumber(ca.Level)
        out.machine_id=ca and tonumber(ca.upgrade)
        out.prices=ca and ca.upgradeCostList
        out.machine_can_upgrade=safe(c.CanUpgradeMachine,c)
        out.edit_workshop=tonumber(edit.CurRoomIndex)
    end
    local m=package.loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeDataModel']
    if m and out.panel=='UI/Prison/PrisonBuildingUpgrade/PrisonBuildingUpgrade' then
        out.room_id=tonumber(m.buildType)
        out.config_id=tonumber(m.selectRoomId)
        local cfg=config(m.selectRoomId,'PrisonRoomFactory')
        out.target_level=cfg and cfg.roomLevel
        out.prices=cfg and cfg.lvUpCost
        for idx,row in pairs(m.roomLvData or {}) do
            if type(row)=='table' and tonumber(row.config)==out.config_id then
                out.selected_index=idx
                out.can_upgrade=safe(m.GetUpgradeState,idx)==m.UpgradeState.CanUpgrade
            end
        end
    end
    local lv=package.loaded['UIPrisonLevel/UIPrisonLevelDataModel']
    out.selected_level=lv and lv.CurSelectLevel
    local m1=package.loaded['UIPrison/UIPrisonDataModel']
    out.focus=m1 and m1.focus
    out.focus_id=m1 and m1.selectTypeId
    out.workshop=pd.roomIndex
    local q=package.loaded['UIPrisonTask/UIPrisonTaskDataModel']
    if out.panel=='UI/Prison/PrisonTask/PrisonTask' then out.task_list=q and q.questList end
    local view=package.loaded["UIHYOrderStation/UIHYOrderStationDataModel"]
    out.order_tab=view and view.curMenuTab
    local raw=package.loaded['UIMaterialProductionEdit/UIMaterialProductionEditDataModel']
    if raw then out.raw_id=tonumber(raw.RoomTypeId) end
end
if section=='summary' then
    out.rooms={}
    for k,v in pairs(prison.rooms or {}) do
        local m=package.loaded['UIPrison/UIPrisonDataModel'] or {}
        local left=safe(m.GetRoomBuildRemainTime,tonumber(k))
        out.rooms[tostring(k)]={level=v.lv,start_ts=v.start_ts,finish_at=left and left>0 and out.now+left or 0}
    end
    -- The first level is offered from a locked room only if the actual
    -- overview confirms that its level prerequisite has been reached.
    local overview=package.loaded['UIPrison/UIPrisonDataModel']
    if overview and overview.RoomStatus and type(prison.rooms)=='table' then
        for _,id in ipairs({87500001,87500002,87500003,87500004,87500010,87500012,87500014,
                            87500015,87500016,87500017,87500018,87500019,87500020,87500021}) do
            if not owned(prison.rooms,id) and safe(overview.GetRoomStatus,id)==overview.RoomStatus.Lock then
                local ca=config(id,'PrisonRoomTypeFactory')
                local first=ca and ca.roomList and ca.roomList[1]
                local gate=first and safe(overview.GetBuildLockStatus,id,first.config)
                if gate and gate.levelCanOpen then
                    out.rooms[tostring(id)]={level=0,finish_at=0,can_upgrade=true,construction=true}
                end
            end
        end
    end
    out.claimed_levels=prison.lv_reward
    out.power_used=safe(pd.GetUsePower)
    out.power_limit=safe(pd.GetCurPower)
    out.quests={};out.claimed_quests={}
    local states=EnumDefine.EQuestState
    local shown=safe(pd.GetShowQuest)
    if type(shown)=='table' then
        for _,q in ipairs(shown) do
            local id=type(q)=='table' and q.id or q
            local st=safe(PlayerData.GetQuestState,id)
            local row=server.quests and owned(server.quests.branch_quests,id)
            if st==states.Receive then
                out.claimed_quests[#out.claimed_quests+1]=tonumber(id)
            elseif st~=nil and st~=states.Lock then
                out.quests[#out.quests+1]={id=tonumber(id),state=st==states.Finish and 'claimable' or 'active',progress=row and row.pcnt}
            end
        end
    end
    out.raw_limit=safe(pd.GetRawMaterialWarehouseMaxCapacity)
    out.raw_used=safe(pd.GetRawMaterialWarehouseCapacity)
    out.product_limit=safe(pd.GetProductWarehouseMaxCapacity)
    out.product_used=safe(pd.GetProductWarehouseCapacity)
    out.auto_top_up=prison.margin_switch
    out.attributes={safety=prison.safety,stability=prison.stability,hygiene=prison.hygiene,obedience=prison.obedience}
end
return Json.encode(out)
)lua";
const std::string prison_action_script = std::string(prison_panel) + prison_order_rewards + std::string(R"lua(
local request,state=...
local a=Json.decode(request)
local panel=prisonPanel()
local server=PlayerData and not PlayerData.visitMode and PlayerData.ServerData
local user=server and server.user_info
local p=server and server.user_prison_info
local pd=PrisonData or package.loaded['UIPrisonMain/PrisonData']
local function result(status,reason)
    return Json.encode({schema='resonance_pc.prison_action.v1',request_id=a.request_id,status=status,reason=reason,panel=panel})
end
local function block(why) return result('blocked',why) end
if not user or state.user~=user or state.generation~=a.generation or state.uid~=tostring(user.uid)
    or state.realm~=tostring(user.server_id or user.server or '')
    or not p or not pd then return block('account_changed') end
if panel~=a.panel then return block('panel_changed') end
state.requests=state.requests or {}
for _,key in ipairs(state.requests) do
    if key==a.request_id then return block('duplicate_request') end
end
state.requests[#state.requests+1]=a.request_id
if #state.requests>128 then table.remove(state.requests,1) end
local cmd=a.command
local overview='UI/Prison/Overview/Prison'
local tasks='UI/Prison/PrisonTask/PrisonTask'
local levels='UI/Prison/Overview/PrisonLevel/PrisonLevel'
local building='UI/Prison/PrisonBuildingUpgrade/PrisonBuildingUpgrade'
local physical='UI/Prison/Main/PrisonMain'
local edit='UI/Prison/Manage/PrisonEdit'
local production='UI/Prison/PrisonerProduction/PrisonProductionEdit'
local loaded=package.loaded
local function active(name)
    local view=loaded[name..'/'..name..'View']
    local root=view and view.self
    return root and not root:IsNull() and root.gameObject.activeInHierarchy
end
local function promptMatches(mark)
    if panel~='UI/Common/Prompt/Prompt' or not active('UIPrompt') or mark.user~=user
        or mark.id~=a.confirm_token or not mark.text or math.abs(TimeUtil:GetServerTimeStamp()-mark.created)>30
        then return false end
    local view=loaded['UIPrompt/UIPromptView']
    local text=view.Group_Prompt.TextIcon_Prompt.gameObject:GetComponent('Text')
    return text and text.text==mark.text
end
local function has(t,n)
    for _,v in ipairs(t or {}) do if tonumber(v)==n then return true end end
    return false
end
local function slotIndex()
    if type(a.row)=='number' and type(a.column)=='number' and a.row>=1 and a.row<=3 and a.column>=1 and a.column<=6
        and a.row%1==0 and a.column%1==0 then return (a.column-1)*3+a.row end
end
local function price(items)
    local coins,tickets=0,0
    for _,q in pairs(items or {}) do
        if tonumber(q.id)==11400001 then coins=coins+q.num
        elseif tonumber(q.id)==11400119 then tickets=tickets+q.num
        else return false end
    end
    return coins==a.coins and tickets==a.tickets and coins>=0 and tickets>=0 and tonumber(user.gold)>=coins
        and (tickets==0 or PlayerData:GetGoodsById(11400119).num>=tickets)
end
local function open(url,args)
    if args then UIManager:Open(url,Json.encode(args)) else UIManager:Open(url) end
end
if cmd=='dismiss_reward' then
    local m=loaded['UIShowItem/UIShowItemDataModel']
    local v=loaded['UIShowItem/UIShowItemViewFunction']
    if not active('UIShowItem') or not m or not m.Data or not v or not a.rewards or #a.rewards==0 or
        #m.Data~=#a.rewards then return block('reward_changed') end
    for i,item in ipairs(m.Data) do
        if tonumber(item.id)~=a.rewards[i].id or tonumber(item.num)~=a.rewards[i].num then return block('reward_changed') end
    end
    v.ShowItem_Btn_OK_Click()
elseif active('UIShowItem') then return block('reward_open')
elseif cmd=='back' then
    if panel==overview then
        if not active('UIPrison') or loaded['UIPrison/UIPrisonDataModel'].focus then return block('focused') end
        loaded['UIPrison/UIPrisonViewFunction'].Prison_Group_CommonTopLeft_Btn_Return_Click()
    elseif panel==physical then loaded['UIPrisonMain/UIPrisonMainViewFunction'].PrisonMain_Group_CommonTopLeft_Btn_Return_Click()
    elseif panel==edit then
        if next(loaded['UIPrisonEdit/UIPrisonEditDataModel'].roomEditDirty or {}) then return block('edits_pending') end
        loaded['UIPrisonEdit/UIPrisonEditViewFunction'].PrisonEdit_Group_CommonTopLeft_Btn_Return_Click()
    elseif panel==tasks then loaded['UIPrisonTask/UIPrisonTaskViewFunction'].PrisonTask_Group_CommonTopLeft_Btn_Return_Click()
    elseif panel==levels then UIManager:GoBack()
    elseif panel==building then loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeViewFunction'].PrisonBuildingUpgrade_Group_CommonTopLeft_Btn_Return_Click()
    else return block('return_source_changed') end
elseif panel=='UI/MainUI/ESC' and active('UIESC') then
    local v=loaded['UIESC/UIESCViewFunction']
    if cmd=='close_profile' then v.ESC_Btn_Close_Click()
    else
        local target=cmd=='open_overview' and overview or
            cmd=='open_machining' and 'UI/Home_MachiningMenu/Home_MachiningMenu' or
            cmd=='open_stages' and 'UI/StageQuest/StageQuest' or nil
        if cmd=='open_overview' then
            local amount=0
            if p.margin_switch==1 then
                local limit
                for _,q in pairs(pd.GetPrisonCA().prisonCostPrice) do
                    if tonumber(q.id)==11400001 then limit=q.num end
                end
                if not limit or not p.margin then return block('margin_unknown') end
                if p.margin<math.floor(limit*0.8) then amount=math.min(user.gold,limit-p.margin) end
            end
            if amount~=(a.quantity or 0) then return block('margin_change') end
        end
        local index=nil
        for j,row in ipairs(loaded['UIESC/UIESCDataModel'].FuncShowList or {}) do
            if target and row.prefab==target then index=j end
        end
        if not index then return block('menu_locked') end
        v.ESC_NewScrollGrid_BtnList_Group_Item_Btn_Func_Click(nil,tostring(index))
    end
)lua") + prison_incidents_actions + prison_areas_actions + R"lua(
elseif panel==overview and active('UIPrison') then
    local m=loaded['UIPrison/UIPrisonDataModel']
    if cmd=='open_tasks' then open(tasks,{stationId=83000017})
    elseif cmd=='open_levels' then open(levels)
    elseif cmd=='open_build' then
        local room=a.room_id
        if not tonumber(room) or not p.rooms or not ((room>=87500001 and room<=87500004) or
            room==87500010 or room==87500012 or (room>=87500014 and room<=87500021)) then
            return block('room_unavailable') end
        if not p.rooms[tostring(room)] then
            local first=PlayerData:GetFactoryData(room,'PrisonRoomTypeFactory').roomList[1]
            local gate=m.GetBuildLockStatus(room,first.config)
            if m.GetRoomStatus(room)~=m.RoomStatus.Lock or not gate or not gate.levelCanOpen then
                return block('room_unavailable') end
        end
        open(building,{buildType=room})
    elseif cmd=='room' then
        local r=tonumber(a.room_id)
        if not r or not ((r>=87500005 and r<=87500011) or (r>=87500014 and r<=87500021)) then return block('room_unavailable') end
        if not p.rooms[tostring(r)] and not PlayerData:GetFactoryData(r,'PrisonRoomTypeFactory').isInitial then
            return block('room_unavailable')
        end
        m.OpenRoomUI(r)
    elseif cmd=='workshop' then
        if not p.workshops_front[tostring(a.workshop)] then return block('room_unavailable') end
        m.OpenProductRoom(a.workshop, a.workshop==1 and 87500013 or 87500020+a.workshop)
    else return block('overview_command_unknown') end
elseif panel==physical and active('UIPrisonMain') and tonumber(pd.roomIndex)==a.workshop then
    local v=loaded['UIPrisonMain/UIPrisonMainViewFunction']
    if cmd=='open_work_edit' then v.PrisonMain_Group_ProductionBtn_Btn_PrisonEdit_Click()
    elseif cmd=='production_page' then v.PrisonMain_Group_ProductionBtn_Btn_PrisonProduct_Click()
    elseif cmd=='collect_products' then
        local total,seen=0,{}
        for j,prod in pairs(pd.GetRoomProducts(a.workshop) or {}) do
            if pd.IsProductCanReceive(a.workshop,tonumber(j)) then
                local cfg=PlayerData:GetFactoryData(tonumber(prod.formula_group_id),'ProductionFactory')
                local detail=prod.product_detail
                local n=detail and ((detail.normal or 0)+(detail.extra or 0)+(detail.buff or 0)) or 0
                local exact=n>0
                if not exact then n=cfg.perNum*prod.count end
                total=total+n*(exact and 1 or 2)
                local key=tostring(cfg.product)
                seen[key]=(seen[key] or 0)+n
            end
        end
        if total<=0 or not a.outputs or table.count(a.outputs)~=table.count(seen)
            or pd.GetProductWarehouseCapacity()+total>pd.GetProductWarehouseMaxCapacity() then return block('storage_full') end
        for id,n in pairs(seen) do if a.outputs[id]~=n then return block('stock_changed') end end
        v.PrisonMain_Group_ProductionBtn_Btn_BatchGet_Click()
    else return block('workshop_command_unknown') end
elseif panel==edit and active('UIPrisonEdit') then
    local m=loaded['UIPrisonEdit/UIPrisonEditDataModel']
    local c=loaded['UIPrisonEdit/UIPrisonEditController']
    local v=loaded['UIPrisonEdit/UIPrisonEditViewFunction']
    local idx=slotIndex()
    if not idx or tonumber(m.CurRoomIndex)~=a.workshop or next(m.roomEditDirty or {})
        or idx>m.GetUnlockGridCount(a.workshop) or m.IsWorkPlaceHasPlant(a.workshop,idx) then return block('slot_changed') end
    if cmd=='select_slot' then c:SelectWorkerElement(idx)
    elseif m.CurSelectWorkerIndex~=idx then return block('slot_changed')
    elseif cmd=='upgrade_machine' then
        local machine=m.GetWorkMachineInfo(a.workshop,idx)
        local conf=machine and PlayerData:GetFactoryData(machine.id,'HomeFurnitureFactory')
        if not conf or tonumber(conf.Level)+1~=a.target_level or tonumber(conf.upgrade)~=a.machine_id or not price(conf.upgradeCostList)
            or not c:CanUpgradeMachine() then return block('machine_changed') end
        v.PrisonEdit_Group_Edit_Group_Detail_Group_MachineInfo_Btn_UpMachine_Click()
    elseif cmd=='staff' then
        if not a.uid or not p.prison_backpack[a.uid] or m.HasWorkingPrisoner(a.workshop,idx)
            or m.GetPrisonerState(a.uid)~=m.PrisonerState.Free then return block('worker_unavailable') end
        c:PrisonerToWork(a.uid,idx)
        if tostring(m.GetWorkPrisonerUid(a.workshop,idx))~=a.uid or table.count(m.roomEditDirty)~=1
            then return block('worker_selection_changed') end
        v.PrisonEdit_Group_Edit_Group_Detail_Btn_hold_Click()
    else return block('edit_command_unknown') end
)lua" + prison_work_actions + prison_orders_actions + prison_equipment_actions + prison_transit_actions + prison_resources_actions + prison_warehouse_actions + prison_personnel_actions + prison_sewing_actions + prison_market_actions + R"lua(
elseif cmd=='claim_task' and panel==tasks and active('UIPrisonTask') then
    local m=loaded['UIPrisonTask/UIPrisonTaskDataModel']
    if not has(m.questList,a.quest_id) or PlayerData.GetQuestState(a.quest_id)~=EnumDefine.EQuestState.Finish then
        return block('task_not_claimable')
    end
    m.ReceiveReward(a.quest_id)
elseif panel==levels and active('UIPrisonLevel') then
    local m=loaded['UIPrisonLevel/UIPrisonLevelDataModel']
    local c=loaded['UIPrisonLevel/UIPrisonLevelController']
    if not a.level or a.level<1 or a.level>tonumber(p.lv) or has(p.lv_reward,a.level) then
        return block('level_not_claimable')
    end
    if cmd=='select_level' then c:SelectLevel(a.level)
    elseif cmd=='claim_level' and m.CurSelectLevel==a.level then c:TryGetLevelReward()
    else return block('level_selection_changed') end
elseif panel==building and active('UIPrisonBuildingUpgrade') and cmd=='upgrade' then
    local m=loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeDataModel']
    local v=loaded['UIPrisonBuildingUpgrade/UIPrisonBuildingUpgradeViewFunction']
    local r=p.rooms[tostring(a.room_id)]
    local cfg=PlayerData:GetFactoryData(a.config_id,'PrisonRoomFactory')
    local kind=PlayerData:GetFactoryData(a.room_id,'PrisonRoomTypeFactory')
    local lv=kind and kind.roomList[a.target_level]
    local index=nil
    for j,row in pairs(m.roomLvData or {}) do
        if type(row)=='table' and tonumber(row.config)==a.config_id then index=j end
    end
    if not cfg or not lv or tonumber(lv.config)~=a.config_id or (r and tonumber(r.lv) or 0)+1~=a.target_level
        or (not r and (m.serverRoomData or a.target_level~=1))
        or tonumber(m.buildType)~=a.room_id or tonumber(cfg.roomLevel)~=a.target_level
        or not index or m.GetUpgradeState(index)~=m.UpgradeState.CanUpgrade then return block('upgrade_unavailable') end
    local coins,tickets=0,0
    for _,q in pairs(cfg.lvUpCost) do
        if tonumber(q.id)==11400001 then coins=coins+q.num
        elseif tonumber(q.id)==11400119 then tickets=tickets+q.num
        else return block('unapproved_resource') end
    end
    if coins~=a.coins or tickets~=a.tickets or coins<=0 or tonumber(user.gold)<coins
        or not pd.IsPowerEnoughToUpgrade(a.room_id,a.config_id) then return block('cost_or_power_changed') end
    if tonumber(m.selectRoomId)~=a.config_id then return block('selection_changed') end
    v.PrisonBuildingUpgrade_Group_Right_Group_Upgrade_Group_CanBuild_Btn_Build_Click(nil,tostring(index))
else return block('unexpected_prison_panel') end
return result('sent')
)lua";
} // namespace bridge
