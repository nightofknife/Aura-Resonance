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
        for _,tile in ipairs(out.map.tiles) do
            if tile.preview then tile.preview.finishers=nil end
        end
        result = Json.encode(out)
    end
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
-- Both tower_input and the snapshot reader call this helper. Define it
-- before the input closure so the restart guard binds the local function.
local function query(t, method, ...)
    if not obj(t) or type(t[method]) ~= 'function' then return nil end
    local ok, value = pcall(t[method], t, ...)
    if ok then return value end
    return nil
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

-- A heartbeat only needs the live session and the activity guard. Avoid
-- copying controls, inventory and equipment just to extend the same lease.
if args.commit and args.button=='@renew' then
    if (obj(session.params) or {}).activityId~=86000462 then
        if tracking.lease and tracking.lease.owner[1]==session then release(tracking.lease) end
        return reply('changed','wrong_activity')
    end
    if renewal(session) then return reply('submitted') end
    return reply('waiting','background_unavailable')
end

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
-- BattlePlayback finishes when age reaches score.duration (milliseconds).
-- This is a scheduling hint only. Await the live controls even at zero.
if obj(session.playback) and not session.playback.awaitingRecord then
    local age=scalar(session.playback.age)
    local duration=scalar((obj(session.playback.score) or {}).duration)
    if type(age)=='number' and type(duration)=='number' and age>=0 and duration>=0 then
        ui.playback_remaining_ms=math.max(0,duration-age)
    end
end
if state and ui.dialogId=='mabelMystery' then
    -- RunItems.trialGift also offers gear. Only this receipt proves a new
    -- soul was given. The inherited ledger can contain legacy tier keys.
    for _,gift in ipairs(obj(session.dialogueGifts) or {}) do
        if obj(gift) and gift.id=='outsiderSoul' then ui.outsider_soul_receipt=true break end
    end
    local tier=state.difficulty or ((session.data.config.difficulties or {})[1] or {}).id
    if type(tier)=='string' and obj(state.outsiderGifts) then
        for key in next,state.outsiderGifts do
            local name=type(key)=='string' and key:gsub('#%d+$','')
            if name==tier or name==tier..'-defeat' then ui.outsider_soul_claimed=true break end
        end
    end
end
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
-- Session.inspect ignores the wine tile for 1750 ms after closing the
-- clue. Acknowledged early clicks would exhaust both navigation attempts.
local rising=obj(session.wineRise)
if rising and type(rising.start)=='number' and type(session.elapsedMs)=='number'
    and session.elapsedMs-rising.start<1750 and not ui.clue_reading then
    ui.animation=true
    ui.animation_ms=math.floor(session.elapsedMs-rising.start)
end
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
-- A resumed run may not have opened its HUD yet. Build the same calculator
-- against a private owner, never attach an inventory to the live session.
if not rules and state and args.include_preview and not args.commit then
    local inventory=obj(loaded['UIBSTower/Inventory'])
    if inventory and type(inventory.rules)=='function' and loaded['BSTower/CombatRules']
       and loaded['BSTower/CombatVitality'] and loaded['BSTower/CombatTreasure'] then
        local ok,v=pcall(inventory.rules,{data=session.data})
        if ok then rules=obj(v) end
    end
end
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
    for _,key in ipairs({'atk','def','critChance','critDamage'}) do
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
    row.combatPerk=describe(v.combatPerk,'kind type value chance amount rate turn element hpBonus regenFlat cap')
    row.traits=describe(v.traits,'criticalPower crit hitReduction guardBonus evadeBonus attackRate damageRate refund castAttack spellPierce pierce slash open hpCost hpBonus life defenseKeep perfect heal')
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
            row.product = describe(v.product,'id kind price slot key cost level amount remaining pickupKind owned locked candy depth')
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
out.progress = fields(state, 'deepest steps kills dead deathCount ending playTimeMs arrivedByTrain rushCleared mabelGiftOffered moveGuidePending magicGuidePending slashGuidePending breakGuidePending stationEnding lievJoined lievWaiting')
local depth_config=obj(session.data.config.depth) or {}
out.progress.lievHealPercent=scalar(depth_config.lievHealPercent) or 5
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

)lua";

inline constexpr auto bstower_player = R"lua(
local player = fields(state, 'hp atk def gold souls facing critChance orbCapacity yellowSoulsCollected outsiderSouls')
player.rabbitKey=state.rabbitKey==true
player.yellowSoulLimit=scalar(((session.data.catalog or {}).rules or {}).yellowSoulLimit)
-- ExploreHud reads the equipped values from Inventory.rules. Avoid creating
-- an inventory or loading rules on a read if the HUD is still being built.
if rules and type(rules.stat)=='function' then
    player.stats={}
    for _,name in ipairs({'atk','def','critChance','critDamage'}) do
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
player.supplies = fields(state, 'watches wines tonics largeTonics starOrbBoxes candies mysteryMeats')
out.player = player
-- The runner polls through long turn animations to maintain the lease.
-- Preserve the HUD and progress but do not expand the inventory or grid
-- until the frame can actually be used for a decision.
if session.busy or session.pendingArrival or session.pendingDecode then return stop('network_busy') end
if ui.moving or ui.playback or ui.animation or ui.opening_chest or ui.heal_receipt then
    return stop('animating')
end
if args.include_preview then
    if rules and type(rules.tonicHealing)=='function' then
        for key,id in pairs({tonic_heal='tonic',large_tonic_heal='largeTonic'}) do
            local ok,value=pcall(rules.tonicHealing,state,id)
            if ok then player[key]=scalar(value) end
        end
    end
    local run_items=obj(loaded['BSTower/RunItems'])
    if run_items and type(run_items.mabelHealTerms)=='function' then
        local ok,price,left=pcall(run_items.mabelHealTerms,world)
        if ok then player.mabel_heal_cost,player.mabel_heals_left=scalar(price),scalar(left) end
    end
    player.levelUps=scalar(state.levelUps) or 0
    if depth_config.levelCost and player.levelUps<(depth_config.levelLimit or 0) then
        player.level_cost=(player.levelUps+1)*depth_config.levelCost
    end
    if (player.supplies.mysteryMeats or 0)>0 then
        for _,row in ipairs((session.data.config.loot or {}).supplies or {}) do
            if row.id=='mysteryMeat' then player.meat_bonus=fields(row,'hpGain atkGain defGain') break end
        end
    end
    local potion=obj((session.data.config.vitality or {}).potion)
    if potion and type(potion.base)=='number' and type(potion.perDepth)=='number' then
        player.potion_heal=potion.base+depth*potion.perDepth
    end
end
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
            row.item=fields(r,'id power healPercent heal effect element rate auraValue auraTurns spellPower regenTurns regenRate doubleTurns doubleUses repeatLightning spearTurns vulnerableTurns vulnerable immuneTurns groundRate groundTurns reductionTurns')
            row.item.sequence={}
            for i,element in ipairs(r.sequence or r.orbs or {}) do
                if i>16 then break end
                row.item.sequence[i]=scalar(element)
            end
        end
    end
end
-- Map.gemGain uses a local roll seeded by floor and position. Unlike
-- applyGem it neither consumes the tile nor modifies player attributes.
local map_rules=obj(loaded['BSTower/Map'])
local tier=obj((session.data.config.difficulties or {})[out.difficulty_index])
local function watch_location(board,floor,tile,index,p)
    if not floor.nordenDone or floor.watchTaken or not tile then return end
    local shown=obj(tile.visit) or tile
    if (shown.kind=='nordenWatch' and player.rabbitKey and not floor.rabbitChestOpened)
       or (shown.kind=='rabbitDrop' and shown.id=='rabbitWatch' and floor.rabbitChestOpened) then
        board.watch={floor=index,p=p}
    end
end
local function gem_gain(color,p)
    if map_rules and type(map_rules.gemGain)=='function' then
        local ok,gain=pcall(map_rules.gemGain,session.data.config,state,color,p)
        if ok and type(gain)=='number' then return scalar(gain) end
    end
end
local function defense_terms(tile,shown,p,exit)
    if not args.include_preview or battle or ui.moving then return end
    if tile.kind=='gem' then tile.gem_gain=gem_gain(tile.color,p) end
    if tile.kind~='enemy' then return end
    -- The regular victory path reveals drop or under, except at the exit.
    -- A story override may still replace it. Re-read before claiming loot.
    local drop=obj(shown.drop) or obj(shown.under)
    if p~=exit and drop and drop.kind=='gem' then
        tile.drop_kind,tile.drop_color='gem',scalar(drop.color)
        tile.drop_gain=gem_gain(drop.color,p)
    end
    if type(tile.atk)=='number' and tier then
        -- CombatMagic.counterBase only applies a minimum to regular mobs.
        -- This is the physical base before skill, armor and recovery effects.
        local spec=obj((session.data.config.monsters or {})[tile.type])
        if tile.guardian or tile.ashTrial or shown.ashSpirit or (spec and present(spec.bossMoves)) then
            tile.counter_floor=0
        elseif type(tier.mobMinHit)=='number' then
            tile.counter_floor=math.min(tile.atk,math.max(tier.mobMinBase or 0,math.ceil(tile.atk*tier.mobMinHit/100)))
        end
    end
end

)lua";

inline constexpr auto bstower_estimates = R"lua(
local floor = obj(state.floors) and obj(state.floors[depth+1])
if not floor or not obj(floor.grid) then return stop('floor_loading') end
local tile_fields = 'kind id type color key element value amount hp maxHp atk def first gold level used opened revealed decoration inspectOnly orbLessonGuard mentorSeat kicked read searched firstOrbTeacher writingRead traceRead holeRead nordenHole rabbitKey portalChallenge fifthVisit cellarProp drained ambushCleared'
tile_fields = tile_fields .. ' usesSpent dropped fragment prisonGate ashTrial gateKey bloodKey returnKey keyExchange spareKeyOrigin guardian noKeyDrop prisonLord owlRenewed deferMasterKey orbWard twentySecondGuest prisonLoot vaultLoot rematch lootClaimed soulClaimed'
local function enemy_modifiers(row,enemy)
    if not args.include_preview or not enemy then return end
    local combat=obj(session.combat)
    if combat and type(combat.resistance)=='function' then
        local ok,value=pcall(combat.resistance,enemy,'critical')
        if ok and type(value)=='number' then row.crit_resistance=value end
        -- The HUD cannot change weapons after entering a guardian fight.
        -- Include its low-HP resistance so the opening rate isn't used for
        -- the whole encounter. No change to the live enemy or its HP.
        if row.guardian and not session.battle then
            local config=obj((obj(session.data) or {}).config) or {}
            local spec=obj((obj(config.monsters) or {})[row.type]) or {}
            local resistance=obj(spec.resistance) or {}
            local later=(obj(resistance.phase) or {}).critical
            if type(later)=='number' and type(resistance.below)=='number' then
                row.crit_resistance_below=resistance.below
                row.crit_resistance_late=later
            end
        end
    end
    if combat and (row.type=='owl' or row.prisonLord) and type(combat.openingHit)=='function' then
        local ok,v=pcall(combat.openingHit,state,enemy)
        if ok then row.opening_hit=scalar(v) end
    end
end
local function forecast(result)
    local row = fields(result, 'error total loss remainingHp lethal first counter healing actionRate playerBroken stance moveName attackArt battleEnds exposed charged counterBlocked openingBlocked rescue phaseBefore interrupt breakChance breakResisted extra selfHeal selfLoss orbWardAfter requiresOrbs')
    if obj(result) then
        for _,k in ipairs({'songLeft','songExpires','responds','bannerTurns'}) do
            local v=scalar(result[k])
            if v and v~=0 then row[k]=v end
        end
    end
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

-- Collect available attacking recipes once per board. recipeOrbs checks
-- the actual book, color limits and inventory without touching chosen.
local function board_casts()
    local bag, casts = obj(session.orbs), {}
    local stock = #(state.orbs or {})
    if stock < 7 or not bag or type(bag.recipeOrbs)~='function' or out.scene~='map'
        or ui.menu or ui.encounter or session.choices or session.movement then return casts end
    local learned = {}
    for _,id in ipairs(state.learned or {}) do learned[id]=true end
    for _,id in ipairs({'margielaDrain','iceLance','soulArrow','firePillar','bloodBloom',
                        'queenMask','calamityMoon','blackSlash','cinderRift','darkStar','heavySoulArrow'}) do
        local slots = learned[id] and query(bag,'recipeOrbs',state,id)
        if obj(slots) and #slots>=2 and #slots<=4 and stock-#slots>=5 then
            casts[#casts+1]=slots
        end
    end
    table.sort(casts, function(a,b)
        if #a~=#b then return #a<#b end
        return table.concat(a,',')<table.concat(b,',')
    end)
    return casts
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
    local count, casts, budget = 0, board_casts(), 32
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
                local slash = tile.preview.modes.slash
                if budget>0 and not slash.unavailable and not slash.battleEnds and not tile.guardian
                    and not tile.prisonLord and not tile.orbLessonGuard and not tile.rematch then
                    -- Equal-length kills can leave very different healing
                    -- recipes. Let the planner price a few alternatives.
                    local wins={}
                    for _,slots in ipairs(casts) do
                        if budget<=0 or #wins>=3 then break end
                        budget=budget-1
                        local ok,v=pcall(combat.displayPreview,state,enemy,'enchanted',slots)
                        if ok and obj(v) and not v.error and v.battleEnds and v.lethal==false
                            and type(v.remainingHp)=='number' and v.remainingHp>0
                            and type(v.total)=='number' and v.total>=(tile.hp or 0) then
                            wins[#wins+1]={slots=slots,remainingHp=v.remainingHp,total=v.total}
                        end
                    end
                    if #wins>0 then tile.preview.finishers=wins end
                end
                if tile.preview.count > 0 then count = count + 1 end
            end
        end
    end
    out.preview.estimated_enemies = count
end
)lua";

inline constexpr auto bstower_snapshot = R"lua(
-- The same vendor kind shares stock across floors. Ask the game's shelf for
-- current prices, locks and remaining counts. Do not open a menu or generate
-- random lessons. Only report sellers on already lit, visited floors.
local function camp_supplies(board)
    local seen={}
    board.camps,board.shops={},{}
    for i,f in ipairs(state.floors) do
        if i>64 or i-1>(state.deepest or depth) then break end
        if obj(f) and f.campLit and obj(f.grid) then
            board.camps[#board.camps+1]=i-1
            for p=1,64 do
                local tile=obj(f.grid[p])
                watch_location(board,f,tile,i-1,p-1)
                local kind=tile and tile.kind
                if kind=='merchant' or kind=='livia' or kind=='polarBear' or kind=='whiteCrow'
                    or (kind=='mabelRest' and not tile.twentySecondGuest and not f.cellar) then
                    board.shops[#board.shops+1]={floor=i-1,p=p-1,kind=kind}
                    seen[kind]=true
                end
            end
        end
    end
    if not board.campLit then return end
    local destinations=obj(query(world,'campDestinations'))
    if destinations then
        board.camp_destinations={}
        for _,f in ipairs(destinations) do
            if type(f)=='number' and f>=0 and f<64 then
                board.camp_destinations[#board.camp_destinations+1]=f
            end
        end
    end
    local shelf=obj(loaded['UIBSTower/Shelf'])
    if not shelf or type(shelf.rows)~='function' then return end
    local stocks={}
    for kind in pairs(seen) do
        if kind=='whiteCrow' then
            local ok,rows=pcall(shelf.rows,session.data,state,kind,'gear')
            if ok and obj(rows) then
                for _,row in ipairs(rows) do
                    if row.id=='neroShield' then
                        stocks[kind]={neroShield=fields(row,'price depth locked owned')}
                        break
                    end
                end
            end
        else
            local ok,rows=pcall(shelf.rows,session.data,state,kind,'supply')
            if ok and obj(rows) then
                local offers={}
                for i,row in ipairs(rows) do
                    if i>48 then break end
                    if obj(row) and type(scalar(row.id))=='string' then
                        local offer=fields(row,'price remaining')
                        if row.locked then offer.locked=true end
                        offers[row.id]=offer
                    end
                end
                if next(offers) then stocks[kind]=offers end
            end
        end
    end
    if next(stocks) then board.vendor_stock=stocks end
end
if args.include_map then
    local board = fields(floor, 'index start exit gateOpen campLit terminalRoom bossRoom vaultRoom cellar eyeSeat dreamSeat marySeat mabelSeat emmaFound courtTalked routeLocksVersion')
    board.routeLocksVersion=board.routeLocksVersion or scalar(state.routeLocksVersion)
    board.gate_ready = scalar(query(world,'gateReady'))
    board.boss_guards_gate = scalar(query(world,'bossGuardsGate'))
    board.lever_guarded = scalar(query(world,'leverGuarded'))
    board.camp_position = scalar(query(world,'campPosition'))
    board.highest_camp = 0
    for i,f in ipairs(state.floors) do
        if obj(f) and f.campLit == true then board.highest_camp = i-1 end
    end
    if args.include_preview and not battle and not ui.moving and not ui.busy then camp_supplies(board) end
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
            defense_terms(tile,shown,p,board.exit)
            if tile.kind=='enemy' then enemy_modifiers(tile,shown) end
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
                local percent=shown.springTier==2 and cfg.springLargeHealPercent or cfg.springHealPercent
                if percent and player.max_hp then tile.spring_heal=math.max(1,math.floor(player.max_hp*percent/100)) end
            end
            if base.kind ~= shown.kind then tile.base_kind = scalar(base.kind) end
        end
        board.tiles[p+1] = tile
    end
end

if out.map and out.map.unknown > 0 then return stop('incomplete_map') end
if not battle and obj(state.activeBattle) and out.scene == 'battle' then return stop('battle_loading') end
if battle then
    if battle.floor ~= nil and battle.floor ~= depth then return stop('battle_loading') end
    local foe = obj(query(session, 'battleTarget'))
    local info = fields(battle, 'p mode target turn round')
    local effects=' doubleTurns doubleUses spearTurns vulnerableTurns immuneTurns groundTurns groundDamage reductionTurns'
    info.enemy = fields(foe, tile_fields .. ' enemyHp stance bossNext cooldown breakWait breakGuideFollowUp exposed weakness wineTurn wineUses watchUses firebreakTurns thornCageTurns soulShieldTurns iceRainTurns rimeTurns flashCoronaTurns iceLanceTurns mirrorsLeft regenTurns regenRate' .. effects)
    local host = type(battle.p)=='number' and obj(floor.grid[battle.p+1])
    if host and host.type=='ashMabel' and host~=foe then
        -- Shared effects stay with Mabel as the player targets different
        -- spirits. Vulnerability and ground damage belong to the target.
        for _,k in ipairs({'wineTurn','wineUses','watchUses','regenTurns','regenRate',
                'doubleTurns','doubleUses','spearTurns','firebreakTurns','immuneTurns','soulShieldTurns',
                'iceRainTurns','flashCoronaTurns'}) do
            info.enemy[k]=scalar(host[k])
        end
    end
    local combat=obj(session.combat)
    if args.include_preview and combat and type(combat.remainingUses)=='function' and (host or foe) then
        for k,id in pairs({wineLeft='wine',watchLeft='rabbitWatch'}) do
            local ok,n=pcall(combat.remainingUses,host or foe,id)
            if ok and type(n)=='number' then info.enemy[k]=scalar(n) end
        end
    end
    enemy_modifiers(info.enemy,foe)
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
            if first=='enchanted' then
                local ok,v=pcall(session.combat.displayPreview,state,foe,'slash',nil)
                if ok and obj(v) then info.slash_preview=forecast(v) end
            end
            for _,id in ipairs({'tonic','largeTonic','starOrbBox'}) do
                local field=id=='starOrbBox' and 'starOrbBoxes' or id..'s'
                if (state[field] or 0)>0 then out.preview.modes[id]=forecast(query(session,'preview',id)) end
            end
            local tested,spell_limit={},64
            local function add_spell(slots,recipe)
                -- Subsequent taps can only extend the already chosen prefix.
                -- Keep single-element forecasts for resistance comparisons.
                if #slots>1 and #orbs.chosen>0 then
                    if #slots<=#orbs.chosen then return end
                    for i,v in ipairs(orbs.chosen) do if slots[i]~=v then return end end
                end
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
