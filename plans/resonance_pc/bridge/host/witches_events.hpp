#pragma once

namespace bridge {

inline constexpr auto witches_events_script = R"lua(
local read_witches_events
do
local function ca(id, factory)
    id = tonumber(id)
    if id and id > 0 then return PlayerData:GetFactoryData(id, factory) end
end

-- Grid callbacks receive a one-based *display* position as their second argument.
-- Resolve it again on every read; callers identify a choice by the actual item ID.
local function button(action, id, widget, handler, position, detail)
    if type(handler) ~= 'function' or not clickable(widget) then return end
    offer(action, id, function()
        handler(nil, position and tostring(position) or nil)
        return 'submitted'
    end, detail)
end

local function pages_only(list, amount)
    local cost = list and list[1]
    return cost and not list[2] and tonumber(cost.id) == 11401256
        and tonumber(cost.num) == amount and (tonumber(run.coin) or -1) >= amount
end

-- Reuse the main panel's lookup, just like UIWitchMainDataModel.GetSealEffect.
-- Rebuilding all 35 combinations for every bag item would stall the UI thread.
local flames = {[11401242]=true, [11401250]=true, [11401241]=true, [11401249]=true}
flame_effect = function(ids)
    if not ids or #ids ~= 4 then return nil end
    local _, model = parts('UIWitchMain')
    local weights = model and model.sealEffectWeight
    local combos = model and model.CombineSealEffectList
    local total = 0
    for i = 1, 4 do
        if not flames[ids[i]] then return nil end
        local weight = weights and tonumber(weights[tostring(ids[i])])
        total = total and weight and total + weight
    end
    if total and combos then return tonumber(combos[tostring(total)]) end
    local effects = WitchData.GetSealEffect and WitchData.GetSealEffect(ids)
    return effects and tonumber(effects[1])
end
-- Prefer party-wide effects to the 12 element-specific bonuses when the deck is
-- unknown. The yellow ticket also buffs the electric combo.
local flame_scores = {
    -- Attack per energy spent, four red, rainbow, four blue, on-gain healing, damage reduction.
    [60800055]=100, [60800072]=98, [60800071]=96, [60800063]=88, [60800069]=82, [60800078]=81,
    -- Energy, four yellow, four purple, conditional mitigation and attack/defence scaling.
    [60800057]=80, [60800077]=78, [60800066]=76, [60800047]=70, [60800046]=65,
    [60800054]=57, [60800048]=55, [60800059]=55, [60800053]=55, [60800075]=50,
    [60800052]=47, [60800067]=43, [60800076]=40, [60800070]=40, [60800056]=40,
    [60800079]=38, [60800050]=28,
}
flame_rank = function(ids, ticket)
    local effect = flame_effect(ids)
    if not effect or effect < 60800045 or effect > 60800079 then return 0 end
    -- Each explicit step exceeds the cauldron's 12-point improvement threshold.
    -- The unsorted tail retains the deck-independent ranking and tie behaviour.
    local rank = flame_order[effect]
    if rank then return 100 + 12 * (36 - rank), effect end
    if effect == 60800051 and ticket == 11401239 then return 52, effect end
    return flame_scores[effect] or 30, effect
end

-- Keep the current four on ties. Never edit user_seal or the outgoing snapshot.
local function best_slot(ids, incoming)
    local target, best, effect = -1, flame_rank(ids, out.ticket_id)
    local candidate = {ids[1], ids[2], ids[3], ids[4]}
    for i, old in ipairs(ids) do
        candidate[i] = incoming
        local score, next_effect = flame_rank(candidate, out.ticket_id)
        if score > best then target, best, effect = i, score, next_effect end
        candidate[i] = old
    end
    return target, best, effect
end

local function best_copy()
    local ids = out.seals
    if #ids ~= 3 and #ids ~= 4 then return nil end
    local current = flame_rank(ids, out.ticket_id)
    if #ids == 4 and current == 0 then return nil end
    local pos, best, effect = nil, current, nil
    for i, id in ipairs(ids) do
        local score, next_effect
        if #ids == 3 then
            score, next_effect = flame_rank({ids[1], ids[2], ids[3], id}, out.ticket_id)
        else
            local slot
            slot, score, next_effect = best_slot(ids, id)
        end
        if score > best then pos, best, effect = i, score, next_effect end
    end
    if best >= 75 and best - current >= 12 then return pos, best, effect end
end

local function copy_choice()
    local pos, score, effect = best_copy()
    out.copy_pos, out.copy_score = pos, score
    out.next_flame_effect, out.next_flame_score = effect, score
    out.next_flame_priority_rank = flame_order[effect]
    return pos
end

local shops = {[88800406]=true, [88800493]=true, [88800516]=true}
local shop_dialogs = {[88800358]=88800406, [88800518]=88800406, [88800472]=88800493,
                      [88800481]=88800493, [88800470]=88800516, [88800514]=88800516}

local function free_transition(id, dest)
    if id <= 0 then return true end
    if not dest or shops[id] or (dest.CostList and next(dest.CostList)) then return false end
    if id == 88800402 or id == 88800491 then return true end -- book or tea
    if id == 88800524 then return dest.moveType == 'Option' end
    -- First and repeat NPC encounters, treasure, landmarks and the moving float
    -- all use ordinary dialogue chains. Native callbacks own rewards and completion.
    return id >= 88800358 and id <= 88800540 and id ~= 88800398
        and dest.dialogList and dest.dialogList[1] ~= nil
end

local function dialog(v, m, b)
    local event = ca(m.eventId, 'MonopolyEventFactory')
    local data = event and event.dialogList and event.dialogList[1]
    if not data or m.isEndingEvent or not v.Img_BG then return wait('dialog_loading') end
    local two = visible(v.Img_BG.Group_TwoOption)
    local key = two and 'Group_TwoOption' or 'Group_OneOption'
    local group = v.Img_BG[key]
    if not visible(group) or two ~= (type(data.selection2) == 'string' and data.selection2 ~= '') then
        return wait('dialog_options_loading')
    end
    local id = tonumber(m.eventId)
    local token = tostring(data.selection1Next) .. '/' .. tostring(data.selection2Next)
    if id == 88800442 then token = token .. '/' .. table.concat(out.seals, ',') end
    panel('dialog', v.self, id, token)
    out.dialog_id = id
    local npc = tonumber(data.eventNPC)
    if npc and npc > 0 then out.npc_id = npc end
    if event.isCar then out.car_event = true end
    local function option(pos, amount)
        local name = pos == 1 and 'Btn_Option_000' or 'Btn_Option_001'
        local next_id = tonumber(data['selection' .. pos .. 'Next']) or -1
        local dest = ca(next_id, 'MonopolyEventFactory')
        if amount then
            if not dest or not pages_only(dest.CostList, amount) then return end
            if amount == 80 and (dest.sealEventType ~= 'copyOneSeal' or tonumber(dest.sucid) ~= 88800540) then return end
            if amount == 50 and (dest.sealEventType ~= 'refreshSealToFull' or tonumber(dest.sucid) ~= 88800539) then return end
        elseif not free_transition(next_id, dest) then
            return wait('dialog_options_changed')
        end
        local handler = b['WitchesEvent_Img_BG_' .. key .. '_' .. name .. '_Click']
        local detail = {next_id=next_id, cost=amount or 0}
        if amount == 80 then detail.priority_rank = out.next_flame_priority_rank end
        if amount then
            if type(handler) ~= 'function' or not clickable(group[name]) then return end
            offer('dialog_option', pos, function()
                -- A balance change can be visible before the result overlay opens.
                -- Do not interpret that new revision as another cauldron visit.
                tracking.ev_cauldron = {run=run, run_id=args.run_id, grid=out.grid_id,
                    id=next_id, seals=table.concat(out.seals, ',')}
                handler(nil, nil)
                return 'submitted'
            end, detail)
        else
            button('dialog_option', pos, group[name], handler, nil, detail)
        end
    end
    if id == 88800442 then
        -- Copy only for a strong, predictable upgrade. Never reroll a completed set.
        if tracking.ev_cauldron or not two or not event.isBack then return wait('cauldron_options_loading') end
        if (out.coin or 0) >= 80 and tonumber(data.selection2Next) == 88800467 and copy_choice() then option(2, 80) end
        if #out.seals < 4 and tonumber(data.selection1Next) == 88800464 then option(1, 50) end
        button('dialog_back', id, v.Group_CommonTopLeft and v.Group_CommonTopLeft.Btn_Return,
            b.WitchesEvent_Group_CommonTopLeft_Btn_Return_Click)
        return
    end
    local first = tonumber(data.selection1Next)
    -- Decline shops and the broken lantern's random teleport. The intact lantern
    -- lets the route planner select a destination on the map.
    if not two then
        if id == 88800398 then return wait('random_lantern_pending') end
        option(1)
    elseif (tonumber(data.selection2Next) or -1) > 0 then
        return wait('dialog_options_changed')
    elseif (shop_dialogs[id] and shop_dialogs[id] == first) or (id == 88800451 and first == 88800398) then
        option(2)
    elseif id == 88800502 and first == 88800422 then
        option(1)
    else
        return wait('dialog_options_changed')
    end
end
)lua"
R"lua(

local function shop(v, m, b)
    local id = tonumber(m.eventId)
    if type(m.selectInfo) ~= 'table' or not shops[id] then return wait('shop_loading') end
    panel('shop', v.self, id, m.selectInfo)
    local prompt = UIManager:GetPanel('UI/Common/Prompt/Prompt')
    if prompt and prompt.IsActive then return wait('unexpected_prompt') end
    out.goods = {}
    -- Some offers have identical item IDs at different prices. Only expose the
    -- native return button, whose handler sends the no-purchase index (-1).
    for _, row in ipairs(m.selectInfo) do
        local cfg = ca(row.dialog_id, 'MonopolyEventFactory')
        for _, item in ipairs(cfg and cfg.goodsList or {}) do
            if tonumber(item.index) == tonumber(row.index) and tonumber(item.id) == tonumber(row.id) then
                out.goods[#out.goods+1] = {id=tonumber(row.id), remaining=tonumber(row.limit),
                    dialog_id=tonumber(row.dialog_id), index=tonumber(row.index),
                    currency=tonumber(item.currencyId), cost=tonumber(item.currencyNum)}
                break
            end
        end
    end
    button('leave_shop', id, v.Group_CommonTopLeft and v.Group_CommonTopLeft.Btn_Return,
        b.WitchesShop_Group_CommonTopLeft_Btn_Return_Click)
end

local function fountain(v, m, b)
    local cfg = ca(m.eventId, 'MonopolyEventFactory')
    local grid = v.StaticGrid_BuffList and v.StaticGrid_BuffList.grid
    if tonumber(m.eventId) ~= 88800491 or not grid or not cfg or type(m.selectInfo) ~= 'table'
        or #m.selectInfo ~= tonumber(cfg.buffNum) or (cfg.CostList and next(cfg.CostList)) then
        return wait('fountain_loading')
    end
    panel('fountain', v.self, tonumber(m.eventId), m.selectInfo)
    local positions, allowed = {}, {}
    for _, buff in ipairs(cfg.buffList or {}) do
        local id = tonumber(buff.id)
        if id then allowed[id] = true end
    end
    for pos, value in ipairs(m.selectInfo) do
        local id = tonumber(value)
        if not allowed[id] then return wait('fountain_choices_changed') end
        positions[id] = pos
    end
    -- Explicit choices first, then unconditional healing and the built-in order.
    local function offer_buff(id)
        local pos = positions[id]
        if pos then
            positions[id] = nil
            local element = grid[pos]
            button('choose_buff', id, element and element.Btn_Buy,
                b.WitchesTeaBuff_StaticGrid_BuffList_Group_TeaBuff_Btn_Buy_Click, pos,
                {position=pos, priority_rank=tea_order[id]})
        end
    end
    for _, id in ipairs(strategy.tea_priority or {}) do offer_buff(id) end
    for _, id in ipairs({12303145,12303146,12303143,12303140,12303139,12303141,
                         12303138,12303137,12303142,12303136,12303144}) do offer_buff(id) end
end

local function cauldron(v, m, b)
    local id = tonumber(m.eventId)
    if not id or m.isSubmitting then return wait('cauldron_loading') end
    local selected = tonumber(m.selectIndex) or 0
    local token = table.concat(out.seals, ',')
    panel('cauldron', v.self, id, tostring(selected) .. '/' .. token)
    if id == 88800464 and m.sealEventType == 'refreshSealToFull' and visible(v.Group_GetMulti) then
        -- The reroll was already charged on the previous screen.
        button('dismiss_reroll', id, v.Img_mask and v.Img_mask.Btn_, b.ChangeSealEvent_Img_mask_Btn__Click)
    elseif id == 88800467 and m.sealEventType == 'copyOneSeal' and visible(v.Group_Copy) then
        local requested = tracking.ev_cauldron
        if not requested or requested.id ~= id then return wait('copy_not_requested') end
        if requested.submitted then return wait('cauldron_loading') end
        if requested.seals ~= token then return wait('seal_changed') end
        local cfg = ca(id, 'MonopolyEventFactory')
        if not cfg or cfg.sealEventType ~= m.sealEventType or tonumber(cfg.sucid) ~= 88800540
            or not pages_only(cfg.CostList, 80) then return wait('copy_cost_changed') end
        local seals = m.sealList or {}
        local grid = v.Group_Copy.Group_Deal and v.Group_Copy.Group_Deal.StaticGrid_Seal
        if #seals ~= #out.seals then return wait('seal_count_changed') end
        for pos, seal in ipairs(seals) do
            if tonumber(seal) ~= out.seals[pos] then return wait('seal_changed') end
        end
        local preferred = copy_choice()
        if not preferred then return wait('no_seal_to_copy') end
        if preferred == selected then
            local confirm = b.ChangeSealEvent_Group_Copy_Btn_Confirm_Click
            if type(confirm) ~= 'function' or not clickable(v.Group_Copy.Btn_Confirm) then return end
            offer('confirm_copy', selected, function()
                requested.submitted = true
                confirm(nil, nil)
                return 'submitted'
            end, {seal_id=tonumber(seals[selected]), cost=80, priority_rank=out.next_flame_priority_rank})
        else
            local element = grid and grid.grid and grid.grid[preferred]
            button('select_copy', preferred, element and element.Btn_Instead,
                b.ChangeSealEvent_Group_Copy_Group_Deal_StaticGrid_Seal_Group_Seal_Btn_Instead_Click, preferred,
                {seal_id=tonumber(seals[preferred]), priority_rank=out.next_flame_priority_rank})
        end
    end
end

local function seal(v, m, b)
    local incoming = tonumber(m.NewSealId)
    local pending = run.other_seal and next(run.other_seal) ~= nil
    local selected = tonumber(m.CurSelectPos) or 0
    if not flames[incoming] then return wait('seal_loading') end
    if m.WitchEventNextId and tonumber(m.WitchEventNextId) ~= 88800540 then
        return wait('dialog_options_changed')
    end
    local token = tostring(selected) .. '/' .. tostring(pending) .. '/' .. table.concat(out.seals, ',')
    panel('seal', v.self, incoming, token)
    out.incoming_seal = incoming
    out.flame_score, out.flame_effect = flame_rank(out.seals, out.ticket_id)
    out.flame_priority_rank = flame_order[out.flame_effect]
    if m.IsConvert then
        -- Bag conversions update the specified slot before opening this animation.
        local slot = tonumber(m.ConvertIndex)
        if pending or tonumber(m.TargetId) ~= incoming or out.seals[slot] ~= incoming then
            return wait('seal_conversion_pending')
        end
        out.converted_slot = slot
    end
    if not pending then
        button('dismiss_seal', incoming, v.Img_mask and v.Img_mask.Btn_, b.Seal_Img_mask_Btn__Click)
        return
    end
    local deal = v.Group_Multi and v.Group_Multi.Group_Deal
    local grid = deal and deal.StaticGrid_Seal and deal.StaticGrid_Seal.grid
    if not grid or not visible(deal) or m.IsSelected or m.IsConvert or tonumber(m.OtherSeal) ~= incoming
        or tonumber(run.other_seal[1]) ~= incoming then return wait('seal_transition') end
    local list = m.SealList or {}
    if #list ~= 4 or #out.seals ~= 4 then return wait('seal_count_changed') end
    for i, entry in ipairs(list) do
        if tonumber(entry.id) ~= out.seals[i] then return wait('seal_changed') end
    end
    if out.flame_score == 0 then return wait('seal_effect_unknown') end
    local target, score, effect = best_slot(out.seals, incoming)
    out.next_flame_score, out.next_flame_effect = score, effect
    out.next_flame_priority_rank = flame_order[effect]
    -- The client highlights the first click and commits a second click on that same slot.
    local action = selected == target and 'confirm_seal' or 'select_seal'
    if target == -1 then
        button(action, 0, deal.Btn_Drop, b.Seal_Group_Multi_Group_Deal_Btn_Drop_Click, nil,
            {priority_rank=out.next_flame_priority_rank})
    else
        button(action, target, grid[target] and grid[target].Btn_Instead,
            b.Seal_Group_Multi_Group_Deal_StaticGrid_Seal_Group_Seal_Btn_Instead_Click, target,
            {old_id=tonumber(list[target].id), priority_rank=out.next_flame_priority_rank})
    end
end
)lua"
R"lua(
-- Heuristic for the 2nd event's GuKa/Skill table. No assumptions about the squad.
-- Only these 27 may be equipped or upgraded. The other eight trade away HP,
-- ally damage or enemy vulnerability. New, unreviewed books also stay in the bag.
local priority = {
    -- Party damage, starting resources, cost-based scaling and general buffs.
    [60200106]=120,[60200064]=100,[60200119]=92,[60200135]=88,[60200129]=82,
    [60200121]=77,[60200173]=74,[60200148]=70,[60200147]=68,[60200154]=63,
    [60200136]=61,[60200153]=59,[60200108]=57,[60200065]=54,[60200107]=45,
    -- Depend on specific cards, damage types, factions or summons.
    [60200105]=30,[60200165]=28,[60200166]=28,[60200126]=26,[60200059]=24,
    [60200123]=23,[60200137]=22,[60200160]=22,[60200120]=20,[60200152]=20,
    [60200092]=18,[60200125]=18,
}
-- Inventory preferences may include a collectible that must never be placed.
-- Keep the equipment allowlist independent of the user's acquisition order.
for id in pairs(blocked_books) do priority[id] = nil end
local function book_entry(map, id)
    return map and (map[tostring(id)] or map[id])
end

local function book_score(row)
    -- Even the last explicit rank beats the largest built-in level bonus.
    if row.priority_rank and not row.owned then return 200 - row.priority_rank end
    if not priority[row.id] then return -1000 end
    if row.owned then return -200 end
    if row.fits == false then return -100 end
    return priority[row.id] + math.min(32, 8 * (row.level - 1))
end
local function rank_books(rows)
    table.sort(rows, function(a, b)
        if book_score(a) ~= book_score(b) then return book_score(a) > book_score(b) end
        return a.position < b.position
    end)
    return rows
end

-- Use the native rotated shape including holes. TryAutoPlace needs either a
-- legal unrotated fit or a free in-bounds origin for its GetEmptyGrid fallback.
local function book_target(m, id, free, first_only)
    local function fits(block, x, y)
        for dx, column in ipairs(block.shape) do
            for dy, value in ipairs(column) do
                if not free(x+dx-1, y+dy-1, value) then return false end
            end
        end
        return true
    end
    local best, can_start
    for rotation=0,3 do
        local block = m.GetBlockData(id, rotation)
        if not block or not block.shape or #block.shape == 0 then return end
        for x=1,m.BoardWidth-block.width+1 do
            -- Leave consecutive columns free for large books. On ties use
            -- fewer rotations and the same scan order as TryAutoPlace.
            local right = x + block.width - 1
            if best and right >= best.right then break end
            for y=1,m.BoardHeight-block.height+1 do
                if rotation == 0 and free(x, y, 1) then can_start = true end
                if fits(block, x, y) then
                    best = {x=x, y=y, rotation=rotation, right=right}
                    if first_only then return best end
                    break
                end
            end
        end
        if not can_start and not best then return end
    end
    return best
end

-- At a choice screen the bag model may be closed or stale. Project only saved
-- positions, without calling InitBoard or requiring a UI module for the first time.
local function saved_book_space()
    local _, m = parts('UIGuKa')
    if not m or m.BoardWidth ~= 12 or m.BoardHeight ~= 5 or not next(run.wearing or {})
        or type(m.GetBlockData) ~= 'function' or type(m.ConvertIndex2Pos) ~= 'function' then return end
    local used = {}
    for id, slot in pairs(run.wearing) do
        local index, rotation = tonumber(slot.index), tonumber(slot.rotateIndex)
        if not index or index < 1 or index > 60 or not rotation or rotation < 0 or rotation > 3 then return end
        local x, y = m.ConvertIndex2Pos(index)
        local block = m.GetBlockData(id, rotation)
        if not block or not block.shape then return end
        for dx, column in ipairs(block.shape) do
            for dy, value in ipairs(column) do
                if value == 1 then used[(y+dy-2)*12+x+dx-1] = true end
            end
        end
    end
    return function(id)
        local function free(x, y, value) return value == 0 or not used[(y-1)*12+x] end
        return book_target(m, id, free, true) ~= nil
    end
end

local function free_book_refresh(v, m, b, list, best)
    if strategy.free_refresh == false then return false end
    local previous = tracking.ev_refresh
    local free = run.free_guka_refresh
    local group = v.Group_Choose and v.Group_Choose.Group_Refresh
    local btn = group and group.Btn_Refresh
    local refresh = b.GuKaChoose_Group_Choose_Group_Refresh_Btn_Refresh_Click
    if not out.grid_id or (previous and previous.run == run and previous.used[out.grid_id])
        or m.rewardType ~= 'guka' or m.IsOptional or m.IsRefresh ~= true or #list ~= 3
        or type(free) ~= 'number' or free < 1 or free % 1 ~= 0 or free > (tonumber(run.max_free_guka_refresh) or 3)
        or book_score(best) >= 45
        or type(refresh) ~= 'function' or not clickable(btn) or not visible(btn.Group_Pay1)
        or not btn.Group_Pay2 or visible(btn.Group_Pay2) or visible(group.Group_NoInteractive) then return false end
    -- The same button can charge premium currency. Both the active reward event
    -- and the free-only UI state are re-read by the dispatcher before the click.
    local events = run.end_events or {}
    local event = events[#events] or run.start_id
    if tonumber(tostring(event):match('^([^:]+)')) ~= 88800402 then return false end
    offer('refresh_books_free', free, function()
        local used = previous and previous.run == run and previous.used or {}
        used[out.grid_id] = true
        tracking.ev_refresh = {run=run, grid=out.grid_id, used=used, list=list, free=free, paid=run.pay_guka_refresh}
        refresh(nil, nil)
        return 'submitted'
    end, {cost=0})
    return true
end

local function book_choice(v, m, b)
    local list, source = m.GuKaList, m.rewardType
    if m.IsSelect or type(list) ~= 'table' or #list < 1 or #list > 35
        or (source ~= 'guka' and source ~= 'item_guka') or not run.temp_select
        or run.temp_select[source] ~= list then return wait('book_choices_loading') end
    local index = tonumber(m.CurSelectIdx) or 0
    panel('book_choice', v.self, index, list)
    out.book_optional, out.book_source = m.IsOptional == true, source
    out.free_book_refreshes = tonumber(run.free_guka_refresh)
    local previous = tracking.ev_refresh
    if source == 'guka' and previous and previous.list and previous.run == run and previous.grid == out.grid_id then
        if list == previous.list or out.free_book_refreshes ~= previous.free - 1
            or run.pay_guka_refresh ~= previous.paid then return wait('book_refresh_pending') end
        previous.list = nil
    end
    local choices, room = {}, saved_book_space()
    for pos, value in ipairs(list) do
        local id = tonumber(value)
        if not id or not ca(id, 'GuKaFactory') then return wait('unknown_book') end
        local info = book_entry(run.guka, id)
        local owned = info and tonumber(info.had)==1 or false
        choices[pos] = {id=id, position=pos, owned=owned, blocked=not priority[id],
                        level=tonumber(info and info.lv) or 1, priority_rank=not owned and book_order[id] or nil}
        if room and priority[id] and not choices[pos].owned then choices[pos].fits = room(id) end
    end
    local selected = choices[index]
    out.book_candidates = rank_books(choices)
    if index > 0 then
        if not selected then return wait('book_choice_changed') end
        button('confirm_book', selected.id, v.Group_Sure and v.Group_Sure.Btn_,
            b.GuKaChoose_Group_Sure_Btn__Click, nil, {position=index, level=selected.level,
             priority_rank=selected.priority_rank, blocked=selected.blocked, owned=selected.owned, fits=selected.fits})
        return
    end
    if free_book_refresh(v, m, b, list, choices[1]) then return end
    for _, row in ipairs(choices) do
        local pos = row.position
        local detail = {level=row.level, owned=row.owned, position=pos, fits=row.fits,
                        priority_rank=row.priority_rank, blocked=row.blocked}
        if m.IsOptional then
            -- The optional list is virtualized. Its native handler takes the model index.
            local pick = b.GuKaChoose_Group_Optional_ScrollGrid__Group_Item_Group_1_Btn_SelectGuKa_Click
            if visible(v.Group_Optional) and type(pick) == 'function' then
                offer('select_book', row.id, function() pick(nil, tostring(pos)); return 'submitted' end, detail)
            end
        else
            local group = v.Group_Choose and v.Group_Choose['Group_' .. pos]
            button('select_book', row.id, group and group.Btn_SelectGuKa,
                b['GuKaChoose_Group_Choose_Group_' .. pos .. '_Btn_SelectGuKa_Click'], nil, detail)
        end
    end
end

)lua"
R"lua(
local function upgrade(v, m, b)
    local selected = tonumber(m.CurSelectGuKaIndex)
    local remaining = tonumber(m.RemainUpgradeCount)
    local effect = visible(v.Group_Effect)
    if m.IsClosing or not remaining or not selected or not m.BagData
        or remaining ~= tonumber(run.guka_num or 0) then return wait('upgrade_loading') end
    panel('book_upgrade', v.self, remaining, selected .. '/' .. tostring(m.CurSelectGuKaId) .. '/' .. tostring(effect))
    out.upgrades_left = remaining
    local spent = tracking.ev_upgrade
    if spent and spent.run == run and spent.grid == out.grid_id then
        local book = book_entry(run.guka, spent.id)
        if remaining ~= spent.remaining - 1 or out.coin ~= spent.coin - 50 or not book
            or tonumber(book.lv) ~= spent.level + 1 then return wait('upgrade_pending') end
        tracking.ev_upgrade = nil
    end
    if effect then
        button('close_upgrade_effect', 1, v.Group_Effect.Btn_Close, b.GuKaUpgrade_Group_Effect_Btn_Close_Click)
        return
    end
    if visible(v.Video_Majila) then return wait('upgrade_animation') end
    -- Each level costs 50 pages and adds the same increment. Rank the gain
    -- on equipped books, re-reading their positions after each bag rebuild.
    local choices = {}
    if remaining > 0 then
        for pos, row in ipairs(m.BagData) do
            local id, level = tonumber(row.id), tonumber(row.lv)
            local info = book_entry(run.guka, id)
            local cfg = ca(id, 'GuKaFactory')
            local link = cfg and cfg.upgradeCostList and cfg.upgradeCostList[level]
            local cost = link and ca(link.id, 'ListFactory')
            if not info or tonumber(info.had) ~= 1 or not level or level ~= tonumber(info.lv) then
                return wait('upgrade_bag_changed')
            end
            if priority[id] and book_entry(run.wearing, id) and level >= 1 and cost
                and level < (tonumber(cfg.maxLv) or 0) and pages_only(cost.materialList, 50) then
                choices[#choices+1] = {id=id, position=pos, level=level, priority_rank=upgrade_order[id]}
            end
        end
    end
    table.sort(choices, function(a, b)
        local ra, rb = a.priority_rank or 36, b.priority_rank or 36
        if ra ~= rb then return ra < rb end
        if priority[a.id] ~= priority[b.id] then return priority[a.id] > priority[b.id] end
        return a.position < b.position
    end)
    out.upgrade_candidates = choices
    local best = choices[1]
    if best then
        if selected ~= best.position or tonumber(m.CurSelectGuKaId) ~= best.id then
            local pick = b.GuKaUpgrade_Group_Pack_ScrollGrid__Group_Item_Group_GuKa_Btn__Click
            if visible(v.Group_Pack) and type(pick) == 'function' then
                offer('select_upgrade', best.id, function() pick(nil, tostring(best.position)); return 'submitted' end,
                    {level=best.level, position=best.position, priority_rank=best.priority_rank})
            end
        elseif clickable(v.Btn_UpGrade) and type(b.GuKaUpgrade_Btn_UpGrade_Click) == 'function' then
            offer('upgrade_book', best.id, function()
                tracking.ev_upgrade = {run=run, grid=out.grid_id, id=best.id, level=best.level,
                                       remaining=remaining, coin=out.coin}
                b.GuKaUpgrade_Btn_UpGrade_Click(nil, nil)
                return 'submitted'
            end, {level=best.level, position=best.position, cost=50, priority_rank=best.priority_rank})
        end
        return
    end
    local leave = b.GuKaUpgrade_Group_CommonTopLeft_Btn_Return_Click
    if type(leave) == 'function' and clickable(v.Group_CommonTopLeft and v.Group_CommonTopLeft.Btn_Return) then
        offer('leave_upgrade', 1, function()
            tracking.ev_leave = {owner=v.self, run=run, grid=out.grid_id, run_id=args.run_id}
            leave(nil, nil)
            return 'submitted'
        end)
    end
end

local function upgrade_prompt(v, m, b)
    local leave = tracking.ev_leave
    local previous = parts('UIGuKaUpgrade')
    local confirm = b.Prompt_Witches_Btn_Confirm_Witches_Click
    if not leave or leave.run ~= run or leave.grid ~= out.grid_id or leave.run_id ~= args.run_id
        or not previous or previous.self ~= leave.owner or (leave.prompt and leave.prompt ~= v.self)
        or type(GetText) ~= 'function' or m.content ~= GetText(80610474) then return wait('unexpected_prompt') end
    leave.prompt = v.self
    panel('upgrade_prompt', v.self, 80610474, leave)
    if type(confirm) == 'function' and clickable(v.Btn_Confirm_Witches) then
        offer('confirm_leave_upgrade', 80610474, function()
            tracking.ev_leave = nil
            confirm(nil, nil)
            return 'submitted'
        end)
    end
end

-- A plan applies only to the new preview created by our own bag click. Native
-- RotateBlock can clamp the origin. Re-read the preview after every rotation.
local function place_preview(v, m, b, current, plan)
    local block, controls = m.CurBlockData, v.Group_ControlPanel
    if not plan or plan.block ~= block or plan.id ~= current or plan.confirmed
        or not priority[current] or book_entry(run.wearing, current) or book_entry(m.GuKaPlaceData, current)
        or plan.turns ~= block.rotateIndex or not m.IsPlacingBlock() then return wait('placement_changed') end
    if not visible(controls) or not visible(v.Img_Guka) then return wait('placement_pending') end
    local detail = {x=plan.x, y=plan.y, rotation=plan.rotation, priority_rank=book_order[current]}
    if plan.turns < plan.rotation then
        local rotate = b.GuKa_Group_ControlPanel_Btn_Rotate_Click
        if type(rotate) == 'function' and clickable(controls.Btn_Rotate) then
            offer('rotate_book', current, function()
                plan.turns = plan.turns + 1
                rotate(nil, nil)
                return 'submitted'
            end, detail)
        end
        return
    end
    if not m.CheckBlockPlace(plan.x, plan.y) then return wait('placement_conflict') end
    if block.x ~= plan.x or block.y ~= plan.y then
        -- Same preview-only endpoint as OnDragBlock. Never reposition a saved book.
        local _, _, _, controller = parts('UIGuKa')
        if plan.moved or not controller or type(controller.PlaceBlock) ~= 'function' then
            return wait('placement_changed')
        end
        offer('position_book', current, function()
            plan.moved = true
            controller:PlaceBlock(plan.x, plan.y)
            return 'submitted'
        end, detail)
        return
    end
    if not m.CheckBoardNoConflict() then return wait('placement_conflict') end
    local confirm = b.GuKa_Group_ControlPanel_Btn_OK_Click
    if type(confirm) == 'function' and clickable(controls.Btn_OK) then
        offer('confirm_placement', current, function()
            plan.confirmed = true
            confirm(nil, nil)
            return 'submitted'
        end, detail)
    end
end

local function books(v, m, b)
    if type(run.wearing) ~= 'table' or not m.BagData or #m.BagData == 0 or #m.BagData ~= #out.book_ids
        or not m.GuKaPlaceData or not m.CurBlockData or m.BoardWidth ~= 12 or m.BoardHeight ~= 5
        or type(m.CheckBoardNoConflict) ~= 'function' or type(m.CheckPosCanPlace) ~= 'function'
        or type(m.CheckBlockPlace) ~= 'function' or type(m.ConvertPos2Index) ~= 'function'
        or type(m.IsPlacingBlock) ~= 'function' or type(m.GetBlockData) ~= 'function' then return wait('books_loading') end
    local placed, layout = {}, {}
    for key, slot in pairs(m.GuKaPlaceData) do
        local id = tonumber(key)
        if not id or (not priority[id] and not book_entry(run.wearing, id)) then return wait('unknown_placement') end
        placed[#placed+1] = id
        layout[#layout+1] = id .. '/' .. tostring(slot.index) .. '/' .. tostring(slot.rotateIndex)
    end
    table.sort(placed)
    table.sort(layout)
    out.placed_ids = placed
    if not args.commit then out.preview_layout = book_layout(m.GuKaPlaceData) end
    local block = m.CurBlockData
    local current = tonumber(block.id)
    layout[#layout+1] = tostring(block.x) .. '/' .. tostring(block.y) .. '/' .. tostring(block.rotateIndex)
    panel('books', v.self, current or 0, table.concat(layout, ','))
    if not current then return wait('placement_pending') end
    -- The native back button always saves, even when the board is empty.
    -- Only allow additions. Keep every original book in its saved position.
    for id, old in pairs(run.wearing) do
        local slot = m.GuKaPlaceData[id] or m.GuKaPlaceData[tostring(id)] or m.GuKaPlaceData[tonumber(id)]
        if not slot or slot.index ~= old.index or slot.rotateIndex ~= old.rotateIndex then
            return wait('equipped_book_changed')
        end
    end
    local plan = tracking.ev_place
    if plan and (plan.owner ~= v.self or plan.board ~= m.GuKaPlaceData or plan.run_id ~= args.run_id
        or plan.run ~= run or plan.grid ~= out.grid_id) then plan = nil end
    if current > 0 then return place_preview(v, m, b, current, plan) end
    if not m.CheckBoardNoConflict() then return wait('placement_conflict') end
    if plan then
        local slot = book_entry(m.GuKaPlaceData, plan.id)
        if not plan.confirmed or not slot or slot.index ~= m.ConvertPos2Index(plan.x, plan.y)
            or slot.rotateIndex ~= plan.rotation then return wait('placement_pending') end
        tracking.ev_place = nil
    end
    local candidates = {}
    for pos, row in ipairs(m.BagData) do
        local id = tonumber(row.id)
        local info = book_entry(run.guka, id)
        if not info or tonumber(info.had) ~= 1 then return wait('book_bag_loading') end
        if priority[id] and tonumber(row.isUse) == 0 and not book_entry(m.GuKaPlaceData, id) then
            local target = book_target(m, id, m.CheckPosCanPlace)
            if target then
                target.id, target.position, target.level = id, pos, tonumber(row.lv) or 1
                target.priority_rank = book_order[id]
                candidates[#candidates+1] = target
            end
        end
    end
    local pick = b.GuKa_Group_Pack_ScrollGrid__Group_Item_Group_GuKa_Btn__Click
    if #candidates > 0 then
        if not visible(v.Group_Pack) or type(pick) ~= 'function' then return wait('book_bag_loading') end
        for _, row in ipairs(rank_books(candidates)) do
            offer('place_book', row.id, function()
                local target = {owner=v.self, board=m.GuKaPlaceData, run=run, run_id=args.run_id, grid=out.grid_id,
                                id=row.id, x=row.x, y=row.y, rotation=row.rotation, turns=0}
                tracking.ev_place = target
                pick(nil, tostring(row.position))
                target.block = m.CurBlockData
                return 'submitted'
            end, {level=row.level, x=row.x, y=row.y, rotation=row.rotation, priority_rank=row.priority_rank})
        end
        return
    end
    button('save_books', 1, v.Group_CommonTopLeft and v.Group_CommonTopLeft.Btn_Return,
        b.GuKa_Group_CommonTopLeft_Btn_Return_Click)
end
)lua"
R"lua(
local function reward(v, m, b)
    local first = m.Data and m.Data[1]
    local id = first and tonumber(first.id)
    if not id then return wait('reward_loading') end
    panel('reward', v.self, id, m.Data)
    out.rewards = {}
    for _, row in ipairs(m.Data) do
        if tonumber(row.id) then
            out.rewards[#out.rewards+1] = {id=tonumber(row.id), num=tonumber(row.num)}
        end
    end
    button('dismiss_reward', id, v.Btn_OK, b.ShowItem_Btn_OK_Click)
end

-- New books use their own acquisition panel. Duplicates use Common/ShowItem.
local function book_reward(v, m, b)
    local id = tonumber(m.GuKaId)
    if not ca(id, 'GuKaFactory') then return wait('new_book_loading') end
    panel('reward', v.self, id, id)
    button('dismiss_reward', id, v.Btn_Close, b.Group_ShowGuka_Btn_Close_Click)
end

local pages = {
    [path('Event/WitchesEvent')]={'UIWitchesEvent', dialog},
    [path('Event/WitchesShop')]={'UIWitchesShop', shop},
    [path('Event/WitchesTeaBuff')]={'UIWitchesTeaBuff', fountain},
    [path('Event/ChangeSealEvent')]={'UIChangeSealEvent', cauldron},
    [path('Main/Seal')]={'UISeal', seal},
    [path('Guka/GuKaChoose')]={'UIGuKaChoose', book_choice},
    [path('Guka/Group_ShowGuka')]={'UIGroup_ShowGuka', book_reward},
    [path('Guka/GuKaUpgrade')]={'UIGuKaUpgrade', upgrade},
    [path('Guka/GuKa')]={'UIGuKa', books},
    [path('Common/Prompt_Witches')]={'UIPrompt_Witches', upgrade_prompt},
    ['UI/Common/ShowItem']={'UIShowItem', reward},
}
read_witches_events = function()
    local page = pages[url]
    local pending = tracking.ev_cauldron
    if pending and (pending.run ~= run or pending.run_id ~= args.run_id or pending.grid ~= out.grid_id) then
        tracking.ev_cauldron = nil
    end
    if tracking.ev_leave and (not page or (page[2] ~= upgrade and page[2] ~= upgrade_prompt)) then
        tracking.ev_leave = nil
    end
    if not page or not out.joined or not run then return nil end
    if page[2] == upgrade_prompt and not tracking.ev_leave then return nil end
    if page[2] == reward and not (WitchData and WitchData.inWitchMap and out.grid_id) then return nil end
    local view, model, buttons = parts(page[1])
    local owner = UIManager:GetPanel(url)
    if not owner or owner.IsPlayAnimator or not visible(view) or not model or not buttons then
        wait('event_loading')
    else
        page[2](view, model, buttons)
        if #out.rows == 0 and not out.wait_reason then wait('event_control_pending') end
    end
    return true
end
end
)lua";
} // namespace bridge
