#pragma once

namespace bridge {

// Observe protocol arguments and callback return values without changing them.
inline constexpr auto deep_dive_event_trace_script = R"lua(
local mode = ...
local registry = debug.getregistry()
local key = 'AuraBridge.DeepDiveEventTrace.v1'
local trace = registry[key]

local function detach()
    if trace and trace.net.SendProto == trace.wrapper then
        trace.net.SendProto = trace.original
    end
    if trace and trace.callback_wrapper and trace.net.Callback == trace.callback_wrapper then
        trace.net.Callback = trace.original_callback
    end
    registry[key] = nil
end

if mode == 'stop' then
    detach()
    return {status='stopped'}
end
if trace and not trace.tracks_vortex_recovery then
    -- A hot-loaded bridge can inherit an earlier trace wrapper.
    detach()
    trace = nil
end

local net = Net
if type(net) ~= 'table' or type(net.SendProto) ~= 'function' then
    return {status='unsupported_net'}
end
if not trace then
    trace = {net=net, original=net.SendProto, records={}, sequence=0, tracks_vortex_recovery=true,
             pending=setmetatable({}, {__mode='k'})}
    local function record(stage, request, proto, coord, event_id, response_code)
        trace.sequence = trace.sequence + 1
        local records = trace.records
        if #records == 24 then table.remove(records, 1) end
        records[#records + 1] = {sequence=trace.sequence, stage=stage, request=request,
                                  protocol=proto, coord=coord, event_id=event_id, response_code=response_code}
        return trace.sequence, records[#records]
    end
    if type(net.Callback) == 'function' then
        trace.original_callback = net.Callback
        trace.callback_wrapper = function(...)
            local response, callback = ...
            local request = trace.pending[callback]
            if request and registry[key] == trace then
                local code
                if type(response) == 'string' and Json and type(Json.decode) == 'function' then
                    local decoded, body = pcall(Json.decode, response)
                    local rc = decoded and type(body) == 'table' and rawget(body, 'rc')
                    if type(rc) == 'number' or rc == 'ok' or rc == 'undisplay'
                        or type(rc) == 'string' and #rc <= 12 and rc:match('^%-?%d+$') then
                        code = tostring(rc)
                    end
                end
                record('response_received', request.sequence, request.protocol, request.coord, nil, code)
            end
            return trace.original_callback(...)
        end
        net.Callback = trace.callback_wrapper
    end
    trace.wrapper = function(owner, proto, ...)
        if os.time() > trace.expires and registry[key] == trace then detach() end
        if registry[key] ~= trace or (proto ~= 'cube.move' and proto ~= 'cube.event' and proto ~= 'cube.end_rest') then
            return trace.original(owner, proto, ...)
        end
        local callback, param = ...
        local coord = type(param) == 'string' and param:match('^%d+:%d+:%d+$')
        local request = record('send', nil, proto, coord)
        local evidence = {sequence=request, coord=coord}
        if proto == 'cube.move' then
            trace.last_move = evidence
            trace.last_event = nil
            trace.vortex_recovery = nil
        elseif proto == 'cube.event' then
            local model = package.loaded['UICubeRogueMain/UICubeRogueMainDataModel']
            evidence.map_id = model and model.mapID
            evidence.round = model and model.stepNum
            trace.last_event = evidence
        else
            trace.end_rest_sequence = request
            trace.last_move = nil
            trace.last_event = nil
            trace.vortex_recovery = nil
        end
        if type(callback) ~= 'function' then
            return trace.original(owner, proto, ...)
        end
        local function observe_reply(...)
            local reply = ...
            local event_id = type(reply) == 'table' and tonumber(rawget(reply, 'event_id'))
            if registry[key] == trace then
                local _, entry = record('reply', request, proto, coord, event_id)
                local cube = proto == 'cube.end_rest' and type(reply) == 'table' and rawget(reply, 'cube')
                if type(cube) == 'table' then
                    local rest_id = rawget(cube, 'rest_id')
                    entry.reply_has_rest = rest_id ~= nil and rest_id ~= ''
                    entry.reply_rest_id = tonumber(rest_id)
                end
            end
            local result = table.pack(callback(...))
            if registry[key] == trace then
                evidence.success = type(reply) == 'table' and rawget(reply, 'rc') == ''
                evidence.event_id = event_id
                record('callback_returned', request, proto, coord, event_id)
            end
            return table.unpack(result, 1, result.n)
        end
        trace.pending[observe_reply] = {sequence=request, protocol=proto, coord=coord}
        return trace.original(owner, proto, observe_reply, select(2, ...))
    end
    trace.expires = os.time() + 120
    net.SendProto = trace.wrapper
    registry[key] = trace
elseif trace.net ~= net or net.SendProto ~= trace.wrapper then
    return {status='net_handler_changed'}
end
trace.expires = os.time() + 120

local model = package.loaded['UICubeRogueMain/UICubeRogueMainDataModel']
local controller = package.loaded['UICubeRogueMain/UICubeRoguewMainController']
local function cell_snapshot(cell)
    if type(cell) ~= 'table' then return nil end
    return {face=tonumber(cell.face), row=tonumber(cell.row), col=tonumber(cell.col),
            template_id=tonumber(cell.netData), event_id=tonumber(cell.realId),
            has_template=cell.netData ~= nil and cell.netData ~= '',
            has_special_item=cell.specialItemModel ~= nil}
end
local panel = controller and controller.curOptionEvent
local result = {status='active', records=trace.records,
                response_tracking=trace.callback_wrapper ~= nil and net.Callback == trace.callback_wrapper}
trace.records = {}
if trace.vortex_recovery then
    result.vortex_recovery_request = trace.vortex_recovery.sequence
    result.vortex_recovery_outcome = trace.vortex_recovery.outcome
end
local run = PlayerData and PlayerData.TempCache and PlayerData.TempCache.CubeRogueData
if type(run) == 'table' then
    result.rest_id = tonumber(run.rest_id)
    result.has_rest = run.rest_id ~= nil and run.rest_id ~= ''
end
if model then
    result.map_id = tonumber(model.mapID)
    result.player = cell_snapshot(model.playerCube)
    result.selected = cell_snapshot(model.curSelectCube)
    result.need_start_round = not not model.needStartRound
    result.need_trigger_round_end = not not model.needTriggerRoundEnd
    if model.roleCtrl then result.role_moving = not not model.roleCtrl.IsMoving end
    result.round = tonumber(model.stepNum)
    result.moves = tonumber(model.curMoveNum)
    result.rotations = tonumber(model.curRotNum)
end
if controller then
    result.option_event_id = type(panel) == 'table' and tonumber(panel.id) or nil
    result.option_state = tonumber(controller.optionPanelState)
    result.pending_rewards = type(controller.rewardList) == 'table' and #controller.rewardList or 0
    result.awaiting_reward_trigger = not not controller.NeedTriggerAfterReward
end
local function visible(widget)
    if type(widget) == 'table' then widget = widget.self end
    return not not (widget and not widget:IsNull() and widget.gameObject.activeInHierarchy)
end
-- Unity display state is supplementary. Keep the protocol records if this
-- client does not expose an expected widget.
pcall(function()
    local view = package.loaded['UICubeRogueMain/UICubeRogueMainView']
    if view then
        result.rest_visible = visible(view.Group_RestArea)
        result.option_panel_visible = visible(view.Group_EventOptions)
        result.option_controls_visible = visible(view.Group_EventOptions and view.Group_EventOptions.Group_Options)
    end
    if UIManager then
        result.panel_url = UIManager:GetCurrentPanelURL()
        local mask = UIManager:GetPanel('UI/Common/NetMask')
        result.network_busy = not not (mask and mask.IsActive)
    end
end)
-- Resolve completed event callbacks outside the network callback itself.
if PlayerData and type(PlayerData.GetFactoryData) == 'function' then
    for _, entry in ipairs(result.records) do
        if entry.protocol == 'cube.event' and entry.stage == 'callback_returned' and entry.event_id then
            local ok, type_id, level = pcall(function()
                local event = PlayerData:GetFactoryData(entry.event_id, 'CubeEventFactory')
                if event then return tonumber(event.typeId), tonumber(event.levelId) end
            end)
            if ok then
                entry.type_id = type_id
                if level and level > 0 and level < 2147483648 then entry.level_id = level end
            end
        end
    end
end
return result
)lua";

inline constexpr auto deep_dive_missing_vortex_script = R"lua(
local model, map_id, round, face, row, col, move_request, event_request, template_id = ...
local trace = debug.getregistry()['AuraBridge.DeepDiveEventTrace.v1']
local move = trace and trace.last_move
local event = trace and trace.last_event
local coord = row .. ':' .. col .. ':' .. face
if not (trace and trace.tracks_vortex_recovery and Net == trace.net
        and Net.SendProto == trace.wrapper and trace.callback_wrapper and Net.Callback == trace.callback_wrapper
        and os.time() <= trace.expires
        and move and move.sequence == move_request and move.coord == coord and move.success
        and event and event.sequence == event_request and event.coord == coord and event.sequence > move.sequence
        and event.map_id == map_id and event.round == round and event.success and event.event_id == nil) then
    return 'waiting', 'vortex_receipt_unavailable'
end
if trace.vortex_recovery == event then return 'submitted' end

local prefix = 'UICubeRogueMain/'
local controller = package.loaded[prefix .. 'UICubeRoguewMainController']
local view = package.loaded[prefix .. 'UICubeRogueMainView']
local function matches(cell)
    return cell and cell.face == face and cell.row == row and cell.col == col
        and tonumber(cell.netData) == template_id and cell.realId == nil and not cell.specialItemModel
end
local function visible(widget)
    if type(widget) == 'table' then widget = widget.self end
    return widget and not widget:IsNull() and widget.gameObject.activeInHierarchy
end
local function owns_landing()
    local role = model.roleCtrl
    return controller and view and UIManager
        and package.loaded[prefix .. 'UICubeRogueMainDataModel'] == model
        and model.mapID == map_id and model.stepNum == round
        and model.needStartRound and model.needTriggerRoundEnd
        and model.curMoveNum >= model.GetMaxStepNum() and model.curRotNum >= model.GetMaxRotNum()
        and role and role.face == face and role.x == row and role.y == col and not role.IsMoving
        and matches(model.playerCube) and matches(model.curSelectCube)
        and view.Group_EventOptions and not visible(view.Group_EventOptions)
        and not visible(view.Group_RestArea) and not visible(view.Group_Enter)
        and not controller.curOptionEvent and not controller.NeedTriggerAfterReward
        and (not controller.rewardList or #controller.rewardList == 0)
        and not controller.playerMoving and not model.bossRotating
        and not (view.Group_MoveTips and visible(view.Group_MoveTips.Group_BossMove))
        and UIManager:GetCurrentPanelURL() == 'UI/CubeRogue/Main/CubeRogueMain'
end
if not owns_landing() then return 'waiting', 'vortex_round_state_changed' end
local mask = UIManager:GetPanel('UI/Common/NetMask')
local run = PlayerData and PlayerData.TempCache and PlayerData.TempCache.CubeRogueData
local template = PlayerData and PlayerData:GetFactoryData(template_id, 'ActivityListFactory')
if (mask and mask.IsActive) or (run and run.rest_id and run.rest_id ~= '')
    or not template or tonumber(template.typeId) ~= 12601616 then
    return 'waiting', 'vortex_round_state_changed'
end

local function empty(value)
    return value == nil or value == '' or (type(value) == 'table' and next(value) == nil)
end

-- The native Continue button reads cube.info. RubikCube.SetData restores the
-- current cell's realId from faces[face][row][col].eid, independently of cube.event.
trace.vortex_recovery = event
event.outcome = 'refresh_pending'
Net:SendProto('cube.info', function(reply)
    if debug.getregistry()['AuraBridge.DeepDiveEventTrace.v1'] ~= trace
        or trace.vortex_recovery ~= event or trace.last_move ~= move or trace.last_event ~= event then return end
    event.outcome = 'refresh_unverified'
    if not owns_landing() or type(reply) ~= 'table' or reply.rc ~= '' then return end
    local cube = reply.cube
    if type(cube) ~= 'table' or tonumber(cube.cube_id) ~= map_id or cube.cur_lct ~= coord
        or tonumber(cube.round_cnt) ~= round or tonumber(cube.move_cnt) ~= model.curMoveNum
        or tonumber(cube.rotate_cnt) ~= model.curRotNum or not empty(cube.rest_id)
        or not empty(cube.packages) or not empty(cube.selected) or not empty(cube.option_pack)
        or not empty(cube.reward) or not empty(reply.reward) then return end
    local saved_face = type(cube.faces) == 'table' and cube.faces[tostring(face)]
    local saved_row = type(saved_face) == 'table' and saved_face[row]
    local saved = type(saved_row) == 'table' and saved_row[col]
    if type(saved) ~= 'table' or tonumber(saved.tp_id) ~= template_id then return end
    local event_id = tonumber(saved.eid)
    if event_id and event_id > 0 then
        local config = type(GetCA) == 'function' and GetCA(event_id, 'RogueEventFactory')
        if not config or config.func ~= 'Options' or type(controller.StartEvent) ~= 'function' then return end
        model.curSelectCube.realId = event_id
        model.playerCube.realId = event_id
        controller.StartEvent()
        event.outcome = 'event_restored'
    elseif empty(saved.eid) and empty(cube.cur_event) then
        if tonumber(cube.round_ss) == 0 and type(controller.TryShowNextRound) == 'function' then
            controller.TryShowNextRound()
            event.outcome = 'round_end'
        elseif tonumber(cube.round_ss) == 1 and type(controller.SendNetEvent) == 'function' then
            -- With a template and no saved realId, the native resume path requests the event.
            event.outcome = 'event_retried'
            controller.SendNetEvent(coord)
        end
    end
end)
return 'submitted'
)lua";

} // namespace bridge
