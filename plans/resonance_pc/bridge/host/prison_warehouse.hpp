#pragma once

namespace bridge {
inline constexpr auto prison_warehouse_snapshot = R"lua(
if section=='panel' then
    local base='UI/Prison/PrisonWarehouse/'
    if out.panel==base..'PrisonWarehouse' then
        local m=package.loaded['UIPrisonWarehouse/UIPrisonWarehouseDataModel']
        if m and m.ChangeGoods then
            out.warehouse_dirty=next(m.ChangeGoods[1] or {})~=nil or next(m.ChangeGoods[2] or {})~=nil
            out.warehouse_mode=m.CurExchangeType
            out.warehouse_city=tonumber(m.CurStation)
        end
    elseif out.panel==base..'WarehouseNew/PrisonWarehouseOption' then
        local m=package.loaded['UIPrisonWarehouseOption/UIPrisonWarehouseOptionDataModel']
        out.warehouse_type=m and m.initParams and m.initParams.type
        out.slot_limit=m and m.GoldMaxSpace
    elseif out.panel==base..'WarehouseNew/PrisonWarehouseBuy' then
        local m=package.loaded['UIPrisonWarehouseBuy/UIPrisonWarehouseBuyDataModel']
        if m then
            out.warehouse_type=m.BuyType
            out.slot_limit=m.GoldMaxSpace
            out.slot_mode=m.CurCapacityBuyMode
            out.quantity=m.BuySpaceNum
            if m.CurCapacityBuyMode==1 then out.unit_costs=pd.GetPrisonCA().buyWarePrice end
        end
    end
end
)lua";

inline constexpr auto prison_warehouse_actions = R"lua(
elseif panel=='UI/Prison/PrisonWarehouse/PrisonWarehouse' and active('UIPrisonWarehouse') then
    local m=loaded['UIPrisonWarehouse/UIPrisonWarehouseDataModel']
    local c=loaded['UIPrisonWarehouse/UIPrisonWarehouseController']
    local v=loaded['UIPrisonWarehouse/UIPrisonWarehouseViewFunction']
    if not m.ChangeGoods or next(m.ChangeGoods[1] or {}) or next(m.ChangeGoods[2] or {}) then
        return block('warehouse_dirty') end
    if cmd=='leave_warehouse' then v.PrisonWarehouse_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='open_capacity' and (a.warehouse_type==1 or a.warehouse_type==2) then
        c:ClickExpandSpace(a.warehouse_type)
    elseif cmd=='withdraw' or cmd=='deposit' then
        local kinds=m.GoodsPlaceType
        local codes={train=kinds.Train,product=kinds.Product,raw=kinds.Material}
        local from,to=codes[a.source],codes[a.destination]
        if not from or not to or from==to or (cmd=='deposit' and a.source~='train')
            or (cmd=='withdraw' and a.destination~='train') or tonumber(m.CurStation)~=83000017 or m.InTravel
            or server.user_home_info.station_info.is_arrived~=2 or a.quantity%1~=0 or a.quantity<=0
            then return block('transfer_unavailable') end
        local goods=m.GetGoodsDataByType(from)
        local idx=nil
        for j,q in ipairs(goods) do
            if tonumber(q.info.id)==a.goods_id and q.num>=a.quantity then
                if idx then return block('goods_ambiguous') end
                idx=j
            end
        end
        if not idx or m.GetRemainSpaceByType(to)<a.quantity then return block('stock_changed') end
        local kind=(a.source=='raw' or a.destination=='raw') and m.ExchangeType.MaterialAndTrain or m.ExchangeType.ProductAndTrain
        if m.CurExchangeType~=kind then c:ChangeExchangeType(kind) end
        c:ExchangeGoods(from,to,idx,a.quantity)
        local bag=(a.source=='raw' or a.destination=='raw') and 1 or 2
        local diff=m.ChangeGoods[bag] or {}
        if table.count(diff)~=1 or next(m.ChangeGoods[3-bag] or {})
            or math.abs(tonumber(diff[a.goods_id] or diff[tostring(a.goods_id)]) or 0)~=a.quantity then
            return block('warehouse_preview_changed') end
        c:ReturnToMain()
    else return block('warehouse_command_unknown') end
elseif panel=='UI/Prison/PrisonWarehouse/WarehouseNew/PrisonWarehouseOption' and active('UIPrisonWarehouseOption') then
    local m=loaded['UIPrisonWarehouseOption/UIPrisonWarehouseOptionDataModel']
    local v=loaded['UIPrisonWarehouseOption/UIPrisonWarehouseOptionViewFunction']
    if cmd=='space_cancel' then v.PrisonWarehouseOption_Btn_BG_Click()
    elseif cmd=='preview_space' and m.initParams.type==a.warehouse_type and m.GoldMaxSpace>=a.quantity and a.quantity>0 then
        v.PrisonWarehouseOption_Group_Buy_Btn__Click()
    else return block('slot_limit_changed') end
elseif panel=='UI/Prison/PrisonWarehouse/WarehouseNew/PrisonWarehouseBuy' and active('UIPrisonWarehouseBuy') then
    local m=loaded['UIPrisonWarehouseBuy/UIPrisonWarehouseBuyDataModel']
    local v=loaded['UIPrisonWarehouseBuy/UIPrisonWarehouseBuyViewFunction']
    local cfg=pd.GetPrisonCA().buyWarePrice
    if cmd=='space_cancel' then v.PrisonWarehouseBuy_Btn_Cancel_Click()
    elseif m.BuyType~=a.warehouse_type or m.CurCapacityBuyMode~=1 or a.quantity<=0 or a.quantity%1~=0
        or a.quantity>m.GoldMaxSpace or #cfg~=1 or tonumber(cfg[1].id)~=11400001 or not m.CanBuySpace then
        return block('gold_slots_unavailable')
    elseif cmd=='space_gold' then
        v.PrisonWarehouseBuy_Group_Slider_Slider_Value_Slider(nil,a.quantity)
    elseif cmd=='expand' and m.BuySpaceNum==a.quantity and a.coins==a.quantity*cfg[1].num and user.gold>=a.coins then
        v.PrisonWarehouseBuy_Btn_Sale_Click()
    else return block('space_cost_changed') end
)lua";
} // namespace bridge
