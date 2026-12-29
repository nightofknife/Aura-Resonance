#pragma once

namespace bridge {
inline constexpr auto prison_areas_snapshot = R"lua(
if section=='summary' and prison.cell_front then
    local cfg=config(86800014,'PrisonFactory')
    out.dormitories={}
    local n=0
    for k,v in pairs(prison.cell_front) do
        local indices={}
        for index,position in ipairs(cfg.prisonRoomPosition) do
            if v[tostring(position.id)]~=nil then indices[#indices+1]=index end
        end
        out.dormitories[#out.dormitories+1]={index=tonumber(k),areas=indices,unlocked=count(v)}
        n=n+count(v)
    end
    table.sort(out.dormitories,function(a,b) return a.index<b.index end)
    out.free_beds=count(prison.cell_bed_list)
    out.temporary_count=count(prison.temporary_backpack or {})
    out.beds=n*cfg.roomPrisonerNum
end
if section=='panel' then
    local function shown(name)
        local v=package.loaded[name..'/'..name..'View']
        return v and v.self and not v.self:IsNull() and v.self.gameObject.activeInHierarchy
    end
    local cfg=config(86800014,'PrisonFactory')
    local edit=package.loaded['UIPrisonEdit/UIPrisonEditDataModel']
    if out.panel=='UI/Prison/Manage/PrisonEdit' and edit then
        local ok,can,index=pcall(edit.CheckNextAreaCanUnlock)
        if ok and can then out.next_work_area=index end
    end
    if out.panel=='UI/Prison/Main/PrisonAccomodation/PrisonAccomodation' then
        local m=package.loaded['UIPrisonAccomodation/UIPrisonAccomodationDataModel']
        out.dormitory=m and tonumber(m.roomIndex)
    end
    if shown('UIPrisonSpaceUnlockPrompt') then
        local m=package.loaded['UIPrisonSpaceUnlockPrompt/UIPrisonSpaceUnlockPromptDataModel']
        out.area_prompt='work_area'
        out.area_room=m and tonumber(m.RoomIndex)
        local ok,can,index=pcall(edit.CheckNextAreaCanUnlock)
        out.area_target=ok and can and index or nil
    elseif shown('UIPrisonRoomUnlockPrompt') then
        local m=package.loaded['UIPrisonRoomUnlockPrompt/UIPrisonRoomUnlockPromptDataModel']
        out.area_prompt='living_area'
        out.area_room=m and tonumber(m.roomIndex)
        out.area_target=m and tonumber(m.areaIndex)
    elseif shown('UIPrisonWorkshopContract') or shown('UIPrisonAccommodationContract') then
        out.area_prompt=shown('UIPrisonWorkshopContract') and 'new_workshop' or 'new_dormitory'
        local m=package.loaded['UIPrison/UIPrisonDataModel']
        local idx=m and tonumber(m.selectTypeId)
        if idx then out.area_room=idx-(out.area_prompt=='new_workshop' and 87500020 or 87500026) end
    end
    if out.area_prompt then
        local contract=out.area_prompt=='new_workshop' or out.area_prompt=='new_dormitory'
        out.area_prices=contract and cfg.buyWorkshopPrice or cfg.buySpacePrice
        out.area_reward=contract and cfg.buyWorkshopReward or cfg.buySpaceReward
        out.area_power=(out.area_prompt=='work_area' and cfg.workshopSpaceOccupyPower
            or out.area_prompt=='living_area' and cfg.cellSpaceOccupyPower
            or out.area_prompt=='new_workshop' and cfg.workshopSpaceOccupyPower*cfg.initialSpaceNum
            or cfg.cellSpaceOccupyPower*cfg.initialRoomNum)
    end
    for _,name in ipairs({'UIOpenWorkshopSuccess','UIOpenRoomSuccess','UIPrisonWorkshopOpenSuccess','UIPrisonDormOpenSuccess'}) do
        if shown(name) then out.area_success=name end
    end
end
)lua";

inline constexpr auto prison_areas_actions = R"lua(
elseif cmd=='leave_dorm' and active('UIPrisonAccomodation') then
    loaded['UIPrisonAccomodation/UIPrisonAccomodationViewFunction'].PrisonAccomodation_Group_CommonTopLeft_Btn_Return_Click()
elseif cmd=='dismiss_area_success' then
    if a.success_page=='UIOpenWorkshopSuccess' and active('UIOpenWorkshopSuccess') then
        loaded['UIOpenWorkshopSuccess/UIOpenWorkshopSuccessViewFunction'].OpenWorkshopSuccess_Btn_Mask_Click()
    elseif a.success_page=='UIOpenRoomSuccess' and active('UIOpenRoomSuccess') then
        loaded['UIOpenRoomSuccess/UIOpenRoomSuccessViewFunction'].OpenRoomSuccess_Btn_Mask_Click()
    elseif a.success_page=='UIPrisonWorkshopOpenSuccess' and active('UIPrisonWorkshopOpenSuccess') then
        loaded['UIPrisonWorkshopOpenSuccess/UIPrisonWorkshopOpenSuccessViewFunction'].PrisonWorkshopOpenSuccess_Btn_Mask_Click()
    elseif a.success_page=='UIPrisonDormOpenSuccess' and active('UIPrisonDormOpenSuccess') then
        loaded['UIPrisonDormOpenSuccess/UIPrisonDormOpenSuccessViewFunction'].PrisonDormOpenSuccess_Btn_Mask_Click()
    else return block('expansion_receipt_changed') end
elseif cmd=='cancel_area' then
    if active('UIPrisonSpaceUnlockPrompt') then
        loaded['UIPrisonSpaceUnlockPrompt/UIPrisonSpaceUnlockPromptViewFunction'].PrisonSpaceUnlockPrompt_Btn_Cancel_Click()
    elseif active('UIPrisonRoomUnlockPrompt') then
        loaded['UIPrisonRoomUnlockPrompt/UIPrisonRoomUnlockPromptViewFunction'].PrisonRoomUnlockPrompt_Btn_Cancel_Click()
    elseif active('UIPrisonWorkshopContract') then
        loaded['UIPrisonWorkshopContract/UIPrisonWorkshopContractViewFunction'].PrisonWorkshopContract_Btn_BG_Click()
    elseif active('UIPrisonAccommodationContract') then
        loaded['UIPrisonAccommodationContract/UIPrisonAccommodationContractViewFunction'].PrisonAccommodationContract_Btn_BG_Click()
    else return block('area_prompt_missing') end
elseif cmd=='dormitory' and panel==overview and active('UIPrison') then
    if not p.cell_front[tostring(a.room)] or a.room<1 or a.room>6 then return block('dormitory_unavailable') end
    loaded['UIPrison/UIPrisonDataModel'].OpenPrisonerRoom(a.room,87500026+a.room)
elseif cmd=='preview_work_area' and panel==edit and active('UIPrisonEdit') then
    local m=loaded['UIPrisonEdit/UIPrisonEditDataModel']
    local can,target=m.CheckNextAreaCanUnlock()
    if tonumber(m.CurRoomIndex)~=a.room or not can or target~=a.area or next(m.roomEditDirty or {})
        then return block('work_area_changed') end
    loaded['UIPrisonEdit/UIPrisonEditController']:TryUnlockNextArea()
elseif cmd=='preview_living_area' and panel=='UI/Prison/Main/PrisonAccomodation/PrisonAccomodation'
    and active('UIPrisonAccomodation') then
    local m=loaded['UIPrisonAccomodation/UIPrisonAccomodationDataModel']
    local id=pd.CellRoomAreaIndexToAreaIdMap[a.area]
    if tonumber(m.roomIndex)~=a.room or not id or m.IsAreaUnLock(id) then return block('living_area_changed') end
    local group=loaded['UIPrisonAccomodation/UIPrisonAccomodationView'].Group_Area['Group_'..tostring(a.area)]
    local button=group and group.Group_Locked.Group_Available.Btn_Lock
    if not button or not (button.self or button).gameObject.activeInHierarchy then
        return block('living_area_locked') end
    m.OpenArea(a.area)
elseif (cmd=='preview_new_workshop' or cmd=='preview_new_dormitory') and panel==overview and active('UIPrison') then
    local m=loaded['UIPrison/UIPrisonDataModel']
    local work=cmd=='preview_new_workshop'
    local rooms=work and p.workshops_front or p.cell_front
    if a.room<2 or a.room>6 or table.count(rooms)+1~=a.room or rooms[tostring(a.room)] then return block('room_changed') end
    if work then m.OpenProductRoom(a.room,87500020+a.room) else m.OpenPrisonerRoom(a.room,87500026+a.room) end
elseif cmd=='work_area' or cmd=='living_area' or cmd=='new_workshop' or cmd=='new_dormitory' or cmd=='confirm_new_room' then
    local cfg=pd.GetPrisonCA()
    local lv=cfg.lvList[pd.GetPrisonLv()]
    local contract=cmd=='new_workshop' or cmd=='new_dormitory' or cmd=='confirm_new_room'
    local work=cmd=='work_area' or cmd=='new_workshop' or (cmd=='confirm_new_room' and state.contract and state.contract.work)
    local rooms=work and p.workshops_front or p.cell_front
    local power=work and cfg.workshopSpaceOccupyPower or cfg.cellSpaceOccupyPower
    if contract then power=power*(work and cfg.initialSpaceNum or cfg.initialRoomNum) end
    local reward=contract and cfg.buyWorkshopReward or cfg.buySpaceReward
    if not lv or not a.room or a.room<1 or a.room>6 or power~=a.power or pd.GetUsePower()+power>pd.GetCurPower()
        or not price(contract and cfg.buyWorkshopPrice or cfg.buySpacePrice) or #reward~=1
        or tonumber(reward[1].id)~=11400114 or reward[1].num~=a.xp then return block('area_cost_changed') end
    if not contract then
        local room=rooms[tostring(a.room)]
        if not room or not a.area or a.area<1 or a.area>6 then return block('area_not_available') end
        if work and active('UIPrisonSpaceUnlockPrompt') then
            local m=loaded['UIPrisonEdit/UIPrisonEditDataModel']
            local can,target=m.CheckNextAreaCanUnlock()
            local pop=loaded['UIPrisonSpaceUnlockPrompt/UIPrisonSpaceUnlockPromptDataModel']
            if not can or target~=a.area or table.count(room)~=(a.area-1)*3 or tonumber(pop.RoomIndex)~=a.room
                or tonumber(m.CurRoomIndex)~=a.room or next(m.roomEditDirty or {}) then return block('work_area_changed') end
            loaded['UIPrisonSpaceUnlockPrompt/UIPrisonSpaceUnlockPromptViewFunction'].PrisonSpaceUnlockPrompt_Btn_Confirm_Click()
        elseif not work and active('UIPrisonRoomUnlockPrompt') then
            local m=loaded['UIPrisonRoomUnlockPrompt/UIPrisonRoomUnlockPromptDataModel']
            local n=0
            for _,r in pairs(rooms) do n=n+table.count(r) end
            local id=pd.CellRoomAreaIndexToAreaIdMap[a.area]
            if not id or room[tostring(id)]~=nil or n>=lv.roomNum or tonumber(m.roomIndex)~=a.room
                or tonumber(m.areaIndex)~=a.area then return block('living_area_changed') end
            loaded['UIPrisonRoomUnlockPrompt/UIPrisonRoomUnlockPromptViewFunction'].PrisonRoomUnlockPrompt_Btn_Confirm_Click()
        else return block('area_not_selected') end
    else
        local roomType=(work and 87500020 or 87500026)+a.room
        local m=loaded['UIPrison/UIPrisonDataModel']
        if tonumber(m.selectTypeId)~=roomType or a.room>(work and lv.workshopNum or lv.cellNum)
            or table.count(rooms)+1~=a.room or rooms[tostring(a.room)] then return block('room_not_selected') end
        if cmd=='confirm_new_room' then
            local mark=state.contract
            if not mark or mark.room~=a.room or mark.cost~=a.coins or not promptMatches(mark)
                then return block('contract_changed') end
            state.contract=nil
            loaded['UIPrompt/UIPromptViewFunction'].Prompt_Btn_Confirm_Click()
        else
            local text=string.format(GetText(80607264),a.coins,PlayerData:GetFactoryData(11400001).name)
            state.contract={id=a.request_id,room=a.room,cost=a.coins,text=text,work=work,created=TimeUtil:GetServerTimeStamp(),user=user}
            if work and active('UIPrisonWorkshopContract') then
                loaded['UIPrisonWorkshopContract/UIPrisonWorkshopContractViewFunction'].PrisonWorkshopContract_Btn_Confirm_Click()
            elseif not work and active('UIPrisonAccommodationContract') then
                loaded['UIPrisonAccommodationContract/UIPrisonAccommodationContractViewFunction'].PrisonAccommodationContract_Btn_Confirm_Click()
            else return block('contract_missing') end
        end
    end
)lua";
} // namespace bridge
