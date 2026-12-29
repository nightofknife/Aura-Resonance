#pragma once

namespace bridge {
inline constexpr auto prison_equipment_snapshot = R"lua(
if section=='supply' then
    out.materials={}
    for _,id in ipairs({11700050,11700185,11700198,11700200,11700205,11700206}) do
        local n=goods(id)
        if n and n>=0 then out.materials[tostring(id)]=n end
    end
    local found=0
    for _,v in pairs(home and home.furniture or {}) do
        local id=tonumber(v.id)
        if id==81300331 or id==81300381 or id==81300382 then
            found=found+1
            local ca=config(id,'HomeFurnitureFactory')
            out.sewing_id=id
            out.next_sewing_id=ca and tonumber(ca.upgrade)
            out.sewing_prices=ca and ca.upgradeCostList
        end
    end
    if found~=1 then out.sewing_id=nil;out.next_sewing_id=nil;out.sewing_prices=nil end
end
if section=='panel' then
    local menu=package.loaded['UIHome_MachiningMenu/UIHome_MachiningMenuDataModel']
    if menu and out.panel=='UI/Home_MachiningMenu/Home_MachiningMenu' then
        for i,t in ipairs(menu.allProductFur or {}) do
            local f=t.productData and t.productData.furData
            if f and (tonumber(f.id)==81300331 or tonumber(f.id)==81300381 or tonumber(f.id)==81300382) then
                out.menu_sewing_id=tonumber(f.id)
            end
        end
    elseif out.panel=='UI/HomeUpgrade/HomeUpgrade' then
        local m=package.loaded['UIHomeUpgrade/UIHomeUpgradeDataModel']
        out.upgrade_from=m and tonumber(m.curFurId)
        local ca=config(out.upgrade_from,'HomeFurnitureFactory')
        out.upgrade_to=ca and tonumber(ca.upgrade)
        out.upgrade_prices={}
        for _,q in pairs(m and m.CostItems or {}) do
            out.upgrade_prices[#out.upgrade_prices+1]={id=tonumber(q.id),num=q.num}
        end
    end
end
)lua";

inline constexpr auto prison_equipment_actions = R"lua(
elseif cmd=='view_train_upgrade' and panel=='UI/Home_MachiningMenu/Home_MachiningMenu' and active('UIHome_MachiningMenu') then
    local m=loaded['UIHome_MachiningMenu/UIHome_MachiningMenuDataModel']
    local v=loaded['UIHome_MachiningMenu/UIHome_MachiningMenuViewFunction']
    local row=m.allProductFur[a.index]
    local f=row and row.productData and row.productData.furData
    if not f or tonumber(f.id)~=a.sewing_id or (a.sewing_id~=81300331 and a.sewing_id~=81300381) then
        return block('machine_missing') end
    state.upgrade={user=user,uid=tostring(row.productData.ufid),id=a.sewing_id}
    v.Home_MachiningMenu_ScrollGrid_Furniture_Group_Contain_Group_Able_Btn_Upgrade_Click(nil,tostring(a.index))
elseif panel=='UI/HomeUpgrade/HomeUpgrade' and active('UIHomeUpgrade') then
    local m=loaded['UIHomeUpgrade/UIHomeUpgradeDataModel']
    local v=loaded['UIHomeUpgrade/UIHomeUpgradeViewFunction']
    local mark=state.upgrade
    if not mark or mark.user~=user or mark.id~=tonumber(m.curFurId) or mark.uid~=tostring(m.curFurUfid) then
        return block('machine_selection_changed') end
    if cmd=='close_train_upgrade' then
        state.upgrade=nil
        v.HomeUpgrade_Btn_Close_Click()
    elseif cmd=='upgrade_train' then
        local ca=PlayerData:GetFactoryData(mark.id,'HomeFurnitureFactory')
        if not ca or a.sewing_id~=mark.id or tonumber(ca.upgrade)~=a.machine_id or a.coins<=0 or a.coins>user.gold
            or not a.materials or table.count(a.materials)~=4 then return block('machine_upgrade_changed') end
        local function matches(rows)
            local bill={}
            for _,q in pairs(rows or {}) do
                local id=tostring(q.id)
                if bill[id] or q.num<=0 or PlayerData:GetGoodsById(tonumber(id)).num<q.num then return false end
                bill[id]=q.num
            end
            if table.count(bill)~=5 or bill['11400001']~=a.coins then return false end
            for id,n in pairs(a.materials) do
                if not tostring(id):match('^11700%d%d%d$') or bill[tostring(id)]~=n then return false end
            end
            return true
        end
        if not matches(m.CostItems) or not matches(ca.upgradeCostList) then return block('machine_materials_changed') end
        state.upgrade=nil
        v.HomeUpgrade_Img_UpgradeBG_Group_Btn_Btn_Upgrade_Click()
    else return block('unknown_equipment_command') end
)lua";
} // namespace bridge
