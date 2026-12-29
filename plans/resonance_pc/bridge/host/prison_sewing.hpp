#pragma once

namespace bridge {
inline constexpr auto prison_sewing_snapshot = R"lua(
if section=='supply' then
    out.train_core={}
    for k,v in pairs(server.engines or {}) do
        if tonumber(k) then out.train_core[tostring(k)]=tonumber(v.lv) end
    end
end
if section=='panel' then
    local shop=package.loaded['UIPrisonShop/UIPrisonShopDataModel']
    if out.panel=='UI/Prison/PrisonShop/PrisonShop' and shop and shop.currentShop then
        local list=shop.currentShop
        out.shop_id=tonumber(list.shopId)
        out.commodities={}
        for i,q in ipairs(list.shopItems or {}) do
            local ca=config(q.commodityId,'CommodityFactory')
            if ca and ca.commodityItemList and ca.commodityItemList[1] then
                out.commodities[#out.commodities+1]={index=i,commodity_id=tonumber(q.commodityId),
                    item_id=tonumber(ca.commodityItemList[1].id),remain=safe(shop.GetRemainBuyNum,q.commodityId)}
            end
        end
    end
    local em=package.loaded['UIExchangeTips/UIExchangeTipsDataModel']
    if em and em.commodityCA and out.panel=='UI/Common/ExchangeTips' then
        out.commodity_id=tonumber(em.commodityCA.id)
        out.shop_id=tonumber(em.shopId)
        out.exchange_index=tonumber(em.index)
        out.item_id=tonumber(em.commodityCA.commodityItemList[1].id)
        out.quantity=em.curSelectNum
        out.max_quantity=em.maxNum
        out.prices={}
        for _,q in pairs(em.commodityCA.moneyList) do
            out.prices[#out.prices+1]={id=tonumber(q.moneyID),num=q.moneyNum}
        end
    end
    local menu=package.loaded['UIHome_MachiningMenu/UIHome_MachiningMenuDataModel']
    if menu and out.panel=='UI/Home_MachiningMenu/Home_MachiningMenu' then
        for i,t in ipairs(menu.allProductFur or {}) do
            local f=t.productData and t.productData.furData
            if f and (tonumber(f.id)==81300331 or tonumber(f.id)==81300381 or tonumber(f.id)==81300382) then
                out.sewing_index=i
                out.sewing_panel=t.productCfg.cfg.UIName
            end
        end
    end
    local m=package.loaded['UIHome_MachiningLathe/HomeMakeFurModel']
    if m and out.panel=='UI/Home_MachiningLathe/SewingMachine/Home_SewingMachine' then
        out.sewing_formulas={}
        for j,row in ipairs(m.formulaGroupList or {}) do
            local prod=config(row.id,'ProductionFactory')
            if prod and row.isOwn then
                for _,f in ipairs(prod.condition or {}) do
                    if safe(m.FormulaIsUnLock,tonumber(f.id)) then
                        out.sewing_formulas[#out.sewing_formulas+1]={formula_id=tonumber(f.id),group_id=tonumber(row.id),index=j}
                    end
                end
            end
        end
        out.selected_formula=tonumber(m.nowPormulaId)
        out.max_batches=m.maxCompoundNum
        out.batches=m.selectNum
        out.group_id=tonumber(m.selectGroupId)
        out.move_cost=m.moveEnergyCost
        out.level_sewing=m.furLevel
        if m.costList and m.selectNum then
            out.inputs={};out.sewing_stock={}
            for _,row in ipairs(m.costList) do
                local id=tostring(row.id)
                out.inputs[id]=row.num*m.selectNum
                out.sewing_stock[id]={train=goods(row.id),shared=safe(m.GetItemNumInPrisonMaterial,row.id)}
            end
            local recipe=out.selected_formula and config(out.selected_formula,'FormulaFactory')
            local output=recipe and recipe.draw and recipe.draw[1]
            if output and #recipe.draw==1 and output.numMax and output.numMin then
                local maximum=output.numMax
                local known=true
                for _,item in ipairs(recipe.added or {}) do
                    if item.id~=output.id or not item.numMax then known=false;break end
                    maximum=maximum+item.numMax
                end
                if known then
                    out.sewing_output={goods_id=tonumber(output.id),minimum=output.numMin*m.selectNum,
                                       maximum=maximum*m.selectNum}
                end
            end
        end
    end
end
)lua";

inline constexpr auto prison_sewing_actions = R"lua(
elseif panel=='UI/Prison/PrisonShop/PrisonShop' and active('UIPrisonShop') then
    local m=loaded['UIPrisonShop/UIPrisonShopDataModel']
    local v=loaded['UIPrisonShop/UIPrisonShopViewFunction']
    if cmd=='leave_store' then v.PrisonShop_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='view_recipes' then m.RefreshPurchase()
    elseif cmd=='view_commodity' then
        local list=m.currentShop
        local row=list and list.shopItems[a.index]
        if not row or tonumber(row.commodityId)~=a.commodity_id or tonumber(list.shopId)~=40300063
            or m.GetRemainBuyNum(row.commodityId)<1 then return block('commodity_missing') end
        local ca=PlayerData:GetFactoryData(a.commodity_id,'CommodityFactory')
        if not ca or tonumber(ca.commodityItemList[1].id)~=a.item_id or ca.commodityItemList[1].num~=1
            or not p.rooms['87500010'] or p.rooms['87500010'].lv<ca.prisonGradeCondition
            or has(server.formula_items,a.item_id) then return block('locked_or_owned') end
        v.PrisonShop_HomeCOCShop_Group_Store_Group_Exchange_Group_Middle_ScrollGrid_List_Group_Item_Group_Btn_Group_Can_Btn__Click(nil,tostring(a.index))
    else return block('shop_command_unknown') end
elseif panel=='UI/Common/ExchangeTips' and active('UIExchangeTips') and cmd=='close_tip' then
    UIManager:GoBack()
elseif panel=='UI/Common/ExchangeTips' and active('UIExchangeTips') and cmd=='unlock_recipe' then
    local m=loaded['UIExchangeTips/UIExchangeTipsDataModel']
    local ca=m.commodityCA
    local book=PlayerData:GetFactoryData(a.recipe_id,'ProductionFactory')
    if not ca or not book or tonumber(book.unlock)~=a.item_id or tonumber(ca.id)~=a.commodity_id
        or tonumber(ca.commodityItemList[1].id)~=a.item_id or ca.commodityItemList[1].num~=1
        or has(server.formula_items,a.item_id) or m.curSelectNum~=1 or m.maxNum<1 or tonumber(m.shopId)~=40300063
        then return block('recipe_changed') end
    local costs={}
    for i,q in pairs(ca.moneyList) do costs[i]={id=q.moneyID,num=q.moneyNum} end
    if not price(costs) or a.coins<=0 or a.tickets<=0 then return block('recipe_cost_changed') end
    loaded['UIExchangeTips/UIExchangeTipsViewFunction'].ExchangeTips_Btn_Sale_Click()
elseif panel=='UI/Home_MachiningMenu/Home_MachiningMenu' and active('UIHome_MachiningMenu') then
    local m=loaded['UIHome_MachiningMenu/UIHome_MachiningMenuDataModel']
    local v=loaded['UIHome_MachiningMenu/UIHome_MachiningMenuViewFunction']
    if cmd=='leave_train' then v.Home_MachiningMenu_Group_CommonTopLeft_Btn_Return_Click()
    elseif cmd=='open_machine' then
        local row=m.allProductFur[a.index]
        local id=row and row.productData and tonumber(row.productData.furData.id)
        if id~=81300331 and id~=81300381 and id~=81300382 then return block('sewing_missing') end
        v.Home_MachiningMenu_ScrollGrid_Furniture_Group_Contain_Group_Able_Btn_Goto_Click(nil,tostring(a.index))
    else return block('machining_command_unknown') end
elseif panel=='UI/Home_MachiningLathe/SewingMachine/Home_SewingMachine' and active('UIHome_SewingMachine') then
    local model=loaded['UIHome_MachiningLathe/HomeMakeFurModel']
    local c=loaded['UIHome_MachiningLathe/HomeMakeFurController']
    local v=loaded['UIHome_SewingMachine/UIHome_SewingMachineViewFunction']
    if cmd=='leave_train' then v.Home_SewingMachine_Group_CommonTopLeft_Btn_Return_Click()
    else
        local row=model.formulaGroupList[a.index]
        local ca=row and PlayerData:GetFactoryData(row.id,'ProductionFactory')
        local match=false
        for _,q in ipairs(ca and ca.condition or {}) do if tonumber(q.id)==a.formula_id then match=true end end
        if not match or not row.isOwn or not model.FormulaIsUnLock(a.formula_id) or a.batches<1
            or a.batches%1~=0 or a.batches>20 then return block('formula_locked') end
        if cmd=='select_formula' then
            c.SelectFormulaGroup(a.index)
            c.OpenMakePanel(a.formula_id)
            c.RefreshMakePanel(a.batches)
        elseif cmd=='manufacture' then
            local formula=PlayerData:GetFactoryData(a.formula_id,'FormulaFactory')
            if model.nowPormulaId~=a.formula_id or model.selectNum~=a.batches or model.maxCompoundNum<a.batches
                or not formula or #formula.composeCondition~=1 or formula.composeCondition[1].id~=11400039
                or a.fatigue~=formula.composeCondition[1].num*a.batches or not model.MaterialIsEnough(a.formula_id)
                or user.move_energy+a.fatigue>loaded['Common/HomeCommon'].GetMaxHomeEnergy() then return block('manufacture_changed') end
            local output=formula.draw and formula.draw[1]
            if not output or #formula.draw~=1 or tonumber(output.id)~=a.goods_id
                or output.numMin*a.batches~=a.quantity then return block('train_output_changed') end
            local maximum=output.numMax
            for _,drop in ipairs(formula.added or {}) do
                if tonumber(drop.id)~=a.goods_id then return block('train_output_changed') end
                maximum=maximum+drop.numMax
            end
            if maximum*a.batches~=a.reserve_quantity then return block('train_output_changed') end
            local n,released=0,0
            for _,q in ipairs(formula.drawForm or {}) do
                n=n+1
                local id=tostring(q.id)
                local required=a.batches*q.num
                local split=a.input_split and a.input_split[id]
                if not split or not a.inputs or a.inputs[id]~=required then return block('train_materials_changed') end
                local extra=model.GetItemNumInPrisonMaterial(q.id)
                local have={train=PlayerData:GetGoodsById(q.id).num,raw=0,product=0}
                if extra>0 then
                    local station=server.user_home_info.station_info
                    if tonumber(station.sid)~=83000017 or station.is_arrived~=2 or station.status~=-1 then
                        return block('train_sources_changed') end
                    have.raw=((p.raw_material or {})[id] or {}).num or 0
                    have.product=((p.product or {})[id] or {}).num or 0
                    if have.raw+have.product~=extra then return block('train_sources_changed') end
                end
                local spent=0
                for wh,num in pairs(have) do
                    local amount=split[wh] or 0
                    if amount~=math.min(required,num) then return block('train_sources_changed') end
                    spent=spent+amount
                end
                if spent~=required then return block('train_sources_changed') end
                released=released+(split.train or 0)
            end
            if n==0 or n~=table.count(a.inputs) or n~=table.count(a.input_split)
                or user.space_info.now_train_goods_num-released+a.reserve_quantity>PlayerData:GetMaxTrainGoodsNum()
                then return block('train_storage_full') end
            v.Home_SewingMachine_Img_Right_Group_Make_Btn_Start_Click()
        else return block('sewing_command_unknown') end
    end
)lua";
} // namespace bridge
