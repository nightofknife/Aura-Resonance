#pragma once

namespace bridge {
inline constexpr auto prison_personnel_snapshot = R"lua(
local wheel=package.loaded['UIBattle_Material/UIBattle_MaterialDataModel']
if wheel and wheel.maxNum then
    out.sweeps_used=tonumber(wheel.CurrentNum)
    out.sweeps_limit=tonumber(wheel.maxNum)
end
if section=='panel' then
    local roster=package.loaded['UIPrisonerList/UIPrisonerListDataModel']
    if roster and out.panel=='UI/Prison/PrisonerList/PrisonerList' then
        out.residents=roster.isInPrison
        out.selected_uids={}
        out.candidate_uids={}
        for j,r in ipairs(roster.coachPrisonerList or {}) do
            local id=tostring(r.uid or r.u_pid or '')
            out.candidate_uids[#out.candidate_uids+1]=id
            if (roster.checkInPrisonerList or {})[j]==true then out.selected_uids[#out.selected_uids+1]=id end
        end
    end
    local stage=package.loaded['UIStageQuest/UIStageQuestDataModel']
    if stage and out.panel=='UI/StageQuest/StageQuest' then
        out.battle_tab=stage.TitleChoose==stage.TitleType.Battle
        out.battle_group=stage.BattleLeftIndex
        out.battle_used=stage.BattleCurrentNum
        for i,v in ipairs(stage.BattleList or {}) do
            if v.nodeName=='Group_Material' then
                out.capture_group=i
                out.battle_limit=v.materialLevelTimes
                local row=v.ChooseLeftData and v.ChooseLeftData[1]
                if row then out.battle_group_id=row.id;out.battle_open=row.isActivity end
            end
        end
    end
    if wheel and out.panel=='UI/Chapter/Battle_Material/Battle_Material' then
        out.capture_levels={}
        out.stage_index=wheel.LeftIndex
        out.stage_group=wheel.LevelConfig and wheel.LevelConfig.id
        out.battle_open=safe(wheel.CheckIsActive,wheel)
        for j,row in ipairs(wheel.LevelList or {}) do
            local cfg=config(row.levelId,'LevelFactory')
            if cfg then
                out.capture_levels[#out.capture_levels+1]={level_id=row.levelId,index=j,
                    unlocked=row.unlock,passed=safe(PlayerData.GetLevelPassBySelf,PlayerData,row.levelId),
                    sweepable=cfg.isSkipWin,humanoid=cfg.isCatchPrison~=true,clarity=cfg.energyEnd}
            end
        end
    end
    if out.panel=='UI/Common/BattleSkipTips' then
        local c=package.loaded['UIBattleSkipTips/UIBattleSkipTipsController']
        local ok,v,quantity=pcall(c.CheckCanArrest,c)
        out.humanoid=ok and v
        out.arrestable=ok and quantity or 0
        out.level_id=PlayerData.BattleInfo.battleStageId
        out.choose_ready=ok
        out.bag_space=safe(c.GetPrisonerCellNum,c)
    end
    local result=package.loaded['UIArrest_Success/UIArrest_SuccessView']
    out.arrest_animation=result and result.self and not result.self:IsNull() and result.self.gameObject.activeInHierarchy or false
    if out.panel=='UI/Prison/ArrestPrisoner/ArrestTips' then
        local m=package.loaded['UIArrestTips/UIArrestTipsDataModel']
        out.max_warrants=m.maxNum
        out.warrants_selected=m.curSelectNum
        out.from_sweep=m.isSkip
        out.warrant_id=tonumber(m.arrestItem)
    end
end
)lua";

inline constexpr auto prison_personnel_actions = R"lua(
elseif cmd=='close_arrest_result' and panel=='UI/Prison/ArrestPrisoner/SkipArrestSettlement' and active('UISkipArrestSettlement') then
    loaded['UISkipArrestSettlement/UISkipArrestSettlementViewFunction'].SkipArrestSettlement_Btn__Click()
elseif cmd=='close_arrest_animation' and active('UIArrest_Success') then
    loaded['UIArrest_Success/UIArrest_SuccessViewFunction'].Arrest_Success_Group_Tips_Btn_Skip_Click()
elseif panel=='UI/Prison/PrisonerList/PrisonerList' and active('UIPrisonerList') then
    local m=loaded['UIPrisonerList/UIPrisonerListDataModel']
    if cmd=='leave_roster' then m:OnClickReturnBtn()
    elseif cmd=='admission' and m.isInPrison then m:OnClickPrisonEnterBtn()
    elseif not m.isInPrison and tonumber(server.user_home_info.station_info.sid)==83000017 and
        server.user_home_info.station_info.is_arrived==2 and server.user_home_info.station_info.status==-1 then
        if cmd=='pick_candidate' then
            local pos
            for j,q in ipairs(m.coachPrisonerList or {}) do if tostring(q.uid)==a.uid then pos=j end end
            if not pos or m.checkInPrisonerList[pos] or not p.carrying_backpack[a.uid] then return block('candidate_changed') end
            m:OnClickPickPrisoner(tostring(pos))
        elseif cmd=='admit' then
            if a.count<=0 or m:GetCheckInCount()~=a.count or #a.uids~=a.count or
                table.count(p.prison_backpack)+table.count(p.temporary_backpack or {})+a.count>m:GetMaxPrisonerNum()
                then return block('admission_changed') end
            local wanted={}
            for _,id in ipairs(a.uids) do wanted[id]=true end
            for j,chosen in pairs(m.checkInPrisonerList) do
                if chosen and not wanted[tostring(m.coachPrisonerList[tonumber(j)].uid)] then return block('candidate_changed') end
            end
            m:OnClickCheckInConrirm()
        else return block('roster_command_unknown') end
    else return block('admission_station_required') end
elseif panel=='UI/StageQuest/StageQuest' and active('UIStageQuest') then
    if cmd~='leave_stages' then return block('sweep_unavailable') end
    loaded['UIStageQuest/UIStageQuestViewFunction'].StageQuest_Group_CommonTopLeft_Btn_Return_Click()
elseif panel=='UI/Chapter/Battle_Material/Battle_Material' and active('UIBattle_Material') then
    local m=loaded['UIBattle_Material/UIBattle_MaterialDataModel']
    local c=loaded['UIBattle_Material/UIBattle_MaterialController']
    local v=loaded['UIBattle_Material/UIBattle_MaterialViewFunction']
    if cmd=='leave_dungeon' then v.Battle_Material_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='view_sweep' then
        local row=m.LevelList[a.index]
        if not row or row.levelId~=a.level_id or not row.unlock or not PlayerData:GetLevelPassBySelf(row.levelId)
            or m.CurrentNum>=m.maxNum or not m:CheckIsActive() then return block('stage_locked') end
        local cfg=PlayerData:GetFactoryData(row.levelId,'LevelFactory')
        if cfg.isCatchPrison==true or not cfg.isSkipWin or cfg.energyEnd~=a.clarity or user.energy<a.clarity
            then return block('stage_cost_changed') end
        c:SelectDifficulty(a.index)
        if m.LeftIndex~=a.index then return block('selection_changed') end
        c:ClickSkipWin()
    else return block('dungeon_command_unknown') end
elseif panel=='UI/Common/BattleSkipTips' and active('UIBattleSkipTips') then
    local c=loaded['UIBattleSkipTips/UIBattleSkipTipsController']
    local v=loaded['UIBattleSkipTips/UIBattleSkipTipsViewFunction']
    local m=loaded['UIBattle_Material/UIBattle_MaterialDataModel']
    if cmd=='close_capture' then v.BattleSkipTips_Btn_Close_Click()
    elseif cmd=='capture' and m and m.LevelConfig and m.LevelConfig.id==60900004 then
        local level=m.LevelList[m.LeftIndex]
        local cfg=level and PlayerData:GetFactoryData(level.levelId,'LevelFactory')
        local check,limit=c:CheckCanArrest()
        if not level or level.levelId~=a.level_id or PlayerData.BattleInfo.battleStageId~=a.level_id
            or m.CurrentNum>=m.maxNum or not m:CheckIsActive() or not PlayerData:GetLevelPassBySelf(a.level_id)
            or cfg.isCatchPrison==true or not cfg.isSkipWin or cfg.energyEnd~=a.clarity or user.energy<a.clarity
            or not check or limit<a.warrants or a.warrants<1 or a.warrants%1~=0 or c:GetPrisonerCellNum()<a.warrants
            or PlayerData:GetGoodsById(11400265).num<a.warrants then return block('sweep_changed') end
        state.capture={user=user,warrants=a.warrants,level=a.level_id,token=a.request_id}
        v.BattleSkipTips_Btn_Confirm_Click()
    else return block('capture_unavailable') end
elseif panel=='UI/Prison/ArrestPrisoner/ArrestTips' and active('UIArrestTips') and state.capture then
    local m=loaded['UIArrestTips/UIArrestTipsDataModel']
    if state.capture.user~=user or state.capture.token~=a.sweep_token or state.capture.warrants~=a.warrants
        or not m.isSkip or not m.arrestItem or tonumber(m.arrestItem)~=11400265 or m.maxNum<a.warrants or PlayerData:GetGoodsById(11400265).num<a.warrants
        then return block('arrest_changed') end
    if cmd=='pick_warrants' then m:SetSelectNum(a.warrants)
    elseif cmd=='confirm_capture' and m.curSelectNum==a.warrants then
        state.capture=nil
        loaded['UIArrestTips/UIArrestTipsViewFunction'].ArrestTips_Btn_Sale_Click()
    else return block('arrest_selection_changed') end
)lua";
} // namespace bridge
