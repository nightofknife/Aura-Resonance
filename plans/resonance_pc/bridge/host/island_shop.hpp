#pragma once

#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json execute_island_shop(const nlohmann::json &args);

inline constexpr auto island_shop_script = R"lua(
local request, state = ...
local args = Json.decode(request)
local function result(status, fields, reason)
    fields = fields or {}
    fields.schema, fields.status, fields.reason = 'resonance_pc.island_shop.v1', status, reason
    fields.request_id = args.request_id
    return Json.encode(fields)
end

local building, bag_id = 84400087, 12601231
local gold_id, voucher_id = 11400001, 11400218
local gold_key, voucher_key = tostring(gold_id), tostring(voucher_id)
local shop_panel = 'UI/Building/BuildingShop'
local island_panel = 'UI/Playground/Playground'
local buy_panel, sell_panel = 'UI/Common/BuyTips', 'UI/Common/ShopSaleTips'
local buy_tabs, sell_tabs = {40300067, 40300068}, {40300070, 40300069}
local bag = PlayerData and not PlayerData.visitMode and CommonCoachData
    and CommonCoachData.GetFurData(bag_id)
if type(bag) ~= 'table' then return result('blocked', nil, 'own_island_unavailable') end

local function stock(furniture_id)
    local ids, count = {}, 0
    for uid, item in pairs(bag) do
        if tonumber(item.id) == furniture_id then
            ids[tostring(uid)] = item.u_cid == ''
            count = count + 1
        end
    end
    return ids, count
end

if args.command == 'instances' then
    local ids = stock(args.furniture_id)
    local stored = {}
    for uid, available in pairs(ids) do
        if available then stored[#stored + 1] = uid end
    end
    table.sort(stored)
    return result('ready', {furniture_id = args.furniture_id, instance_ids = stored})
end

local function wallet()
    local gold, vouchers = PlayerData:GetGoodsById(gold_id), PlayerData:GetGoodsById(voucher_id)
    local a, b = tonumber(gold and gold.num), tonumber(vouchers and vouchers.num)
    if a and b then return {gold = a, vouchers = b} end
end

state.trades = state.trades or {}
local prior = state.trades[args.request_id]
local function same_request(trade)
    return args.command == trade.side and args.commodity_id == trade.commodity_id_arg
        and args.quantity == trade.quantity_arg and args.instance_id == trade.instance_id
        and args.expected_furniture_id == trade.expected_furniture_id
end

local function readback(trade)
    if trade.receipt then return result('confirmed', trade.receipt) end
    local funds = wallet()
    local ids, count = stock(trade.furniture_id)
    local expected_delta = trade.side == 'buy' and trade.item_count or -1
    local added, removed, existing_changed = {}, {}, false
    for uid, available in pairs(ids) do
        if trade.ids[uid] == nil then
            added[#added + 1] = uid
            existing_changed = existing_changed or not available
        elseif trade.ids[uid] ~= available then
            existing_changed = true
        end
    end
    for uid in pairs(trade.ids) do
        if ids[uid] == nil then removed[#removed + 1] = uid end
    end
    local inventory_ok = not existing_changed and count - trade.count == expected_delta
        and (trade.side == 'buy' and #added == expected_delta and #removed == 0
            or trade.side == 'sell' and #added == 0 and #removed == 1 and removed[1] == trade.instance_id)
    local wallet_ok = funds and funds.gold == trade.funds.gold + trade.delta.gold
        and funds.vouchers == trade.funds.vouchers + trade.delta.vouchers or false
    local receipt = {operation = trade.side, commodity_id = trade.commodity_id, furniture_id = trade.furniture_id,
        quantity = trade.quantity, instance_id = trade.instance_id, expected_wallet_delta = trade.delta,
        before = {owned = trade.count, wallet = trade.funds}, after = {owned = count, wallet = funds},
        inventory_verified = inventory_ok, wallet_verified = wallet_ok}
    if not inventory_ok or not wallet_ok then return result('pending', receipt, 'trade_readback_pending') end
    table.sort(added)
    receipt.instance_ids = trade.side == 'buy' and added or removed
    trade.receipt, trade.ids, state.pending = receipt, nil, nil
    state.reward = trade.side == 'buy' and {[trade.furniture_id] = trade.item_count}
        or {[gold_id] = trade.delta.gold, [voucher_id] = trade.delta.vouchers}
    return result('confirmed', receipt)
end

if args.command == 'status' then
    if not prior then return result('blocked', nil, 'operation_not_found') end
    return readback(prior)
end
if prior then
    if not same_request(prior) then return result('blocked', nil, 'request_id_conflict') end
    return readback(prior)
end
local loaded = package.loaded
local shop = loaded['UIBuildingShop/UIBuildingShopDataModel']
local store = loaded['UIBuildingShop/UIBuildingShopController']
local panel = UIManager:GetCurrentPanelURL()
local correct_shop = shop and store and tonumber(shop.initParams and shop.initParams.buildId) == building
local function settle_reward()
    if state.reward then
        local reward_view = loaded['UIShowItem/UIShowItemView']
        local root = reward_view and reward_view.self
        if root and not root:IsNull() and root.gameObject.activeInHierarchy then
            local reward_model = loaded['UIShowItem/UIShowItemDataModel']
            local buttons = loaded['UIShowItem/UIShowItemViewFunction']
            local rewards, actual, matches = reward_model and reward_model.Data, {}, true
            for _, row in ipairs(rewards or {}) do
                local id, quantity = tonumber(row.id), tonumber(row.num)
                if not quantity or not id or not state.reward[id] then matches = false break end
                actual[id] = (actual[id] or 0) + quantity
            end
            for id, quantity in pairs(state.reward) do
                matches = matches and (actual[id] or 0) == quantity
            end
            if matches and buttons and type(buttons.ShowItem_Btn_OK_Click) == 'function' then
                state.reward = nil
                buttons.ShowItem_Btn_OK_Click()
            end
            return true
        end
        state.reward = nil
    end
    return false
end

if args.command == 'page' or args.command == 'open' or args.command == 'close' then
    if args.command == 'close' and correct_shop then
        if state.pending then return result('blocked', {pending_request_id = state.pending}, 'previous_trade_pending') end
        if settle_reward() then return result('opening', nil, 'settling_previous_trade') end
        if panel == shop_panel then
            store:Return()
            return result('opening', nil, 'returning_to_island')
        end
    end
    if correct_shop and (panel == shop_panel or args.command == 'page' and (state.pending or state.reward)) then
        return result('ready', {page = 'shop', pending_request_id = state.pending})
    end
    local model = loaded['UIPlayground/UIPlaygroundDataModel']
    local controller = loaded['UIPlayground/UIPlaygroundController']
    if panel == island_panel and model and controller
        and tonumber(model.initParams and model.initParams.playgroundId) == 87300002 then
        if args.command == 'open' then
            controller:OpenBuildingShop()
            return result('opening')
        end
        return result('ready', {page = 'island', pending_request_id = state.pending})
    end
    return result('blocked', nil, 'island_or_shop_unavailable')
end
if state.pending then
    return result('blocked', {pending_request_id = state.pending}, 'previous_trade_pending')
end
if not correct_shop then
    return result('blocked', nil, 'wrong_shop')
end

local is_buy = args.command == 'buy'
local function contains_uid(row, instance_id)
    for _, uid in pairs(row.uids or {}) do
        if uid == instance_id then return true end
    end
    return false
end

if args.phase == 'prepare' then
    local prepared = state.prepared
    if prepared and prepared.request_id == args.request_id then
        if not same_request(prepared) then return result('blocked', nil, 'request_id_conflict') end
        if panel == (is_buy and buy_panel or sell_panel) then return result('prepared') end
    end
    if settle_reward() then return result('blocked', nil, 'settling_previous_trade') end
    if panel ~= shop_panel then return result('blocked', nil, 'shop_not_ready') end
    local item = not is_buy and bag[args.instance_id]
    if not is_buy and (not item or item.u_cid ~= '') then
        return result('blocked', nil, 'instance_not_available')
    end
    state.prepared = nil
    local tabs = is_buy and buy_tabs or sell_tabs
    for tab, shop_id in ipairs(tabs) do
        if not is_buy then
            shop.InitCanSaleData()
            shop.RefreshSpecialTypeData(tab)
        end
        store:ChooseTab(tab, is_buy and shop.TradeType.Buy or shop.TradeType.Sale)
        local list = shop.Now_List
        if not list or tonumber(list.shopId) ~= shop_id then
            return result('blocked', nil, 'unexpected_shop_tab')
        end
        for index, row in pairs((is_buy and list.shopList or list.commodityList) or {}) do
            local matches = is_buy and tonumber(row.id) == args.commodity_id
                or not is_buy and tonumber(row.id) == tonumber(item.id) and contains_uid(row, args.instance_id)
            if matches then
                if is_buy then
                    local limit = tonumber(row.residue) or 0
                    if row.buyLimit or row.bindFurniture and not row.furUnLock then
                        return result('blocked', nil, 'commodity_locked')
                    end
                    if args.quantity > limit then
                        return result('blocked', {max_quantity = limit}, 'quantity_unavailable')
                    end
                    store:ClickBuyElement(nil, tostring(index))
                else
                    store:ClickSaleElement(nil, tostring(index))
                end
                state.prepared = {request_id = args.request_id, side = args.command, shop_id = shop_id,
                    commodity_id_arg = args.commodity_id, quantity_arg = args.quantity, instance_id = args.instance_id,
                    expected_furniture_id = args.expected_furniture_id,
                    commodity_id = is_buy and args.commodity_id or tonumber(row.commodityId),
                    furniture_id = not is_buy and tonumber(row.id) or nil}
                return result('prepared')
            end
        end
    end
    return result('blocked', nil, is_buy and 'commodity_not_found' or 'instance_not_sellable')
end

local trade = state.prepared
if not trade or trade.request_id ~= args.request_id or not same_request(trade) then
    return result('blocked', nil, 'preparation_not_found')
end
local popup = is_buy and buy_panel or sell_panel
if panel == shop_panel then return result('prepared', nil, 'waiting_for_popup') end
if panel ~= popup then return result('blocked', nil, 'unexpected_popup') end
local view = loaded[is_buy and 'UIBuyTips/UIBuyTipsView' or 'UIShopSaleTips/UIShopSaleTipsView']
local root = view and view.self
if not root or root:IsNull() or not root.gameObject.activeInHierarchy then
    return result('prepared', nil, 'waiting_for_popup')
end

local buy = loaded['UIBuyTips/UIBuyTipsDataModel']
local sale = loaded['UIShopSaleTips/UIShopSaleTipsDataModel']
local sale_controller = loaded['UIShopSaleTips/UIShopSaleTipsController']
local function abandon(reason, fields)
    state.prepared = nil
    if is_buy then UIManager:GoBack(false, 1) else sale_controller:Cancel() end
    return result('blocked', fields, reason)
end

-- Normalize the native quote while requiring every quoted currency to be checked.
local function amounts(rows, cost)
    if type(rows) ~= 'table' or #rows == 0 then return nil end
    local values = {}
    for _, row in ipairs(rows) do
        local key = tostring(row.moneyID)
        if (key ~= gold_key and key ~= voucher_key) or values[key] ~= nil then return nil end
        local amount = tonumber(cost and (cost[row.moneyID] or cost[key]) or not cost and row.moneyNum)
        if not amount or amount < 0 or amount % 1 ~= 0 then return nil end
        values[key] = amount
    end
    for id in pairs(cost or {}) do
        if values[tostring(id)] == nil then return nil end
    end
    return {gold = values[gold_key] or 0, vouchers = values[voucher_key] or 0}
end

local quote, submit
if is_buy then
    local row = buy and buy.CommoditData
    local product = buy and buy.commoditCA
    if not row or not product or tonumber(row.shopid) ~= trade.shop_id
        or tonumber(product.id) ~= trade.commodity_id then
        return result('blocked', nil, 'unexpected_purchase_popup')
    end
    local items = product.commodityItemList
    local product_item = items and #items == 1 and items[1]
    local furniture_id = tonumber(product_item and product_item.id)
    local item_count = tonumber(product_item and product_item.num)
    local config = furniture_id and PlayerData:GetFactoryData(furniture_id, 'HomeFurnitureFactory')
    if not config or tonumber(config.bag) ~= bag_id or not item_count or item_count < 1 or item_count % 1 ~= 0 then
        return abandon('unsupported_commodity')
    end
    if trade.expected_furniture_id and (furniture_id ~= trade.expected_furniture_id or item_count ~= 1) then
        return abandon('commodity_item_changed')
    end
    local limit = tonumber(row.residue) or 0
    if args.quantity > limit then return abandon('quantity_unavailable', {max_quantity = limit}) end
    if buy.currentNum ~= args.quantity then buy:SetSlider(args.quantity) end
    if buy.currentNum ~= args.quantity or type(buy.costResult) ~= 'table' then
        return abandon('purchase_quantity_or_quote_unavailable')
    end
    quote = amounts(product.moneyList, buy.costResult)
    if not quote then return abandon('purchase_quote_unavailable') end
    trade.furniture_id, trade.quantity, trade.item_count = furniture_id, args.quantity, item_count * args.quantity
    submit = function() buy:BuyCommodit() end
else
    local row = sale and sale.Data
    if not row or not sale_controller or tonumber(row.shopId) ~= trade.shop_id
        or tonumber(row.id) ~= trade.furniture_id or tonumber(row.commodityId) ~= trade.commodity_id then
        return result('blocked', nil, 'unexpected_sale_popup')
    end
    local item = bag[trade.instance_id]
    if not item or tonumber(item.id) ~= trade.furniture_id or item.u_cid ~= ''
        or not contains_uid(row, trade.instance_id) or sale.CurrentNum ~= 1 then
        return abandon('sale_instance_or_quantity_changed')
    end
    quote = amounts(sale.MoneyList)
    if not quote then return abandon('sale_quote_unavailable') end
    trade.quantity = 1
    submit = function()
        -- Confirm consumes the first N UIDs. Narrow a popup-only copy to the exact instance.
        local selected = {}
        for key, value in pairs(row) do selected[key] = value end
        selected.uids, selected.num = {trade.instance_id}, 1
        sale.Data = selected
        sale_controller:Confirm()
    end
end

local funds = wallet()
if not funds then return abandon('wallet_unavailable') end
if is_buy and (funds.gold < quote.gold or funds.vouchers < quote.vouchers) then
    return abandon('insufficient_balance')
end
local sign = is_buy and -1 or 1
trade.funds, trade.delta = funds, {gold = sign * quote.gold, vouchers = sign * quote.vouchers}
trade.ids, trade.count = stock(trade.furniture_id)
-- Record before calling the native handler, including when that call raises or the RPC disconnects.
state.trades[args.request_id], state.pending, state.prepared = trade, args.request_id, nil
submit()
return readback(trade)
)lua";
} // namespace bridge
