#pragma once

namespace bridge {

// Snapshot and input share one main-thread observation. Only the action RPC
// sets commit. A snapshot alone never resumes gameplay or presses a control.
inline constexpr auto bstower_prelude = R"lua(
local request, tracking = ...
local args = Json.decode(request)
local url = UIManager and UIManager:GetCurrentPanelURL(true)
local out = {schema='resonance_pc.bstower.v1', task_run_id=args.run_id, panel_url=url or '',
             status='waiting', scene='unknown', preview={status=args.include_preview and 'unavailable' or 'disabled'}}
local function encode()
    local result = Json.encode(out)
    -- The shared panel transport caps replies at 60 KiB. Preserve the map
    -- and turn data in preference to optional board forecasts and gear.
    if #result > 60*1024 and out.map and out.preview.estimated_enemies then
        for _,tile in ipairs(out.map.tiles) do tile.preview = nil end
        out.preview.estimated_enemies, out.preview.reason = nil, 'prediction_budget'
        result = Json.encode(out)
    end
    if #result > 60*1024 and out.player then
        out.player.gear, out.inventory_truncated = nil, true
        result = Json.encode(out)
    end
    if #result > 60*1024 and out.battle and out.battle.orb_previews then
        -- Keep the currently selected turn, supplies and active spell book.
        -- Only discard the tail of supplemental casts when over budget.
        local rows=out.battle.orb_previews
        while #rows>0 and #result>60*1024 do
            for i=#rows,math.max(1,#rows-7),-1 do rows[i]=nil end
            out.preview.reason='prediction_budget'
            result=Json.encode(out)
        end
    end
    if #result > 60*1024 and out.player then
        out.player.learned = nil
        result = Json.encode(out)
    end
    if #result > 60*1024 then
        return Json.encode({schema=out.schema, status='unavailable', scene=out.scene,
                            wait_reason='snapshot_too_large'})
    end
    return result
end
local function stop(reason, status)
    out.wait_reason, out.status = reason, status or 'waiting'
    return encode()
end
local loaded = package.loaded
local Session = loaded['UIBSTower/Session']
local Data = loaded['BSTower/Data']
local function present(v)
    return v ~= nil and v ~= false and not (Data and rawequal(v, Data.null))
end
local function obj(v)
    if type(v) == 'table' and present(v) then return v end
end
)lua";

inline constexpr auto bstower_fields = R"lua(
if not obj(Session) then return stop('session_module_missing') end
if not debug or not debug.getupvalue then return stop('upvalues_unavailable', 'unavailable') end

-- UIBSTowerLuaBehaviour returns {callbacks, View, ...}. Only the loaded
-- tower's perupdate closure is authoritative, never a cached old instance.
local module = obj(loaded['UIBSTower/UIBSTowerLuaBehaviour'])
local callbacks = module and (obj(module[1]) or module)
local update = callbacks and callbacks.perupdate
if type(update) ~= 'function' then return stop('no_live_session', 'unavailable') end
local _, session = debug.getupvalue(update, 1)
if not obj(session) or not rawequal(getmetatable(session), Session) or not session.alive or
   session.panelDisabled or session.leaving then return stop('no_live_session', 'unavailable') end
out.session_source = 'module'

-- Only copy bounded primitive fields. Data.null is distinct from both nil
-- and the JSON encoder's sentinel. Positions and floor indices are zero based.
local function scalar(v)
    local t = type(v)
    if t == 'boolean' or (t == 'number' and math.abs(v) < math.huge)
        or (t == 'string' and #v <= 128) then return v end
end
local function fields(t, names)
    local dst = {}
    if obj(t) then
        for key in names:gmatch('%S+') do dst[key] = scalar(rawget(t, key)) end
    end
    return dst
end
local function items(t)
    if not obj(t) then return end
    local result, count = {}, 0
    for k,v in next,t do
        if count >= 64 then out.inventory_truncated = true break end
        local key = scalar(k)
        if type(key) == 'number' or type(key) == 'string' then
            local row = {key=key, value=scalar(v)}
            if obj(v) then row.item = fields(v, 'id kind type slot level count element color forged') end
            result[#result+1] = row
            count = count+1
        end
    end
    table.sort(result, function(a,b)
        if type(a.key) ~= type(b.key) then return type(a.key) == 'number' end
        return a.key < b.key
    end)
    return result
end
local function query(t, method, ...)
    if not obj(t) or type(t[method]) ~= 'function' then return nil end
    local ok, value = pcall(t[method], t, ...)
    if ok then return value end
    return nil
end
local record = obj(session.record) or {}
out.run_id, out.revision = scalar(record.runId), scalar(record.revision)
out.record_status = scalar(record.status)
out.can_start, out.start_clarity_cost = scalar(record.canStart), scalar(record.startClarityCost)
-- Locked difficulties have no hit targets. Ask the same question as the
-- native selection page, including when only the first tier is available.
out.difficulty_limit = scalar(query(session,'tierLimit'))
local user = PlayerData and PlayerData.ServerData and PlayerData.ServerData.user_info
if user then out.clarity = tonumber(user.energy) end
out.profile = fields(record.profile, 'observerSouls observerOffset')
out.activity_id = scalar((obj(session.params) or {}).activityId)
out.ui = fields(session, 'menu status busy encounter door dialogId storyPage choicePage inspected nextAction difficultyIndex storyOffset destination observerGain observerBonus')
out.ui.moving = present(session.movement) or present(session.keyWalk) or
                (obj(session.route) ~= nil and #session.route > 0 and present(session.destination))
out.ui.playback = present(session.playback)
out.ui.confirming = present(session.confirm)
out.ui.pending_turn = present(session.pendingTurn)
-- The tower has its own hit list, independent of Unity button components.
-- Keep action identifiers only, without the view objects or their callbacks.
local screen = obj(session.screen)
if screen and obj(screen.hits) then
    local controls, seen = {}, {}
    for _,hit in ipairs(screen.hits) do
        local id = obj(hit) and scalar(hit.id)
        if type(id) == 'string' and not seen[id] then
            seen[id] = true
            controls[#controls+1] = id
            if #controls >= 128 then break end
        end
    end
    if #controls > 0 then out.ui.controls = controls end
end
local world = obj(session.world)
local state = world and obj(world.state)
local ui = out.ui
local function describe(v,keys)
    if obj(v) then return fields(v,keys) end
    return scalar(v)
end
local action_keys = 'id kind p slot type key floor target page offset item count amount tab name mode'
ui.confirm = describe(session.confirm,'id kind mode reason')
ui.nextAction = describe(session.nextAction,action_keys)
ui.storyBeat = describe(session.storyBeat,'id phase index')
ui.opening = present(session.opening)
ui.offering = present(session.offering)
ui.challenge = present(session.challenge)
ui.choiceDetail = describe(session.choiceDetail,action_keys)
ui.purchase = describe(session.purchase,'index paid quantity limit cost price')
ui.heal_receipt = present(session.healReceipt)
ui.opening_chest = present(session.openingChest)
ui.completion = session.completionReceipt == true
ui.collecting = present(session.collecting)
ui.retry_collection = type(session.retryCollection) == 'function'
ui.receipted = out.run_id ~= nil and session.receiptedRun == out.run_id
ui.ending_menu = query(session,'endingMenu') == true
ui.tower_active = session.hadTowerFocus == true
ui.clue_reading = present(session.clueReading)
ui.bear_pickup = present(session.bearPickup)
ui.animation = present(session.gateArrival) or present(session.trainIntro) or present(session.pendingFilms)
    or present(session.fifthCut) or present(session.dollFlight) or present(session.maidenBreak)
    or present(session.letterFlight) or (ui.bear_pickup and not ui.clue_reading) or present(session.corpseSequence)
    or present(session.mirandaStudy) or present(session.kaiserFarewell) or present(session.finiaShift)
    or present(session.bearSearch)
local owl = obj(loaded['UIBSTower/OwlOpening'])
if owl and type(owl.pending)=='function' then
    local ok,pending = pcall(owl.pending,session)
    if ok and pending then ui.animation = true end
end
local film = obj(session.kaiserFarewell) or obj(session.finiaShift) or obj(session.trainIntro)
if film then ui.animation_ms = scalar(film.age) end
local gear_by_id = {}
if state and session.data and session.data.config and session.data.config.loot then
    for _,v in ipairs(session.data.config.loot.gear or {}) do
        if v.id then gear_by_id[v.id]=v end
    end
end
-- Use the HUD's read-only stat calculator with a private loadout. Subtract
-- the same loadout with this slot empty to include percentage perks without
-- counting the other three slots in every item's score.
local rules = obj(rawget(session,'bagTreasure'))
local sample,empty_slot,stats_by_id=nil,{},{}
if state and obj(state.equipped) and args.include_preview and not args.commit
    and not session.battle and not ui.moving and rules and type(rules.stat)=='function' then
    sample={}
    for k,v in next,state do sample[k]=v end
    sample.equipped={}
    for k,v in next,state.equipped do sample.equipped[k]=v end
end
local function stats_with(slot,id)
    local before=sample.equipped[slot]
    sample.equipped[slot]=id
    local values={}
    for _,key in ipairs({'atk','def','critChance'}) do
        local ok,value=pcall(rules.stat,sample,key)
        if ok and type(value)=='number' then values[key]=value end
    end
    sample.equipped[slot]=before
    return values
end
local function equipment(v)
    if type(v)=='string' then v=gear_by_id[v] end
    if not obj(v) then return end
    local row=fields(v,'id slot atk def maxHp critChance rank rarity level stars forged type qualityStars critDamage guardBonus evadeBonus hitReduction forgeLimit gunPower block')
    row.combatPerk=describe(v.combatPerk,'kind type value chance amount rate turn element')
    row.traits=describe(v.traits,'criticalPower crit hitReduction guardBonus evadeBonus attackRate damageRate refund castAttack spellPierce pierce slash open hpCost hpBonus')
    if state and row.id then
        local n=(obj(state.forged) or {})[row.id] or 0
        local depth=obj(session.data.config.depth) or {}
        row.forged=math.min(n,v.forgeLimit or 0)
        row.effectiveAtk=(row.atk or 0)+row.forged*(depth.forgeGain or 0)
        local items = obj(loaded['BSTower/RunItems'])
        if row.forgeLimit and row.forged<row.forgeLimit and items and type(items.forgeCost)=='function' then
            local ok,value=pcall(items.forgeCost,depth,row.id,row.forged)
            if ok then row.forgeCost=scalar(value) end
        end
        if sample and row.slot and gear_by_id[row.id] then
            if not stats_by_id[row.id] then
                local base=empty_slot[row.slot] or stats_with(row.slot,'')
                empty_slot[row.slot]=base
                local bonus=stats_with(row.slot,row.id)
                for k,x in pairs(bonus) do bonus[k]=base[k] and (x-base[k]) or nil end
                stats_by_id[row.id]=bonus
            end
            row.statBonus=stats_by_id[row.id]
        end
    end
    return row
end
local choices = obj(session.choices)
if choices then
    ui.choices = {}
    ui.vendor=scalar(choices.vendor)
    ui.service_offset,ui.service_max=scalar(choices.offset),scalar(choices.maxOffset)
    ui.purchase=describe(choices.purchase,'index paid quantity limit cost price before') or ui.purchase
    ui.road,ui.service_tab=present(choices.road),scalar(choices.serviceTab)
    for i,v in ipairs(choices) do
        if i > 64 then break end
        local row = fields(v,'label disabled reason learnedBook nextBook challengeTarget cost price serviceTab name id kind key p slot count confirmService tab shop visit returnShop')
        row.index,row.button = i,'choice'..i
        if obj(v) then
            row.action = describe(v.action,action_keys)
            row.product = describe(v.product,'id kind price slot key cost level amount remaining pickupKind owned locked candy')
            if obj(row.product) and row.product.kind=='gear' then
                row.product.item=equipment(v.product.item or row.product.id)
            end
            for _,k in ipairs({'victoryReceipt','shopReceipt','gearReward','enemy','challenge','altarTitle'}) do
                if present(v[k]) then row[k] = scalar(v[k]) or true end
            end
        end
        ui.choices[i] = row
    end
end
local gear = obj(session.gearReward)
if gear then
    ui.gear_reward = {item=equipment(gear.item),worn=equipment(gear.worn)}
    ui.gearReward = true
end
if obj(session.inventory) and obj(session.inventory.rows) then
    ui.inventory_tab=scalar(session.inventory.tab)
    ui.inventory_offset,ui.inventory_max=scalar(session.inventory.offset),scalar(session.inventory.maxOffset)
    ui.inventory = {}
    for i,v in ipairs(session.inventory.rows) do
        if i>64 then break end
        local row = fields(v,'id use reason kind slot amount count worn order')
        row.index=i
        ui.inventory[i]=row
    end
end
local dispatch = tower_input(session, state, out, choices)
if dispatch then return dispatch end
if not state then
    out.scene = 'menu'
    return stop(session.busy and 'network_busy' or 'no_active_world')
end
local depth, pos = state.floor, state.pos
if type(depth) ~= 'number' or depth < 0 or depth % 1 ~= 0 or
   type(pos) ~= 'number' or pos < 0 or pos >= 64 or pos % 1 ~= 0 then
    return stop('invalid_position', 'unavailable')
end
out.floor, out.pos, out.difficulty = depth, pos, scalar(state.difficulty)
for i,tier in ipairs(session.data.config.difficulties or {}) do
    if tier.id == state.difficulty then out.difficulty_index=i break end
end
out.progress = fields(state, 'deepest steps kills dead deathCount ending playTimeMs arrivedByTrain rushCleared moveGuidePending magicGuidePending slashGuidePending breakGuidePending stationEnding')
out.progress.firstOrbLesson = describe(state.firstOrbLesson,'stage p orb slot floor')
local battle = obj(session.battle)
if state.dead then out.scene = 'death'
elseif present(state.ending) then out.scene = 'ending'
elseif session.menu then out.scene = 'menu'
elseif session.gearReward or present(state.pendingChestReward) or present(state.pendingCorpseReward) then
    out.scene = 'reward'
-- When Mabel concedes, the battle controls disappear but activeBattle
-- persists until the player accepts the visible storyNext choice.
elseif session.opening or session.dialogId or session.storyBeat or session.trainIntro
    or (not battle and obj(state.activeBattle) and ui.choices and #ui.choices>0) then out.scene = 'story'
elseif battle or obj(state.activeBattle) then out.scene = 'battle'
else out.scene = 'map' end

local player = fields(state, 'hp atk def gold souls facing critChance orbCapacity yellowSoulsCollected')
-- ExploreHud reads the equipped values from Inventory.rules. Avoid creating
-- an inventory or loading rules on a read if the HUD is still being built.
if rules and type(rules.stat)=='function' then
    player.stats={}
    for _,name in ipairs({'atk','def','critChance'}) do
        local ok,value=pcall(rules.stat,state,name)
        if ok then player.stats[name]=scalar(value) end
    end
end
-- A new World can be visible during a cutscene before the HUD initializes
-- world.vitality. Reuse the loaded calculator without modifying the world.
player.max_hp = scalar(state.maxHp)
if rawget(world, 'vitality') then
    player.max_hp = scalar(query(world, 'maxHp')) or player.max_hp
elseif type(loaded['BSTower/CombatVitality'])=='function' then
    local ok,value=pcall(function()
        local vitality=loaded['BSTower/CombatVitality'](world.data.config,world.data.catalog.rules)
        return vitality.limit(state)
    end)
    if ok then player.max_hp=scalar(value) or player.max_hp end
end
local hud = loaded['UIBSTower/ExploreHud']
if obj(hud) and type(hud.observerBalance) == 'function' then
    local ok, balance = pcall(hud.observerBalance, session)
    if ok then player.observer_balance = scalar(balance) end
end
player.keys = fields(state.keys, 'gold blue blood')
player.supplies = fields(state, 'watches wines tonics largeTonics starOrbBoxes candies')
player.orbs, player.equipped = items(state.orbs), items(state.equipped)
player.gear, player.learned = items(state.gearBag), items(state.learned)
for _,row in ipairs(player.gear or {}) do row.item=equipment(row.value) end
for _,row in ipairs(player.equipped or {}) do row.item=equipment(row.value) end
if args.include_preview and obj(player.learned) then
    local known={}
    for _,r in ipairs(session.data.config.recipes or {}) do
        if r.id then known[r.id]=r end
    end
    for _,row in ipairs(player.learned) do
        local r=known[row.value]
        if r then
            row.item=fields(r,'id power healPercent heal effect element rate auraValue auraTurns spellPower')
            row.item.sequence={}
            for i,element in ipairs(r.sequence or r.orbs or {}) do
                if i>16 then break end
                row.item.sequence[i]=scalar(element)
            end
        end
    end
end
out.player = player

)lua";

inline constexpr auto bstower_snapshot = R"lua(
local floor = obj(state.floors) and obj(state.floors[depth+1])
if not floor or not obj(floor.grid) then return stop('floor_loading') end
local tile_fields = 'kind id type color key element value amount hp maxHp atk def first gold level used opened revealed decoration inspectOnly orbLessonGuard mentorSeat kicked read searched firstOrbTeacher writingRead traceRead holeRead nordenHole rabbitKey portalChallenge fifthVisit cellarProp drained ambushCleared'
tile_fields = tile_fields .. ' usesSpent dropped fragment prisonGate ashTrial gateKey bloodKey returnKey keyExchange spareKeyOrigin guardian noKeyDrop prisonLord owlRenewed deferMasterKey orbWard twentySecondGuest'
local function owl_damage(row,enemy)
    if not args.include_preview or not enemy or (row.type~='owl' and not row.prisonLord) then return end
    local combat=obj(session.combat)
    if combat and type(combat.openingHit)=='function' then
        local ok,v=pcall(combat.openingHit,state,enemy)
        if ok then row.opening_hit=scalar(v) end
    end
end
local function forecast(result)
    local row = fields(result, 'error total loss remainingHp lethal first counter healing actionRate playerBroken stance moveName attackArt battleEnds exposed charged counterBlocked openingBlocked rescue phaseBefore interrupt extra selfHeal selfLoss orbWardAfter requiresOrbs')
    if row.error or (row.total == nil and row.remainingHp == nil and row.loss == nil) then
        row.unavailable = true
    end
    return row
end
local function preview_modes(first, source, calculate)
    local modes, count = {}, 0
    for _,mode in ipairs({first, 'break', 'defend', 'evade'}) do
        local ok, value = pcall(calculate, mode)
        local row = forecast(ok and value)
        if not row.unavailable then count = count+1 end
        modes[mode] = row
    end
    return {status=count > 0 and source or 'unavailable', source='displayPreview', modes=modes, count=count}
end

-- On the board there is no selected target. Ask the same display-only
-- calculator about opening actions, without selecting a tile, entering
-- an encounter or carrying over any previously selected orbs. Special fights
-- need their actual setup, so only preview those through the combat UI.
local function estimate_enemies(board)
    local combat = obj(session.combat)
    local config = obj((obj(session.data) or {}).config)
    local monsters = config and obj(config.monsters)
    if not combat or type(combat.displayPreview) ~= 'function' or not monsters then return end
    local count = 0
    for _,tile in ipairs(board.tiles) do
        if tile.kind == 'enemy' and tile.anchor == tile.p and tile.type ~= 'mimic' then
            local enemy = floor.grid[tile.p+1]
            local spec = obj(monsters[tile.type])
            if spec and not present(spec.bossMoves) and not present(spec.boss)
                and not enemy.ashTrial and not enemy.portalChallenge and not enemy.boss
                and rawequal(enemy, query(world, 'shownTile', tile.p)) then
                tile.preview = preview_modes('slash', 'estimated', function(mode)
                    return combat.displayPreview(state, enemy, mode, nil)
                end)
                if tile.preview.count > 0 then count = count + 1 end
            end
        end
    end
    out.preview.estimated_enemies = count
end
if args.include_map then
    local board = fields(floor, 'index start exit gateOpen campLit terminalRoom bossRoom vaultRoom cellar eyeSeat dreamSeat marySeat mabelSeat emmaFound courtTalked')
    board.gate_ready = scalar(query(world,'gateReady'))
    board.boss_guards_gate = scalar(query(world,'bossGuardsGate'))
    board.lever_guarded = scalar(query(world,'leverGuarded'))
    board.camp_position = scalar(query(world,'campPosition'))
    board.highest_camp = 0
    for i,f in ipairs(state.floors) do
        if obj(f) and f.campLit == true then board.highest_camp = i-1 end
    end
    if floor.arrivedByTrain then out.progress.arrivedByTrain = true end
    board.openingLessonRoute = describe(floor.openingLessonRoute,'orb from to mentor guard')
    if obj(floor.route) then
        board.route = {}
        for _,p in ipairs(floor.route) do
            if type(p)=='number' and p>=0 and p<64 then board.route[#board.route+1]=p end
        end
    end
    local loot = session.data.config.loot or {}
    local chests = loot.chests or {}
    board.width, board.height, board.tiles, board.unknown = 8, 8, {}, 0
    out.map = board
    for p=0,63 do
        local base = obj(floor.grid[p+1])
        local shown = base and obj(query(world, 'shownTile', p))
        local tile = fields(shown, tile_fields)
        tile.p, tile.x, tile.y = p, p%8, math.floor(p/8)
        if not tile.kind then
            tile.kind = 'unknown'
            board.unknown = board.unknown + 1
        else
            local interaction = obj(query(world, 'interactionTile', p))
            tile.interaction = interaction and scalar(interaction.kind)
            tile.anchor = scalar(query(world, 'anchor', p))
            tile.can_transit = scalar(query(world, 'canTransit', shown, p))
            tile.guard = scalar(query(world,'guard',shown,p))
            if tile.kind=='enemy' then owl_damage(tile,shown) end
            local chest = obj(chests[tile.kind])
            if chest then
                tile.chest_key, tile.chest_cost=scalar(chest.key),shown.ambushCleared and 0 or scalar(chest.keyCount)
            end
            if tile.kind == 'door' then
                tile.available_key = scalar(query(world, 'doorKey', p))
                tile.after_gate, tile.route_lock = scalar(shown.afterGate), scalar(shown.routeLock)
            elseif tile.kind == 'spring' then
                local cfg = obj(session.data.config.depth) or {}
                if cfg.springUses then tile.spring_remaining=math.max(0,cfg.springUses-(shown.usesSpent or 0)) end
                tile.spring_cost=scalar(shown.springTier==2 and cfg.springLargeCost or cfg.springCost)
            end
            if base.kind ~= shown.kind then tile.base_kind = scalar(base.kind) end
        end
        board.tiles[p+1] = tile
    end
end

if session.busy or session.pendingArrival or session.pendingDecode then return stop('network_busy') end
if out.ui.moving or out.ui.playback then return stop('animating') end
if out.map and out.map.unknown > 0 then return stop('incomplete_map') end
if not battle and obj(state.activeBattle) and out.scene == 'battle' then return stop('battle_loading') end
if battle then
    if battle.floor ~= nil and battle.floor ~= depth then return stop('battle_loading') end
    local foe = obj(query(session, 'battleTarget'))
    local info = fields(battle, 'p mode target turn round')
    info.enemy = fields(foe, tile_fields .. ' enemyHp stance bossNext cooldown breakWait breakGuideFollowUp exposed weakness wineTurn wineUses watchUses firebreakTurns thornCageTurns soulShieldTurns iceRainTurns rimeTurns flashCoronaTurns iceLanceTurns mirrorsLeft')
    local host = type(battle.p)=='number' and obj(floor.grid[battle.p+1])
    if host and host.type=='ashMabel' and host~=foe then
        for _,k in ipairs({'wineTurn','wineUses','watchUses'}) do info.enemy[k]=scalar(host[k]) end
    end
    owl_damage(info.enemy,foe)
    local spec = foe and obj(session.data.config.monsters[foe.type])
    if spec and not info.enemy.weakness then info.enemy.weakness=scalar(spec.weakness) end
    info.active = fields(state.activeBattle, 'p target turn enemyHp phase')
    info.chosen = items((obj(session.orbs) or {}).chosen)
    out.battle = info
    if args.include_preview then
        local orbs = obj(session.orbs)
        if (out.scene ~= 'battle' and ui.menu ~= 'inventory') or session.pendingTurn or not orbs or
           orbs.gesture or not obj(orbs.chosen) then
            out.preview.reason = 'battle_input_pending'
        elseif not foe or foe.kind ~= 'enemy' then
            out.preview.reason = 'no_enemy_target'
        else
            -- Same display-only preview as BattleControls. Never select orbs,
            -- simulate a committed turn or invoke the input handler.
            local first = #orbs.chosen > 0 and 'enchanted' or 'slash'
            out.preview = preview_modes(first, 'displayed', function(mode) return session:preview(mode) end)
            for _,id in ipairs({'tonic','largeTonic','starOrbBox'}) do
                local field=id=='starOrbBox' and 'starOrbBoxes' or id..'s'
                if (state[field] or 0)>0 then out.preview.modes[id]=forecast(query(session,'preview',id)) end
            end
            local tested,spell_limit={},64
            local function add_spell(slots,recipe)
                local key=table.concat(slots,',')
                if tested[key] or #info.orb_previews>=spell_limit then return end
                tested[key]=true
                local ok,v=pcall(session.combat.displayPreview,state,foe,'enchanted',slots)
                local row=forecast(ok and v)
                if row.unavailable then return end
                row.slot,row.slots=#slots==1 and slots[1] or nil,slots
                row.recipe=recipe or (obj(v.recipe) and scalar(v.recipe.id)) or scalar(v.recipe)
                info.orb_previews[#info.orb_previews+1]=row
            end
            info.orb_previews={}
            local colors,order={},{}
            local max_cast,max_same=math.min(orbs.maxCast or 5,16),math.min(orbs.maxSame or 3,16)
            -- Slots contain element strings. Equal single-orb casts have
            -- the same preview, while recipes still need the actual indices.
            -- Late-game capacity can exceed 16 slots.
            for i=1,math.min(#(state.orbs or {}),64) do
                local e=state.orbs[i]
                if not colors[e] then
                    colors[e]={}
                    if e==info.enemy.weakness then table.insert(order,1,e) else order[#order+1]=e end
                    add_spell({i-1})
                end
                local slots=colors[e]
                if #slots<math.min(max_cast,max_same) then slots[#slots+1]=i-1 end
            end
            local mixed={}
            for _,e in ipairs(order) do
                local slots=colors[e]
                if #slots>1 then add_spell(slots) end
                for _,i in ipairs(slots) do
                    if #mixed<max_cast then mixed[#mixed+1]=i end
                end
            end
            if #mixed>1 then add_spell(mixed) end
            -- Later books usually unlock stronger multi-orb spells.
            for i=#(state.learned or {}),1,-1 do
                if #info.orb_previews>=spell_limit then break end
                local id=state.learned[i]
                local slots=query(orbs,'recipeOrbs',state,id)
                if obj(slots) and #slots>=2 then add_spell(slots,id) end
            end
        end
    end
elseif args.include_preview then
    out.preview.status = 'not_in_battle'
    if out.map and (out.scene == 'map' or out.scene == 'story') and not obj(state.activeBattle)
        and not session.confirm and not session.pendingTurn then
        estimate_enemies(out.map)
    end
end
out.status = 'ready'
return encode()
)lua";

} // namespace bridge
