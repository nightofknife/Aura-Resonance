#pragma once

namespace bridge {
inline constexpr auto prison_resources_snapshot = R"lua(
local rawPanel='UI/Prison/MaterialProduction/MaterialProductionEdit'
local procurement='UI/Prison/PurchaseOrder/PurchaseOrder'
if section=='panel' then
    if out.panel==rawPanel then
        local m=package.loaded['UIMaterialProductionEdit/UIMaterialProductionEditDataModel']
        if m and m.RoomLevelCfg then
            out.raw_id=tonumber(m.RoomTypeId)
            out.raw_workers=count(m.PlacedPrisonerList)
            out.raw_capacity=m.RoomLevelCfg.prisonerNum
            out.raw_recipe=tonumber(m.SelectFormulaId)
            out.raw_cost=safe(m.CalPrisonerCost)
            out.raw_balance=safe(m.GetStorageCoin)
            out.raw_active=m.IsInProduct
            out.raw_amount=m.BatchNum
            out.raw_plans={}
            for j,t in ipairs(m.FormulaList or {}) do
                out.raw_plans[#out.raw_plans+1]={index=j,id=tonumber(t.id),available=safe(m.CheckFormulaUnlock,t.id)}
            end
            local ok,qty,seconds=pcall(m.CalExpectProductCountAndTime)
            if ok then out.raw_forecast=qty;out.raw_duration=seconds end
        end
    elseif out.panel==procurement then
        local m=package.loaded['UIPurchaseOrder/UIPurchaseOrderDataModel']
        if m then
            out.cards={}
            for j,row in ipairs(m.orderList or {}) do
                if row.prison_oid and row.uid then
                    out.cards[#out.cards+1]={index=j,uid=tostring(row.uid),order_id=tonumber(row.prison_oid)}
                end
            end
        end
    elseif out.panel=='UI/Prison/Contract/PrisonContractManage/PrisonContractManage' then
        local m=package.loaded['UIPrisonContractManage/UIPrisonContractManageDataModel']
        out.margin_max=m and safe(m.GetMarginMax)
        out.auto_open=m and m.autoOpen
    end
    local a=package.loaded['UIPrisonerRelease/UIPrisonerReleaseView']
    local b=package.loaded['UIPrisonerEscape/UIPrisonerEscapeView']
    if a and a.self and not a.self:IsNull() and a.self.gameObject.activeInHierarchy then out.report='release'
    elseif b and b.self and not b.self:IsNull() and b.self.gameObject.activeInHierarchy then out.report='escape' end
end
)lua";

inline constexpr auto prison_resources_actions = R"lua(
elseif cmd=='dismiss_release' and active('UIPrisonerRelease') then
    loaded['UIPrisonerRelease/UIPrisonerReleaseViewFunction'].PrisonerRelease_Btn_Close_Click()
elseif cmd=='dismiss_escape' and active('UIPrisonerEscape') then
    loaded['UIPrisonerEscape/UIPrisonerEscapeViewFunction'].PrisonerEscape_Btn_Close_Click()
elseif panel=='UI/Prison/PurchaseOrder/PurchaseOrder' and active('UIPurchaseOrder') then
    local m=loaded['UIPurchaseOrder/UIPurchaseOrderDataModel']
    local v=loaded['UIPurchaseOrder/UIPurchaseOrderViewFunction']
    if cmd=='leave_procurement' then v.PurchaseOrder_Group_CommonTopLeft_Btn_Return_Click()
    else
        local order=p.orders[a.uid]
        local view=m.orderList[a.index]
        if not order or not view or tostring(view.uid)~=a.uid or tonumber(view.prison_oid)~=a.order_id
            or tonumber(order.prison_oid)~=a.order_id then return block('card_changed') end
        local cfg=PlayerData:GetFactoryData(a.order_id,'PrisonProcurementFactory')
        if not cfg or tonumber(cfg.target)~=a.goods_id or cfg.targetNum~=a.quantity
            or cfg.targetNum+pd.GetRawMaterialWarehouseCapacity()>pd.GetRawMaterialWarehouseMaxCapacity()
            then return block('procurement_capacity_changed') end
        if cmd=='procurement_start' and order.purchase_ts==0 then
            if cfg.costTime~=a.duration_seconds or #cfg.costList~=table.count(a.inputs) then return block('procurement_changed') end
            for _,q in ipairs(cfg.costList) do
                if a.inputs[tostring(q.id)]~=q.num or q.id<82900000 or q.id>=83000000 or pd.GetGoodsById(q.id)<q.num
                    then return block('procurement_inputs_changed') end
            end
            v.PurchaseOrder_NewScrollGrid_Order_Group_Item_Group_Show_Group_Defult_Btn_Buy_Click(nil,tostring(a.index))
        elseif cmd=='procurement_claim' and order.purchase_ts>0 and order.purchase_ts+cfg.costTime<=TimeUtil:GetServerTimeStamp() then
            v.PurchaseOrder_NewScrollGrid_Order_Group_Item_Group_Show_Group_Finished_Btn_Get_Click(nil,tostring(a.index))
        else return block('procurement_not_ready') end
    end
elseif panel=='UI/Prison/MaterialProduction/MaterialProductionEdit' and active('UIMaterialProductionEdit') then
    local m=loaded['UIMaterialProductionEdit/UIMaterialProductionEditDataModel']
    local c=loaded['UIMaterialProductionEdit/UIMaterialProductionEditController']
    local v=loaded['UIMaterialProductionEdit/UIMaterialProductionEditViewFunction']
    local room=m.GetRoomData()
    if cmd=='leave_raw' then v.MaterialProductionEdit_Group_CommonTopLeft_Btn_Return_Click()
    elseif not room or tonumber(m.RoomTypeId)~=a.room_id then return block('raw_room_changed')
    else
        local detail=room.product_detail or {}
        local n=(detail.normal or 0)+(detail.extra or 0)+(detail.buff or 0)
        if cmd=='collect_raw' then
            if n~=a.quantity or n<=0 or tonumber(room.formula_group_id)~=a.recipe_id
                or pd.GetRawMaterialWarehouseCapacity()+n>pd.GetRawMaterialWarehouseMaxCapacity()
                then return block('raw_capacity_changed') end
            c:TryGetProduction()
        elseif m.IsInProduct or room.start_ts>0 or n~=0 then return block('raw_room_busy')
        elseif cmd=='staff_raw' then
            if m.PrisonerTab~=1 or not p.prison_backpack[a.uid] or table.count(m.PlacedPrisonerList)~=0
                or pd.IsPrisonerInMedicalRoom(a.uid) or pd.IsIllHappen(a.uid) or pd.IsPrisonerInProductRoom(a.uid)
                or pd.IsPrisonerInDetentionRoom(a.uid) or pd.IsPrisonerInMaterialRoom(a.uid)
                or pd.IsPrisonerInMaterialRoomPreList(a.uid) then return block('worker_changed') end
            c:OpenPrisonerList()
            local idx=nil
            for j,row in ipairs(m.SortFilterPrisoner or {}) do if tostring(row.u_pid)==a.uid then idx=j end end
            if not idx then return block('raw_worker_unavailable') end
            c:SelectPrisoner(idx)
            if table.count(m.SelectPrisoner)~=1 or not m.SelectPrisoner[a.uid] then return block('worker_changed') end
            c:ConfirmSelectPrisoner()
        elseif cmd=='raw_recipe' then
            local t=m.FormulaList[a.index]
            if not t or tonumber(t.id)~=a.recipe_id or not m.CheckFormulaUnlock(t.id) then return block('recipe_locked') end
            c:SelectFormula(a.index)
        elseif tonumber(m.SelectFormulaId)~=a.recipe_id or not m.CheckFormulaUnlock(a.recipe_id)
            or table.count(m.PlacedPrisonerList)~=a.workers or a.workers<1 or m.CalPrisonerCost()~=a.cycle_cost
            then return block('raw_plan_changed')
        elseif cmd=='raw_deposit' or cmd=='prepay_raw' then
            local max=pd.GetPrisonCA().prestoreCost[1]
            if max.id~=11400001 or a.amount<=0 or a.amount%1~=0 or a.amount>user.gold
                or a.amount+m.GetStorageCoin()>max.num or m.GetStorageCoin()+a.amount~=a.cycles*a.cycle_cost then
                return block('prepayment_changed') end
            if cmd=='raw_deposit' then
                c:OpenBatchPanel()
                v.MaterialProductionEdit_BuyTips_Group_Slider_Slider_Value_Slider(nil,a.amount)
            elseif m.BatchNum==a.amount then v.MaterialProductionEdit_BuyTips_Btn_Sale_Click()
            else return block('credit_changed') end
        elseif cmd=='maintain_raw' then
            local qty,seconds=m.CalExpectProductCountAndTime()
            if a.amount~=0 or not qty or qty<=0 or qty~=a.quantity or qty>a.reserve_quantity
                or seconds~=a.duration_seconds or m.GetStorageCoin()<a.cycles*a.cycle_cost
                or pd.GetUsePower()+a.power>pd.GetCurPower()
                or pd.GetRawMaterialWarehouseCapacity()+a.reserve_quantity>pd.GetRawMaterialWarehouseMaxCapacity()
                then return block('raw_duration_changed') end
            c:TryStartProduct()
        else return block('raw_command_unknown') end
    end
elseif panel=='UI/Prison/Contract/PrisonContractManage/PrisonContractManage' and active('UIPrisonContractManage') then
    local m=loaded['UIPrisonContractManage/UIPrisonContractManageDataModel']
    local v=loaded['UIPrisonContractManage/UIPrisonContractManageViewFunction']
    if cmd=='leave_contract' and (not m.autoOpen or pd.GetMargin()>0) then v.PrisonContractManage_Btn_BG_Click()
    elseif cmd=='top_up' and a.quantity>0 and m.GetMarginMax()-pd.GetMargin()==a.quantity
        and user.gold>=a.quantity and pd.GetMarginSwitch()~=1 then
        local text=string.format(GetText(80607299),a.quantity,PlayerData:GetFactoryData(11400001,'ItemFactory').name)
        state.topup={id=a.request_id,user=user,amount=a.quantity,text=text,margin=pd.GetMargin(),
                     created=TimeUtil:GetServerTimeStamp()}
        v.PrisonContractManage_Group_Bond_Btn_Bond_Click()
    else return block('deposit_changed') end
elseif cmd=='confirm_top_up' and active('UIPrompt') and state.topup then
    local mark=state.topup
    if not promptMatches(mark) or mark.amount~=a.quantity
        or mark.margin~=pd.GetMargin() or user.gold<a.quantity then return block('topup_changed') end
    state.topup=nil
    loaded['UIPrompt/UIPromptViewFunction'].Prompt_Btn_Confirm_Click()
)lua";
} // namespace bridge
