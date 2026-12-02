using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed partial class FreightProgress
{
    private bool ObserveTreeReceipt(string group, string stage, string raw, string state, string key, JsonObject data, JsonObject detail)
    {
        string leaf, label, note = TreeDescription(data, detail);
        var result = Object(data["result"]);
        FreightFocusSummary? focus = null;
        (long? Current, long? Confirmed)? cups = null;
        if (state == "skipped") return false;
        switch (stage)
        {
            case "passenger_recruit" when key.Length == 0:
                if (raw == "submitted")
                {
                    leaf = "submit"; label = "提交揽客"; note = "已提交揽客请求";
                    state = "completed";
                    focus = new("running", "等待核实传单扣除", "", note);
                }
                else if (state == "completed")
                {
                    leaf = "receipt"; label = "核实传单扣除";
                    var reply = Object(data["recruitment"]);
                    var used = Integer(reply["flyers_used"]);
                    var before = Integer(reply["flyers_before"]);
                    var after = Integer(reply["flyers_remaining"]);
                    if (Yes(reply["success"]) && Yes(reply["success_marker_confirmed"]) && used > 0 &&
                        before >= 0 && after >= 0 && before - after == used)
                    {
                        note = $"实际扣除 {used} 张传单";
                        focus = new(state, "揽客完成", "", note);
                    }
                    else
                    {
                        state = "unconfirmed"; note = "尚未核实传单扣除数量";
                        focus = new(state, "传单扣除未确认", note, "");
                    }
                }
                else if (state == "running")
                {
                    leaf = "submit"; label = "提交揽客";
                    var target = Text(Object(data["trip"])["to_city"]);
                    note = target.Length == 0 ? "准备提交" : $"乘客前往{target}";
                    focus = new(state, "正在提交揽客请求", "", "");
                }
                else return false;
                break;
            case "passenger_settlement" when key.Length == 0 && state is "running" or "completed":
                leaf = "receipt"; label = "确认客运结算";
                var settlement = Object(data["settlement"]);
                if (state == "completed" && Yes(settlement["success"]) && Text(settlement["status"]) == "completed")
                {
                    var amount = Integer(settlement["ticket_revenue"]) ?? Integer(Object(settlement["revenue"])["ticket_revenue"]);
                    var ticketEvidence = amount is >= 0 ? $"实收票款 {amount:N0}" : "票款未读取";
                    note = amount is >= 0 ? ticketEvidence : "已确认结算，票款未读取";
                    focus = new(state, "客运结算完成", "", ticketEvidence);
                }
                else if (state == "completed")
                {
                    note = "未收到客运结算回执"; state = "unconfirmed";
                    focus = new(state, "客运结算未确认", note, "");
                }
                else focus = new(state, "正在办理客运结算", "", "");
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
                var previous = raw == "started" && key.Length == 0 ? null : treeFacts.GetValueOrDefault(group + "/consume")?.Cups;
                cups = (number is > 0 ? number : previous?.Current, count is >= 0 ? count : previous?.Confirmed);
                var evidence = cups.Value.Confirmed is { } confirmed ? $"已确认 {confirmed} 杯" : "";
                string cause = First(RuntimeText(Text(water["reason"])), TreeDescription(data, detail), Text(water["reason"]));
                if (Failure(state)) note = First(cause, "未收到饮用完成回执");
                if (evidence.Length > 0) note = string.Join(" · ", new[] { evidence, note }.Where(s => s.Length > 0));
                if (state == "completed" && key.Length == 0 && count is not > 0) state = "unconfirmed";
                bool pendingCup = cups.Value.Current is { } active && (cups.Value.Confirmed ?? -1) < active;
                string action = state switch
                {
                    "failed" or "blocked" => pendingCup ? $"第 {cups.Value.Current} 杯未确认" : "饮用气泡水未完成",
                    "completed" => "气泡水饮用完成",
                    "unconfirmed" => "气泡水用量未确认",
                    _ when number > 0 && requested > 0 => $"正在饮用第 {number} / {requested} 杯",
                    _ when requested > 0 => $"准备饮用 {requested} 杯气泡水",
                    _ => "正在饮用气泡水"
                };
                focus = new(state, action, Failure(state) ? First(cause, "未收到饮用完成回执") : "", evidence);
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
        if (focus != null) treeFacts[treeFocus] = treeFacts[treeFocus] with { Focus = focus, Cups = cups };
        return true;
    }
}
