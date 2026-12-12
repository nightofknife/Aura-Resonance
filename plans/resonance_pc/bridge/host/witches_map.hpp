#pragma once

namespace bridge {

inline constexpr auto witches_map_script = R"lua(
local park_id, gate_id = 60600003, 60700413
local home_url = path('ActivityMain/WitchsActivityMain')
local prompt_url = path('Common/ItemPrompt_Witches')

local function active_entrance(model)
    local activity = model and model.ActivityCA
    return activity and tonumber(model.ActivityId) == activity_id
        and tonumber(activity.id) == activity_id and tonumber(activity.witchesGameMap) == park_id
        and type(model.IsInActivityTime) == 'function' and model.IsInActivityTime()
        and type(model.IsEntranceQuestCompleted) == 'function' and model.IsEntranceQuestCompleted()
end

-- OpenWitchScene uses a gift first, then one previously purchased permit.
-- The prompt's itemNum and useNum can retain their prefab defaults.
local function entrance_item()
    if not out.tickets or out.tickets < 1 or not out.gift_tickets or not out.bought_tickets then return end
    local park = PlayerData:GetFactoryData(park_id, 'ParkMapFactory')
    local gift = park and park.ticketList and park.ticketList[1]
    local bought = park and park.ticketBuyItem and park.ticketBuyItem[1]
    if not gift or tonumber(gift.id) ~= 11401237 or tonumber(gift.num) ~= 1
        or not bought or tonumber(bought.id) ~= 11401262 or tonumber(park.ticketCostExtra) ~= 11401262 then return end
    if out.gift_tickets > 0 then return 11401237 end
    if out.gift_tickets == 0 and out.bought_tickets > 0 then return 11401262 end
end

local function witches_home()
    tracking.map_bag = nil
    -- A return from a dismissed prompt invalidates its authorization.
    if tracking.map_entry and (tracking.map_entry.prompt or tracking.map_entry.run_id ~= args.run_id
            or out.joined) then tracking.map_entry = nil end
    local view, model, buttons = parts('UIWitchsActivityMain')
    local join = view and view.Group_Join
    local level = join and join.Group_Level
    local enter = buttons and buttons.WitchsActivityMain_Group_Join_Group_Level_Btn__Click
    panel('home', view and view.self, activity_id, run)
    if not active_entrance(model) or not visible(level and level.Group_Can)
        or not clickable(level and level.Btn_) or type(enter) ~= 'function' then
        return wait('entrance_unavailable')
    end
    if type(run) ~= 'table' then return wait('activity_data_pending') end
    if out.joined then
        if tonumber(run.stamina) == nil then return wait('resume_data_pending') end
        offer('resume', activity_id, function() enter(nil, nil) end)
        return
    end
    local item = entrance_item()
    if not item then return wait(out.tickets == 0 and 'no_tickets' or 'ticket_data_pending') end
    out.ticket_item_id = item
    offer('enter', activity_id, function()
        enter(nil, nil)
        tracking.map_entry = {run_id=args.run_id, item=item, gift=out.gift_tickets, bought=out.bought_tickets}
    end)
end

local function witches_ticket()
    local view, model, buttons = parts('UIItemPrompt_Witches')
    local confirm = buttons and buttons.ItemPrompt_Witches_Btn_Confirm_Witches_Click
    local pending = tracking.map_entry
    local item = model and tonumber(model.itemId)
    out.ticket_item_id = item
    panel('ticket_confirm', view and view.self, item or 0, pending)
    if not pending or not args.run_id or pending.run_id ~= args.run_id
        or type(run) ~= 'table' or out.joined or pending.item ~= item
        or pending.gift ~= out.gift_tickets or pending.bought ~= out.bought_tickets
        or item ~= entrance_item() or not active_entrance(package.loaded['UIWitchsActivityMain/UIWitchsActivityMainDataModel'])
        or (pending.prompt and pending.prompt ~= (view and view.self)) then
        return wait('ticket_confirmation_unmatched')
    end
    if not clickable(view and view.Btn_Confirm_Witches) or type(confirm) ~= 'function' then
        return wait('ticket_prompt_pending')
    end
    pending.prompt = view.self
    offer('confirm_ticket', item, function()
        -- Retire the one-shot authorization before the callback can close the
        -- panel. A timeout or an exception must not put it back.
        tracking.map_entry = nil
        confirm(nil, nil)
    end)
end

local function witches_stamina()
    local view, model, buttons = parts('UIStamina')
    local park = model and model.ParkMapCA
    local index = model and tonumber(model.curSelectIndex) or 0
    local choose = buttons and buttons.Stamina_StaticGrid_Option_Group_Stamina_Btn_Choose_Click
    out.selected_index = index
    panel('stamina', view and view.self, index, park)
    if out.stamina and out.stamina >= 0 then return wait('stamina_confirmed') end
    if not out.joined or not park or tonumber(park.id) ~= park_id or type(choose) ~= 'function' then
        return wait('stamina_data_pending')
    end
    for i, data in ipairs(park.initialEnergyList or {}) do
        if tonumber(data.num) == 100 and tonumber(data.extraCost) == 0 then
            local element = model.selectElementList and model.selectElementList[i]
            if not clickable(element and element.Btn_Choose) then return wait('stamina_option_pending') end
            -- The handler submits only if this exact option was already selected.
            offer(index == i and 'confirm_free' or 'select_free', i, function() choose(nil, tostring(i)) end)
            return
        end
    end
    wait('free_stamina_unavailable')
end

local function server_cell(id)
    return run.map[tostring(id)] or run.map[id]
end

local function edge_ids(edges)
    local ids = {}
    for _, entry in ipairs(edges or {}) do ids[#ids + 1] = tonumber(entry.id) end
    return ids
end
)lua"
R"lua(

-- Only the in-run inventory is eligible. Never fall back to player goods.
-- The UTF-8 ItemFactory.mod used by WitchData.RefreshUseItems for witchItems.
local bag_mod = '\xe9\xbb\x91\xe6\x9c\x88\xe6\xb8\xb8\xe4\xb9\x90\xe5\x9f\x8e'
             .. '\xe5\x8f\xaf\xe4\xbd\xbf\xe7\x94\xa8\xe9\x81\x93\xe5\x85\xb7'
local bag_types = {
    [11401270]='floatInquiry', [11401255]='floatInquiry',
    [11401265]='energizer', [11401263]='energizer', [11401257]='guka',
    [11401258]='Broom', [11401260]='Fastpass'
}
local inquiry_targets = {
    [11401238]=60700391, [11401240]=60700390, [11401247]=60700456, [11401248]=60700363,
    [11401264]=60700504, [11401266]=60700502, [11401267]=60700276, [11401268]=60700312
}
local conversions = {
    [11401251]={11401249,11401250}, [11401259]={11401250,11401249},
    [11401261]={11401242,11401241}, [11401269]={11401241,11401242}
}
for id in pairs(inquiry_targets) do bag_types[id] = 'SealInquiry' end
for id in pairs(conversions) do bag_types[id] = 'Sealconvert' end

-- A kaleidoscope updates run.map via grid_info, even after the layout was cached.
local function read_known_seals()
    if type(run.map) ~= 'table' then return end
    out.known_seals = {}
    local function include(id)
        local cell = server_cell(id)
        local seal = tonumber(cell and cell.seal)
        if seal and seal > 0 then out.known_seals[tostring(id)] = seal end
    end
    for _, id in pairs(inquiry_targets) do include(id) end
    include(gate_id)
end

local function read_supplies()
    if not out.joined then return end
    out.stamina_max = tonumber(run.stamina_max)
    local inquiry = run.effect_items and run.effect_items.floatInquiry
    out.inquiry_rounds = tonumber(inquiry and inquiry.rounds) or 0
    if type(run.witchItems) ~= 'table' then return end
    out.bag = {}
    for id in pairs(bag_types) do
        local key = tostring(id)
        local item = run.witchItems[key]
        out.bag[key] = tonumber(item and item.num) or 0
    end
    -- The destination can itself award another lantern. Acknowledge the
    -- decrement at the first matching snapshot, before collecting rewards.
    local visit = tracking.map_bag
    if visit and visit.run_id == args.run_id and visit.armed and visit.destination
        and visit.destination == out.grid_id and out.bag['11401258'] == visit.armed - 1 then
        tracking.map_bag = nil
    end
end

local function read_route()
    if out.inquiry_rounds <= 0 then return end
    out.float_loc, out.direction = tonumber(run.float_loc), tonumber(run.direction)
    out.float_route = tonumber(run.float_route)
    local route = out.float_route and PlayerData:GetFactoryData(out.float_route, 'ListFactory')
    if route and route.carRouteList then out.route_ids = edge_ids(route.carRouteList) end
end

local function bag_visit()
    local visit = tracking.map_bag
    if visit and visit.run_id == args.run_id and visit.grid == out.grid_id then return visit end
end

local function inventory_item(id)
    local kind = bag_types[id]
    if not kind or not out.bag or (out.bag[tostring(id)] or 0) < 1 then return end
    local item = PlayerData:GetFactoryData(id, 'ItemFactory')
    if item and item.mod == bag_mod and item.playerParkItemType == kind then return item end
end

-- UseItem changes the first matching seal immediately. Re-evaluate the exact
-- four on both sides of opening the bag, and never spend an item on a tie.
local function best_conversion(visit)
    if #out.seals ~= 4 or not flame_rank or (run.other_seal and run.other_seal[1])
        or (visit and visit.used.Sealconvert) then return end
    local best, score, effect
    for id, pair in pairs(conversions) do
        local item = inventory_item(id)
        if item and tonumber(item.parkChangeItem) == pair[1] and tonumber(item.parkChangeNewItem) == pair[2] then
            local ids = {out.seals[1], out.seals[2], out.seals[3], out.seals[4]}
            for i, seal in ipairs(ids) do
                if seal == pair[1] then
                    score = score or flame_rank(out.seals, out.ticket_id)
                    if score <= 0 then return end
                    ids[i] = pair[2]
                    local rank, next_effect = flame_rank(ids, out.ticket_id)
                    if rank > score or (best and rank == score and id < best) then
                        best, score, effect = id, rank, next_effect
                    end
                    break
                end
            end
        end
    end
    if best then
        out.next_flame_score, out.next_flame_effect = score, effect
        out.next_flame_priority_rank = flame_order[effect]
    end
    return best
end

local function usable_item(id, visit, conversion)
    local kind = bag_types[id]
    -- Fastpass is shown only to the battle reader, never used from the bag.
    if not kind or kind == 'Fastpass' or (kind == 'Sealconvert' and id ~= conversion) then return end
    local key = kind == 'SealInquiry' and id or kind
    if visit and (visit.armed or visit.used[key]) then return end
    local item = inventory_item(id)
    if not item then return end
    if kind == 'floatInquiry' and out.inquiry_rounds > 0 then return end
    if kind == 'energizer' and (not out.stamina or out.stamina < 0 or not out.stamina_max
            or out.stamina >= out.stamina_max) then return end
    if kind == 'Broom' and item.parkMoveType ~= 'Option' then return end
    if kind == 'SealInquiry' then
        local target = inquiry_targets[id]
        local cell = run.map and server_cell(target)
        -- The native handler rejects even a numeric zero in the seal field.
        if tonumber(item.parkBuildingGrid) ~= target or not cell or cell.seal or tonumber(cell.com) == 1 then return end
        local here = PlayerData:GetFactoryData(out.grid_id, 'ParkGridFactory')
        local grid = PlayerData:GetFactoryData(target, 'ParkGridFactory')
        if not grid or not here or grid.floor <= here.floor or not grid.gridSealList or #grid.gridSealList == 0 then return end
    end
    return kind, key
end

local function offer_bag(view, buttons, emergency)
    local open = buttons.WitchMain_Btn_Bag_Click
    if not out.bag or type(open) ~= 'function' or not clickable(view.Btn_Bag) then return end
    local visit, available, targets = bag_visit(), {}, {}
    local conversion = not emergency and best_conversion(visit) or nil
    for id in pairs(bag_types) do
        local kind = usable_item(id, visit, conversion)
        if kind and (not emergency or kind == 'energizer' or kind == 'Broom') then
            available[#available + 1] = id
            if inquiry_targets[id] then targets[tostring(id)] = inquiry_targets[id] end
        end
    end
    if #available == 0 then return end
    table.sort(available)
    offer('open_bag', out.grid_id, function()
        visit = visit or {run_id=args.run_id, grid=out.grid_id, used={}}
        tracking.map_bag = visit
        visit.inquiry_grid_id = nil
        visit.offered = {}
        for _, id in ipairs(available) do visit.offered[id] = out.bag[tostring(id)] end
        open(nil, nil)
    end, {available=available, best_conversion=conversion, inquiry_targets=targets})
    return true
end

local function witches_bag()
    local view, model, buttons = parts('UIWitchBag')
    local items = model and model.items
    local index = model and tonumber(model.selectIndex)
    out.selected_item_id = items and tonumber(items[index])
    panel('bag', view and view.self, out.selected_item_id or 0, items)
    if not out.joined or not out.grid_id or not visible(view) or not buttons then
        return wait('bag_loading')
    end
    local visit = bag_visit()
    local close = buttons.WitchBag_Group_CommonTopLeft_Btn_Return_Click
    if type(close) == 'function' and clickable(view.Group_CommonTopLeft and view.Group_CommonTopLeft.Btn_Return) then
        offer('close_bag', out.grid_id, function()
            if visit then visit.offered = nil end
            close(nil, nil)
        end)
    end
    -- A manually opened bag may be closed, but cannot authorize consumption.
    if not visit or not visit.offered or not out.bag or not items or not index
        or type(model.IsItemCanUseInBag) ~= 'function' then return end
    local use = buttons.WitchBag_Group_ItemInfo_Btn_Use_Click
    local select_item = buttons.WitchBag_ScrollGrid__Group_Item_Group_Item_Btn_Item_Click
    local conversion = best_conversion(visit)
    for i, raw_id in ipairs(items) do
        local id = tonumber(raw_id)
        local kind, key = usable_item(id, visit, conversion)
        if kind and visit.offered[id] == out.bag[tostring(id)] and model.IsItemCanUseInBag(raw_id) then
            if index == i then
                if type(use) == 'function' and clickable(view.Group_ItemInfo and view.Group_ItemInfo.Btn_Use) then
                    local pair = conversions[id]
                    offer(kind == 'Broom' and 'arm_lantern' or 'use_item', id, function()
                        -- Reserve before invocation. UseItemRefresh can reset the
                        -- selection to 1 and rebuild the list after consumption.
                        if kind == 'Broom' then visit.armed = visit.offered[id] end
                        visit.inquiry_grid_id = inquiry_targets[id]
                        visit.used[key], visit.offered = true, nil
                        use(nil, nil)
                    end, {inquiry_grid_id=inquiry_targets[id], source_seal_id=pair and pair[1],
                          target_seal_id=pair and pair[2], priority_rank=pair and out.next_flame_priority_rank})
                end
            elseif visible(view.ScrollGrid_) and type(select_item) == 'function' then
                -- ClickBagItems takes the one-based model index. Virtualized
                -- element slots can be recycled and do not identify the item.
                offer('select_item', id, function() select_item(nil, tostring(i)) end,
                    {priority_rank=conversions[id] and out.next_flame_priority_rank})
            end
        end
    end
end

local function witches_inquiry()
    local view, _, buttons = parts('UIItemFloatInquirySettlement')
    local close = buttons and buttons.ItemFloatInquirySettlement_Btn_Close_Click
    local visit = bag_visit()
    out.inquiry_grid_id = visit and visit.inquiry_grid_id
    if out.joined and out.inquiry_grid_id then
        read_known_seals()
        out.inquiry_seal_id = out.known_seals and out.known_seals[tostring(out.inquiry_grid_id)]
    end
    -- This read-only panel is shared by floatInquiry and SealInquiry. The
    -- latter reveals one building and does not set any convoy rounds.
    panel('inquiry', view and view.self, out.grid_id, out.inquiry_grid_id or out.inquiry_rounds)
    if not out.joined or not out.grid_id
        or not clickable(view and view.Btn_Close) or type(close) ~= 'function' then
        return wait('inquiry_pending')
    end
    offer('dismiss_inquiry', out.grid_id, function() close(nil, nil) end)
end
)lua"
R"lua(
local function read_layout()
    local park = PlayerData:GetFactoryData(park_id, 'ParkMapFactory')
    if not park then return end
    -- The track itself is fixed. Location and direction still require an
    -- active floatInquiry and are exposed exclusively by read_route().
    if park.carRouteList and #park.carRouteList == 1 then
        local route = PlayerData:GetFactoryData(park.carRouteList[1].id, 'ListFactory')
        if route and route.carRouteList then out.convoy_path = edge_ids(route.carRouteList) end
    end
    local rows = {}
    -- Walk the configured IDs, not all server data. The four starting cells
    -- are separate from gridList and may have no event record.
    for _, list in ipairs({park.startList or {}, park.gridList or {}}) do
        for _, entry in ipairs(list) do
            local id = tonumber(entry.id)
            local grid = id and PlayerData:GetFactoryData(id, 'ParkGridFactory')
            if not grid or #rows >= 256 then return end
            local cell = server_cell(id)
            local seal = grid.gridSealList and #grid.gridSealList > 0 and cell and tonumber(cell.seal)
            rows[#rows + 1] = {id, tonumber(cell and cell.event) or 0, tonumber(cell and cell.com) or 0,
                               seal or 0, tonumber(grid.floor), tonumber(grid.order),
                               edge_ids(grid.canMoveGridList), edge_ids(grid.canMoveExtraGridList)}
        end
    end
    out.map = rows
end

local function witches_overview()
    local view, _, buttons = parts('UIWitchesMap')
    local info = view and view.Group_BuildingInfo
    local expanded = visible(info)
    panel('overview', view and view.self, out.grid_id, expanded)
    if not out.joined or not out.grid_id or not WitchData.inWitchMap or not visible(view) or not buttons then
        return wait('overview_loading')
    end
    local group, close, action
    if expanded then
        group = info.Btn_Close
        close = buttons.WitchesMap_Group_BuildingInfo_Btn_Close_Click
        action = 'dismiss_building'
    else
        group = view.Group_CommonTopLeft and view.Group_CommonTopLeft.Btn_Return
        close = buttons.WitchesMap_Group_CommonTopLeft_Btn_Return_Click
        action = 'close_overview'
    end
    if type(close) ~= 'function' or not clickable(group) then return wait('overview_loading') end
    offer(action, out.grid_id, function() close(nil, nil) end)
end

local function offer_overlay(view, group, kind, action, click)
    panel(kind, view.self, out.grid_id, group.self)
    if not clickable(group.Img_ and group.Img_.Btn_) or type(click) ~= 'function' then
        return wait('overlay_pending')
    end
    offer(action, out.grid_id, function() click(nil, nil) end)
end

local function legal_edge(grid, id, lantern)
    for _, edge in ipairs(grid.canMoveGridList or {}) do
        if tonumber(edge.id) == id then return true end
    end
    if lantern then
        for _, edge in ipairs(grid.canMoveExtraGridList or {}) do
            if tonumber(edge.id) == id then return true end
        end
    end
    return false
end

local function grid_click(listener)
    if not listener or not listener.enabled or not listener.gameObject.activeInHierarchy then return end
    -- UIWitchMainDataController.AddEventTrigger binds its local onBtnClick
    -- to this EventTrigger. Its closure captures the actual gridData and does
    -- not inspect eventData. Preserve the native lantern and reward callbacks.
    local triggers = listener.triggers
    if not triggers then return end
    local pointer = CS.UnityEngine.EventSystems.EventTriggerType.PointerClick
    local entry
    for i = 0, triggers.Count - 1 do
        local candidate = triggers[i]
        if candidate.eventID == pointer then
            if entry then return end
            entry = candidate
        end
    end
    if not entry or not entry.callback then return end
    local ok, handler = pcall(function() return listener.OnPointerClick end)
    if ok and type(handler) == 'function' then
        return function() listener:OnPointerClick(nil) end
    end
    if type(entry.callback.Invoke) == 'function' then
        return function() entry.callback:Invoke(nil) end
    end
end

local function destination_data(model, id)
    local target = model.gridList[id]
    if not target or tonumber(target.id) ~= id or tonumber(target.floor) ~= out.floor + 1 then return end
    local destination = PlayerData:GetFactoryData(id, 'ParkGridFactory')
    local cell = server_cell(id)
    local event = cell and tonumber(cell.event)
    if not destination or tonumber(destination.floor) ~= out.floor + 1 or not event
        or event ~= tonumber(target.eventId) or tonumber(cell.com) == 1 then return end
    return {id=id, floor=tonumber(destination.floor), order=tonumber(destination.order), event_id=event}
end

-- Preview only. UseItemCalculateNextTriggers must actually bind an enabled
-- listener to the chosen grid before an extra destination becomes clickable.
local function read_extra_moves(model, grid)
    if not inventory_item(11401258) then return end
    out.extra_moves = {}
    for _, edge in ipairs(grid.canMoveExtraGridList or {}) do
        local id = tonumber(edge.id)
        if id and not legal_edge(grid, id, false) then
            local data = destination_data(model, id)
            if data then out.extra_moves[#out.extra_moves + 1] = data end
        end
    end
end

local function offer_move(model, grid, target, visit)
    local id = tonumber(target.id)
    if not id or model.gridList[id] ~= target or not legal_edge(grid, id, out.lantern)
        or (target.isBroomSelect == true) ~= out.lantern then return end
    if out.lantern then
        if tonumber(target.broomEventId) ~= out.lantern_event_id
            or tonumber(target.useBroomItemId) ~= out.lantern_item_id then return end
    elseif out.com ~= 1 and out.floor > 0 then return end
    local data = destination_data(model, id)
    if not data then return end
    local click = grid_click(target.listener)
    if not click then return end
    data.lantern = out.lantern
    offer('move', id, function()
        -- The item is not consumed by its bag button. Only this callback
        -- submits ReqUseBroomItem, so an indeterminate move cannot be retried.
        if out.lantern_item_id then visit.destination = id end
        click()
    end, data)
end

local function witches_board(gate)
    local view, model, buttons = parts('UIWitchMain')
    local id = out.grid_id
    if not out.joined or not run or type(run.map) ~= 'table' or not id or id <= 0
        or not model or not model.isInited or not model.gridList then
        return wait('board_loading')
    end
    local grid = PlayerData:GetFactoryData(id, 'ParkGridFactory')
    local cell = server_cell(id)
    -- On a new run InitPlayer can resolve a starting point from ParkGridFactory
    -- even when neither the network map nor the scene instantiates that cell.
    if not grid or (tonumber(grid.floor) ~= 0 and not model.gridList[id]) then return wait('grid_pending') end
    out.floor, out.order = tonumber(grid.floor), tonumber(grid.order)
    out.com, out.event_id = tonumber(cell and cell.com), tonumber(cell and cell.event)
    read_known_seals()
    read_route()
    if args.include_map then read_layout() end
    local previous = tracking.map_bag
    if previous and previous.run_id == args.run_id and previous.armed and previous.grid ~= id then
        return wait('lantern_unverified')
    end
    if gate then
        local entry, _, handlers = parts('UIToWitchHouse')
        local close = handlers and handlers.ToWitchHouse_Btn_Close_Click
        panel('gate', entry and entry.self, id, cell)
        if out.floor ~= 16 or out.com ~= 1 or model.toWitchHouseCompleted
            or not legal_edge(grid, gate_id, false) or not model.gridList[gate_id]
            or not clickable(entry and entry.Btn_Close) or type(close) ~= 'function' then
            return wait('gate_pending')
        end
        if not out.stamina or not model.move_consume or out.stamina < model.move_consume then
            return wait('stamina_insufficient')
        end
        offer('enter_gate', gate_id, function() close(nil, nil) end)
        return
    end
    if not visible(view) or not buttons or model.mainPanel ~= url then return wait('board_loading') end
    if model.isFireworkAnimPlaying or visible(view.Img_FireMask) then return wait('firework_animation') end
    if visible(view.Group_TicketShow) then
        return offer_overlay(view, view.Group_TicketShow, 'ticket_info', 'dismiss_ticket',
                             buttons.WitchMain_Group_TicketShow_Img__Btn__Click)
    end
    if visible(view.Group_SealShow) then
        if out.floor ~= 20 or not model.bossEventId then return wait('firework_context_pending') end
        return offer_overlay(view, view.Group_SealShow, 'fireworks', 'show_fireworks',
                             buttons.WitchMain_Group_SealShow_Img__Btn__Click)
    end
    panel('board', view.self, id, model.triggers)
    if out.floor == 16 and out.com == 1 then return wait('gate_opening') end
    local float = package.loaded['UIWitchMain/UIWitchMainFloatController']
    if float and float.isMoving then return wait('moving') end
    if not out.floor or type(model.triggers) ~= 'table' then return wait('moves_pending') end
    if (run.other_seal and run.other_seal[1]) or (run.temp_select and run.temp_select.item_guka
        and #run.temp_select.item_guka > 0) then return wait('reward_pending') end
    local first = model.triggers[1]
    local visit = bag_visit()
    out.lantern = first and first.isBroomSelect == true or false
    if out.lantern then
        out.lantern_item_id = tonumber(first.useBroomItemId)
        out.lantern_event_id = tonumber(first.broomEventId)
        if out.lantern_item_id then
            local item = inventory_item(11401258)
            if out.lantern_item_id ~= 11401258 or first.broomEventId ~= nil or not visit
                or not visit.armed or visit.destination or not item or item.parkMoveType ~= 'Option'
                or visit.armed ~= out.bag['11401258'] then return wait('lantern_unverified') end
        else
            local event = out.lantern_event_id == 88800524 and PlayerData:GetFactoryData(88800524, 'MonopolyEventFactory')
            if not event or event.moveType ~= 'Option' or first.useBroomItemId ~= nil
                or (visit and visit.armed) then return wait('lantern_unverified') end
        end
    else
        if visit and visit.armed then return wait('lantern_pending') end
        if out.com == 0 or (out.floor > 0 and out.com ~= 1) then
            -- On resume DealEventAfterInMap reopens the last chain entry.
            -- Never start a second event or advance past the unfinished cell.
            local events = run.end_events
            local current = events and events[#events] or run.start_id
            out.pending_event_id = tonumber(tostring(current):match('^(%d+)')) or out.event_id
            return wait('event_pending')
        end
        if not first or not out.stamina or not model.move_consume then return wait('moves_pending') end
        read_extra_moves(model, grid)
        if out.stamina < model.move_consume then
            if offer_bag(view, buttons, true) then return end
            return wait('stamina_insufficient')
        end
    end
    for _, target in ipairs(model.triggers) do offer_move(model, grid, target, visit) end
    if #out.rows == 0 then return wait('grid_click_pending') end
    if not out.lantern then offer_bag(view, buttons) end
    local books = buttons.WitchMain_Btn_Guka_Click
    if not out.lantern and clickable(view.Btn_Guka) and type(books) == 'function' then
        offer('open_books', id, function() books(nil, nil) end)
    end
end

local function read_witches_map()
    if url ~= prompt_url and url ~= home_url then tracking.map_entry = nil end
    read_supplies()
    if url == home_url then
        witches_home()
    elseif url == prompt_url then
        witches_ticket()
    elseif url == path('Main/Stamina') then
        witches_stamina()
    elseif url == path('Main/WitchBag') then
        witches_bag()
    elseif url == path('Main/ItemFloatInquirySettlement') then
        witches_inquiry()
    elseif url == path('Common/Tips_Witches') then
        -- Energizers display a timed notice. It closes itself in update().
        panel('tip')
        wait('tip_animating')
    elseif url == path('Map/WitchesMap') then
        witches_overview()
    elseif url == path('Main/WitchMain') or url == path('Main/ToWitchHouse') then
        witches_board(url == path('Main/ToWitchHouse'))
    else
        return nil
    end
    return true
end
)lua";

} // namespace bridge
