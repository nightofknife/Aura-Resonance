#pragma once

namespace bridge {

inline constexpr auto witches_battle_script = R"lua(
local function read_witches_battle()
    local enemy = url == path('Event/WitchesEnemy')
    local squads = url == 'UI/Squads/Squads'
    local results = url == 'UI/Settlement/Settlement'
    local final = url == path('Main/SettleAccount')
    local finish = url == path('Main/MainFinish')
    local info = PlayerData and PlayerData.BattleInfo
    local chapter = PlayerData and PlayerData.Last_Chapter_Parms
    local function belongs_to_run(params)
        return params and (params.isWitchBattle == true or tonumber(params.isWitchBattle) == 1)
            and params.scene == 'WitchesPark2_Asset'
            and params.witchSettleAccountPath == path('Main/SettleAccount')
    end
    -- Squads and Settlement are shared with every other mode. A retained
    -- WitchData model alone does not establish ownership of either screen.
    local own_battle = out.joined and info and tonumber(info.activityId) == activity_id
        and belongs_to_run(chapter) and PlayerData.BattleCallBackPage == path('Main/WitchMain')
    local function blocked(reason)
        wait(reason)
        return true
    end
    local function ready(view, model, buttons)
        local owner = UIManager:GetPanel(url)
        return owner and not owner.IsPlayAnimator and visible(view) and model and buttons
    end
    local function button(action, id, widget, handler)
        if type(handler) ~= 'function' or not clickable(widget) then
            return blocked('battle_control_unavailable')
        end
        offer(action, id, function() handler(nil, nil) end)
        return true
    end
    local chain_event, pass_item = 88800457, 11401260
    local function stage_cost(level)
        if not level or level <= 0 then return end
        local ca = PlayerData:GetFactoryData(level, 'LevelFactory')
        if not ca or tonumber(ca.id) ~= level or tonumber(ca.correspondingActivity) ~= activity_id
                or (ca.saleLevelType ~= 'Activity' and ca.saleLevelType ~= 'Infinite')
                or (ca.itemCost and (type(ca.itemCost) ~= 'table' or next(ca.itemCost))) then return end
        local start, ending = tonumber(ca.energyStart), tonumber(ca.energyEnd)
        if not start or not ending or start < 0 or ending < 0 then return end
        return start + ending, ca
    end
    local function read_level(level)
        local cost, ca = stage_cost(level)
        if not ca then return end
        out.level_id, out.is_boss = level, ca.isWitchesBoss == true
        out.energy_cost = cost
        local frames = tonumber(ca.timeLimit) or 0
        if frames > 0 then out.time_limit_sec = frames / 60 end
        out.battle_type = out.is_boss and 'boss' or level == 20103699 and 'gate'
            or (ca.saleLevelType == 'Infinite' or frames > 0) and 'timed' or 'common'
        -- The five fights share one event and one enemy panel. The level
        -- changes after each win, including an inventory pass on that stage.
        local chain = PlayerData:GetFactoryData(chain_event, 'MonopolyEventFactory')
        local stages = chain and chain.levelIDList
        for index, entry in ipairs(stages or {}) do
            if tonumber(entry.id) == level then
                local remaining = cost
                for i = index + 1, #stages do
                    local next_cost = stage_cost(tonumber(stages[i].id))
                    if not next_cost then return end
                    remaining = remaining + next_cost
                end
                out.chain_index, out.chain_total = index, #stages
                out.chain_energy_left, out.battle_type = remaining, 'chain'
                break
            end
        end
        return ca
    end
    local function can_fight()
        if out.is_boss and not out.boss_times then
            wait('battle_event_mismatch')
        elseif out.is_boss and out.boss_times < 1 then
            wait('boss_attempts_depleted')
        elseif not out.energy or not out.energy_cost or out.energy_cost < 0 then
            wait('energy_unknown')
        elseif out.energy < out.energy_cost then
            wait('energy_insufficient')
        else
            return true
        end
    end
    local function event_matches(event_id, level)
        if not event_id or not level then return false end
        local event = PlayerData:GetFactoryData(event_id, 'MonopolyEventFactory')
        if not event or (event.battleType == 'Boss') ~= out.is_boss then return false end
        if out.chain_index then
            return event_id == chain_event and out.chain_total == 5
        end
        return event_id ~= chain_event and tonumber(event.levelID) == level
    end
    local function chain_matches()
        if not out.chain_index then return true end
        -- Combat encodes a zero-based completed round. ReqUseFastPassItem
        -- appends the same components without separators before RefreshLevel.
        local history = run.end_events
        local last = tostring((history and history[#history]) or run.start_id)
        if out.chain_index == 1 then return tonumber(last) == chain_event end
        local previous = out.chain_index - 2
        return last == chain_event .. ':' .. previous .. ':win'
            or last == chain_event .. previous .. 'win'
    end

    if not results then
        tracking.battle_retry_prompt = nil
    end
    if enemy or finish or final then
        if not WitchData or type(WitchData.GetActivityId) ~= 'function'
                or tonumber(WitchData.GetActivityId()) ~= activity_id then
            return blocked('battle_activity_mismatch')
        end
    end
    if finish then
        local view, model = parts('UIMainFinish')
        panel('main_finish', view and view.self, activity_id, model)
        -- Both paying for a revive and abandoning the run are user decisions.
        return blocked(model and tonumber(model.showRevive) == 1 and 'revive_required' or 'exit_prompt')
    end
    if final then
        local view, model, buttons = parts('UISettleAccount')
        if not ready(view, model, buttons) then return blocked('settlement_loading') end
        local win = tonumber(model.win)
        local won = win == 1
        if (not won and win ~= 0) or visible(view.Group_Win) ~= won
                or visible(view.Group_Lose) ~= (not won) then
            return blocked('settlement_transition')
        end
        local group = won and view.Group_Win or view.Group_Lose.Group_
        local confirm = buttons[won and 'SettleAccount_Group_Win_Btn_Confirm_Click'
            or 'SettleAccount_Group_Lose_Group__Btn_Confirm_Click']
        out.outcome = won and 'win' or 'lose'
        out.damage = won and tonumber(model.damageTotal) or 0
        out.rewards = {}
        for _, reward in ipairs(model.reward or {}) do
            local id, num = tonumber(reward.itemId), tonumber(reward.num)
            if id and num and num > 0 then out.rewards[#out.rewards+1] = {id=id, num=num} end
        end
        panel('settlement', group and group.self, activity_id, model.reward or out.outcome)
        return button('finish_run', activity_id, group and group.Btn_Confirm, confirm)
    end
    local pending = tracking.battle_fastpass
    local prompt_pass = url == path('Common/Prompt_Witches') and pending
    if enemy or prompt_pass then
        local view, model, buttons = parts('UIWitchesEnemy')
        if not out.joined or not view or not model or (enemy and not ready(view, model, buttons)) then
            return blocked(prompt_pass and 'fastpass_unverified' or 'enemy_loading')
        end
        local level, event = tonumber(model.levelId), tonumber(model.eventId)
        if not read_level(level) or not event_matches(event, level) then
            return blocked('battle_event_mismatch')
        end
        if not chain_matches() then return blocked('battle_chain_mismatch') end
        out.event_id = event
        -- FastPassBattle falls back to an old item, then to a purchase when
        -- inventory is empty. Offer only this park's owned item, and recheck
        -- both the inventory and the exact native use prompt before confirming.
        local count = out.bag and out.bag[tostring(pass_item)] or 0
        local function owned_pass()
            if (out.battle_type ~= 'common' and out.battle_type ~= 'chain')
                    or not out.energy or out.energy_cost <= 0 or not out.grid_id or out.grid_id == gate_id
                    or count < 1 or count % 1 ~= 0 then return end
            local squad = server.squad and server.squad[1]
            if not squad or type(squad.role_list) ~= 'table' or not next(squad.role_list) then return end
            local park = PlayerData:GetFactoryData(park_id, 'ParkMapFactory')
            local item = inventory_item(pass_item)
            if park and tonumber(park.fastpassBattleItem) == pass_item and item
                    and tonumber(item.id) == pass_item and item.name then return item end
        end
        local function same_enemy(previous)
            return previous and previous.run == run and previous.grid == out.grid_id
                and previous.level == level and previous.event == event and previous.owner == view.self
        end
        if prompt_pass then
            local v, m, b = parts('UIPrompt_Witches')
            local item = owned_pass()
            local confirm = b and b.Prompt_Witches_Btn_Confirm_Witches_Click
            panel('fastpass_prompt', v and v.self, pass_item, pending)
            if not same_enemy(pending) or pending.run_id ~= args.run_id or pending.count ~= count
                    or not item or not m or not v or (pending.prompt and pending.prompt ~= v.self)
                    or m.content ~= string.format(GetText(80610454), item.name) then
                return blocked('fastpass_unverified')
            end
            if type(confirm) ~= 'function' or not clickable(v.Btn_Confirm_Witches) then
                return blocked('fastpass_prompt_pending')
            end
            pending.prompt = v.self
            offer('confirm_fastpass', pass_item, function()
                tracking.battle_fastpass, tracking.battle_pass_receipt = nil, pending
                confirm(nil, nil)
            end)
            return true
        end
        -- Energy and inventory both affect whether the runner selects a pass.
        panel('enemy', view.self, level, event .. '/' .. count .. '/' .. tostring(out.energy))
        local spent = tracking.battle_pass_receipt
        if same_enemy(pending) or same_enemy(spent) then
            return blocked('fastpass_pending')
        end
        if spent and spent.run == run and spent.grid == out.grid_id and out.chain_index
                and spent.event == event and spent.count - 1 ~= count then
            return blocked('fastpass_unverified')
        end
        tracking.battle_fastpass, tracking.battle_pass_receipt = nil, nil
        tracking.battle_retry = nil
        local name = out.is_boss and 'Btn_Boss' or 'Btn_Fight'
        local right = view.Img_RightBG
        local fight = right and right[name]
        local skip = buttons.WitchesEnemy_Img_RightBG_Btn_Fight_Btn_FastPass_Click
        local pass = owned_pass() and type(skip) == 'function' and clickable(fight and fight.Btn_FastPass)
        if not pass or out.energy >= out.energy_cost then
            if not can_fight() then return true end
            button('fight', level, fight, buttons['WitchesEnemy_Img_RightBG_' .. name .. '_Click'])
        end
        if pass then
            offer('fastpass', pass_item, function()
                tracking.battle_fastpass = {run=run, run_id=args.run_id, owner=view.self, grid=out.grid_id,
                                            level=level, event=event, count=count}
                skip(nil, nil)
            end)
        end
        return true
    end
)lua"
R"lua(
    if not own_battle then return end
    local level = tonumber(info.battleStageId)
    local stage = read_level(level)
    if squads then
        local view, model, buttons = parts('UISquads')
        if not ready(view, model, buttons) then return blocked('squads_loading') end
        local params = model.InitParams
        if not params or tonumber(params.activityId) ~= activity_id or not belongs_to_run(params.extraUIParamData)
                or tonumber(params.levelId) ~= level or tonumber(model.curLevelId) ~= level
                or not stage or not event_matches(tonumber(params.dialogId), level) then
            return blocked('squads_context_mismatch')
        end
        if not chain_matches() then return blocked('battle_chain_mismatch') end
        out.event_id = tonumber(params.dialogId)
        if visible(view.Group_CharacterSelect) or visible(view.Group_Detail) or visible(view.Group_ChangeName)
                or visible(view.Group_CardYard) or visible(view.Group_ProvingGround)
                or visible(view.Group_EquipSelected) then
            return blocked('squads_editing')
        end
        local units = {}
        for slot, role in pairs(model.curSquad or {}) do
            local id = type(role) == 'table' and tonumber(role.unitId)
            if id and id > 0 then units[#units+1] = tostring(slot) .. '=' .. tostring(id) end
        end
        table.sort(units)
        out.squad_size = #units
        panel('squads', view.self, level, tostring(model.curSquadIndex) .. '/' .. table.concat(units, ','))
        if #units == 0 then return blocked('squad_empty') end
        if #units < (tonumber(stage.minRoleNum) or 1) then return blocked('squad_incomplete') end
        -- The native start handler can reorder a team while the same page remains visible.
        local started = tracking.started_squad
        if started and started.owner == view.self and started.level == level and started.grid == out.grid_id then
            return blocked('battle_starting')
        end
        if not can_fight() then return true end
        return button('start_battle', level, view.Btn_Start, buttons.Squads_Btn_Start_Click)
    end
    if not results then
        -- The fight UI is native and may have no Lua panel at all. Only
        -- observe a live combat manager, never change the user's autoplay.
        if not stage or not CBus or not CS or not CS.ManagerName then return end
        local manager = CBus:GetManager(CS.ManagerName.BattleControlManager, true)
        local team = manager and manager.currentPlayerTeamData
        if not team or not team.cardSystem then return end
        local phase = tostring(manager.currentState):match('^%w+')
        if phase ~= 'Fight' then
            if url ~= 'UI/Battle/TestLevel' then return end
            out.battle_phase = phase
            panel('battle', team, level)
            return blocked('battle_transition')
        end
        out.battle_phase, out.native_auto = phase, manager.isUseCardAI
        out.battle_frame = manager:GetBattleFrame()
        panel('battle', team, level, team:GetHashCode())
        return blocked('battle_in_progress')
    end

    local view, model, buttons = parts('UISettlement')
    if not ready(view, model, buttons) or not model.LevelCA or tonumber(model.LevelCA.id) ~= level
            or not stage or out.is_boss ~= (chapter.witchBattleType == 'Boss') then
        return blocked('battle_settlement_loading')
    end
    local result = info.BattleResult
    local victory, defeat = visible(view.Group_Victory), visible(view.Group_Defeat)
    local prompt = view.Group_SettlementPrompt
    -- A server timeout (80601508) can cover either outcome. The stage's
    -- own time limit is a normal fight and does not authorize this action.
    if visible(view.Group_Timeout) and not visible(prompt) then
        panel('battle_timeout', view.Group_Timeout.self, level, result or info)
        return button('battle_continue', level, view.Group_Timeout.Btn_Next,
            buttons.Settlement_Group_Timeout_Btn_Next_Click)
    end
    if not result then return blocked('battle_settlement_loading') end
    -- On reconnect the battle screen may have been missed. A lower counter
    -- permits the next retry. Merely hiding the prompt never does.
    local prior = tracking.battle_retry
    local same_attempt = prior and prior.level == level and prior.times == out.boss_times
    if same_attempt and prior.result == result then return blocked('battle_retry_in_progress') end
    local retryable = out.is_boss and out.energy_cost == 0 and (out.boss_times or 0) > 0
        and (not prior or prior.level ~= level or out.boss_times < prior.times)
    if visible(prompt) then
        local opened = tracking.battle_retry_prompt
        local confirm = buttons.Settlement_Group_SettlementPrompt_Btn_Confirm_Click
        panel('battle_retry_confirm', prompt.self, level, result)
        if not retryable or not opened or opened.run_id ~= args.run_id
                or opened.level ~= level or opened.result ~= result or opened.owner ~= view.self
                or opened.prompt ~= prompt.self or opened.times ~= out.boss_times
                or not clickable(prompt.Btn_Confirm) or type(confirm) ~= 'function' then
            return blocked('battle_retry_unverified')
        end
        offer('confirm_battle_retry', level, function()
            tracking.battle_retry_prompt = nil
            tracking.battle_retry = {level=level, result=result, times=out.boss_times}
            confirm(nil, nil)
        end)
        return true
    end
    if visible(view.Group_GradeUp) then
        panel('battle_grade_up', view.Group_GradeUp.self, level, result)
        return button('battle_continue', level, view.Group_GradeUp.Btn_Shade,
            buttons.Settlement_Group_GradeUp_Btn_Shade_Click)
    end
    if victory == defeat or result.isWin ~= victory or model.AutoNextGoState == true then
        return blocked('battle_settlement_transition')
    end
    local group = victory and view.Group_Victory.Group_btn or view.Group_Defeat
    local prefix = victory and 'Settlement_Group_Victory_Group_btn_' or 'Settlement_Group_Defeat_'
    panel(victory and 'battle_victory' or 'battle_defeat', group and group.self, level, result)
    if not group then return blocked('battle_settlement_loading') end
    local next_handler = buttons[prefix .. 'Btn_Next_Click']
    if not clickable(group.Btn_Next) or type(next_handler) ~= 'function' then
        return blocked('battle_next_unavailable')
    end
    offer('battle_next', level, function() next_handler(nil, nil) end)
    local retry = buttons[prefix .. 'Btn_Restart_Click']
    if retryable and prompt and prompt.self and clickable(group.Btn_Restart) and type(retry) == 'function' then
        offer('battle_retry', level, function()
            tracking.battle_retry_prompt = {run_id=args.run_id, owner=view.self, level=level,
                                            result=result, prompt=prompt.self, times=out.boss_times}
            retry(nil, nil)
        end)
    end
    return true
end
)lua";

} // namespace bridge
