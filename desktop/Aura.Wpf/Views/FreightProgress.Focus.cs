using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed record FreightFocusSummary(string State, string Action, string Detail, string Evidence);

internal sealed partial class FreightProgress
{
    private FreightFocusSummary DescribeFocus(ProgressTreeSnapshot tree, string runtime)
    {
        var id = tree.ActiveNodeId;
        var target = FindNode(tree.Nodes, id);
        if (target == null) return new("waiting", "等待货运任务", "", "");
        var state = Failure(runtime) || Stop(runtime) || runtime == "disconnected" ? runtime : target.State;
        var fact = treeFacts.GetValueOrDefault(id);
        if (fact?.Focus is { } receipt && target.State == fact.State &&
            (!(Failure(state) || Stop(state) || state == "disconnected") || receipt.State == state)) return receipt;

        string key = id[(id.LastIndexOf('/') + 1)..];
        string label = id == FinishId ? "货运" : target.Label;
        if (Failure(state))
        {
            string reason = Failure(fact?.State ?? "") || id == FinishId ? target.Detail : "";
            return new(state, label + (state == "blocked" ? "受阻" : "失败"), reason, "");
        }
        if (Stop(state) || state == "disconnected")
            return new(state, state switch
            {
                "stopping" => "正在停止货运", "cancelled" => "货运已取消", "stopped" => "货运已停止",
                "disconnected" => "货运连接中断", _ => "货运等待确认"
            }, Stop(fact?.State ?? "") ? target.Detail : "", "");
        if (id == FinishId && state is "completed" or "skipped")
        {
            bool preview = Text(Summary["request_kind"]) == "preview" || Yes(Summary["preview"]);
            return new(state, preview ? "路线试算完成" : state == "completed" ? "货运已完成" : "本次未执行货运路线",
                "", "");
        }
        if (state == "unconfirmed") return new(state, label + "未确认", target.Detail, "");
        if (state == "skipped") return new(state, "已跳过" + label, target.Detail, "");
        if (state == "completed")
        {
            string completed = key switch
            {
                "startup_profile" => "开局个人数据已刷新", "carriages" => "车厢盘点完成",
                "city" => "已识别当前城市", "market" => "市场行情已就绪", "planning" => "路线规划完成",
                "arrival" or "travel.wait_arrival" => "已确认到站", "buy.confirming" => "已确认买入",
                "sell.confirming" => "已确认售出", _ when label.StartsWith("已") || label.EndsWith("完成") => label,
                _ => label + "完成"
            };
            return new(state, completed, "", key is "startup_profile" or "carriages" or "city" or "buy.confirming" or "sell.confirming" ? target.Detail : "");
        }
        if (state == "running" && (id.StartsWith("freight/leg/") || id.StartsWith(RepositionId + "/")) &&
            label.Split(" → ", StringSplitOptions.None) is [var from, var to])
            return new(state, RuntimeSegment is { DepartureConfirmed: true } segment && segment.From == from && segment.To == to
                ? $"正在从{from}前往{to}" : $"准备从{from}前往{to}", "", "");
        string action = state is "waiting" or "preview" or "not_started" ? label : key switch
        {
            "startup_profile" => "正在刷新开局个人数据", "carriages" => "正在盘点车厢",
            "preparation" => "正在准备货运", "target" => "正在准备游戏窗口", "city" => "正在识别当前城市",
            "market" => "正在刷新市场", "planning" => "正在规划路线", "passenger_startup" => "正在检查客舱与传单",
            "arrival" => "正在确认到站", "travel.wait_arrival" => "正在等待到站",
            _ when label.StartsWith("等待") || label.StartsWith("正在") => label,
            _ => "正在" + label
        };
        bool beforeRoute = id == PreparationId || id == PendingRouteId || id.StartsWith(PreparationId + "/", StringComparison.Ordinal);
        return new(state, action, beforeRoute && !HasPlan ? "路线待规划" : "", "");
    }

    private static FreightFocusSummary? DescribeTravel(string key, string state, JsonObject detail)
    {
        if (Failure(state) || Stop(state)) return null;
        return key switch
        {
            "travel.destination" => new(state, state == "completed" ? "已选定目的地" : "正在选择目的地", "", Text(detail["to_city_name"])),
            "travel.departure_confirming" when Yes(detail["confirmed"]) => new(state, "已确认出发", "",
                Text(detail["gate_state"]) == "trailer_departed" ? "拖车已发车" : ""),
            "travel.departure_confirming" => new(state, "等待确认出发", "", ""),
            "travel.road_visible" when Yes(detail["horn_observed"]) => new(state, "已确认行车", "", "已识别行车界面"),
            "travel.road_visible" => new("unconfirmed", "行车状态未确认", "未收到行车界面回执", ""),
            "travel.wait_arrival" when state == "running" => new(state, "正在等待到站",
                Yes(detail["departure_confirmed"]) ? "" : "出发尚未单独确认", ""),
            "travel.trailer" when state == "skipped" => new(state, "改为普通发车", "拖车额度已用完", ""),
            "travel.trailer" when state == "running" => new(state, "正在申请拖车", "", ""),
            _ => null
        };
    }

    private static ProgressTreeNode? FindNode(IReadOnlyList<ProgressTreeNode> nodes, string id)
    {
        foreach (var node in nodes)
        {
            if (node.Id == id) return node;
            // Collapsed skipped groups own the original IDs of their children.
            if (node.Children.Count > 0 && (Below(id, node.Id) || node.Id.EndsWith("/skipped-group", StringComparison.Ordinal)) &&
                FindNode(node.Children, id) is { } match) return match;
        }
        return null;
    }
}
