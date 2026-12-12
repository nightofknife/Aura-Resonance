#pragma once
#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json read_warehouse_inventory(bool items, bool materials, bool equipment);

// Read the same sources as UIDepotDataModel.NewData without changing its tab,
// sort or filters. Never return equipment instance IDs or the entire player record.
inline constexpr auto warehouse_inventory_script = R"lua(
local request = ...
local args = Json.decode(request)
local out = {schema='resonance_pc.warehouse_inventory.v1', status='waiting'}
local view = package.loaded['UIDepot/UIDepotView']
local model = package.loaded['UIDepot/UIDepotDataModel']
local root = view and view.self
if not UIManager or UIManager:GetCurrentPanelURL() ~= 'UI/Depot/Depot'
    or not root or root:IsNull() or not root.gameObject.activeInHierarchy
    or not model or type(model.Now_List) ~= 'table'
    or not PlayerData or not PlayerData.ServerData or PlayerData.visitMode then
    return Json.encode(out)
end

local function integer(value, min, max)
    local n = tonumber(value)
    if n and n >= min and n <= (max or 2147483647) and n % 1 == 0 then return n end
end

-- This is the complete backing list of the item grid, including the synthetic
-- currency rows and the live, day-grouped limited items. Never rebuild the model.
local function items()
    local tab = EnumDefine.Depot.Item
    if model.Index ~= tab or not model.Data or model.Now_List ~= model.Data[tab] then
        return {error='items_tab'}
    end
    local now = TimeUtil:GetServerTimeStamp()
    local rows, by_id, stacks = {}, {}, 0
    for _, entry in ipairs(model.Now_List) do
        local id = integer(entry.data.id, 1)
        local count = integer(entry.num or (entry.server and entry.server.num), 1, 9007199254740991)
        if not id or not count or id ~= tonumber(entry.id) then return end
        local deadline = entry.deadline or (entry.limitedData and entry.limitedData.dead_line)
        if not deadline or deadline == 0 or deadline > now then
            local row = by_id[id]
            if not row then
                row = {id=id, count=0, stacks=0, name=entry.data.name}
                rows[#rows+1] = row
                by_id[id] = row
            end
            row.count = row.count + count
            row.stacks = row.stacks + 1
            stacks = stacks + 1
        end
    end
    -- The Depot omits zero balances. A missing positive balance means that
    -- a list is still loading or is stale, not that the player owns nothing.
    local user = PlayerData:GetUserInfo()
    local function agrees(id, balance)
        return (by_id[id] and by_id[id].count or 0) == tonumber(balance)
    end
    if not user or not agrees(11400001, user.gold) or not agrees(11400005, user.bm_rock)
        or not agrees(11400017, user.medal) then return end
    table.sort(rows, function(a, b) return a.id < b.id end)
    return {rows=rows, size=#rows, stacks=stacks}
end
local function materials()
    local source = PlayerData:GetMaterials()
    if type(source) ~= 'table' then return end
    local rows, seen = {}, {}
    for key, stack in pairs(source) do
        local id = integer(key, 1)
        local count = integer(stack.num, 0)
        if not id or not count or seen[id] then return end
        seen[id] = true
        if count > 0 then
            local data = PlayerData:GetFactoryData(key, 'SourceMaterialFactory')
            if not data then return end
            if not data.isNotDisplayInBag then
                rows[#rows+1] = {id=id, count=count}
            end
        end
    end
    table.sort(rows, function(a, b) return a.id < b.id end)
    return {rows=rows, size=#rows}
end
local function equipment()
    local source = PlayerData:GetEquips()
    if type(source) ~= 'table' then return end
    local rows, counts, instances = {}, {}, 0
    for _, item in pairs(source) do
        local id = integer(item.id, 1)
        if not id then return end
        instances = instances + 1
        counts[id] = (counts[id] or 0) + 1
    end
    for id, count in pairs(counts) do
        rows[#rows+1] = {id=id, count=count}
    end
    table.sort(rows, function(a, b) return a.id < b.id end)
    return {rows=rows, size=#rows, instances=instances}
end
-- Keep failure of one category from invalidating a complete sibling.
local function read(fn)
    local ok, result = pcall(fn)
    if ok and result then return result end
    return {error='unavailable'}
end
if args.items then out.items = read(items) end
if args.materials then out.materials = read(materials) end
if args.equipment then out.equipment = read(equipment) end
out.status = 'ready'
return Json.encode(out)
)lua";
} // namespace bridge
