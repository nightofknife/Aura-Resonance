using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed partial class FreightProgress
{
    private bool ObserveTreeReceipt(string group, string stage, string raw, string state, string key, JsonObject data, JsonObject detail)
    {
        string leaf, label, note = TreeDescription(data, detail);
        var result = Object(data["result"]);
        if (state == "skipped") return false;
        switch (stage)
        {
            case "passenger_recruit" when key.Length == 0:
                if (raw == "submitted")
                {
                    leaf = "submit"; label = "提交揽客"; note = "已提交，等待核实传单扣除";
                    state = "completed";
                }
                else if (state == "completed")
                {
                    leaf = "receipt"; label = "核实传单扣除";
                    var reply = Object(data["recruitment"]);
                    var used = Integer(reply["flyers_used"]);
                    if (Yes(reply["success"]) && Yes(reply["success_marker_confirmed"]) && used > 0 &&
                        Integer(reply["flyers_before"]) - Integer(reply["flyers_remaining"]) == used)
                        note = $"实际扣除 {used} 张传单";
                    else { state = "unconfirmed"; note = "尚未核实传单扣除数量"; }
                }
                else if (state == "running")
                {
                    leaf = "submit"; label = "提交揽客";
                    var target = Text(Object(data["trip"])["to_city"]);
                    note = target.Length == 0 ? "准备提交" : $"目的地：{target}";
                }
                else return false;
                break;
            case "passenger_settlement" when key.Length == 0 && state is "running" or "completed":
                leaf = "receipt"; label = "确认客运结算";
                var settlement = Object(data["settlement"]);
                if (state == "completed" && Yes(settlement["success"]) && Text(settlement["status"]) == "completed")
                {
                    var amount = Integer(settlement["ticket_revenue"]) ?? Integer(Object(settlement["revenue"])["ticket_revenue"]);
                    note = amount is >= 0 ? $"实收票款 {amount:N0}" : "已确认结算，票款未读取";
                }
                else if (state == "completed") { note = "未收到客运结算回执"; state = "unconfirmed"; }
                break;
            case "sparkling_water":
                var water = result["sparkling_water"] as JsonObject ?? result;
                var requested = Integer(detail["requested"]) ?? Integer(water["requested_count"]) ?? Integer(Object(data["selection"])["drink_count"]);
                var number = Integer(detail["number"]);
                var count = Integer(detail["completed_count"]) ?? Integer(water["completed_count"]);
                if (state == "running" && number == null && requested is not > 0) return false;
                leaf = "consume"; label = "饮用气泡水";
                if (number is > 0 && requested is > 0)
                    note = $"第 {number} / {requested} 杯";
                else if (requested is > 0 && state == "running") note = $"准备饮用 {requested} 杯";
                if (count is >= 0) note = string.Join(" · ", new[] { $"已确认 {count} 杯", note }.Where(s => s.Length > 0));
                if (state == "completed" && key.Length == 0 && count is not > 0) state = "unconfirmed";
                if (Failure(state)) note = First(note, "饮用未取得完成回执");
                break;
            case "bento" when key == "bento.consume" || key.Length == 0 && Integer(result["consumed_count"]) > 0:
                leaf = "consume"; label = "食用便当";
                if (Integer(detail["number"]) is { } portion) note = $"正在食用第 {portion} 份";
                if (Integer(result["consumed_count"]) is { } meals) note = $"已确认食用 {meals} 份";
                break;
            case "fatigue_medicine" when key == "fatigue_medicine.consume":
                leaf = "consume"; label = "使用疲劳药";
                note = string.Join(" · ", new[] { Text(detail["name"]), Integer(detail["count"]) is { } doses ? $"本批提交 {doses} 个" : "" }.Where(s => s.Length > 0));
                break;
            case "fatigue_medicine" when key.Length == 0 && state == "completed":
                leaf = "consume"; label = "使用疲劳药";
                var drugs = Objects(result["items"]).Where(item => Yes(item["confirmed"]) && Integer(item["count"]) > 0)
                    .Select(item => $"{First(Text(item["name"]), "疲劳药")} × {Integer(item["count"])}").ToArray();
                if (drugs.Length == 0) { note = "本次没有已确认用量"; state = "unconfirmed"; }
                else note = "已确认：" + string.Join("、", drugs);
                break;
            case "buy" when state == "completed" && key.Length == 0:
                leaf = "buy.confirming"; label = "确认买入与结算";
                if (Yes(data["bought"]) && data["selected_products"] is not JsonArray { Count: 0 })
                    note = data["selected_products"] is JsonArray goods ? "已买入：" + string.Join("、", goods.Select(x => Text(x))) : "本批买入已确认";
                else { note = "本批未确认买入"; state = "unconfirmed"; }
                break;
            case "sell" or "final_sale" when state == "completed" && key.Length == 0:
                leaf = "sell.confirming"; label = "确认卖出与结算";
                if (Yes(data["sold_confirmed"]) || Yes(Object(Object(data["final_sale"])["sell"])["sold_confirmed"])) note = "本批售出已确认";
                else { note = "本次未确认售出货物"; state = "skipped"; }
                break;
            default: return false;
        }
        if (state is "skipped" or "unconfirmed" && treeFacts.TryGetValue(group, out var parent) && parent.State == "completed")
            treeFacts[group] = parent with { State = state, Detail = note };
        WriteFact(group, leaf, label, state, note);
        treeFocus = group + "/" + leaf;
        return true;
    }
}
