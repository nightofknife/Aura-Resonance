using System.Collections.Generic;
using System.Text.Json.Nodes;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private static ToolPage BuildPrison()
    {
        var body = Stack();
        var origin = Choice<string>([new("main", "列车主界面"), new("base_city", "云岫桥建筑页"),
            new("profile", "头像菜单"), new("overview", "监狱总览")], "main");
        Row(body, "游戏起始画面", origin);
        var stages = new PrisonStageEditor("admit", "collect_products", "inventory");
        body.Children.Add(stages);
        JsonObject Inputs() => new() { ["start_page"] = Pick<string>(origin), ["stages"] = stages.ReadStages() };
        return new ToolPage("整顿中心经营", Scroll(body), new ToolAction("开始经营", PrisonRef, "run", Inputs, "正在执行监狱经营任务……"));
    }

    private static Report PrisonReport(JsonObject receipt, string framework, string failure)
    {
        if (framework == "cancelled") return new Report("cancelled", "监狱经营已取消", failure);
        var details = new List<(string, string)>();
        foreach (var row in Objects(receipt["results"]))
        {
            var op = Field(row, "operation");
            var stage = Get(row, "result");
            var label = PrisonStageEditor.LabelFor(op);
            details.Add((label, First(Field(stage, "reason"), Field(stage, "status"))));
        }
        var ok = framework == "success" && failure.Length == 0 && Bool(receipt["success"]) == true;
        return new Report(ok ? "success" : "failed", ok ? "监狱经营已完成" : "监狱经营已中止",
            First(failure, Field(receipt, "reason")), Groups: [new DetailGroup("各环节结果", details)]);
    }
}
