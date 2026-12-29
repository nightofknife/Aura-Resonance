#pragma once

namespace bridge {
inline constexpr auto prison_market_snapshot = R"lua(
local function visible(element)
    local root=element and element.self
    return root and not root:IsNull() and root.gameObject.activeInHierarchy or false
end
local mainView=package.loaded['UIMainUI/UIMainUIView']
local top=mainView and mainView.Group_Common
local map=package.loaded['UIHome/UIHomeMapDataModel']
local base=top and top.SoftMask_HomeMap and top.SoftMask_HomeMap.Group_HomeMap
local running=package.loaded['UIHome/UIHomeTradeDataModel']
out.map_open=visible(base) and map~=nil and map.HomeMapType==2
out.trade_settlement=visible(package.loaded['UITradeSettlement/UITradeSettlementView'])
if visible(package.loaded['UIEmptyTip/UIEmptyTipView']) then out.empty_tip=true end
out.traveling=running and running.InTravel
out.destination_id=running and tonumber(running.EndCity)
out.can_arrive=out.panel=='UI/MainUI/MainUI' and top and visible(top.Btn_Enter) or false
if section=='panel' or section=='supply' then
    local ready=home and home.readiness or {}
    out.durability=(ready.repair or {}).current_durable
    out.auto_fuel=safe(PlayerData.GetPlayerPrefs,PlayerData,'int','IsAutoAddRush')
    out.fuel_limit=safe(PlayerData.GetMaxFuelNum)
    out.fuel=(ready.fuel or {}).fuel_num
    local cost=config(99900007,'ConfigFactory')
    local fuel=cost and cost.trainRushBuyList and cost.trainRushBuyList[1]
    if fuel and tonumber(fuel.id)==11400001 and out.fuel_limit and out.fuel then
        out.fuel_unit=fuel.num
        out.refuel_cost=out.auto_fuel==1 and math.max(out.fuel_limit-out.fuel,0)*fuel.num or 0
    end
    if out.map_open and map then
        local s=base.Group_StationInfo
        local target=tonumber(map.CurSelectedId)
        out.destination_preview=target
        out.map_type=map.HomeMapType
        out.can_travel=s and visible(s.Btn_Go)
        out.can_trade=s and visible(s.Btn_Trade)
        out.travel_distance=target and target>0 and safe(map.GetTargetStationDistance,target)
        local cfg=config(99900014,'ConfigFactory')
        if out.travel_distance and cfg then
            out.travel_fatigue=cfg.energyStart+math.max(0,math.ceil((out.travel_distance-cfg.disEnergyStart)/cfg.disEnergyPer))*cfg.energyPer
        end
    end
    local shop=package.loaded['UIHomeTrade/UITradeDataModel']
    local view=package.loaded['UIHomeTrade/UIHomeTradeView']
    if section=='panel' and shop and visible(view) then
        out.trade_station=tonumber(shop.StationId)
        out.trade_active=visible(view.Group_Trade)
        local warehouse=package.loaded['UIHomeTrade/UIWarehouseDataModel']
        out.station_warehouse=visible(view.Group_Warehouse)
        if out.station_warehouse and warehouse then
            out.station_dirty=next(warehouse.ChangeGoods or {})~=nil
            out.station_goods={}
            for idx,q in ipairs(warehouse.StationGoods or {}) do
                if prisonGoods[tonumber(q.info.id)] then
                    out.station_goods[#out.station_goods+1]={index=idx,goods_id=tonumber(q.info.id),quantity=q.num}
                end
            end
        end
        if out.trade_active and shop.CurCityGoodsInfo then
            out.market_side=shop.CurTradeType==shop.TradeType.Buy and 'buy' or 'sell'
            out.trade_money=safe(shop.GetMoney)
            out.market_tax=safe(shop.GetTax)
            out.trade_activity_tax=safe(shop.GetActivityGoodsTax)
            out.trade_cart={}
            for _,t in pairs(shop.TempGoodsList or {}) do
                out.trade_cart[#out.trade_cart+1]={id=tonumber(t.id),quantity=t.num}
            end
            out.trade_buy_total=shop.TempCurCost
            out.trade_gross=shop.TempCurTotalSalePrice
            out.trade_profit=shop.TempCurProfit
            out.market={}
            for _,v in pairs(out.market_side=='buy' and shop.CurSellList or shop.CurAcquisitionList) do
                local g=tonumber(v.goodsId or v.id)
                local row={goods_id=g,id=tonumber(v.id),unit_price=v.newPrice,quantity=v.num,avg_price=v.avgPrice,
                           banned=v.isBan,is_local=v.isLocal,active=v.isActive}
                if out.market_side=='buy' then
                    row.reputation=safe(shop.GetStationGoodRepUnLocked,v)
                    row.quest=safe(shop.GetGoodQuestIsUnlock,v)
                end
                if prisonGoods[g] then
                    out.market[#out.market+1]=row
                end
            end
            if out.market_side=='sell' and shop.GetTradeGoldRate()==1 then
                out.offers={}
                local city=shop.CurCityGoodsInfo
                for id,quote in pairs(city.buy_price or {}) do
                    local listing=config(id,'ListFactory')
                    local gid=listing and tonumber(listing.goodsId)
                    if gid and prisonGoods[gid]
                        and not (city.sell_price or {})[id] and not (shop.LocalSellGoods or {})[tonumber(id)]
                        and quote.price and city.r_quota then
                        out.offers[#out.offers+1]={id=tonumber(id),goods_id=gid,
                            unit_price=math.floor(quote.price*(1+city.r_quota)+0.5)}
                    end
                end
            end
        end
    end
end
)lua";

inline constexpr auto prison_market_actions = R"lua(
elseif cmd=='confirm_departure' and active('UIEmptyTip') and state.departure then
    local m=loaded['UIHome/UIHomeMapDataModel']
    if state.departure.user~=user or a.station_id~=state.departure.sid or m.CurSelectedId~=a.station_id
        or user.move_energy~=state.departure.energy or user.gold~=state.departure.gold or
        math.abs(TimeUtil:GetServerTimeStamp()-state.departure.ts)>25 then return block('departure_changed') end
    state.departure=nil
    loaded['UIEmptyTip/UIEmptyTipViewFunction'].EmptyTip_Btn_Go_Click()
elseif panel=='UI/MainUI/MainUI' and active('UIMainUI') then
    local m=loaded['UIHome/UIHomeMapDataModel']
    local c=loaded['UIHome/UIHomeMapController']
    local v=loaded['UIMainUI/UIMainUIViewFunction']
    local nav=loaded['UIHome/UIHomeTradeDataModel']
    local top=loaded['UIMainUI/UIMainUIView'].Group_Common
    local base=top.SoftMask_HomeMap.Group_HomeMap
    local info=base.Group_StationInfo
    local function show(t)
        return t and t.self and not t.self:IsNull() and t.self.gameObject.activeInHierarchy
    end
    local station=server.user_home_info.station_info
    if cmd=='arrive' and show(top.Btn_Enter) and tonumber(nav.EndCity)==a.station_id then
        v.MainUI_Group_Common_Btn_Enter_Click()
    elseif cmd=='close_map' and show(base) and m.HomeMapType==2 then
        v.MainUI_Group_Common_SoftMask_HomeMap_Group_HomeMap_Group_CommonTopLeft_Btn_Return_Click()
    elseif station.is_arrived~=2 or station.status~=-1 or nav.InTravel then return block('station_required')
    elseif cmd=='open_profile' and m.HomeMapType==1 then
        v.MainUI_Group_Common_Group_TopLeft_Btn_ProfilePhoto_Click()
    elseif cmd=='open_map' and m.HomeMapType==1 and show(base) then v.MainUI_Group_Common_Btn_Leave_Click()
    elseif cmd=='select_station' and show(base) and m.HomeMapType==2 then
        local stations=loaded['UIMainUI/UIMainUIDataModel'].mapStationList
        local index
        for j,q in ipairs(stations) do if tonumber(q.id)==a.station_id then index=j end end
        if not index then return block('station_unavailable') end
        c:ClickBtn(nil,tostring(index))
    elseif cmd=='open_market' and show(base) and m.HomeMapType==2 and tonumber(station.sid)==a.station_id and show(info.Btn_Trade) and m.CurSelectedId==a.station_id then
        v.MainUI_Group_Common_SoftMask_HomeMap_Group_HomeMap_Group_StationInfo_Btn_Trade_Click()
    elseif cmd=='travel' and show(base) and m.HomeMapType==2 and show(info.Btn_Go) and m.CurSelectedId==a.station_id
        and tonumber(station.sid)==a.origin_id and a.station_id~=a.origin_id then
        local cfg=PlayerData:GetFactoryData(99900014,'ConfigFactory')
        local dist=m.GetTargetStationDistance(a.station_id)
        local fatigue=cfg.energyStart+math.max(0,math.ceil((dist-cfg.disEnergyStart)/cfg.disEnergyPer))*cfg.energyPer
        local ready=server.user_home_info.readiness
        local fuel=PlayerData:GetFactoryData(99900007,'ConfigFactory').trainRushBuyList[1]
        local refill=PlayerData:GetPlayerPrefs('int','IsAutoAddRush')==1 and
            math.max(0,PlayerData.GetMaxFuelNum()-ready.fuel.fuel_num)*fuel.num or 0
        if ready.repair.current_durable<=0 or dist<=0 or fatigue~=a.fatigue or tonumber(fuel.id)~=11400001
            or user.move_energy+fatigue>loaded['Common/HomeCommon'].GetMaxHomeEnergy() or refill+PlayerData.GetMaxFuelNum()*fuel.num~=a.coins
            or a.coins>user.gold then return block('travel_cost_changed') end
        state.departure={sid=a.station_id,ts=TimeUtil:GetServerTimeStamp(),energy=user.move_energy,user=user,gold=user.gold}
        v.MainUI_Group_Common_SoftMask_HomeMap_Group_HomeMap_Group_StationInfo_Btn_Go_Click()
    else return block('map_command_unavailable') end
elseif cmd=='settle_trade' and active('UITradeSettlement') then
    loaded['UITradeSettlement/UITradeSettlementViewFunction'].TradeSettlement_Btn_Close_Click()
elseif panel=='UI/HomeTrade/HomeTrade' and active('UIHomeTrade') then
    local v=loaded['UIHomeTrade/UIHomeTradeViewFunction']
    local view=loaded['UIHomeTrade/UIHomeTradeView']
    local m=loaded['UIHomeTrade/UITradeDataModel']
    local w=loaded['UIHomeTrade/UIWarehouseDataModel']
    if cmd=='open_station_store' and not view.Group_Trade.self.IsActive and tonumber(m.StationId)==a.station_id then
        v.HomeTrade_Group_Main_Btn_Warehouse_Click()
    elseif cmd=='station_load' and w and view.Group_Warehouse.self.IsActive then
        if tonumber(m.StationId)~=a.station_id or tonumber(server.user_home_info.station_info.sid)~=a.station_id
            or next(w.ChangeGoods or {}) or a.quantity<=0 or a.quantity%1~=0 then return block('station_dirty') end
        local row=w.StationGoods[a.index]
        if not row or tonumber(row.info.id)~=a.goods_id or row.num<a.quantity
            or w.CurGoodsMaxSpace-w.CurGoodsSpace<a.quantity then return block('station_stock_changed') end
        local warehouse=loaded['UIHomeTrade/UIWarehouseController']
        warehouse:StationToCur(a.index,a.quantity)
        if table.count(w.ChangeGoods)~=1 or w.ChangeGoods[row.info.id]~=-a.quantity then return block('station_change_mismatch') end
        warehouse:ReturnToMain()
    elseif cmd=='trade_close' and table.count(m.TempGoodsList or {})==0 and (not w or not next(w.ChangeGoods or {})) then
        v.HomeTrade_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='trade_buy' and not view.Group_Trade.self.IsActive then v.HomeTrade_Group_Main_Btn_Buy_Click()
    elseif cmd=='trade_sell' and not view.Group_Trade.self.IsActive then v.HomeTrade_Group_Main_Btn_Sell_Click()
    elseif cmd=='clear_selection' and view.Group_Trade.self.IsActive then
        local hold=state.cart
        local row=m.TempGoodsList[1]
        if not hold or hold.user~=user or hold.selection~=a.selection or not row
            or table.count(m.TempGoodsList)~=1 or tonumber(row.id)~=hold.listing or row.num~=hold.quantity
            or tonumber(m.StationId)~=hold.station or (m.CurTradeType==m.TradeType.Buy)~=(hold.side=='buy')
            then return block('market_cart_changed') end
        local c=loaded['UIHomeTrade/UITradeController']
        if hold.side=='buy' then c:ClearBuy() else c:ClearSale() end
        state.cart=nil
    elseif cmd=='select_goods' or cmd=='buy' or cmd=='sell' then
        local c=loaded['UIHomeTrade/UITradeController']
        local buy=m.CurTradeType==m.TradeType.Buy
        if not view.Group_Trade.self.IsActive or tonumber(m.StationId)~=a.station_id
            or tonumber(server.user_home_info.station_info.sid)~=a.station_id or m.GetMoney()~=user.gold
            or TimeUtil:GetServerTimeStamp()>=a.expires_at or a.quantity<1 or a.quantity%1~=0 or a.amount<=0
            or (buy and a.side~='buy') or (not buy and a.side~='sell') then return block('market_changed') end
        local f=PlayerData:GetFactoryData(a.station_id,'HomeStationFactory')
        if f.isExCity==true or m.GetActivityGoodsTax()~=0 then return block('foreign_currency_or_extra_tax') end
        if cmd=='select_goods' then
            if table.count(m.TempGoodsList)~=0 or type(a.selection)~='string' or #a.selection~=32 then return block('market_cart_busy') end
            local offer
            for _,q in pairs(buy and m.CurSellList or m.CurAcquisitionList) do
                if tonumber(q.id)==a.listing_id and tonumber(q.goodsId or q.id)==a.goods_id then offer=q end
            end
            if not offer or offer.newPrice~=a.unit_price or offer.num<a.quantity
                or offer.isBan or m.GetCanBuyOrSaleMaxNum(offer,false)<a.quantity then return block('market_offer_changed') end
            if buy then
                if not m.GetStationGoodRepUnLocked(offer) or not m.GetGoodQuestIsUnlock(offer)
                    or math.floor(0.5+offer.newPrice*a.quantity*(1+m.GetTax()))~=a.amount then
                    return block('purchase_changed') end
                c:BuyToTemp(offer,a.quantity)
            else
                if offer.isLocal or not offer.isActive then return block('sale_blocked') end
                c:SaleToTemp(offer,a.quantity)
            end
            state.cart={user=user,goods=a.goods_id,listing=a.listing_id,price=a.unit_price,side=a.side,
                        quantity=a.quantity,selection=a.selection,station=a.station_id}
        else
            local hold=state.cart
            local row=m.TempGoodsList[1]
            if not hold or hold.user~=user or hold.goods~=a.goods_id or hold.listing~=a.listing_id or hold.side~=cmd
                or hold.selection~=a.selection or hold.quantity~=a.quantity or hold.station~=a.station_id
                or hold.price~=a.unit_price or table.count(m.TempGoodsList)~=1 or not row
                or tonumber(row.id)~=a.listing_id or row.num~=a.quantity then return block('market_cart_changed') end
            if buy then
                if cmd~='buy' or user.gold<a.amount or m.TempCurCost~=a.quantity*a.unit_price
                    or math.floor(m.TempCurCost*(1+m.GetTax())+0.5)~=a.amount then return block('purchase_cost_changed') end
                state.cart=nil
                v.HomeTrade_Group_Trade_Group_Buy_Btn_Confirm_Click()
            else
                local tax=math.max(0,math.floor(m.TempCurProfit*m.GetTax()+0.5))
                if cmd~='sell' or m.TempCurTotalSalePrice-tax~=a.amount then return block('sale_price_changed') end
                state.cart=nil
                v.HomeTrade_Group_Trade_Group_Sell_Btn_Confirm_Click()
            end
        end
    else return block('market_command_unavailable') end
)lua";
} // namespace bridge
