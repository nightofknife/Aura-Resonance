#pragma once

namespace bridge {

inline constexpr auto deep_dive_interval_script = R"lua(
local interval_entries = {
    [89800013] = {'recruit', 'UI/CubeRogue/RoleHire/RoleHire', 'UIRoleHire', 'RoleHire'},
    [89800016] = {'revive', 'UI/CubeRogue/Revive/Revive', 'UIRevive', 'Revive'},
    [89800015] = {'intensify', 'UI/CubeRogue/GamingShop/IntensifyShop', 'UIIntensifyShop', 'IntensifyShop'},
    [89800004] = {'awake', 'UI/CubeRogue/Wake/Wake', 'UIWake', 'Wake'},
}
local interval_coin = 11400607
local interval_intensify_url = interval_entries[89800015][2]
local interval_feedback_url = 'UI/CubeRogue/ItemGet/ItemGet'

local function interval_row(panel, id, action, apply, fields)
    local row = fields or {}
    row.id, row.action, row.index = id, action, #panel.rows + 1
    row.apply, row.disabled = apply, type(apply) ~= 'function'
    panel.rows[row.index] = row
end

local function interval_price(config, prefix, quality)
    local suffix = ({[0]='N', 'N', 'R', 'SR', 'SSR'})[quality]
    local list = suffix and config and config[prefix .. suffix .. 'List']
    local price = list and list[1]
    return price and tonumber(price.id) == interval_coin and tonumber(price.num) or nil
end

local function interval_recruits(visible_roles, available)
    local owned = PlayerData.ServerData and PlayerData.ServerData.roles
    if type(owned) ~= 'table' or type(visible_roles) ~= 'table' then return nil end
    local candidates, included, hidden = {}, {}, {}
    local function add(value)
        local id = reward_choice_id(value)
        if id and available[id] == nil and not included[id] and owned[tostring(id)] then
            candidates[#candidates + 1], included[id] = id, true
        end
    end
    for _, value in ipairs(visible_roles) do add(value) end
    for key in pairs(owned) do
        local id = reward_choice_id(key)
        if id and available[id] == nil and not included[id] then hidden[#hidden + 1] = id end
    end
    table.sort(hidden)
    for _, id in ipairs(hidden) do add(id) end
    return candidates
end

local function interval_roster(roles)
    local available, count = {}, 0
    -- Match the game's continue callback before normalizing role IDs.
    for key, role in pairs(roles) do
        if role then
            if type(role) ~= 'table' or (role.hp ~= nil and type(role.hp) ~= 'number') then return nil end
            local alive = role.hp == nil or role.hp > 0
            local member = reward_choice_id(key)
            if member then available[member] = alive end
            if alive then count = count + 1 end
        end
    end
    return available, count
end

local function interval_main(panel, rest, view, run, available, model)
    local controller = package.loaded[main_controller]
    local buttons = package.loaded['UICubeRogueMain/UICubeRogueMainViewFunction']
    local skills = package.loaded['UICubeSkill/UICubeSkillDataModel']
    local open = buttons and buttons.CubeRogueMain_Group_RestArea_StaticGrid_List_Group_Item_Btn__Click
    local advance = buttons and buttons.CubeRogueMain_Group_RestArea_Group_Next_Btn__Click
    local quit = buttons and buttons.CubeRogueMain_Group_CommonTopLeft_Btn_Return_Click
    if not visible(rest) or visible(view.Group_EventOptions) or not controller
        or not controller.CanDealRotStuff() then return end
    if type(advance) ~= 'function' then
        panel.reason = 'interval_continue_callback_unavailable'
        return
    end
    if not open or not quit then return end

    panel.party, panel.roster = {}, {}
    local included = {}
    if type(run.deck) ~= 'table' then return end
    for key in pairs(run.deck) do
        local member = reward_choice_id(key)
        if member and not included[member] then
            included[member] = true
            panel.party[#panel.party + 1] = member
        end
    end
    table.sort(panel.party)
    for member, alive in pairs(available) do
        if alive then panel.roster[#panel.roster + 1] = member end
    end
    table.sort(panel.roster)
    for _, row in ipairs(model.restPanelCfg.restEventList) do
        local entry = interval_entries[row.id]
        if entry then
            local prerequisite = tonumber(row.prepositionId)
            if prerequisite == 4294967295 then prerequisite = -1 end
            if prerequisite and prerequisite > 0 and (not skills or not skills.lockState
                or type(skills.GetSkillLockState) ~= 'function') then return end
            local unlocked = not prerequisite or prerequisite <= 0
                or skills.GetSkillLockState({id=prerequisite}) == skills.lockState.Unlocked
            if entry[1] == 'revive' and unlocked then
                unlocked = model.GetDescentAttr('BanRevive').value == 0
            end
            interval_row(panel, row.id, entry[1], unlocked and function()
                open(nil, tostring(row.id))
                return 'submitted'
            end)
        end
    end
    -- Continue through the game's handler using the live interval and roster.
    local can_continue = panel.available_count >= panel.required_count
    interval_row(panel, panel.subject_id, 'continue', can_continue and function()
        local previous_config = model.restPanelCfg
        local trace = debug.getregistry()['AuraBridge.DeepDiveEventTrace.v1']
        local previous_request = trace and trace.end_rest_sequence
        advance(nil, nil)
        if model.restPanelCfg ~= previous_config or (trace and trace.end_rest_sequence ~= previous_request) then
            return 'submitted'
        end
        return 'not_started'
    end)
    interval_row(panel, panel.subject_id, 'quit', function()
        quit(nil, nil)
        tracking.interval_exit = {rest=rest.self, id=panel.subject_id}
        return 'submitted'
    end)
    panel.identity, panel.ready = rest.self, true
end
)lua";

inline constexpr auto deep_dive_interval_subpage_script = R"lua(
local function interval_revive_selection(model, requested)
    if type(model.selectedIndex) ~= 'table' or type(model.roleList) ~= 'table' then return nil end
    local selected_alive = {}
    for key, selected in pairs(model.selectedIndex) do
        local position = reward_choice_id(key)
        local role = position and model.roleList[position]
        if type(key) ~= 'string' or not position or tostring(position) ~= key or type(selected) ~= 'boolean'
            or type(role) ~= 'table' or type(role.hp) ~= 'number' then return nil end
        if role.hp <= 0 then
            -- The game submits every dead role indexed by the table, even if its value is false.
            if not requested[position] or requested[position] ~= reward_choice_id(role.id) then return nil end
        elseif selected then
            selected_alive[#selected_alive + 1] = position
        end
    end
    return selected_alive
end

local function interval_confirm_revive(panel, model, controller, ids)
    if type(controller.OnClickRoleBtn) ~= 'function' or type(controller.OnBtnRevive) ~= 'function'
        or type(model.selectedIndex) ~= 'table' or reward_choice_id(model.costId) ~= interval_coin then
        return 'waiting'
    end
    local buy_rows = {}
    for _, row in ipairs(panel.rows) do
        if row.action == 'buy' and not row.disabled then
            if buy_rows[row.id] then return 'changed' end
            buy_rows[row.id] = row
        end
    end
    local requested, positions, total = {}, {}, 0
    for _, id in ipairs(ids) do
        local row = buy_rows[id]
        if not row or not row.native_position then return 'changed' end
        local position = row.native_position
        requested[position] = id
        positions[#positions + 1] = position
        total = total + row.price
    end
    if total > panel.balance then return 'changed' end
    local selected_alive = interval_revive_selection(model, requested)
    if not selected_alive then return 'changed' end

    -- Healed selections do not enter the request, but they still count toward the displayed cost.
    table.sort(selected_alive)
    for _, position in ipairs(selected_alive) do
        controller:OnClickRoleBtn(tostring(position))
    end
    for _, position in ipairs(positions) do
        local key = tostring(position)
        if model.selectedIndex[key] ~= true then controller:OnClickRoleBtn(key) end
    end

    selected_alive = interval_revive_selection(model, requested)
    if not selected_alive or #selected_alive > 0 or model.costNum ~= total then return 'waiting' end
    for _, position in ipairs(positions) do
        if model.selectedIndex[tostring(position)] ~= true then return 'waiting' end
    end
    local money = PlayerData:GetGoodsById(model.costId)
    if not money or type(money.num) ~= 'number' or money.num < total or network_busy() then return 'waiting' end
    controller:OnBtnRevive()
    return 'submitted'
end

local function interval_subpage(panel, entry_id, entry, view, model, controller, buttons, run, available)
    local operation, button_prefix = entry[1], entry[4]
    local back = buttons[button_prefix .. '_Btn_Back_Click']
    if not visible(view) or not visible(view.Btn_Back) or type(back) ~= 'function' then return end
    if operation == 'recruit' and visible(view.Group_SuccessTip) then
        local close = buttons.RoleHire_Group_SuccessTip_Btn_Close_Click
        if type(close) ~= 'function' or not visible(view.Group_SuccessTip.Btn_Close) then return end
        interval_row(panel, entry_id, 'dismiss', function() close(nil, nil); return 'applied' end)
        panel.identity, panel.ready = view.Group_SuccessTip.self, true
        return
    end
    interval_row(panel, entry_id, 'back', function() back(nil, nil); return 'submitted' end)

    local candidates
    if operation == 'recruit' then candidates = interval_recruits(model.Roles, available)
    elseif operation == 'intensify' then candidates = model.DataList
    else candidates = model.roleList end
    if type(candidates) ~= 'table' then return end
    local config = GetCA(entry_id, 'RogueEventFactory')
    for position, value in ipairs(candidates) do
        local id = reward_choice_id(type(value) == 'table' and value.id or value)
        if not id then return end
        local role = operation ~= 'intensify' and PlayerData:GetFactoryData(id) or nil
        local quality = role and role.qualityInt
        local fields, buy = {}, nil
        if operation == 'recruit' and available[id] == nil then
            fields.price = interval_price(config, 'recruitPrice', quality)
            local account = PlayerData:GetRoleById(tostring(id))
            fields.level = account and tonumber(account.lv)
            buy = function()
                local selected = model.SelectList
                if type(selected) ~= 'table' or #selected > 1
                    or (#selected == 1 and reward_choice_id(selected[1]) ~= id) then return 'waiting' end
                if #selected == 0 then controller.SelectRole(id) end
                if #model.SelectList ~= 1 or reward_choice_id(model.SelectList[1]) ~= id or not model.IsEnough
                    or model.NeedCoinNum ~= fields.price then return 'waiting' end
                controller.OnHireClick()
                return 'submitted'
            end
        elseif operation == 'revive' and available[id] == false and value.hp <= 0 then
            fields.price = interval_price(config, 'resurgencePrice', quality)
            fields.native_position = position
            buy = function()
                local selected = model.selectedIndex
                if type(selected) ~= 'table' then return 'waiting' end
                for key, active in pairs(selected) do
                    if active and tonumber(key) ~= position then return 'waiting' end
                end
                if not selected[tostring(position)] then controller:OnClickRoleBtn(tostring(position)) end
                if not selected[tostring(position)] or model.costNum ~= fields.price then return 'waiting' end
                controller:OnBtnRevive()
                return 'submitted'
            end
        elseif operation == 'intensify' and not value.intensify then
            fields.price = tonumber(value.upCostId) == interval_coin and tonumber(value.upCostNum) or nil
            fields.recommended = value.isRec == 1
            buy = function()
                controller.Select(position)
                if model.CurSelect ~= position then return 'waiting' end
                controller.ConfirmClick()
                return 'submitted'
            end
        elseif operation == 'awake' then
            local account = PlayerData:GetRoleById(tostring(id))
            local member = run.roles[tostring(id)]
            if not (account and role and member and type(role.breakthroughList) == 'table') then return end
            fields.awake = (account.awake_lv or 0) + (member.awake_lv or 0)
            fields.max_awake = #role.breakthroughList - 1
            if fields.awake < fields.max_awake then
                fields.price = interval_price(config, 'breakPrice', quality)
                buy = function()
                    controller:OnSelectRole(position)
                    if model.selectedIndex ~= position or model.costNum ~= fields.price then return 'waiting' end
                    controller:OnBtnAwake()
                    return 'submitted'
                end
            end
        end
        if buy then
            if not fields.price or fields.price < 0 or (operation == 'recruit' and not fields.level) then return end
            interval_row(panel, id, 'buy', function()
                if panel.balance < fields.price then return 'changed' end
                return buy()
            end, fields)
        end
    end
    if operation == 'revive' then
        panel.confirm_revive = function(ids) return interval_confirm_revive(panel, model, controller, ids) end
    end
    panel.identity, panel.ready = view.self, true
end

local function read_interval_feedback(url, rest, page_config, run)
    local panel = {kind='rest_feedback', ready=false, rows={}}
    local owner = UIManager:GetPanel(url)
    local prefix = 'UIItemGet/UIItemGet'
    local view = package.loaded[prefix .. 'View']
    local model = package.loaded[prefix .. 'DataModel']
    local controller = package.loaded[prefix .. 'Controller']
    local items = model and model.dataList
    local item = type(items) == 'table' and items[1]
    local subject = run and reward_choice_id(run.rest_id)
    if not (owner and not owner.IsPlayAnimator and page_config and rest and subject
            and visible(view) and visible(view.Btn_) and controller and type(controller.Clear) == 'function'
            and type(item) == 'table' and #items == 1 and item.intensify == true and reward_choice_id(item.id)) then
        panel.wait_reason = 'interval_intensify_feedback_pending'
        return panel
    end
    interval_row(panel, subject, 'dismiss', function()
        -- This popup returns to the shop. The usual ItemGet button also resumes the board.
        controller.Clear()
        UIManager:GoBack(false)
        return 'submitted'
    end)
    panel.identity, panel.content, panel.subject_id, panel.ready = view.self, items, subject, true
    return panel
end

local function read_rest_interval(url)
    local operation, entry_id, entry
    if url == main_url then operation = 'main'
    elseif url == interval_feedback_url and UIManager:IsPanelOpened(interval_intensify_url) then operation = 'feedback'
    else
        for id, data in pairs(interval_entries) do
            if data[2] == url then entry_id, entry, operation = id, data, data[1]; break end
        end
    end
    if not operation then return nil end
    local model = package.loaded['UICubeRogueMain/UICubeRogueMainDataModel']
    local page_config = model and model.restPanelCfg
    local main_view = package.loaded['UICubeRogueMain/UICubeRogueMainView']
    local rest = main_view and main_view.Group_RestArea
    local active_rest = rest and rest.self and not rest.self:IsNull() and rest.self.gameObject.activeSelf
    if operation == 'feedback' then
        local run = PlayerData and PlayerData.TempCache and PlayerData.TempCache.CubeRogueData
        return read_interval_feedback(url, active_rest, page_config, run)
    end
    if not active_rest or not page_config or type(page_config.restEventList) ~= 'table' then return nil end
    local panel = {kind='rest_' .. operation, ready=false, rows={}}
    local run, _, bridge_count, detail = formation_roster()
    if not run then return formation_wait(panel, 'rest_roster_unavailable', detail) end
    local available, count = interval_roster(run.roles)
    if not available then return formation_wait(panel, 'rest_roster_unavailable', 'invalid_raw_role_hp') end
    panel.subject_id = reward_choice_id(run.rest_id)
    local owner = UIManager:GetPanel(url)
    if not panel.subject_id or not owner or owner.IsPlayAnimator then return panel end
    local money = PlayerData:GetGoodsById(interval_coin)
    panel.balance = money and tonumber(money.num)
    if not panel.balance or panel.balance < 0 then return panel end
    if operation == 'main' then
        panel.available_count, panel.required_count, panel.bridge_available_count = count, formation_size, bridge_count
        interval_main(panel, rest, main_view, run, available, model)
    else
        local prefix = entry[3] .. '/' .. entry[3]
        local view = package.loaded[prefix .. 'View']
        local data = package.loaded[prefix .. 'DataModel']
        local controller = package.loaded[prefix .. 'Controller']
        local buttons = package.loaded[prefix .. 'ViewFunction']
        if view and data and controller and buttons then
            interval_subpage(panel, entry_id, entry, view, data, controller, buttons, run, available)
        end
    end
    if panel.ready then
        local signature = {tostring(panel.balance)}
        for _, row in ipairs(panel.rows) do
            signature[#signature + 1] = table.concat({row.id, row.action, row.price or 0,
                row.awake or 0, row.level or 0, row.max_awake or 0,
                tostring(row.recommended), tostring(row.disabled)}, ':')
        end
        if panel.party then
            signature[#signature + 1] = table.concat(panel.party, ',')
            signature[#signature + 1] = table.concat(panel.roster, ',')
            signature[#signature + 1] = tostring(panel.available_count)
        end
        panel.content = table.concat(signature, '|')
    end
    return panel
end
)lua";

} // namespace bridge
