#pragma once

namespace bridge {

// Only execute_bstower(..., true) supplies commit. The registry holds one
// expiring window of background processing and the last UI observation.
inline constexpr auto bstower_input = R"lua(
local function reply(status, reason)
    return Json.encode({schema=out.schema, request_id=args.request_id, status=status, reason=reason})
end
-- Sound:play normally allocates a voice even when suspended. The game skips
-- paused voices in Sound:update and starts *all* deferred clips on refocus.
-- The tower normally stops ticking while unfocused, but our lease keeps it
-- moving. Drop only new suspended cues, before they allocate a clip/source.
-- Leave the user's mute setting, existing voices and music alone.
local function background_sound(lease, sound)
    local old = lease.effects
    if old then
        local bus = old.bus[1]
        if bus and rawequal(bus, sound) then return end
        if bus and rawget(bus, 'play') == old.filter then
            rawset(bus, 'play', old.previous)
        end
        lease.effects = nil
    end
    if not obj(sound) or type(sound.play) ~= 'function' then return end
    local play = sound.play
    local bus = setmetatable({sound}, {__mode='v'})
    local function filter(self, ...)
        -- A later callback can keep a reference to this wrapper. Let it
        -- delegate normally after a release or a sound-instance change.
        if tracking.lease==lease and lease.effects and lease.effects.bus==bus and
           rawequal(self, bus[1]) and self.suspended then
            lease.skipped = (lease.skipped or 0) + 1
            return -- same result as a muted cue
        end
        return play(self, ...)
    end
    lease.effects = {bus=bus, filter=filter, previous=rawget(sound, 'play')}
    rawset(sound, 'play', filter)
end
local function release(lease)
    if not lease then return end
    background_sound(lease, nil)
    local owner = lease.owner[1]
    if owner and rawget(owner,'syncForeground') == lease.update then
        rawset(owner,'syncForeground',lease.previous)
    end
    if tracking.lease == lease then tracking.lease=nil end
end
local function expired(lease)
    return not lease.until_ms or lease.until_ms<=args.issued_ms
end
-- The tower pauses its own animation and path integrators in the background.
-- Keep the per-frame update alive only on this instance, without focusing
-- Windows or changing the global application, sound, input or time settings.
local function renewal(owner)
    local lease=tracking.lease
    if lease and (lease.owner[1]~=owner or expired(lease)) then
        release(lease)
        lease=nil
    end
    if lease and lease.task~=args.run_id then return false end
    if not lease then
        local original=owner.syncForeground
        if type(original)~='function' then return false end
        local clock=CS.UnityEngine.Time
        lease={owner=setmetatable({owner},{__mode='v'}),task=args.run_id,
               previous=rawget(owner,'syncForeground')}
        lease.update=function(self,enabled)
            if tracking.lease~=lease then return original(self,enabled) end
            -- Use the same per-frame clock as Session:update. An inactive
            -- client may not advance the static C# time accessor in Lua.
            if enabled==nil then lease.remaining=lease.remaining-clock.unscaledDeltaTime end
            if enabled==false or self.leaving or not self.alive or self.panelDisabled or
               (obj(self.params) or {}).activityId~=86000462 or
               lease.remaining<=0 or UIManager:GetCurrentPanelURL(true)~='BSTower/UI/BSTower' then
                release(lease)
                return original(self,enabled)
            end
            -- Foreground play uses the normal session update. When the user
            -- switches away, let the game save and suspend physical input
            -- once, then continue processing tower turns in the background.
            if enabled~=nil or self:isForeground() or self.exitReady then
                if lease.effects then background_sound(lease, nil) end
                return original(self,enabled)
            end
            if self.hadTowerFocus then
                local walking=self.route or self.destination
                original(self,enabled)
                -- suspendInput clears even a route accepted just before
                -- losing focus. Identify that walk across rapid switches.
                if walking and not self.route and not self.destination then
                    tracking.interrupted_walk=tracking.last_request
                end
            end
            background_sound(lease, self.sound)
            return true
        end
        tracking.lease=lease
        rawset(owner,'syncForeground',lease.update)
    end
    lease.until_ms,lease.remaining=args.issued_ms+3000,3
    -- An already backgrounded session can receive an input before its next tick.
    if obj(owner.sound) and owner.sound.suspended then background_sound(lease, owner.sound) end
    return true
end
if args.commit and args.button=='@release' then
    if tracking.lease and tracking.lease.task==args.run_id then release(tracking.lease) end
    return reply('submitted')
end
if url == 'UI/Activity/bsmota/bsmotaActivity' then
    out.scene='home'
    local entry=obj(loaded['UIbsmotaActivity/UIbsmotaActivityLuaBehaviour'])
    local callbacks=entry and (obj(entry[3]) or entry)
    local enter=callbacks and callbacks.bsmotaActivity_Group_Actions_Group_Gameplay_Btn__Click
    out.can_enter=type(enter)=='function'
    if args.commit then
        if not out.can_enter or args.button~='@enter' or tracking.entered==args.run_id then
            return reply('changed','entrance_unavailable')
        end
        tracking.entered=args.run_id
        enter()
        return reply('submitted')
    end
    return stop('tower_not_open')
end
if url ~= 'BSTower/UI/BSTower' then
    if args.commit then return reply('changed','tower_not_open') end
    return stop('tower_not_open')
end

local function tower_input(session,state,s,choices)
    local ui=s.ui
    local id=args.button
    ui.background_update=tracking.lease~=nil and tracking.lease.owner[1]==session
    local sound=obj(session.sound)
    if sound then
        ui.sound_suspended=sound.suspended==true
        if obj(sound.voices) then ui.sound_voices=#sound.voices end
        if obj(sound.idle) then ui.sound_idle=#sound.idle end
    end
    if ui.background_update then ui.background_cues_skipped=tracking.lease.skipped or 0 end
    if tracking.task==args.run_id and tracking.interrupted_walk==tracking.last_request then
        ui.interrupted_walk=tracking.interrupted_walk
    end
    if args.commit and s.activity_id~=86000462 then return reply('changed','wrong_activity') end
    local parts={}
    local function append(...)
        for i=1,select('#',...) do
            local v=select(i,...)
            parts[#parts+1]=type(v)=='table' and 'table' or tostring(v)
        end
    end
    append(s.activity_id,s.can_start,s.start_clarity_cost,s.clarity,s.difficulty_limit,s.run_id,s.revision,s.record_status,
           session.panelRevision,ui.status,ui.menu,ui.encounter,
           ui.door,ui.choicePage,ui.storyPage,ui.storyOffset,ui.dialogId,ui.inspected,ui.difficultyIndex,
           ui.opening,ui.completion,ui.receipted,ui.confirming,ui.pending_turn,ui.moving,ui.playback,
           ui.animation,ui.busy,ui.clue_reading,ui.bear_pickup,ui.opening_chest,ui.collecting,
           ui.heal_receipt,ui.retry_collection,session.requestNumber,ui.interrupted_walk)
    if state then
        append(state.floor,state.pos,state.hp,state.kills,state.steps,state.gold,state.ending,state.dead)
        if ui.dialogId=='mabelMystery' then
            append(state.mabelGiftOffered,state.outsiderSouls,ui.outsider_soul_claimed,ui.outsider_soul_receipt)
        end
        append(state.tonics,state.largeTonics,state.watches,state.wines,state.starOrbBoxes,state.candies)
        for _,v in ipairs(state.orbs or {}) do append(v) end
        for _,slot in ipairs({'armor','head','ring','weapon'}) do
            local v=state.equipped and state.equipped[slot]
            append(v,v and state.forged and state.forged[v])
        end
        if session.battle then
            local foe=session:battleTarget()
            append(session.battle.p,session.battle.turn,foe and foe.hp,foe and foe.type)
            for _,slot in ipairs(session.orbs.chosen or {}) do append(slot) end
        end
    end
    local visible=false
    append(ui.inventory_tab,ui.inventory_offset,ui.inventory_max,ui.service_tab,ui.service_offset,ui.service_max)
    for _,row in ipairs(ui.inventory or {}) do append(row.id,row.use,row.reason,row.worn) end
    if obj(ui.purchase) then
        local p=ui.purchase
        append(p.index,p.quantity,p.cost,p.paid,p.price,p.before)
    end
    local service_scroll,bag_scroll=false,false
    for _,v in ipairs(ui.controls or {}) do
        append(v)
        if v==id then visible=true end
        if v=='service.scroll' then service_scroll=true end
        if v=='inv.scroll' then bag_scroll=true end
    end
    for _,v in ipairs(ui.choices or {}) do
        local a=v.action
        append(v.label,v.disabled,type(a)=='table' and a.kind or a,type(a)=='table' and a.p)
        append(v.price,v.cost,obj(a) and a.id,obj(v.product) and v.product.price)
    end
    local key=table.concat(parts,'|')
    if tracking.key~=key or tracking.task~=args.run_id then
        tracking.generation=(tracking.generation or 0)+1
        tracking.key,tracking.task=key,args.run_id
    end
    s.token=tracking.generation
    if not args.commit then return end
    if tracking.last_request==args.request_id then return reply('submitted') end
    if args.token~=s.token then return reply('changed','stale_state') end
    if not tracking.lease or tracking.lease.task~=args.run_id or tracking.lease.owner[1]~=session or
       expired(tracking.lease) then return reply('waiting','renew_required') end
    if session.busy or session.collecting or session.pendingDecode or session.pendingArrival
       or ui.playback or ui.moving or ui.animation or ui.opening_chest or ui.heal_receipt
       or session.leaving or session.exitReady then return reply('waiting') end
    local p=tonumber(id:match('^cell(%d+)$'))
    local orb=tonumber(id:match('^orb(%d+)$'))
    local index=tonumber(id:match('^choice(%d+)$'))
    if id=='@serviceDown' or id=='@serviceUp' or id=='@bagDown' or id=='@bagUp' then
        local list
        if service_scroll and ui.service_tab and not ui.purchase and id:match('^@service') then
            list=loaded['UIBSTower/Shelf']
        elseif bag_scroll and ui.menu=='inventory' and id:match('^@bag') then
            list=loaded['UIBSTower/Inventory']
        end
        if not list or type(list.scroll)~='function' then return reply('changed','not_scrollable') end
        tracking.last_request=args.request_id
        -- Leave overlapping rows between observations. A long weapon list
        -- can span several thousand pixels, unlike the denser shop rows.
        local step=id:match('^@bag') and 320 or 224
        list.scroll(session,id:match('Down$') and step or -step)
        return reply('submitted')
    elseif p then
        if not state or p>=64 or session.menu or session.opening or session.choices or session.encounter
           or session.confirm or session.status or session.door or state.dead or present(state.ending)
           or session.battle or session.storyBeat or session.dialogId or ui.clue_reading or ui.animation then
            return reply('changed','not_map')
        end
        local tile=session.world:shownTile(p)
        if not tile or (tile.kind=='wall' and not tile.inspectOnly and not tile.visit and not tile.cellarProp
            and not tile.nordenHole and tile.decoration~='mabelTrace' and tile.decoration~='greenBear'
            and tile.decoration~='memoryBear' and tile.decoration~='courtBrazier' and tile.decoration~='courtMourner')
            then return reply('changed','not_target') end
    elseif not visible then
        return reply('changed','hidden_control')
    elseif index and index>0 and (not choices or not choices[index] or choices[index].disabled) then
        return reply('changed','disabled_choice')
    elseif id=='start' then
        local fresh=not state and s.record_status=='empty' and ui.status=='newGame'
        local again=state and s.record_status=='ready' and state.ending=='lastSquare' and ui.receipted
            and ui.menu=='restart' and query(session,'canRestart')
        if not (fresh or again) or not s.can_start or session.startId or tracking.start_task==args.run_id
           or not s.start_clarity_cost or s.start_clarity_cost<0 or not s.clarity
           or s.clarity-s.start_clarity_cost<args.clarity_reserve
           or not s.difficulty_limit or args.start_difficulty>s.difficulty_limit
           or (session.difficultyIndex or 1)~=args.start_difficulty then
            return reply('changed','start_unavailable')
        end
        tracking.start_task=args.run_id
    elseif id:match('^difficulty') then
        local target=tonumber(id:match('^difficulty([1-4])$'))
        if not target or not s.difficulty_limit or target>s.difficulty_limit or session.startId
           or ui.menu~='restart' or not state or state.ending~='lastSquare' or not ui.receipted then
            return reply('changed','unsupported_control')
        end
    elseif id=='restart' then
        if not state or state.ending~='lastSquare' or not ui.ending_menu or not ui.receipted then
            return reply('changed','not_completed')
        end
    elseif id=='observerReturn' then
        if not ui.completion or not ui.receipted then return reply('changed','unconfirmed_finish') end
    elseif id=='retry' then
        -- The same label is also used for failed starts. Only a retry of
        -- the existing completion receipt is safe to trigger automatically.
        if not state or state.ending~='lastSquare' or not ui.retry_collection or ui.receipted then
            return reply('changed','unsupported_control')
        end
    elseif orb then
        if not session.battle or session.menu or session.choices or session.confirm or session.pendingTurn
           or session.orbs.gesture or not state.orbs[orb+1] then
            return reply('changed','invalid_orb')
        end
    elseif id=='confirmTurn' then
        local modes={slash=true,enchanted=true,evade=true,defend=true,['break']=true}
        if not session.battle or not modes[session.confirm] then return reply('changed','not_combat') end
    elseif id=='exit' or id=='replayFinal' or id=='retreat'
       or id:match('^inv%.drop%.') then
        return reply('changed','unsupported_control')
    end
    tracking.last_request=args.request_id
    if orb then
        session.orbs:tap(state,orb)
        session:render()
    else
        session:activate(id)
    end
    return reply('submitted')
end
)lua";

} // namespace bridge
