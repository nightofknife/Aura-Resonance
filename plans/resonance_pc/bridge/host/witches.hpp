#pragma once

namespace bridge {

// All readers run in the same main-thread call as the final action preconditions.
// The registry holds panel identities and receipts, never copies of the player's map.
inline constexpr auto witches_prelude = R"lua(
local request, tracking = ...
local args = Json.decode(request)
local activity_id = 86000384
local url = UIManager and UIManager:GetCurrentPanelURL()
local out = {schema='resonance_pc.witches.v1', strategy_version=1, activity_id=activity_id, panel_url=url or '',
             status='waiting', kind='unknown', rows={}, book_ids={}, wearing_ids={}, seals={}}
local strategy = args.strategy or {}
local function ranks(list)
    local result = {}
    for index, id in ipairs(list or {}) do result[id] = index end
    return result
end
local book_order, blocked_books = ranks(strategy.book_priority), ranks(strategy.blocked_books)
local upgrade_order = strategy.upgrade_follow_books == false and ranks(strategy.upgrade_priority) or book_order
local flame_order, tea_order = ranks(strategy.flame_priority), ranks(strategy.tea_priority)
local flame_rank, flame_effect
local function path(name) return 'UI/Witches/Witches2/' .. name end
local function parts(name)
    local key, loaded = name .. '/' .. name, package.loaded
    return loaded[key .. 'View'], loaded[key .. 'DataModel'], loaded[key .. 'ViewFunction'], loaded[key .. 'Controller']
end
local function visible(widget)
    if type(widget) == 'table' then widget = widget.self end
    return widget and not widget:IsNull() and widget.gameObject.activeInHierarchy or false
end
local function clickable(widget)
    if not visible(widget) then return false end
    if type(widget) == 'table' then widget = widget.self end
    local button = widget.Btn
    return not button or (not button:IsNull() and button.isActiveAndEnabled and button:IsInteractable())
end
local function get_goods(id)
    local item = PlayerData and PlayerData:GetGoodsById(id)
    return item and tonumber(item.num)
end
local server = PlayerData and PlayerData.ServerData
local all = server and server.user_witches_all
local active = WitchData and WitchData.GetActivityId and tonumber(WitchData.GetActivityId())
-- GetWitchesData creates missing entries and redirects the active alias. Do not call it here.
local run = all and (all[tostring(activity_id)] or all[activity_id])
if not all and active == activity_id and server then run = server.user_witches end
if type(run) ~= 'table' then run = nil end

-- GetBlockData is a pure shape constructor. Only use an already loaded model.
-- Native storage is column-major. Return the rotated mask in display row order.
local function book_shape(id, rotation)
    local key = id * 4 + rotation
    local cache = tracking.book_shapes
    if cache and cache[key] then return cache[key] end
    local _, model = parts('UIGuKa')
    if not model or type(model.GetBlockData) ~= 'function' then return end
    local block = model.GetBlockData(id, rotation)
    if not block or not block.shape or not block.width or not block.height
        or block.width < 1 or block.width > 12 or block.height < 1 or block.height > 5 then return end
    local rows = {}
    for y=1,block.height do
        local bits = {}
        for x=1,block.width do
            if not block.shape[x] or not block.shape[x][y] then return end
            bits[x] = block.shape[x][y] == 1 and '1' or '0'
        end
        rows[y] = table.concat(bits)
    end
    tracking.book_shapes = cache or {}
    tracking.book_shapes[key] = rows
    return rows
end
local function book_layout(slots)
    local layout = {}
    for key, slot in pairs(slots or {}) do
        local id = tonumber(key)
        local index, rotation = tonumber(slot.index), tonumber(slot.rotateIndex)
        if id and index and index >= 1 and index <= 60 and rotation and rotation >= 0 and rotation <= 3 then
            layout[#layout+1] = {id=id, x=(index-1)%12+1, y=math.floor((index-1)/12)+1, rotation=rotation,
                                 level=out.book_levels[tostring(id)], shape=book_shape(id, rotation)}
        end
    end
    table.sort(layout, function(a,b) return a.id < b.id end)
    return layout
end
local function read_state()
    local user = server.user_info
    out.energy = user and tonumber(user.energy)
    out.gift_tickets, out.bought_tickets = get_goods(11401237), get_goods(11401262)
    if out.gift_tickets and out.bought_tickets then out.tickets = out.gift_tickets + out.bought_tickets end
    out.joined = run and run.ticket_id and run.ticket_id ~= '' or false
    if not run then return end
    out.ticket_id = tonumber(run.ticket_id)
    out.stamina, out.coin = tonumber(run.stamina), tonumber(run.coin) or 0
    out.grid_id = tonumber(WitchData.GetGridId())
    out.boss_times = tonumber(run.boss_times)
    out.damage = tonumber(run.boss_damage and run.boss_damage.damage_total) or 0
    for i, id in ipairs(run.user_seal or {}) do out.seals[i] = tonumber(id) end
    out.book_levels = {}
    for id, book in pairs(run.guka or {}) do
        if tonumber(book.had) == 1 then
            table.insert(out.book_ids, tonumber(id))
            out.book_levels[tostring(id)] = tonumber(book.lv)
        end
    end
    for id in pairs(run.wearing or {}) do table.insert(out.wearing_ids, tonumber(id)) end
    table.sort(out.book_ids)
    table.sort(out.wearing_ids)
    if out.joined and not args.commit then
        out.book_layout = book_layout(run.wearing)
        if #out.seals == 4 then
            out.flame_score, out.flame_effect = flame_rank(out.seals, out.ticket_id)
            out.flame_priority_rank = flame_order[out.flame_effect]
        end
    end
end

local identity, content, callbacks = nil, nil, {}
local function panel(kind, owner, subject, token)
    out.kind, out.subject_id = kind, subject
    identity, content = owner, token
end
local function wait(reason) out.wait_reason = reason end
local function offer(action, id, callback, detail)
    if type(callback) ~= 'function' or id == nil then return end
    local index = #out.rows + 1
    local row = detail or {}
    row.action, row.id, row.index = action, id, index
    out.rows[index], callbacks[index] = row, callback
end
)lua";

inline constexpr auto witches_dispatch = R"lua(
-- GetCurrentPanelURL can still name the underlying screen while a popup is active.
-- Only resolve known Witches overlays with a live view and an active panel.
local overlays = {
    {path('Common/Tips_Witches'), 'UITips_Witches'},
    {prompt_url, 'UIItemPrompt_Witches'},
    {path('Common/Prompt_Witches'), 'UIPrompt_Witches'},
    {path('Main/SettleAccount'), 'UISettleAccount'},
    {path('Main/MainFinish'), 'UIMainFinish'},
    {path('Main/ItemFloatInquirySettlement'), 'UIItemFloatInquirySettlement'},
    {path('Map/WitchesMap'), 'UIWitchesMap'},
    {path('Guka/Group_ShowGuka'), 'UIGroup_ShowGuka'},
    {'UI/Common/ShowItem', 'UIShowItem'},
    {path('Main/Seal'), 'UISeal'},
    {path('Event/ChangeSealEvent'), 'UIChangeSealEvent'},
    {path('Guka/GuKaChoose'), 'UIGuKaChoose'},
    {path('Main/ToWitchHouse'), 'UIToWitchHouse'},
    {path('Main/WitchBag'), 'UIWitchBag'},
    {path('Guka/GuKaUpgrade'), 'UIGuKaUpgrade'},
    {path('Guka/GuKa'), 'UIGuKa'},
    {path('Event/WitchesEnemy'), 'UIWitchesEnemy'},
    {path('Event/WitchesShop'), 'UIWitchesShop'},
    {path('Event/WitchesTeaBuff'), 'UIWitchesTeaBuff'},
    {path('Event/WitchesEvent'), 'UIWitchesEvent'},
    {path('Main/Stamina'), 'UIStamina'},
}
local function resolve_popup()
    if not url or url:sub(1, #path('')) ~= path('') then return end
    for _, entry in ipairs(overlays) do
        local name = entry[1]
        if name == url then return end
        if visible(parts(entry[2])) then
            local owner = UIManager:GetPanel(name)
            if owner and owner.IsActive then
                out.base_url, url, out.panel_url = url, name, name
                return
            end
        end
    end
end
local function receipt(status)
    return Json.encode({schema=out.schema, request_id=args.request_id, status=status,
                        revision=out.revision, kind=out.kind})
end

-- A commit may only use the policy bound by the most recent read. Keep a
-- bounded history so an intervening inspection cannot rebind another task.
local policies = tracking.policies or {}
local changing_run = tracking.strategy_run ~= args.run_id
if args.commit then
    if changing_run or not policies[args.run_id] or policies[args.run_id] ~= args.strategy_key then
        return receipt('changed')
    end
elseif policies[args.run_id] and policies[args.run_id] ~= args.strategy_key then
    wait('strategy_changed')
    return Json.encode(out)
elseif changing_run then
    if not policies[args.run_id] then
        local history = tracking.policy_history or {}
        if #history >= 8 then policies[table.remove(history, 1)] = nil end
        history[#history+1] = args.run_id
        policies[args.run_id] = args.strategy_key
        tracking.policy_history, tracking.policies = history, policies
    end
    tracking.strategy_run = args.run_id
    tracking.revision = (tracking.revision or 0) + 1
end
local function observe()
    if not server or not WitchData or active ~= activity_id then
        return wait('activity_not_active')
    end
    read_state()
    local mask = UIManager:GetPanel('UI/Common/NetMask')
    if mask and mask.IsActive then return wait('network_busy') end
    resolve_popup()
    if url == 'UI/Battle/TestLevel' or url == 'UI/Settlement/Settlement' then tracking.started_squad = nil end
    -- A new task can resume a confirmed game, but cannot spend another ticket
    -- while an earlier callback's result is unknown, even after reconnecting.
    if tracking.pending_ticket then
        if out.joined and out.tickets == tracking.pending_ticket - 1 then
            tracking.pending_ticket = nil
        else
            if url == home_url then panel('home')
            elseif url == prompt_url then panel('ticket_confirm')
            elseif url == path('Main/Stamina') then panel('stamina') end
            return wait('ticket_unverified')
        end
    end
    if not url or url == '' then
        if not read_witches_battle() then wait('unknown_panel') end
        return
    end
    local owner = UIManager:GetPanel(url)
    if owner and owner.IsPlayAnimator then return wait('animating') end
    local fastpass = url == path('Common/Prompt_Witches') and tracking.battle_fastpass
    if not read_witches_map() and not (fastpass and read_witches_battle())
        and not read_witches_events() and not read_witches_battle() then
        return wait('unknown_panel')
    end
    if not identity or out.wait_reason or #out.rows == 0 then return end
    -- Apply the same ranking to revealed destinations as to the seal popup.
    if out.kind == 'board' and out.known_seals and #out.seals >= 3 and not args.commit then
        local current = flame_rank(out.seals, out.ticket_id)
        out.flame_score, out.seal_gains = current, {}
        for _, incoming in pairs(out.known_seals) do
            local key = tostring(incoming)
            if not out.seal_gains[key] then
                local ids = {out.seals[1], out.seals[2], out.seals[3], out.seals[4]}
                local best = current
                for i = #out.seals == 3 and 4 or 1, 4 do
                    ids[i] = incoming
                    best = math.max(best, (flame_rank(ids, out.ticket_id)))
                    ids[i] = out.seals[i]
                end
                out.seal_gains[key] = best - current
            end
        end
    end
    -- Native panels can be reused with a different set of choices or selection.
    local signature = {url, out.kind, tostring(out.subject_id), tostring(out.grid_id),
                       tostring(out.tickets), tostring(out.stamina), tostring(out.coin),
                       tostring(out.boss_times), tostring(out.level_id), tostring(out.event_id),
                       tostring(out.free_book_refreshes), table.concat(out.seals, ',')}
    for _, row in ipairs(out.rows) do
        signature[#signature+1] = table.concat({row.action, tostring(row.id), tostring(row.event_id),
            tostring(row.cost), tostring(row.next_id), tostring(row.level), tostring(row.position), tostring(row.rotation),
            tostring(row.x), tostring(row.y), tostring(row.seal_id), tostring(row.best_conversion),
            table.concat(row.available or {}, ',')}, '/')
    end
    for _, candidate in ipairs(out.book_candidates or {}) do
        signature[#signature+1] = table.concat({candidate.id, candidate.position, candidate.level,
            tostring(candidate.owned), tostring(candidate.fits)}, '/')
    end
    local key = table.concat(signature, '|')
    if tracking.owner ~= identity or tracking.key ~= key or tracking.content ~= content then
        -- Re-ranking the same panel on reconnect must not clear an in-flight
        -- callback's receipt. A distinct panel/content can start a new action.
        tracking.submitted = changing_run and tracking.submitted and tracking.owner == identity
            and tracking.content == content or false
        tracking.owner, tracking.content, tracking.key = identity, content, key
        tracking.revision = (tracking.revision or 0) + 1
    end
    out.revision = tracking.revision
    out.status = tracking.submitted and 'submitted' or 'ready'
end
observe()
if not args.commit then
    out.last_request_id = tracking.last_request_id
    return Json.encode(out)
end
if args.request_id == tracking.last_request_id then return receipt('submitted') end
if out.status ~= 'ready' then return receipt('waiting') end
local target = out.rows[args.index]
if args.kind ~= out.kind or args.revision ~= out.revision or not target or
   target.action ~= args.action or target.id ~= args.id then return receipt('changed') end
if target.action == 'confirm_ticket' then
    if tracking.ticket_run == args.run_id or out.joined or not out.tickets or out.tickets < 1 then
        return receipt('changed')
    end
    tracking.ticket_run = args.run_id
    tracking.pending_ticket = out.tickets
elseif target.action == 'start_battle' then
    tracking.started_squad = {owner=identity, level=out.level_id, grid=out.grid_id}
end
-- Reserve before invoking the callback. A throw after dispatch has an unknown outcome.
tracking.submitted, tracking.last_request_id = true, args.request_id
callbacks[args.index]()
return receipt('submitted')
)lua";

} // namespace bridge
