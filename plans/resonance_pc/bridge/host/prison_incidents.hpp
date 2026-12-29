#pragma once

namespace bridge {
// The incident view is modal, but the actual panel URL stays on the workshop.
// Snapshot and submit must agree on the topmost actionable view.
inline constexpr auto prison_panel = R"lua(
local function prisonPanel()
    local page=UIManager and UIManager:GetCurrentPanelURL()
    if page=='UI/Prison/Main/PrisonMain' then
        local view=package.loaded['UIPrisonerEvent/UIPrisonerEventView']
        local root=view and view.self
        if root and not root:IsNull() and root.gameObject.activeInHierarchy then
            return 'UI/Prison/Main/PrisonerEvent/PrisonerEvent'
        end
    end
    return page
end
)lua";

inline constexpr auto prison_incidents_snapshot = R"lua(
if section=='people' then
    out.medical_used=count(prison.medical_room or {})
    out.medical_waiting=count(prison.medical_room_temporary or {})
    for _,person in ipairs(out.people) do
        person.in_clinic=safe(pd.IsPrisonerInMedicalRoom,person.uid) and true or false
        person.needs_clinic=not person.in_clinic and safe(pd.IsIllHappen,person.uid) and true or false
    end
    out.sick_residents={}
    local ok=true
    for room,_ in pairs(prison.cell_front or {}) do
        local list=safe(pd.GetIllPrisonerInCell,tostring(room))
        if type(list)~='table' then ok=false;break end
        for _,r in pairs(list) do
            if r.u_pid then out.sick_residents[#out.sick_residents+1]=tostring(r.u_pid) end
        end
    end
    if not ok then out.sick_residents=nil else table.sort(out.sick_residents) end
end
if section=='production' then
    for _,shop in ipairs(out.workshops) do
        for _,slot in ipairs(shop.slots) do
            if slot.event then
                local pos=(slot.column-1)*3+slot.row
                local info=safe(pd.GetAccidentCfg,shop.index,pos)
                local product=safe(pd.GetCellProduct,shop.index,pos)
                slot.event_id=info and tonumber(info.fetterNum)
                if product and product.event_halo and not product.event_trammels then slot.single_event=true end
                slot.partner=product and product.event_trammels and tonumber(product.event_trammels.other)
            end
        end
    end
end
if section=='panel' and out.panel=='UI/Prison/Main/PrisonerEvent/PrisonerEvent' then
    local m=package.loaded['UIPrisonerEvent/UIPrisonerEventDataModel']
    out.event_id=m and m.eventCfg and tonumber(m.eventCfg.fetterNum)
    out.event_position=m and tonumber(m.cellIndex)
    out.event_workshop=m and tonumber(m.roomIndex)
end
)lua";

inline constexpr auto prison_incidents_actions = R"lua(
elseif cmd=='medical' then
    local r=p.rooms['87500015']
    local v=PlayerData:GetFactoryData(87500015,'PrisonRoomTypeFactory')
    local cfg=r and v.roomList[r.lv] and PlayerData:GetFactoryData(v.roomList[r.lv].config,'PrisonRoomFactory')
    local count=table.count(p.medical_room or {})
    if not cfg or not a.uids or #a.uids<=0 or count+#a.uids>cfg.bedNum or next(p.medical_room_temporary or {})
        then return block('clinic_full') end
    local requested={}
    for _,uid in ipairs(a.uids) do
        if not p.prison_backpack[uid] or requested[uid] or pd.IsPrisonerInMedicalRoom(uid)
            or not pd.IsIllHappen(uid) or pd.IsPrisonerInDetentionRoom(uid) or pd.IsPrisonerInMaterialRoom(uid)
            or pd.IsPrisonerInMaterialRoomPreList(uid) then return block('patient_changed') end
        requested[uid]=true
    end
    local seen={}
    for room,list in pairs(p.workshops_front or {}) do
        for k,person in pairs(list) do
            local uid=tostring(person)
            if requested[uid] and pd.GetCellProduct(tonumber(room),tonumber(k)) then return block('patient_working') end
            if a.source=='workshop' and pd.IsIllHappen(uid) then seen[uid]=true end
        end
    end
    if a.source=='dorm' then
        for room,_ in pairs(pd.GetCellRoomList()) do
            for _,patient in pairs(pd.GetIllPrisonerInCell(tostring(room))) do seen[tostring(patient.u_pid)]=true end
        end
    end
    if table.count(seen)~=#a.uids then return block('clinic_list_changed') end
    for uid,_ in pairs(requested) do if not seen[uid] then return block('clinic_list_changed') end end
    if a.source=='dorm' and active('UIPrisonAccomodation') and tonumber(pd.cellRoomIndex)==a.room then
        loaded['UIPrisonAccomodation/UIPrisonAccomodationViewFunction'].PrisonAccomodation_Group_Btn_Btn_MedicalAll_Click()
    elseif a.source=='workshop' and panel==physical and active('UIPrisonMain') and tonumber(pd.roomIndex)==a.room then
        loaded['UIPrisonMain/UIPrisonMainViewFunction'].PrisonMain_Group_AllBtn_Btn_AllMedical_Click()
    else return block('clinic_source_changed') end
elseif cmd=='view_incident' or cmd=='resolve_event' then
    local pos=slotIndex()
    local r=tonumber(pd.roomIndex)
    if not pos or r~=a.workshop or not pd.IsAccidentHappen(r,pos) then return block('event_ended') end
    local cfg=pd.GetAccidentCfg(r,pos)
    local prod=pd.GetCellProduct(r,pos)
    local other=prod and prod.event_trammels and tonumber(prod.event_trammels.other)
    if not cfg or cfg.fetterNum~=a.event_id or cfg.eventType~='Stop' or not prod or not prod.u_pid
        or tostring(prod.u_pid)~=a.uid or pd.IsIllHappen(a.uid) then return block('event_unsafe') end
    if a.single_event==true then
        local person=pd.GetPrisoner(a.uid)
        if not prod.event_halo or prod.event_trammels or a.partner or a.partner_uid or not person
            or cfg.isPunish~=false or cfg.healthNum~=0 or not cfg.prisonerId
            or tonumber(person.personality_id)~=cfg.prisonerId then return block('event_unsafe') end
    else
        local partner=other and pd.GetCellProduct(r,other)
        if not cfg.stopProduce or cfg.firstIsPunish~=false or cfg.secondIsPunish~=false
            or cfg.firstHealthNum~=0 or cfg.secondHealthNum~=0 or not other or other==pos
            or not partner or other~=a.partner or not partner.event_trammels
            or tonumber(partner.event_trammels.other)~=pos or tostring(partner.u_pid)~=a.partner_uid
            or not pd.IsAccidentHappen(r,other) or pd.IsIllHappen(a.partner_uid)
            then return block('event_unsafe') end
    end
    if cmd=='view_incident' and panel==physical and active('UIPrisonMain') then
        open('UI/Prison/Main/PrisonerEvent/PrisonerEvent',{cellIndex=pos})
    elseif cmd=='resolve_event' and panel=='UI/Prison/Main/PrisonerEvent/PrisonerEvent' and active('UIPrisonerEvent') then
        local m=loaded['UIPrisonerEvent/UIPrisonerEventDataModel']
        if tonumber(m.cellIndex)~=pos or tonumber(m.roomIndex)~=r or m.eventCfg.fetterNum~=a.event_id
            then return block('event_changed') end
        loaded['UIPrisonerEvent/UIPrisonerEventViewFunction'].PrisonerEvent_Btn_Dispose_Click()
    else return block('event_missing') end
elseif cmd=='close_incident' and panel=='UI/Prison/Main/PrisonerEvent/PrisonerEvent' and active('UIPrisonerEvent') then
    loaded['UIPrisonerEvent/UIPrisonerEventViewFunction'].PrisonerEvent_Btn_BG_Click()
)lua";
} // namespace bridge
