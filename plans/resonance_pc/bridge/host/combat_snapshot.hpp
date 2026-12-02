#pragma once

#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json read_combat_snapshot(bool include_piles, bool strategy = false,
                                   const nlohmann::json &rule_card_ids = nlohmann::json::array());

inline constexpr auto combat_discard_confirm_script = R"lua(
local expected_battle = ...
if not UIManager or UIManager:GetCurrentPanelURL() ~= 'UI/Battle/GroupDiscardTip' then
    return 'discard_confirmation_missing'
end
local controller = CBus and CBus:GetManager(CS.ManagerName.BattleControlManager, true)
local team = controller and controller.currentPlayerTeamData
if not team or team:GetHashCode() ~= expected_battle or controller.isUseCardAI
        or not tostring(controller.currentState):match('^Fight%f[%W]') then
    return 'battle_changed'
end
local prefix = 'UIGroupDiscardTip/UIGroupDiscardTip'
local view = package.loaded[prefix .. 'View']
local actions = package.loaded[prefix .. 'ViewFunction']
local button = view and view.Btn_Confirm and view.Btn_Confirm.self
local confirm = actions and actions.GroupDiscardTip_Btn_Confirm_Click
if not button or button:IsNull() or not button.gameObject.activeInHierarchy or type(confirm) ~= 'function' then
    return 'discard_confirmation_unavailable'
end
confirm(nil, nil)
return 'submitted'
)lua";

inline constexpr auto combat_snapshot_script = R"lua(
if not Json or not Json.encode then return nil end

local piles_flag, strategy_flag, rule_ids_json = ...
local include_piles = piles_flag == 1
local strategy = strategy_flag == 1
local snapshot = {schema='resonance_pc.combat_snapshot.v1', status='waiting'}
local function reply(reason)
    snapshot.wait_reason = reason
    return Json.encode(snapshot)
end

if not CS or not CS.ManagerName or not LuaSafeMath then return reply('lua_globals_unavailable') end
snapshot.panel = UIManager and UIManager:GetCurrentPanelURL()
local manager = CBus and CBus:GetManager(CS.ManagerName.BattleControlManager, true)
if not manager then return reply('battle_manager_unavailable') end
local state = tostring(manager.currentState)
local phase, phase_code = state:match('^(%w+):%s*(%-?%d+)$')
snapshot.phase = phase or state
snapshot.phase_code = tonumber(phase_code)
snapshot.battle_frame = manager:GetBattleFrame()
snapshot.battle_fps = GameSetting and GameSetting.fps
snapshot.native_auto = manager.isUseCardAI
local info = PlayerData and PlayerData.BattleInfo
snapshot.stage_id = info and tonumber(info.battleStageId)

local team = manager.currentPlayerTeamData
local cards = team and team.cardSystem
if not cards then return reply('combat_model_unavailable') end
snapshot.battle_id = team:GetHashCode()

local function number(value)
    return value ~= nil and LuaSafeMath.SafeNumToFloat(value) or nil
end

local function optional(object, getter, ...)
    local method = object and object[getter]
    if method then return method(object, ...) end
end

local function card(property, source)
    if not property then return nil end
    local active = property.fakeCard or property.card
    local owner = active and active.owner
    local config = active and active.ca
    return {
        instance_id=property.cardUniqueId,
        card_id=config and config.id,
        skill_id=active and active.skillCA and active.skillCA.id,
        owner_id=owner and owner.ca and owner.ca.id,
        owner_instance_id=owner and owner.uniqueId,
        owner_alive=owner and owner.isAlive,
        card_source=source,
        is_role_captain_card=active and active.isLeaderCard or false,
        is_special=strategy and not property.isLeaderCard and property.card and property.card.isLeaderCard or false,
        cost=number(property:GetCostSN(false, false)),
        affordable=property:IsEnoughCost(),
        skill_level=optional(property, 'GetCardLv'),
        card_type=active and active.cardType,
        target_color=config and (config.targetColor or 'Normal'),
        requires_target=config and (config.isUseSingleTarget or (config.targetColor or 'Normal') ~= 'Normal'),
        state=tostring(property.state):match('^%w+'),
    }
end

if rule_ids_json and rule_ids_json ~= '[]' then
    snapshot.card_rules = {}
    local function descriptors(source, rows)
        for _, item in ipairs(source or {}) do
            rows[#rows + 1] = {id=item.condId, parameter_type=item.typeEnum}
        end
    end
    for _, id in ipairs(Json.decode(rule_ids_json)) do
        local ok, config = pcall(PlayerData.GetFactoryData, PlayerData, id, 'CardFactory')
        if ok and type(config) == 'table' then
            local row = {conditions={}, actions={}, linked_card_ids={}}
            descriptors(config.ExCondList, row.conditions)
            descriptors(config.ExActList, row.actions)
            for _, linked in ipairs(config.linkCardId or {}) do
                row.linked_card_ids[#row.linked_card_ids + 1] = type(linked) == 'table' and linked.Id or tonumber(linked)
            end
            snapshot.card_rules[tostring(id)] = row
        end
    end
end

local hand_count = cards:GetHandCardNum()
if hand_count < 0 or hand_count > 64 then return reply('hand_count_invalid') end
snapshot.hand = {}
local seen = {}
for index = 0, hand_count - 1 do
    local value = card(cards:GetCardPropertyByHandIndex(index), 'hand')
    if not value or not value.instance_id or seen[value.instance_id] then
        return reply('hand_in_transition')
    end
    seen[value.instance_id] = true
    value.hand_index = index
    snapshot.hand[#snapshot.hand + 1] = value
end

local deck_count = cards:GetDeckCardNum()
snapshot.energy = {current=number(team.Cost_SN), maximum=number(team.CostMax_SN)}
snapshot.captain = {enabled=cards.isLeaderCardEnable,
    progress=cards:GetLeaderCardProgressPercent(), card=card(cards.leaderCard, 'captain_slot')}
snapshot.draw_pile = {count=deck_count, progress=cards:GetAutoDrawCardPercent(),
    hand_slots_left=optional(cards, 'GetHandCardNumLeft'), auto_draw_blocked=cards.isBanDrawCard}
snapshot.discard_pile = {count=cards:GetGraveCardNum(),
    ready=optional(team, 'IsDiscardBtnReady'), progress_raw=optional(team, 'GetDiscardCardPercent')}
local next_property = deck_count > 0 and cards:GetNextCard() or nil
snapshot.draw_pile.next_card = card(next_property)
if include_piles then
    snapshot.draw_pile.card_groups = Json.decode(cards:GetDeck())
    snapshot.discard_pile.card_groups = Json.decode(cards:GetGraveYard())
end

local function linked_field(object, field, legacy_field)
    local ok, value = pcall(function() return object[field] end)
    if ok and value then return value end
    local legacy_ok, legacy_value = pcall(function() return object[legacy_field] end)
    if legacy_ok then return legacy_value end
end

local buff_budget = 128
local function read_buffs(row, unit)
    local link = optional(unit.buffSystem, 'GetBuffLink')
    if not link or type(link.Count) ~= 'number' then return end
    row.buff_count = link.Count
    row.buffs = {}
    local node = linked_field(link, 'first', 'First')
    for _ = 1, math.min(link.Count, buff_budget) do
        if not node then break end
        local buff = linked_field(node, 'item', 'Value')
        if buff and buff.ca then
            row.buffs[#row.buffs + 1] = {id=buff.ca.id, level=buff.Level,
                current_frame=buff.CurrentFrame, lasting_frames=buff.lastingFrame}
        end
        node = linked_field(node, 'next', 'Next')
    end
    row.buffs_complete = #row.buffs == row.buff_count
    buff_budget = buff_budget - #row.buffs
end

local function unit_row(unit)
    local property = unit.property
    local row = {unit_id=unit.ca and unit.ca.id, instance_id=unit.uniqueId, role_index=unit.roleIndex,
        alive=unit.isAlive, hp_ratio=property and number(property:GetHpPercentSN()),
        shield_ratio=unit:CountShieldPercent(), self_mask=unit.selfMask, hit_mask=unit.hitMask}
    if strategy then
        row.attack = number(optional(property, 'GetValueSN', 'Atk'))
        local point = unit:GetHitPoint()
        row.x = point and number(point.x_SN)
        row.z = point and number(point.z_SN)
    end
    local hp_max = number(optional(property, 'GetValueSN', 'HpMax'))
    local hp_lost = number(optional(property, 'GetLoseHP'))
    if hp_max and hp_max > 0 and hp_lost and row.hp_ratio then
        local hp = math.max(0, hp_max - hp_lost)
        if math.abs(hp / hp_max - row.hp_ratio) < 0.001 then
            row.hp = hp
            row.hp_max = hp_max
        end
    end
    read_buffs(row, unit)
    return row
end

local function append_roster(units, rows, exclude)
    local count = rows.Count
    if #units + count > 128 then error('Combat unit list is too large') end
    for i = 0, count - 1 do
        local unit = rows[i]
        if unit and (not exclude or not exclude[unit.uniqueId]) then
            units[#units + 1] = unit_row(unit)
        end
    end
end

snapshot.allies = {}
snapshot.enemies = {}
if team.roleList then append_roster(snapshot.allies, team.roleList) end
local unit_manager = CBus:GetManager(CS.ManagerName.UnitManager or 'UnitManager', true)
local enemy_mask = 0
local ally_mask = 0
for _, ally in ipairs(snapshot.allies) do
    enemy_mask = enemy_mask | ally.hit_mask
    ally_mask = ally_mask | ally.self_mask
end
local function append_mask(units, mask, exclude)
    if not unit_manager or mask == 0 then return end
    local groups = unit_manager:GetUnitListByHitMask(mask)
    if groups then
        for i = 0, groups.Count - 1 do
            append_roster(units, groups[i], exclude)
        end
    end
end
append_mask(snapshot.enemies, enemy_mask)
if strategy then
    local roster = {}
    for _, ally in ipairs(snapshot.allies) do roster[ally.instance_id] = true end
    snapshot.additional_allies = {}
    append_mask(snapshot.additional_allies, ally_mask, roster)
end
snapshot.status = 'ready'
return Json.encode(snapshot)
)lua";
}
