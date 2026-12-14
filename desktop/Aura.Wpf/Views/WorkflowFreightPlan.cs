using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;
using static Aura.Wpf.FreightProgress;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private void RenderRuntimePlan()
    {
        PlanPanel.Children.Clear();
        if (!freightProgress.HasPlan)
        {
            var empty = Label("货运完成规划后，采用的方案将显示在这里。");
            empty.SetResourceReference(StyleProperty, "CaptionStyle");
            PlanPanel.Children.Add(empty);
            return;
        }
        var summary = freightProgress.Summary;
        var jiaozi = IsJiaozi(summary);
        var route = Objects(freightProgress.Route).ToArray();
        var market = Text(summary["market_source"]);
        var adopted = freightProgress.PlanAdopted;
        var badge = summary["committed_segment"] is JsonObject ? "本段已确定" : "已采用";
        if (route.Length > 0 && Int(summary["visit_offset"], -1) == route.Length && Flag(summary["success"]))
            badge = "行程已完成";
        var marketLabel = market switch { "fallback_cache" => " · 缓存行情", "fresh_cache" => " · 间隔内行情", _ => "" };
        var header = Label(adopted ? badge + marketLabel : "无可执行方案", true);
        header.Margin = new Thickness(0, 0, 0, 4);
        header.SetResourceReference(TextBlock.ForegroundProperty, adopted ? "SuccessBrush" : "WarningBrush");
        PlanPanel.Children.Add(header);
        if (adopted && freightProgress.Revision > 0)
            PlanPanel.Children.Add(Label($"当前路线版本 {freightProgress.Revision}"));
        var notes = new List<string>
        {
            Text(summary["trade_mode"]) switch { "fixed" => "固定线路", "free" => "不定线路", _ => "货运" },
            jiaozi ? "交子优先 · 返程采购已扣除，客运另计。金额按行情估算，实际收支可能超出预算。" :
                "预计净收益已扣除买入税和卖出利润税。收益与疲劳为规划值。"
        };
        if (jiaozi && summary["allow_empty_return"] != null)
            notes.Add(Flag(summary["allow_empty_return"]) ? "允许空货舱返程" : "不允许空货舱返程");
        var recycling = Object(summary["rubbish_recycling_plan"]);
        if (recycling["city_name"] != null)
        {
            var label = Text(summary["rubbish_recycling_status"]) switch
            {
                "" => "计划回收站", "sold" => "已回收", "empty" => "站内无垃圾", _ => "未完成"
            };
            notes.Add($"垃圾回收 · {label}（{Text(recycling["city_name"])}）");
        }
        var reposition = summary["reposition"] as JsonObject ?? freightProgress.Reposition;
        if (Flag(reposition["required"])) notes.Add($"先定位到线路起点，预计疲劳 {Amount(reposition["expected_fatigue"])}（已计入总疲劳）");
        if (!jiaozi && Text(summary["planning_status"]) == "target_unreachable")
            notes.Add($"目标不可达，收益缺口 {Amount(summary["target_gap"])}");
        if (Text(summary["planning_status"]) == "rubbish_recycling_unreachable")
            notes.Add("当前疲劳预算不支持「倒一次垃圾」。");
        if (Text(summary["trade_mode"]) == "fixed")
            notes.Add($"预计完整 {Int(summary["completed_circuits"])} 圈，尾圈 {Int(summary["partial_circuit_legs"])} 段；预算内最后到达城市清仓。");
        if (Text(summary["reason"]) is { Length: > 0 } reason)
            notes.Add(jiaozi && RuntimeText(reason) is { Length: > 0 } message ? message : reason);
        if (EstimateNote(summary) is { Length: > 0 } estimate) notes.Add(estimate);
        if (Formation(summary) is { Length: > 0 } formation) notes.Add("本段编组 · " + formation);
        if (PlannedWater(summary) is { Length: > 0 } water) notes.Add("气泡水 · " + water);
        var warning = freightProgress.MarketWarning();
        if (warning.Length > 0)
        {
            var label = Label(warning);
            label.SetResourceReference(TextBlock.ForegroundProperty, "WarningBrush");
            PlanPanel.Children.Add(label);
        }
        foreach (var note in notes) PlanPanel.Children.Add(Label(note));

        var totalFatigue = Int(summary["expected_fatigue_used"]);
        var remaining = Int(summary["remaining_expected_fatigue"]);
        var combined = summary["expected_combined_profit"];
        var ratio = totalFatigue > 0 && TryAmount(combined ?? summary["expected_profit"], out var profit)
            ? $"{profit / totalFatigue:N2} / 疲劳" : "—";
        if (jiaozi)
        {
            PlanPanel.Children.Add(Label(JiaoziBalance(summary), true));
            PlanPanel.Children.Add(Label($"预计采购支出 · 铁盟币 {Amount(summary["expected_iron_spent"])} · 交子 {Amount(summary["expected_jiaozi_spent"])}"));
            if (summary["expected_passenger_revenue"] != null)
                PlanPanel.Children.Add(Label($"预计客运收入（另计） {Amount(summary["expected_passenger_revenue"])}"));
            if (summary["target_jiaozi"] != null)
            {
                var status = Flag(summary["jiaozi_target_reached"]) ? "预计达标" :
                    $"预计缺口 {Amount(summary["jiaozi_target_gap"])}";
                PlanPanel.Children.Add(Label($"目标净增 {Amount(summary["target_jiaozi"])} 交子 · {status}"));
            }
        }
        else if (combined != null)
        {
            PlanPanel.Children.Add(Label($"预计客货合计 {Amount(combined)} · {ratio}", true));
            PlanPanel.Children.Add(Label($"货运净收益 {Amount(summary["expected_profit"])} · 预计客运收入 {Amount(summary["expected_passenger_revenue"])}"));
        }
        else PlanPanel.Children.Add(Label($"预计净收益 {Amount(summary["expected_profit"])} · {ratio}", true));
        var fatigue = summary["remaining_expected_fatigue"] != null && summary["expected_fatigue_used"] != null
            ? $"{totalFatigue:N0} / {totalFatigue + remaining:N0}" : Amount(summary["expected_fatigue_used"]);
        PlanPanel.Children.Add(Label($"预计疲劳 {fatigue} · 剩余 {Amount(summary["remaining_expected_fatigue"])}"));
        PlanPanel.Children.Add(Label($"进货书 {Amount(summary["books_used"])} · 协商砍价 {Amount(summary["full_bargain_count"])} / 抬价 {Amount(summary["full_raise_count"])}"));
        if (!jiaozi && Int(summary["books_used"]) > 0 && summary["average_book_profit"] != null)
            PlanPanel.Children.Add(Label($"平均每本进货书收益 {Amount(summary["average_book_profit"])}"));
        var passenger = PassengerSummary(Object(summary["passenger"]));
        if (passenger.Length > 0) PlanPanel.Children.Add(Label(passenger));

        if (route.Length == 0)
        {
            return;
        }
        var path = route.Select(leg => Text(leg["to_city"], "下一城市")).Prepend(Text(route[0]["from_city"], "起点"));
        PlanPanel.Children.Add(Label($"路线 · {route.Length} 航段 / {route.Length + 1} 站次", true));
        PlanPanel.Children.Add(Label(string.Join(" → ", path)));
        for (int i = 0; i < route.Length; i++)
        {
            var leg = route[i];
            var card = new StackPanel();
            var scope = LegScope(summary, i);
            var heading = Label($"{(scope.Length > 0 ? scope + " · " : "")}{i + 1}. {Text(leg["from_city"], "—")} → {Text(leg["to_city"], "—")}", true);
            heading.Margin = new Thickness(0, 0, 0, 3);
            card.Children.Add(heading);
            card.Children.Add(Label(jiaozi ? JiaoziBalance(leg) : $"预计净收益  {Amount(leg["expected_profit"])}"));
            var goods = Objects(leg["buys"]).Select(product =>
            {
                var name = First(Text(product["product_name"]), Text(product["name"]), Text(product["product_id"]));
                return name.Length > 0 && product["quantity"] != null ? $"{name} ×{Text(product["quantity"])}" : name;
            }).Where(x => x.Length > 0).ToArray();
            if (goods.Length == 0) goods = Keys(leg["buy_products"]).ToArray();
            var action = jiaozi ? JiaoziLegLabel(leg, goods.Length > 0) : "计划买入";
            card.Children.Add(Label(goods.Length > 0 ? $"{action} · {string.Join("、", goods)}" : jiaozi ? action : "仅迁移"));
            var negotiations = new List<string>();
            if (Flag(leg["bargain_to_cap"])) negotiations.Add("买入砍价");
            if (Flag(leg["raise_to_cap"])) negotiations.Add("到站抬价");
            var bookLimit = summary["book_limit_per_stop"] != null ? $" / 单站上限 {Amount(summary["book_limit_per_stop"])}" : "";
            card.Children.Add(Label($"疲劳 {Amount(leg["expected_fatigue_cost"])} · 进货书 {Int(leg["books_used"])}{bookLimit} · {string.Join(" / ", negotiations.DefaultIfEmpty("无需协商"))}"));
            if (leg["settlement"] is JsonObject settlement && settlement.Count > 0)
            {
                var buyCurrency = jiaozi ? (Text(leg["from_city_id"]) == "21" ? "交子" : "铁盟币") : "";
                var sellCurrency = jiaozi ? (Text(leg["to_city_id"]) == "21" ? "交子" : "铁盟币") : "";
                var net = jiaozi ? "" : $"\n预计净收益 {Amount(settlement["net_profit"])}";
                card.Children.Add(Label($"预计结算（未实测）\n买入支出 {Amount(settlement["buy_total"])}{buyCurrency}（含买入税 {Amount(settlement["buy_tax"])}）\n" +
                    $"卖出到账 {Amount(settlement["sell_total"])}{sellCurrency}（扣卖出利润税 {Amount(settlement["sell_tax"])}）\n" +
                    $"计税利润 {Amount(settlement["taxable_profit"])}{sellCurrency}{net}"));
            }
            if (leg.ContainsKey("is_full_load") && !Flag(leg["is_full_load"]) && goods.Length > 0)
            {
                var note = Text(leg["book_stop_reason"]) switch
                {
                    "per_stop_book_limit" when summary["book_limit_per_stop"] != null &&
                        Int(leg["books_used"]) == Int(summary["book_limit_per_stop"]) => "已达单站用书上限，本段未满仓。",
                    "total_book_budget" => "整趟用书额度不足，本段未满仓。",
                    "book_waste_limit" => "再用一本会超过浪费上限，本段未满仓。",
                    "global_book_allocation" => "用书按整趟总额度分配，本段未满仓。",
                    _ => ""
                };
                if (note.Length > 0) card.Children.Add(Label(note));
            }
            var border = new Border { Child = card, Margin = new Thickness(0, 4, 0, 4), Padding = new Thickness(10, 6, 10, 6) };
            border.SetResourceReference(StyleProperty, "InsetStyle");
            PlanPanel.Children.Add(border);
        }
    }

    private static string PassengerSummary(JsonObject passenger)
    {
        if (passenger.Count == 0 || !Flag(passenger["enabled"], true)) return "";
        var lines = new List<string> { "附加客运" };
        var startup = Object(passenger["startup"]);
        if (startup["occupied_seats"] != null && startup["seat_capacity"] != null)
        {
            var label = Int(passenger["startup_visit_index"]) > 0 ? "到站客舱" : "开局客舱";
            lines.Add($"{label} {Amount(startup["occupied_seats"])} / {Amount(startup["seat_capacity"])} 座已占用");
        }
        var inventory = passenger["inventory"] ?? passenger["inventory_remaining"] ?? startup["flyers_remaining"];
        var max = passenger["max_flyers"];
        var used = passenger["consumed"] ?? passenger["flyers_used"];
        var remaining = passenger["remaining_target"];
        if (passenger.ContainsKey("max_flyers"))
        {
            var limit = max == null ? "本趟传单上限按客运等级自动计算" : $"本趟传单上限 {Amount(max)} 张";
            if (passenger["min_trip_revenue"] != null)
                limit += $" · 单次收益下限 {Amount(passenger["min_trip_revenue"])}";
            lines.Add(limit);
            if (used != null)
            {
                var balance = remaining == null && max != null ? Math.Max(0, Int(max) - Int(used)).ToString("N0") : Amount(remaining);
                lines.Add($"传单已用 {Amount(used)} 张 · 剩余额度 {balance} 张 · 库存 {Amount(inventory)} 张");
            }
            else if (inventory != null) lines.Add($"传单库存 {Amount(inventory)} 张");
        }
        else
        {
            var target = passenger["target"] ?? passenger["flyer_target"];
            if (used != null) lines.Add($"传单实际消耗 {Amount(used)} / 目标 {Amount(target)} · 剩余目标 {Amount(remaining)} · 库存 {Amount(inventory)}");
            else if (passenger["expected_flyers_used"] != null)
                lines.Add($"传单预计消耗 {Amount(passenger["expected_flyers_used"])} / 目标 {Amount(target)} · 库存按目标量假设");
        }
        if (passenger["expected_revenue"] != null) lines.Add($"客运预计收入 {Amount(passenger["expected_revenue"])}");
        if (Flag(passenger["revenue_reading_enabled"], true) &&
            new[] { "ticket_revenue", "extra_revenue", "total_revenue" }.Any(passenger.ContainsKey))
            lines.Add($"已结算票款 {Amount(passenger["ticket_revenue"])} · 额外收入 {Amount(passenger["extra_revenue"])} · 合计 {Amount(passenger["total_revenue"])}");
        var destination = DestinationText(passenger);
        if (destination.Length > 0) lines.Add(destination + "，中途不补客、不分批下客。");
        var attention = PassengerAttention(passenger, false);
        if (attention.Length > 0) lines.Add(attention);
        var reason = PassengerReason(Text(passenger["stop_reason"]));
        if (reason.Length > 0) lines.Add(reason);
        foreach (var trip in Objects(passenger["trips"] ?? passenger["planned_trips"]))
        {
            var from = First(Text(trip["from_city"]), Text(trip["from_city_id"]));
            var to = First(Text(trip["to_city"]), Text(trip["to_city_id"]));
            if (from.Length > 0 || to.Length > 0)
                lines.Add($"{First(from, "?")} → {First(to, "?")} · 预计用券 {Amount(trip["expected_flyers_used"])} 张 · 预计收入 {Amount(trip["expected_revenue"])}");
        }
        return string.Join("\n", lines);
    }

    private static string PassengerAttention(JsonObject passenger, bool stopped)
    {
        var destination = passenger["loaded_destination"];
        if (destination == null || (!stopped && !Flag(passenger["requires_manual_completion"]))) return "";
        string name = destination is JsonObject obj
            ? First(Text(obj["city_name"]), Text(obj["to_city"]), Text(obj["city_id"]), "原定目的地")
            : Text(destination, "原定目的地");
        var state = Text(Object(destination)["state"]) == "submitted_unknown"
            ? "派发已提交，可能已载客" : "当前仍有未结清乘客";
        return $"{state}；目的地 {name}，需要人工确认并完成当前客运，勿重复揽客。";
    }

    private static bool TryAmount(JsonNode? value, out decimal number) =>
        decimal.TryParse(Text(value), NumberStyles.Float, CultureInfo.InvariantCulture, out number);

    private static string Amount(JsonNode? value, string fallback = "—") =>
        TryAmount(value, out var amount) ? amount.ToString("#,0.##", CultureInfo.CurrentCulture) : Text(value, fallback);
}
