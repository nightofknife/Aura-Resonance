#pragma once

namespace bridge {
inline constexpr auto prison_work_snapshot = R"lua(
if section=='panel' and out.panel=='UI/Prison/PrisonerProduction/PrisonProductionEdit' then
    local m=package.loaded['UIPrisonProductionEdit/UIPrisonProductionEditDataModel']
    if m then
        out.edit_workshop=tonumber(m.CurRoomIndex)
        out.recipe_id=tonumber(m.CurSelectFormulaId)
        out.program_index=tonumber(m.CurSelectTimeIdx)
        out.slot_count=count(m.SelectPosIndex)
        out.selected_slot=tonumber((next(m.SelectPosIndex or {})))
        local cfg=m.CurSelectFormulaProductionCfg
        local programme=cfg and cfg.programmeList and cfg.programmeList[m.CurSelectTimeIdx]
        if programme then
            out.duration_seconds=cfg.perTime*60*programme.count
            out.inputs={}
            for _,q in ipairs(cfg.costList) do
                if q.id>0 then out.inputs[tostring(q.id)]=q.num*programme.count end
            end
            out.power=cfg.electricityOccupation
        end
    end
end
)lua";

inline constexpr auto prison_work_actions = R"lua(
elseif panel==production and active('UIPrisonProductionEdit') then
    local m=loaded['UIPrisonProductionEdit/UIPrisonProductionEditDataModel']
    local c=loaded['UIPrisonProductionEdit/UIPrisonProductionEditController']
    local v=loaded['UIPrisonProductionEdit/UIPrisonProductionEditViewFunction']
    if cmd=='leave_schedule' then v.PrisonProductionEdit_Group_CommonTopLeft_Btn_Return_Click()
    else
        local idx=slotIndex()
        local cfg=PlayerData:GetFactoryData(a.recipe_id,'ProductionFactory')
        local programme=nil
        for i,item in ipairs(cfg.programmeList or {}) do
            if cfg.perTime*60*item.count==a.duration_seconds then programme=i end
        end
        if not idx or not programme or tonumber(m.CurRoomIndex)~=a.workshop or not m.CheckUnlockFormula(a.recipe_id)
            or tostring(m.GetWorkPrisonerUid(a.workshop,idx))~=a.uid or not p.prison_backpack[a.uid]
            or pd.IsIllHappen(a.uid) or m.IsWorkPlaceHasPlant(a.workshop,idx)
            or pd.GetCellProduct(a.workshop,idx) then return block('schedule_slot_changed') end
        if cmd=='select_schedule' then
            if next(m.SelectPosIndex or {}) and not (table.count(m.SelectPosIndex)==1 and m.SelectPosIndex[tostring(idx)]) then
                return block('schedule_dirty')
            end
            if not m.SelectPosIndex[tostring(idx)] then c:ClickWorkerElement(idx) end
            c:SelectFormula(a.recipe_id)
            v.PrisonProductionEdit_Group_Bottom_Group_Programme_Group_Programme_Group_Time_StaticGrid_Time_Group_TimeGrid_Btn_Choose_Click(nil,tostring(programme))
        elseif cmd=='schedule' then
            if table.count(m.SelectPosIndex)~=1 or not m.SelectPosIndex[tostring(idx)] or m.CurSelectFormulaId~=a.recipe_id
                or m.CurSelectTimeIdx~=programme or cfg.electricityOccupation~=a.power
                or pd.GetUsePower()+a.power>pd.GetCurPower() then return block('schedule_changed') end
            local times=cfg.programmeList[programme].count
            local quantity=cfg.perNum*times
            if not a.reserve_quantity or a.reserve_quantity<quantity or
                pd.GetProductWarehouseCapacity()+a.reserve_quantity>pd.GetProductWarehouseMaxCapacity() then
                return block('storage_full')
            end
            local n=0
            for _,q in ipairs(cfg.costList or {}) do
                if q.id>0 then
                    n=n+1
                    local amount=q.num*times
                    if not a.inputs or a.inputs[tostring(q.id)]~=amount or m.GetGoodsNumById(q.id)<amount
                        then return block('materials_changed') end
                end
            end
            if n==0 or n~=table.count(a.inputs) then return block('materials_changed') end
            v.PrisonProductionEdit_Group_Bottom_Group_Programme_Group_Programme_Btn_Confirm_Click()
        else return block('programme_command_unknown') end
    end
)lua";
} // namespace bridge
