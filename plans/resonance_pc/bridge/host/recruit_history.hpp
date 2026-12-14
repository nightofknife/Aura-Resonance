#pragma once
#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json read_recruit_history(const nlohmann::json &args);

// Use the same read-only query and paging as UIGachaDetails. A callback only
// stores its own response, never changes the UI or starts another request.
inline constexpr auto recruit_history_script = R"lua(
local request, state = ...
local args = Json.decode(request)
local out = {schema='resonance_pc.recruit_history.v1',status='waiting'}
local function done(reason)
    out.reason=reason
    out.status='ready'
    return Json.encode(out)
end
local server=PlayerData and PlayerData.ServerData
local user=server and server.user_info
local panel=UIManager and UIManager:GetCurrentPanelURL()
if not user or PlayerData.visitMode or panel~='UI/MainUI/MainUI' then
    return done('main_page_required')
end
-- UIMainUI binds its displayed UID to user_info.uid. Check both the session
-- object and the value, since a reconnect can reuse the user table.
local uid=tostring(user.uid or '')
if not uid:match('^%d+$') or uid:match('^0+$') then return done('account_unavailable') end
if state.user~=user or state.uid~=uid then
    state.user=user; state.uid=uid; state.pending=nil; state.sync=nil
end
out.account_id=uid
if args.sync then
    if not args.pool and state.sync~=args.sync then
        state.sync=args.sync
        state.pending=nil
    end
    if state.sync~=args.sync then return done('session_changed') end
end
local pool
local pools={}
for _,v in pairs(PlayerData:GetCardGacha() or {}) do
    if v.id then
        local cfg=PlayerData:GetFactoryData(v.id,'ExtractFactory')
        if cfg and cfg.protectTag then
            local id=tostring(v.id)
            pools[#pools+1]={id=id,name=cfg.name,tag=tostring(cfg.protectTag)}
            if args.pool==id then pool=cfg end
        end
    end
end
if not args.pool then
    out.pools=pools
    local photo=user.avatar and PlayerData:GetFactoryData(user.avatar,'ProfilePhotoFactory')
    out.avatar={id=tostring(user.avatar or ''),name=photo and photo.name,path=photo and photo.imagePath}
    return done()
end
if not pool or type(args.page)~='number' or args.page%1~=0 or args.page<1 or args.page>10000 then
    return done('invalid_page_or_pool')
end
local key=tostring(pool.protectTag)..':'..args.page
local pending=state.pending
if pending and os.time()-pending.started>=12 then
    state.pending=nil
    if pending.key==key then return done('timeout') end
    pending=nil
end
if not pending then
    pending={key=key,started=os.time()}
    state.pending=pending
    local ok=pcall(function()
        Net:SendProto('recruit.records',function(reply)
            pending.reply=reply or false
        end,pool.protectTag,25,args.page)
    end)
    if not ok then state.pending=nil; return done('request_failed') end
end
if pending.key~=key then return done('busy') end
if pending.reply==nil then return Json.encode(out) end
state.pending=nil
local reply=pending.reply
if type(reply)~='table' or not tonumber(reply.record_cnt) then return done('invalid_response') end
out.total=tonumber(reply.record_cnt)
out.page=args.page
out.tag=tostring(pool.protectTag)
out.rows={}
for _,item in ipairs(reply.card_records or {}) do
    local role=PlayerData:GetFactoryData(item.role_id)
    local card=item.card_id and PlayerData:GetFactoryData(item.card_id)
    out.rows[#out.rows+1]={role_id=item.role_id,name=role and role.name,quality=role and role.qualityInt,
        card_id=item.card_id,pool=card and card.name,time=item.obtain_time}
end
return done()
)lua";
}
