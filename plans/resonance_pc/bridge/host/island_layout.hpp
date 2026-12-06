#pragma once

#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json execute_island_layout(const nlohmann::json &args);

inline constexpr auto island_layout_script = R"lua(
local request, state = ...
local args = Json.decode(request)
local function result(status, fields, reason)
    fields = fields or {}
    fields.schema, fields.status, fields.reason = 'resonance_pc.island_layout.v1', status, reason
    return Json.encode(fields)
end

local playground = 87300002
local aquarium_id = 81300560
local config = PlayerData and PlayerData:GetFactoryData(playground, 'PlaygroundFactory')
local bag_tag = config and config.bag
if not bag_tag or not CommonCoachData or PlayerData.visitMode then
    return result('blocked', nil, 'own_island_unavailable')
end
local bag = CommonCoachData.GetFurData(bag_tag)
local rooms = CommonCoachData.GetRoomData(playground)
local slots = CommonCoachData.roomUCid
if type(bag) ~= 'table' or type(rooms) ~= 'table' or type(slots) ~= 'table' then
    return result('blocked', nil, 'island_data_unavailable')
end

local function saved_location(room, instance_id)
    for _, position in pairs(room.location or {}) do
        if tostring(position.id) == instance_id then return position end
    end
end

local function same_position(actual, expected)
    return actual and actual.x == expected.x and actual.y == expected.y and (actual.z or 0) == expected.z
end

local function layout_groups(layout)
    if type(layout) ~= 'string' or not layout:match('^{.*}$') then return nil end
    local groups, cursor = {}, 2
    while cursor < #layout do
        local start, last, group = layout:find('"%d+":%[([^%[%]]+)%],?', cursor)
        if start ~= cursor then return nil end
        groups[#groups + 1], cursor = group, last + 1
    end
    table.sort(groups)
    return table.concat(groups, '\n')
end

local function same_layout(actual, expected)
    if actual == expected then return true end
    local groups = layout_groups(actual)
    return groups ~= nil and groups == layout_groups(expected)
end

local function inventory(include_room_counts)
    local counts, rows = {}, {}
    for _, item in pairs(bag) do
        local furniture_id = tostring(item.id)
        local row = counts[furniture_id]
        if not row then
            local furniture = PlayerData:GetFactoryData(tonumber(furniture_id), 'HomeFurnitureFactory')
            row = {furniture_id = tonumber(furniture_id), owned = 0, available = 0, placed = 0,
                can_store = furniture and furniture.beStored == true or false,
                can_move = furniture and furniture.isForbiddenMoveInDesign == false or false}
            if include_room_counts then
                row.name = furniture and furniture.name
                row.placed_by_room = {}
            end
            counts[furniture_id], rows[#rows + 1] = row, row
        end
        row.owned = row.owned + 1
        if item.u_cid == '' then
            row.available = row.available + 1
        else
            row.placed = row.placed + 1
            if include_room_counts then
                local room_id = tostring(item.u_cid)
                row.placed_by_room[room_id] = (row.placed_by_room[room_id] or 0) + 1
            end
        end
    end
    table.sort(rows, function(a, b) return a.furniture_id < b.furniture_id end)
    return rows
end

if args.command == 'summary' then
    local islands = {}
    for uid, data in pairs(rooms) do
        islands[#islands + 1] = {room_id = tostring(uid), config_id = tonumber(data.id)}
    end
    table.sort(islands, function(a, b) return (a.config_id or 0) < (b.config_id or 0) end)
    return result('ready', {inventory = inventory(true), islands = islands})
end

if args.command == 'status' then
    local pending = state.pending
    if not pending or pending.operation_id ~= args.operation_id then
        return result('blocked', nil, 'operation_not_found')
    end
    local room = rooms[pending.room_id]
    if pending.operation == 'arrange' then
        if not room or not pending.acknowledged then return result('pending', {operation_id = pending.operation_id}) end
        local count = 0
        for _, position in pairs(room.location or {}) do
            local uid = tostring(position.id)
            if not same_position(position, pending.expected[uid]) or not bag[uid] or bag[uid].u_cid ~= pending.room_id then
                return result('pending', {operation_id = pending.operation_id}, 'save_readback_pending')
            end
            count = count + 1
        end
        local stored = {}
        for key, value in pairs(pending.removed) do
            local uid = value == true and key or value
            if not bag[uid] or bag[uid].u_cid ~= '' then
                return result('pending', {operation_id = pending.operation_id}, 'save_readback_pending')
            end
            stored[#stored + 1] = uid
        end
        if count ~= pending.count then return result('pending', {operation_id = pending.operation_id}) end
        pending.confirmed = true
        return result('applied', {operation_id = pending.operation_id, room_id = pending.room_id,
            operation = pending.operation, placed = pending.placed, moved = pending.moved,
            stored = stored, skipped = pending.skipped})
    end
    local item = bag[pending.instance_id]
    if not room or not item or not pending.acknowledged then
        return result('pending', {operation_id = pending.operation_id})
    end
    local position = saved_location(room, pending.instance_id)
    local confirmed = pending.operation == 'place'
        and tostring(item.u_cid) == pending.room_id and same_position(position, pending)
        or pending.operation == 'store' and item.u_cid == '' and not position
    if not confirmed then
        return result('pending', {operation_id = pending.operation_id}, 'save_readback_pending')
    end
    pending.confirmed = true
    return result('applied', {operation_id = pending.operation_id, room_id = pending.room_id,
        instance_id = pending.instance_id, furniture_id = pending.furniture_id, operation = pending.operation})
end

local panel = UIManager:GetCurrentPanelURL()
if args.command == 'open_editor' then
    if state.pending and not state.pending.confirmed then
        return result('blocked', {operation_id = state.pending.operation_id}, 'save_pending')
    end
    local target
    for i, uid in ipairs(slots) do
        if tostring(uid) == args.room_id and rooms[uid] then target = i - 1 break end
    end
    if not target then return result('blocked', nil, 'island_not_unlocked') end
    if panel == 'UI/Building/BuildingShop' then
        local shop = package.loaded['UIBuildingShop/UIBuildingShopDataModel']
        local store = package.loaded['UIBuildingShop/UIBuildingShopController']
        if not shop or not store or tonumber(shop.initParams and shop.initParams.buildId) ~= 84400087 then
            return result('blocked', nil, 'wrong_shop')
        end
        store:Return()
        return result('opening', nil, 'returning_to_island')
    end
    if panel == 'UI/Home/HomeCoach' then return result('opening', nil, 'waiting_for_editor') end
    local overview = package.loaded['UIPlayground/UIPlaygroundDataModel']
    local navigation = package.loaded['UIPlayground/UIPlaygroundController']
    if panel ~= 'UI/Playground/Playground' or not navigation
        or tonumber(overview and overview.initParams and overview.initParams.playgroundId) ~= playground then
        return result('blocked', nil, 'island_editor_unavailable')
    end
    if HomeManager.camRoom ~= target then
        navigation:ClickQuickJump(nil, tostring(target))
        return result('opening', nil, 'switching_island')
    end
    navigation:DoDecorate()
    return result('opening', nil, 'opening_editor')
end
local model = package.loaded['UIHomeCoach/UIHomeCoachDataModel']
local view = package.loaded['UIHomeCoach/UIHomeCoachView']
local widget = view and view.Group_Decorate and view.Group_Decorate.self
local editing = panel == 'UI/Home/HomeCoach' and widget and not widget:IsNull()
    and widget.gameObject.activeInHierarchy and model and model.initParams
    and tonumber(model.initParams.playgroundId) == playground and not model.init
local index = editing and model.roomIndex
local room_id = index and slots[index + 1]
local room = room_id and rooms[room_id]
local layout = room and HomeManager:GetRoomJson(index)
if type(layout) ~= 'string' or #layout > 32000 then
    return result('blocked', nil, 'island_editor_unavailable')
end
room_id = tostring(room_id)
if state.room_id ~= room_id or not same_layout(layout, state.layout) then
    state.revision = (state.revision or 0) + 1
end
state.layout, state.room_id = layout, room_id
-- Reentering the editor can renumber and reorder otherwise identical furniture groups.
local unsaved = not same_layout(layout, model.revertJson)

local function geometry(furniture)
    if not furniture then return {removable = false} end
    local movable = not furniture.isForbiddenMoveInDesign and furniture.place == 'Floor'
    -- The factory describes world dimensions, while the saved x/y are editor grid indices.
    return {width = math.ceil(furniture.x / config.cellX), depth = math.ceil(furniture.z / config.cellZ),
        name = furniture.name, movable = movable,
        removable = furniture.beStored and movable and furniture.type ~= model.ReceptionID or false}
end

local area = PlayerData:GetFactoryData(tonumber(room.id), 'HomeCoachFactory')
local native_room = HomeManager:GetRoom(index)
local floor_map = native_room and native_room.floorMap
local floor_width = area and tonumber(area.CoachX)
local floor_depth = native_room and native_room:GetLimitFloorYInDesign()
if not floor_map or not floor_width or not floor_depth or floor_width < 1 or floor_depth < 1
    or floor_width > 128 or floor_depth > 128 or not config.cellX or config.cellX <= 0
    or not config.cellZ or config.cellZ <= 0 then
    return result('blocked', nil, 'island_geometry_unavailable')
end

local function fits_floor(x, y, dimensions)
    local width, depth = dimensions.width, dimensions.depth
    if not width or not depth or width < 1 or depth < 1 or x + width > floor_width or y + depth > floor_depth then
        return false
    end
    for tx = x, x + width - 1 do
        for ty = y, y + depth - 1 do
            if not floor_map:GetTileVO(tx, ty) then return false end
        end
    end
    return true
end

if args.command == 'inventory' then
    local islands, placements = {}, {}
    for i, uid in ipairs(slots) do
        local data = rooms[uid]
        if data then
            islands[#islands + 1] = {room_index = i - 1, room_id = tostring(uid),
                config_id = tonumber(data.id), placed = #(data.location or {})}
        end
    end
    for _, position in ipairs(room.location or {}) do
        local instance_id = tostring(position.id)
        local item = bag[instance_id]
        if not item then return result('blocked', nil, 'placement_without_inventory_instance') end
        local item_geometry = geometry(PlayerData:GetFactoryData(tonumber(item.id), 'HomeFurnitureFactory'))
        item_geometry.instance_id, item_geometry.furniture_id = instance_id, tonumber(item.id)
        item_geometry.x, item_geometry.y, item_geometry.z = position.x, position.y, position.z or 0
        if item_geometry.furniture_id == aquarium_id then
            item_geometry.layer = item_geometry.z
            local native = HomeManager:GetFurnitureByUfid(instance_id)
            item_geometry.stack_size = native and native:GetCurFurPileUpLayer() or nil
        end
        placements[#placements + 1] = item_geometry
    end
    local stock = inventory(false)
    for _, item in ipairs(stock) do
        local dimensions = geometry(PlayerData:GetFactoryData(item.furniture_id, 'HomeFurnitureFactory'))
        item.width, item.depth, item.removable = dimensions.width, dimensions.depth, dimensions.removable
    end
    local blocked = {}
    for x = 0, floor_width - 1 do
        for y = 0, floor_depth - 1 do
            if not floor_map:GetTileVO(x, y) then blocked[#blocked + 1] = {x = x, y = y} end
        end
    end
    return result('ready', {room_id = room_id, room_index = index, revision = state.revision,
        unsaved = unsaved, inventory = stock, islands = islands, placements = placements,
        pending_operation_id = state.pending and not state.pending.confirmed and state.pending.operation_id or nil,
        floor_width = floor_width, floor_depth = floor_depth, blocked_floor_cells = blocked,
        cell_width = config.cellX, cell_depth = config.cellZ})
end

if state.pending and not state.pending.confirmed then
    return result('blocked', {operation_id = state.pending.operation_id}, 'save_pending')
end
if args.room_id ~= room_id or args.revision ~= state.revision or unsaved
    or HomeManager.selectFurniture ~= nil then
    return result('blocked', nil, 'island_editor_state_changed')
end

local controller = package.loaded['UIHomeCoach/UIHomeCoachController']
local home = package.loaded['UIHome/UIHomeController']
local room_items = CommonCoachData.roomFurnitureData[index + 1]
if not controller or not home or type(room_items) ~= 'table' then
    return result('blocked', nil, 'island_controls_unavailable')
end
if args.command == 'close_editor' then
    controller:CloseDesign()
    return result('closed')
end
local function save(pending, fields)
    state.operation_id = (state.operation_id or 0) + 1
    pending.operation_id, pending.room_id = state.operation_id, room_id
    state.pending = pending
    local submitted = pcall(function()
        controller:DoDecorate(function()
            pending.acknowledged = true
            controller:OnReleaseFurniture()
            HomeManager:ShowAllFurnitureTip()
            controller:CloseDesign()
        end)
    end)
    fields.operation_id = pending.operation_id
    return result(submitted and 'submitted' or 'unknown', fields,
        not submitted and 'save_submission_unconfirmed' or nil)
end

)lua" R"lua(
if args.command == 'arrange' then
    if not layout:match('^{.*}$') then return result('blocked', nil, 'unsupported_layout') end
    local fixed, old_entries, movable, move_targets = {}, {}, {}, {}
    local cursor = 2
    while cursor < #layout do
        local start, last, group = layout:find('"%d+":%[([^%[%]]+)%],?', cursor)
        if start ~= cursor then return result('blocked', nil, 'unsupported_layout') end
        cursor = last + 1
        local entries, removable = {}, true
        for record in group:gmatch('({[^{}]+})') do
            local id, uid = record:match('"id":(%d+),"ufid":(%d+),')
            local pos = uid and saved_location(room, uid)
            local item = uid and bag[uid]
            if not pos or not item or tonumber(item.id) ~= tonumber(id) or tostring(item.u_cid) ~= room_id then
                return result('blocked', nil, 'placement_without_inventory_instance')
            end
            local entry = {uid = uid, id = id, x = pos.x, y = pos.y, z = pos.z or 0}
            if old_entries[uid] then return result('blocked', nil, 'duplicate_placement_instance') end
            entries[#entries + 1], old_entries[uid] = entry, entry
            local furniture = PlayerData:GetFactoryData(tonumber(id), 'HomeFurnitureFactory')
            removable = removable and geometry(furniture).removable
        end
        if #entries == 0 then return result('blocked', nil, 'unsupported_layout') end
        if removable then
            for _, entry in ipairs(entries) do movable[entry.uid] = entry end
        else
            local preserved = {text = group, entries = entries}
            fixed[#fixed + 1] = preserved
            if #entries == 1 then
                local entry = entries[1]
                local furniture = PlayerData:GetFactoryData(tonumber(entry.id), 'HomeFurnitureFactory')
                if geometry(furniture).movable then move_targets[entry.uid] = preserved end
            end
        end
    end
    local old_count = 0
    for _ in pairs(old_entries) do old_count = old_count + 1 end
    if old_count ~= #(room.location or {}) then
        return result('blocked', nil, 'layout_readback_mismatch')
    end

    local function position_key(id, x, y, z) return id .. ':' .. x .. ':' .. y .. ':' .. z end
    local desired = {}
    for _, request in ipairs(args.placements) do
        if not request.instance_id then
            desired[position_key(request.furniture_id, request.x, request.y, request.layer or 0)] = true
        end
    end
    local chosen, skipped, claimed, movements = {}, {}, {}, {}
    local stacks = {}
    for _, request in ipairs(args.placements) do
        local id = tostring(request.furniture_id)
        local layer = request.layer or 0
        local stack_key = position_key(id, request.x, request.y, 0)
        local stack = stacks[stack_key]
        local furniture = PlayerData:GetFactoryData(request.furniture_id, 'HomeFurnitureFactory')
        local stock = model.furnitureData[id]
        local item_geometry = geometry(furniture)
        local reason, slot = nil, nil
        if request.instance_id then
            local target = move_targets[request.instance_id]
            local current = target and target.entries[1]
            if not current or current.id ~= id or claimed[current.uid]
                or not fits_floor(request.x, request.y, item_geometry) then
                skipped[#skipped + 1] = {furniture_id = request.furniture_id, reason = 'furniture_move_unavailable'}
            elseif current.x ~= request.x or current.y ~= request.y then
                claimed[current.uid] = true
                local replaced, count = target.text:gsub('"x":%-?%d+,"y":%-?%d+',
                    '"x":' .. request.x .. ',"y":' .. request.y, 1)
                if count ~= 1 then return result('blocked', nil, 'unsupported_layout') end
                movements[#movements + 1] = {target = target, text = replaced,
                    entry = {uid = current.uid, id = id, x = request.x, y = request.y, z = current.z}}
            end
        elseif not stock or not item_geometry.removable
            or not model.CheckFurniturePosType(index, request.furniture_id) then
            reason = 'furniture_unavailable'
        elseif not fits_floor(request.x, request.y, item_geometry) then
            reason = 'placement_out_of_bounds'
        elseif layer > 0 and (request.furniture_id ~= aquarium_id or not stack or #stack.entries ~= layer) then
            reason = 'stack_support_unavailable'
        else
            local fallback
            for _, item in ipairs(stock.data or {}) do
                local uid = item.server and item.server.u_fid
                if type(uid) == 'string' and uid:match('^%d+$') and not claimed[uid] and bag[uid]
                    and (movable[uid] or item.isUse == false and bag[uid].u_cid == '') then
                    local original = movable[uid]
                    if same_position(original, {x = request.x, y = request.y, z = layer}) then
                        slot = item
                        break
                    end
                    if not original or not desired[position_key(id, original.x, original.y, original.z)] then
                        fallback = fallback or item
                    end
                end
            end
            slot = slot or fallback
            if slot then
                claimed[slot.server.u_fid] = true
            else
                reason = 'inventory_instance_unavailable'
            end
        end
        if reason then
            skipped[#skipped + 1] = {furniture_id = request.furniture_id, reason = reason}
        elseif slot then
            local uid = slot.server.u_fid
            local skin = tonumber(PosClickHandler.GetFurnitureSkinId(uid)) or 0
            if skin == 0 then skin = furniture.defaultSkin end
            local entry = {uid = uid, id = id, x = request.x, y = request.y, z = layer, slot = slot, stock = stock}
            entry.record = string.format('{"id":%s,"ufid":%s,"skinId":%d,"x":%d,"y":%d,"z":%d}',
                id, uid, skin, request.x, request.y, layer)
            if layer == 0 then
                stack = {entries = {}}
                chosen[#chosen + 1], stacks[stack_key] = stack, stack
            end
            stack.entries[#stack.entries + 1] = entry
        end
    end

    local function encode(added)
        local parts = {'{'}
        local function append(text)
            parts[#parts + 1] = '"' .. (#parts - 1) .. '":[' .. text .. '],'
        end
        for _, group in ipairs(fixed) do append(group.text) end
        for _, group in ipairs(added) do
            for _, entry in ipairs(group.entries) do
                append(entry.record)
            end
        end
        parts[#parts + 1] = '}'
        return table.concat(parts)
    end

    local function validate(added)
        HomeManager:LoadJson(index, encode(added))
        HomeManager:RefreshSpecialRoomPileUpData(index)
        if HomeManager:RefreshTiles(index, true) then return false end
        local observed = HomeManager:GetRoomJson(index)
        for _, group in ipairs(fixed) do
            for record in group.text:gmatch('({[^{}]+})') do
                if not observed:find(record, 1, true) then return false end
            end
        end
        for _, group in ipairs(added) do
            for _, entry in ipairs(group.entries) do
                if not observed:find(entry.record, 1, true) then return false end
                if #group.entries > 1 then
                    local furniture = HomeManager:GetFurnitureByUfid(entry.uid)
                    if not furniture or furniture:GetCurFurPileUpLayer() ~= #group.entries then return false end
                end
            end
        end
        return true
    end

    local original_list, original_power = room_items, model.powerCostRecordChange
    local old_stocks, old_flags = {}, {}
    for id, stock in pairs(model.furnitureData) do
        old_stocks[id] = stock.use
        for _, slot in ipairs(stock.data or {}) do old_flags[slot] = slot.isUse end
    end
    local function restore()
        CommonCoachData.roomFurnitureData[index + 1], model.powerCostRecordChange = original_list, original_power
        for id, use in pairs(old_stocks) do model.furnitureData[id].use = use end
        for slot, flag in pairs(old_flags) do slot.isUse = flag end
        HomeManager:LoadJson(index, layout)
        HomeManager:RefreshSpecialRoomPileUpData(index)
        HomeManager:RefreshTiles(index, true)
        home.InitRoomFurnitureExtraData(index + 1)
        controller:RefreshCurGrid()
        assert(same_layout(HomeManager:GetRoomJson(index), layout))
    end

    local placed, moved, expected, removed, count = {}, {}, {}, {}, 0
    local ok, reason = pcall(function()
        for _, movement in ipairs(movements) do
            local target, entry = movement.target, movement.entry
            local text, old = target.text, target.entries[1]
            target.text, target.entries[1] = movement.text, entry
            if validate({}) then
                moved[#moved + 1] = {instance_id = entry.uid, furniture_id = tonumber(entry.id),
                    x = entry.x, y = entry.y, z = entry.z}
            else
                target.text, target.entries[1] = text, old
                skipped[#skipped + 1] = {furniture_id = tonumber(entry.id), reason = 'furniture_move_collision'}
            end
        end
        if #args.placements > 0 and #chosen == 0 and #moved == 0 then return 'no_placements_available' end
        if not validate(chosen) then
            local accepted = {}
            for _, group in ipairs(chosen) do
                accepted[#accepted + 1] = group
                if not validate(accepted) then
                    for _, entry in ipairs(group.entries) do
                        skipped[#skipped + 1] = {furniture_id = tonumber(entry.id), reason = 'tile_collision'}
                    end
                    accepted[#accepted] = nil
                end
            end
            chosen = accepted
            if (#args.placements > 0 and #chosen == 0 and #moved == 0) or not validate(chosen) then
                return 'no_placements_available'
            end
        end
        local changed = false
        for _, groups in ipairs({fixed, chosen}) do
            for _, group in ipairs(groups) do
                for _, entry in ipairs(group.entries) do
                    expected[entry.uid] = {x = entry.x, y = entry.y, z = entry.z}
                    count = count + 1
                    changed = changed or not same_position(old_entries[entry.uid], entry)
                    if entry.slot then
                        placed[#placed + 1] = {instance_id = entry.uid, furniture_id = tonumber(entry.id),
                            x = entry.x, y = entry.y, z = entry.z}
                    end
                end
            end
        end
        if not changed and count == old_count then return 'unchanged' end
        local next_list, power = {}, original_power
        for _, item in ipairs(original_list) do
            if movable[item.ufid] then
                model.RemoveFurnitureByID(item.ufid)
                local furniture = PlayerData:GetFactoryData(tonumber(item.id), 'HomeFurnitureFactory')
                power = power - (furniture.electricCost or 0)
                if not expected[item.ufid] then removed[#removed + 1] = item.ufid end
            else
                next_list[#next_list + 1] = item
            end
        end
        CommonCoachData.roomFurnitureData[index + 1] = next_list
        for _, group in ipairs(chosen) do
            for _, entry in ipairs(group.entries) do
                assert(not entry.slot.isUse)
                entry.slot.isUse = true
                entry.stock.use = math.min(entry.stock.max, entry.stock.use + 1)
                CommonCoachData.AddFurniture(index + 1, {ufid = entry.uid, id = entry.id})
                local furniture = PlayerData:GetFactoryData(tonumber(entry.id), 'HomeFurnitureFactory')
                power = power + (furniture.electricCost or 0)
            end
        end
        model.powerCostRecordChange = power
        home.InitRoomFurnitureExtraData(index + 1)
        controller.InitDecorateRoomInfo()
        controller:RefreshCurGrid()
    end)
    if not ok or reason then
        if not pcall(restore) then return result('unknown', nil, 'restore_unconfirmed') end
        if reason == 'unchanged' then return result('unchanged', {placed = placed, moved = moved, skipped = skipped}) end
        return result('blocked', {skipped = skipped}, ok and reason or 'editor_update_failed')
    end

    return save({operation = 'arrange', expected = expected, removed = removed, count = count,
                 placed = placed, moved = moved, skipped = skipped}, {})
end

)lua" R"lua(
local furniture_id, instance_id, slot, candidate, record
local placing = args.command == 'place'
if placing then
    furniture_id = tostring(args.furniture_id)
else
    instance_id = args.instance_id
    local last = state.pending
    local saved = saved_location(room, instance_id)
    local item = bag[instance_id]
    if not last or last.operation ~= 'place' or last.room_id ~= room_id or last.instance_id ~= instance_id
        or not same_position(saved, last) then
        return result('blocked', nil, 'instance_not_last_placement')
    end
    if not saved or not item or tostring(item.u_cid) ~= room_id then
        return result('blocked', nil, 'instance_not_in_room')
    end
    furniture_id = tostring(item.id)
end
local furniture = PlayerData:GetFactoryData(tonumber(furniture_id), 'HomeFurnitureFactory')
local stock = model.furnitureData[furniture_id]
if not furniture or furniture.place ~= 'Floor' or not furniture.beStored
    or furniture.isForbiddenMoveInDesign or furniture.type == model.ReceptionID or not stock then
    return result('blocked', nil, 'unsupported_furniture')
end
if placing and (not model.CheckFurnitureUseAble(furniture_id)
    or not model.CheckFurniturePosType(index, tonumber(furniture_id))) then
    return result('blocked', nil, 'furniture_unavailable')
end
if placing and not fits_floor(args.x, args.y, geometry(furniture)) then
    return result('blocked', nil, 'placement_out_of_bounds')
end
for _, item in ipairs(stock.data or {}) do
    local uid = item.server and item.server.u_fid
    if uid and (placing and item.isUse == false or not placing and uid == instance_id and item.isUse) then
        instance_id, slot = uid, item
        break
    end
end
if not slot or type(instance_id) ~= 'string' or not instance_id:match('^%d+$') then
    return result('blocked', nil, 'inventory_instance_unavailable')
end

if placing then
    local key = 0
    while layout:find('"' .. key .. '":[', 1, true) do key = key + 1 end
    local skin = tonumber(PosClickHandler.GetFurnitureSkinId(instance_id)) or 0
    if skin == 0 then skin = furniture.defaultSkin end
    record = string.format('{"id":%s,"ufid":%s,"skinId":%d,"x":%d,"y":%d,"z":0}',
        furniture_id, instance_id, skin, args.x, args.y)
    if not layout:match('^{.*}$') then return result('blocked', nil, 'unsupported_layout') end
    local prefix = layout:sub(1, -2)
    local tail = prefix:sub(-1)
    local separator = (tail == '{' or tail == ',') and '' or ','
    candidate = prefix .. separator .. '"' .. key .. '":[' .. record .. '],}'
else
    local removed
    -- Match a whole single-item group so putting an item away cannot split a stack.
    candidate = layout:gsub('"%d+":%[({[^{}%[%]]+})%],', function(record)
        if record:find('"ufid":' .. instance_id .. ',', 1, true) then
            removed = true
            return ''
        end
    end)
    if not removed then return result('blocked', nil, 'unsupported_placement_group') end
end

local old_use, old_flag, old_power = stock.use, slot.isUse, model.powerCostRecordChange
local old_items = {}
for i, item in ipairs(room_items) do old_items[i] = item end
local function restore()
    stock.use, slot.isUse, model.powerCostRecordChange = old_use, old_flag, old_power
    CommonCoachData.roomFurnitureData[index + 1] = old_items
    HomeManager:LoadJson(index, layout)
    HomeManager:RefreshTiles(index, true)
    controller:RefreshCurGrid()
    assert(same_layout(HomeManager:GetRoomJson(index), layout))
end
local ok, reason = pcall(function()
    HomeManager:LoadJson(index, candidate)
    if HomeManager:RefreshTiles(index, true) then return 'tile_collision' end
    local observed = HomeManager:GetRoomJson(index)
    local present = observed:find('"ufid":' .. instance_id .. ',', 1, true) ~= nil
    if same_layout(observed, layout) or present ~= placing or (placing and not observed:find(record, 1, true)) then
        return 'layout_readback_mismatch'
    end
    if placing then
        assert(model.AddFurnitureByID(furniture_id) == instance_id)
        CommonCoachData.AddFurniture(index + 1, {ufid = instance_id, id = furniture_id})
        home.InitFurnitureExtraData(slot.server, instance_id)
    else
        model.RemoveFurnitureByID(instance_id)
        CommonCoachData.RemoveFurniture(index + 1, instance_id)
    end
    model.powerCostRecordChange = old_power + (placing and 1 or -1) * (furniture.electricCost or 0)
    controller.InitDecorateRoomInfo()
    controller:RefreshCurGrid()
end)
if not ok or reason then
    if not pcall(restore) then return result('unknown', nil, 'restore_unconfirmed') end
    return result('blocked', nil, ok and reason or 'editor_update_failed')
end

local pending = {operation = args.command, instance_id = instance_id, furniture_id = tonumber(furniture_id),
    x = args.x, y = args.y, z = 0}
return save(pending, {instance_id = instance_id, furniture_id = pending.furniture_id})
)lua";
} // namespace bridge
