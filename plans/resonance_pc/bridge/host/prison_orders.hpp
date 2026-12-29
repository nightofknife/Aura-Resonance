#pragma once

namespace bridge {
// Keep the live three-currency bill on both sides of the preview. A new
// in-game reward or a changed amount invalidates the old forecast.
inline constexpr auto prison_order_rewards = R"lua(
local function orderRewards(rows)
    local fields={[11400001]='coins',[11400114]='xp',[11400119]='tickets'}
    local values={}
    for _,row in pairs(rows or {}) do
        local key=fields[tonumber(row.id)]
        local n=tonumber(row.num)
        if not key or values[key] or not n or n<=0 or n%1~=0 then return nil end
        values[key]=n
    end
    if values.coins and values.xp and values.tickets then return values end
end
local function sameOrderRewards(rows,expected)
    local actual=orderRewards(rows)
    return actual and expected and actual.coins==expected.coins and actual.xp==expected.xp
        and actual.tickets==expected.tickets
end
)lua";

inline constexpr auto prison_orders_snapshot = R"lua(
if section=='panel' and out.panel=='UI/Prison/HYOrderStation/HYOrderStation' then
    orderState()
    local w=package.loaded['UIHYOrderStation/PrisonHyWeekOrderData']
    out.weekly_amount=w and w.deliverNum
end
if section=='panel' and out.panel=='UI/Common/Prompt/Prompt' then
    local prompt=package.loaded['UIPrompt/UIPromptView']
    local function matches(mark)
        if not mark or mark.user~=user or math.abs(out.now-mark.created)>30 then return false end
        local text=safe(function() return prompt.Group_Prompt.TextIcon_Prompt.gameObject:GetComponent('Text').text end)
        if text and text==mark.text then out.confirm_token=mark.id;return true end
        return false
    end
    if matches(state.week) then out.weekly_confirm=state.week.order end
    matches(state.shipment)
    matches(state.topup)
    matches(state.contract)
    matches(state.fleet)
end
)lua";

inline constexpr auto prison_orders_actions = R"lua(
elseif panel=='UI/Prison/HYOrderStation/HYOrderStation' and active('UIHYOrderStation') then
    local m=loaded['UIHYOrderStation/UIHYOrderStationDataModel']
    local c=loaded['UIHYOrderStation/UIHYOrderStationController']
    local v=loaded['UIHYOrderStation/UIHYOrderStationViewFunction']
    local normal=loaded['UIHYOrderStation/PrisonHyOrderData']
    local week=loaded['UIHYOrderStation/PrisonHyWeekOrderData']
    if cmd=='leave_orders' then v.HYOrderStation_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='order_list' and m.curMenuTab==0 then c.ClickOrderMenu()
    elseif cmd=='weekly_list' and m.curMenuTab==0 and tonumber(p.lv)>=pd.GetPrisonCA().weekOrderLevel then
        c.ClickWeekOrderMenu()
    elseif m.curMenuTab==1 and normal and normal.orders then
        local row=normal.orders[a.index]
        if not row or not row.data or tonumber(row.data.oid)~=a.order_id or tostring(row.serverIndex)~=a.server_index
            or tonumber(row.data.refresh_ts)~=a.refresh_ts
            then return block('order_instance_changed') end
        local cfg=PlayerData:GetFactoryData(a.order_id,'PrisonProcurementFactory')
        local q=cfg and cfg.requireItemList and cfg.requireItemList[1]
        if not q or #cfg.requireItemList~=1 or tonumber(q.id)~=a.goods_id or q.num~=a.quantity then
            return block('order_quantity_changed') end
        if not sameOrderRewards(cfg.rewardsList,a.terms) then return block('order_rewards_changed') end
        if cmd=='order_select' then c.ClickOrderTab(a.index)
        elseif cmd=='deliver' and normal.orderIndex==a.index and normal.IsOrderCanDeliver(a.index)
            and pd.GetGoodsById(q.id)>=q.num then c.DeliverOrderClick()
        else return block('order_not_ready') end
    elseif m.curMenuTab==2 and week and week.orders then
        if cmd=='weekly_bonus' then
            if week.totalRewardCanGet~=1 or week.GetCompletedOrderNum()<pd.GetPrisonCA().weekOrdercompleteNum then
                return block('weekly_incomplete') end
            c.ClickWeekOrderTotalReward()
        elseif not a.index or tonumber(week.orders[a.index])~=a.order_id then return block('weekly_changed')
        elseif cmd=='weekly_select' then c.ClickWeekOrderTab(a.index)
        elseif week.orderIndex~=a.index then return block('weekly_changed')
        elseif cmd=='weekly_accept' or cmd=='weekly_deliver' then
            local cfg=PlayerData:GetFactoryData(a.order_id,'PrisonProcurementFactory')
            local req=cfg and cfg.weekRequireItemList and cfg.weekRequireItemList[1]
            if not req or #cfg.weekRequireItemList~=1 or tonumber(req.id)~=a.goods_id
                or req.totalNum~=a.total or req.perNum~=a.quantity or not a.deadline
                or a.deadline~=TimeUtil:GetNextWeekTime(1,5) or a.deadline<=TimeUtil:GetServerTimeStamp()
                then return block('weekly_supply_changed') end
            if not sameOrderRewards(cfg.weekPerRewardsList,a.terms)
                or not sameOrderRewards(cfg.weekTotalRewardsList,a.tail) then return block('weekly_rewards_changed') end
            if cmd=='weekly_accept' then
                if week.deliverRecordOrders[tostring(a.order_id)] or week.IsOrderLock(a.order_id) then return block('weekly_locked') end
                if req.totalNum~=a.reserved_quantity or pd.GetGoodsById(req.id)<req.totalNum then
                    return block('weekly_supply_changed') end
                local product=PlayerData:GetFactoryData(cfg.weekRequireProduction,'ProductionFactory')
                local unlocked=not product.unlock or product.unlock<=0
                for _,code in pairs(server.formula_items or {}) do
                    if tostring(product.unlock)==tostring(code) then unlocked=true end
                end
                local text=GetText(unlocked and 80609178 or 80609179)
                state.week={id=a.request_id,order=a.order_id,idx=a.index,text=text,user=user,deadline=a.deadline,
                            goods=req.id,quantity=req.totalNum,batch=req.perNum,terms=a.terms,tail=a.tail,
                            created=TimeUtil:GetServerTimeStamp()}
                c.ClickWeekOrderSelect()
            else
                if tonumber(week.deliverRecordOrders[tostring(a.order_id)])~=a.progress or not week.IsOrderCanDeliver(a.order_id)
                    or a.batches~=1 or a.progress<0 or a.progress%req.perNum~=0
                    or a.progress+req.perNum>req.totalNum then return block('weekly_short') end
                c.ClickWeekOrderDeliver()
                if week.deliverNum~=req.perNum or week.maxDeliverNum<req.perNum then return block('weekly_quantity_changed') end
                c.ClickDeliverConfirm()
            end
        else return block('weekly_command_unknown') end
    else return block('order_tab_changed') end
elseif cmd=='confirm_weekly' and active('UIPrompt') and state.week then
    local mark=state.week
    local week=loaded['UIHYOrderStation/PrisonHyWeekOrderData']
    local cfg=PlayerData:GetFactoryData(mark.order,'PrisonProcurementFactory')
    local req=cfg and cfg.weekRequireItemList and cfg.weekRequireItemList[1]
    if not promptMatches(mark) or mark.order~=a.order_id or week.IsOrderLock(a.order_id)
        or not req or #cfg.weekRequireItemList~=1 or req.id~=mark.goods or req.totalNum~=mark.quantity or req.perNum~=mark.batch
        or not sameOrderRewards(cfg.weekPerRewardsList,mark.terms) or not sameOrderRewards(cfg.weekTotalRewardsList,mark.tail)
        or week.deliverRecordOrders[tostring(mark.order)]
        or week.orderIndex~=mark.idx or tonumber(week.orders[mark.idx])~=mark.order
        or mark.deadline~=TimeUtil:GetNextWeekTime(1,5) or pd.GetGoodsById(mark.goods)<mark.quantity
        or mark.deadline<=TimeUtil:GetServerTimeStamp() then return block('weekly_prompt_changed') end
    state.week=nil
    loaded['UIPrompt/UIPromptViewFunction'].Prompt_Btn_Confirm_Click()
)lua";
} // namespace bridge
