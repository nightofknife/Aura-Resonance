#pragma once

namespace bridge {
inline constexpr auto prison_transit_snapshot = R"lua(
if section=='summary' then out.fleet_count=count(prison.fleet_list) end
if section=='supply' and home and prison.routes and prison.fleet_list then
    out.destinations={};out.transfers={};out.free_fleets={}
    local active=prison.fleet_work_info or {}
    local goods=safe(PlayerData.GetGoods,PlayerData) or {}
    local cache=safe(PlayerData.GetTransitGoods,PlayerData) or {}
    local graph=package.loaded['UIHome/UIHomeMapDataModel'] or {}
    local cfg=config(99900014,'ConfigFactory')
    for _,k in ipairs(prison.fleet_list) do
        local id=tostring(k)
        local r=active[id]
        if not r or r.start_ts+2*r.a_way_ts<=out.now then
            out.free_fleets[#out.free_fleets+1]=id
        elseif r.start_ts and r.a_way_ts then
            local sid=tostring(r.city_id)
            local record={fleet_uid=id,route_id=tonumber(sid),destination='station_'..sid,
                start_ts=r.start_ts,finish_at=r.start_ts+r.a_way_ts,return_at=r.start_ts+2*r.a_way_ts,
                uid=id..'/'..tostring(r.start_ts),kind=r.type,
                state=r.start_ts+r.a_way_ts<=out.now and 'arrived' or 'moving'}
            local entries=cache[sid] or {}
            if count(entries)==1 then
                local _,items=next(entries)
                if count(items)==1 then
                    local g,q=next(items)
                    record.quantity=q.num;record.goods_id=tonumber(g)
                end
            end
            out.transfers[#out.transfers+1]=record
        end
    end
    for _,k in ipairs(prison.routes) do
        local sid=tostring(k)
        local city=owned(home.stations,sid)
        local dist=safe(graph.GetTargetStationDistance,tonumber(k),83000017)
        if city and city.is_unlock==1 and cfg and dist and dist>0 then
            local n=safe(PlayerData.GetStationCurrentGoodsNum,tonumber(k))
            local inc=safe(PlayerData.GetStationCurrentTransitGoodsNum,tonumber(k))
            local destination='station_'..sid
            local row={station_id=tonumber(k),warehouse=destination,limit=city.max_goods_space,
                      used=n and inc and n+inc,distance=math.ceil(dist*cfg.disRatio)}
            local stock={}
            for gid,q in pairs(goods) do
                local qty=owned(q.stations,sid)
                if qty and qty>0 then
                    if prisonGoods[tonumber(gid)] then stock[tostring(gid)]=qty end
                end
            end
            out.stock[destination]=stock
            out.destinations[#out.destinations+1]=row
        end
    end
end
if section=='panel' then
    local m=package.loaded['UITransitCenter/UITransitCenterDataModel']
    if m and out.panel=='UI/Prison/TransitCenter/TransitCenter' then
        out.fleet_index=safe(m.GetCanUseFleet)
        out.fleet_count=safe(m.GetFleetCount)
        out.fleet_limit=safe(m.GetMaxFleetCount)
        if out.fleet_count then out.fleet_price=pd.GetPrisonCA().fleetCost[out.fleet_count+1] end
        out.fleet_routes={}
        for i,row in ipairs(m.RouteList or {}) do
            if row.unlock then out.fleet_routes[#out.fleet_routes+1]={index=i,id=tonumber(row.id),limit=row.maxSpace,used=row.curSpace} end
        end
        out.transit_rate=m.TransitGoodsCost
        out.transit_time=m.TransitTime
        out.route_distance=m.SelectRouteDistance
        out.route_selected=tonumber(m.CurSelectRouteId)
        out.ship_quantity=(m.SelectMaterialGoodsSpace or 0)+(m.SelectProductGoodsSpace or 0)
    end
end
)lua";

inline constexpr auto prison_transit_actions = R"lua(
elseif panel=='UI/Prison/TransitCenter/TransitCenter' and active('UITransitCenter') then
    local m=loaded['UITransitCenter/UITransitCenterDataModel']
    local c=loaded['UITransitCenter/UITransitCenterController']
    local v=loaded['UITransitCenter/UITransitCenterViewFunction']
    if cmd=='leave_transit' then v.TransitCenter_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='fleet' then
        local q=pd.GetPrisonCA().fleetCost[m.GetFleetCount()+1]
        if m.GetFleetCount()+1~=a.target_level or m.GetMaxFleetCount()<a.target_level
            or not q or tonumber(q.id)~=11400001 or q.num~=a.coins or user.gold<a.coins
            or (m.SelectMaterialGoodsSpace or 0)+(m.SelectProductGoodsSpace or 0)>0 then return block('fleet_cost_changed') end
        local text=string.format(GetText(80607637),PlayerData:GetFactoryData(q.id).textIcon,q.num)
        state.fleet={id=a.request_id,coins=q.num,user=user,level=a.target_level,text=text,created=TimeUtil:GetServerTimeStamp()}
        c:TryUnlockFleet()
    elseif (cmd=='shipment_preview' or cmd=='transfer') and m.RouteList[a.index] then
        local row=m.RouteList[a.index]
        local tray=a.source=='raw' and 1 or a.source=='product' and 2 or nil
        if not tray or a.quantity<=0 or a.quantity%1~=0 or not row.unlock or tonumber(row.id)~=a.route_id
            or row.maxSpace-row.curSpace<a.quantity or tostring(m.GetCanUseFleet())~=a.fleet_uid
            or tonumber(a.fleet_uid)<1 or not m.IsFleetFree(tonumber(a.fleet_uid)) then return block('fleet_unavailable') end
        if cmd=='shipment_preview' then
            if (m.SelectMaterialGoodsSpace or 0)+(m.SelectProductGoodsSpace or 0)>0 then return block('shipment_dirty') end
            c:EnterTransGoods()
            c:SelectPickRoute(a.index)
            c:SwitchWarehouseTab(tray)
            local candidates=tray==1 and m.MaterialGoods or m.ProductGoods
            local idx
            for j,item in ipairs(candidates) do
                if tonumber(item.info.id)==a.goods_id and item.num>=a.quantity then idx=j end
            end
            if not idx then return block('transit_stock_changed') end
            c:ChooseTransGoods(idx,a.quantity)
        else
            local selection=tray==1 and m.SelectMaterialGoods or m.SelectProductGoods
            local item=selection[tostring(a.goods_id)]
            local n=m.SelectMaterialGoodsSpace+m.SelectProductGoodsSpace
            local cost=math.floor(m.TransitGoodsCost*m.SelectRouteDistance/100*n+0.5)
            if n~=a.quantity or not item or item.num~=n or cost~=a.coins or user.gold<cost
                or tonumber(m.CurSelectRouteId)~=a.route_id or m.SelectRouteDistance~=a.distance
                or m.TransitTime~=a.seconds_per_100km then return block('transfer_cost_changed') end
            local text=string.format(GetText(80607794),PlayerData:GetFactoryData(11400001).textIcon,
                cost,n,PlayerData:GetFactoryData(m.CurSelectRouteId).name)
            state.shipment={id=a.request_id,user=user,text=text,coins=cost,created=TimeUtil:GetServerTimeStamp()}
            c:ConfirmTransit()
        end
    else return block('transit_command_unavailable') end
elseif cmd=='confirm_fleet' and state.fleet then
    local mark=state.fleet
    if not promptMatches(mark) or user.gold<mark.coins or table.count(p.fleet_list)+1~=mark.level
        then return block('fleet_prompt_changed') end
    state.fleet=nil
    loaded['UIPrompt/UIPromptViewFunction'].Prompt_Btn_Confirm_Click()
elseif cmd=='confirm_transfer' and active('UIPrompt') and state.shipment then
    local mark=state.shipment
    if not promptMatches(mark) or user.gold<mark.coins
        then return block('transit_prompt_changed') end
    state.shipment=nil
    loaded['UIPrompt/UIPromptViewFunction'].Prompt_Btn_Confirm_Click()
)lua";
} // namespace bridge
