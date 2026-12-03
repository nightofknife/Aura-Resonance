using System.Text.Json.Nodes;
using Aura.Wpf;

internal static partial class ProgressIntegrity
{
    private static void CheckFocusReceipts(List<JsonObject> events)
    {
        FreightFocusSummary After(JsonObject original, Action<JsonObject>? change = null)
        {
            var model = Before(events, original);
            var packet = Copy(original);
            change?.Invoke(packet);
            Require(model.Apply(packet, false), "focus fixture rejected");
            return model.TreeSnapshot(model.State).FreightSummary!;
        }

        var market = After(events.First(e => Is(e, "market", "started")));
        Require(market.Action == "正在刷新市场" && market.Detail == "路线待规划" && market.Evidence == "", "unmeasured planning progress");

        var submit = events.First(e => Is(e, "passenger_recruit", "submitted"));
        var debit = events.First(e => Is(e, "passenger_recruit", "completed"));
        var model = Before(events, submit);
        model.Apply(submit, false);
        var receiptPending = model.TreeSnapshot("running");
        Require(receiptPending.FreightSummary is { Action: "等待核实传单扣除", Evidence: "已提交揽客请求" }, "submission fabricated a net debit");
        model.Apply(debit, false);
        var settled = model.TreeSnapshot("running");
        Require(settled.FreightSummary is { State: "completed", Action: "揽客完成", Evidence: "实际扣除 70 张传单" }, "missing net debit");
        Require(Node(model, receiptPending.ActiveNodeId).Detail == "已提交揽客请求", "submission kept stale waiting wording");
        Require(receiptPending.FreightSummary!.Action == "等待核实传单扣除", "retained snapshot changed after the debit");
        var invalid = After(debit, e => { Data(e)["recruitment"]!["flyers_before"] = 69; Data(e)["recruitment"]!["flyers_remaining"] = -1; });
        Require(invalid is { State: "unconfirmed", Evidence: "" }, "invalid balance was converted to a debit");

        var payment = events.First(e => Is(e, "passenger_settlement", "completed"));
        var unread = After(payment, e => Data(e)["settlement"]!["expected_ticket_revenue"] = 999_999);
        Require(unread is { State: "completed", Action: "客运结算完成", Evidence: "票款未读取" }, "predicted fare mistaken for actual revenue");
        foreach (int fare in new[] { 0, 120 })
            Require(After(payment, e => Data(e)["settlement"]!["revenue"] = new JsonObject { ["ticket_revenue"] = fare }).Evidence == $"实收票款 {fare}", "lost a measured fare");
        Require(After(payment, e => Data(e)["settlement"]!["success"] = false) is { State: "unconfirmed", Evidence: "" }, "unconfirmed settlement received a fare");

        var journey = events.First(e => Is(e, "travel", "started"));
        Require(After(journey).Action == $"准备从{Payload(journey)["from_city"]}前往{Payload(journey)["to_city"]}", "route name replaced the departure action");
        var gate = events.First(e => Str(Data(e)["operation"], "key") == "travel.departure_confirming" &&
            Str(Data(e)["operation"], "state") == "progress");
        Require(After(gate).Action == "等待确认出发", "assumed departure marked confirmed");
        var road = events.First(e => Str(Data(e)["operation"], "key") == "travel.road_visible");
        Require(After(road).Action == "已确认行车", "road visibility lost");
        Require(After(road, e => Data(e)["operation"]!["detail"]!["horn_observed"] = false).State == "unconfirmed", "no road evidence was accepted");

        var second = events.First(e => Is(e, "sparkling_water", "progress") && (int?)Data(e)["operation"]?["detail"]?["number"] == 2);
        var cups = Before(events, second);
        cups.Apply(second, false);
        Require(cups.TreeSnapshot("running").FreightSummary is { Action: "正在饮用第 2 / 3 杯", Evidence: "" }, "starting a cup implied it was consumed");
        var failure = Copy(second);
        SetSequence(failure, Sequence(second) + 1);
        Payload(failure)["state"] = "failed";
        Data(failure).Remove("operation");
        Data(failure)["result"] = new JsonObject { ["sparkling_water"] = new JsonObject
            { ["requested_count"] = 3, ["completed_count"] = 1, ["reason"] = "sparkling_water_capture_failed" } };
        Require(cups.Apply(failure, false), "recovery failure rejected");
        Require(cups.TreeSnapshot("failed").FreightSummary is
            { State: "failed", Action: "第 2 杯未确认", Detail: "未能读取气泡水界面", Evidence: "已确认 1 杯" }, "failure detail or confirmed cup count lost");
        var outer = Copy(failure);
        SetSequence(outer, Sequence(failure) + 1);
        Payload(outer)["stage"] = "task";
        Payload(outer)["data"] = new JsonObject { ["reason"] = "water_failed" };
        cups.Apply(outer, false);
        Require(cups.TreeSnapshot("failed").FreightSummary is { Action: "第 2 杯未确认", Evidence: "已确认 1 杯" }, "outer failure replaced the actual cup receipt");
    }
}
