using System.Collections.Generic;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private ToolPage BuildPrison(JsonNode? config)
    {
        if (Field(config, "load_error") is { Length: > 0 } error)
            throw new InvalidOperationException(error);
        var body = Stack();
        var origin = Choice<string>([new("main", "列车主界面"), new("base_city", "云岫桥建筑页"),
            new("profile", "头像菜单"), new("overview", "监狱总览")], "main");
        Row(body, "游戏起始画面", origin);
        var mode = Choice<string>([new("management", "日常经营目标"), new("custom", "自定义环节")],
            Field(config, "prison_mode"));
        Row(body, "经营方式", mode);
        var policy = Get(config, "prison_management");
        var daily = Stack();
        var goals = new Dictionary<string, CheckBox>
        {
            ["collect_products"] = Check("收取生产车间成品", Bool(Get(policy, "collect_products")) ?? true),
            ["read_orders"] = Check("查看普通订单", Bool(Get(policy, "read_orders")) ?? true),
            ["inventory"] = Check("读取当前可见库存", Bool(Get(policy, "inventory")) ?? true)
        };
        foreach (var check in goals.Values) daily.Children.Add(check);
        var limit = WorkflowUi.Field(First(Field(policy, "max_deliveries"), "0"));
        Row(daily, "普通订单交付上限（0 表示不交付）", limit);
        daily.Children.Add(Caption("勾选允许交付的商品，右侧填写交付后要保留的数量。"));
        var stock = new ListBox { Height = 238, HorizontalContentAlignment = HorizontalAlignment.Stretch };
        var rules = new Dictionary<string, (CheckBox Allow, TextBox Reserve)>();
        var allowed = Entries(Get(policy, "allowed_products")).Select(Str).ToHashSet();
        var reserves = Get(policy, "reserve_quantities");
        var catalog = WorkflowUi.Catalog(_session, "reforming_order_visual_pc.json");
        foreach (var (name, _) in WorkflowUi.Object(catalog["normal_requirements"]))
        {
            var check = Check(name, allowed.Contains(name));
            var field = WorkflowUi.Field(First(Field(reserves, name), "0"));
            field.Width = 82;
            AutomationProperties.SetName(field, $"{name}保留量");
            var row = new DockPanel();
            DockPanel.SetDock(field, Dock.Right);
            row.Children.Add(field);
            row.Children.Add(check);
            stock.Items.Add(row);
            rules[name] = (check, field);
        }
        daily.Children.Add(stock);
        body.Children.Add(daily);
        var stages = new PrisonStageEditor("inventory");
        if (Get(config, "prison_stages") is JsonArray saved) stages.SetDraft(saved);
        body.Children.Add(stages);

        JsonObject ReadDaily()
        {
            if (!int.TryParse(limit.Text, out var max) || max is < 0 or > 100)
                throw new InvalidOperationException("普通订单交付上限必须是 0～100 的整数。");
            var names = new JsonArray();
            var keep = new JsonObject();
            foreach (var (name, fields) in rules)
            {
                if (fields.Allow.IsChecked == true) names.Add(name);
                if (!long.TryParse(fields.Reserve.Text, out var count) || count < 0)
                    throw new InvalidOperationException($"{name}的保留量必须为非负整数。");
                if (count > 0) keep[name] = count;
            }
            if (max > 0 && names.Count == 0)
                throw new InvalidOperationException("交付普通订单前，请选择至少一种允许交付的商品。");
            if (max == 0 && !goals.Values.Any(toggle => toggle.IsChecked == true))
                throw new InvalidOperationException("整顿中心至少需要启用一项目标。");
            var data = new JsonObject { ["max_deliveries"] = max, ["allowed_products"] = names, ["reserve_quantities"] = keep };
            foreach (var (key, check) in goals) data[key] = check.IsChecked == true;
            return data;
        }

        bool Custom() => Pick<string>(mode) == "custom";
        void SetMode()
        {
            daily.Visibility = Custom() ? Visibility.Collapsed : Visibility.Visible;
            stages.Visibility = Custom() ? Visibility.Visible : Visibility.Collapsed;
        }
        // Keep both valid drafts if the user switches modes before autosave.
        var drafts = new JsonObject();
        void Edited() => QueueConfig(Prison, () =>
        {
            if (Custom()) drafts["prison_stages"] = stages.ReadStages();
            else drafts["prison_management"] = ReadDaily();
            drafts["prison_mode"] = Pick<string>(mode);
            return (JsonObject)drafts.DeepClone();
        });
        SetMode();
        mode.SelectionChanged += (_, _) => { SetMode(); Edited(); };
        stages.Changed += Edited;
        foreach (var check in goals.Values) check.Click += (_, _) => Edited();
        foreach (var (check, field) in rules.Values)
        {
            check.Click += (_, _) => Edited();
            field.TextChanged += (_, _) => Edited();
        }
        limit.TextChanged += (_, _) => Edited();
        JsonObject Inputs() => new()
        {
            ["start_page"] = Pick<string>(origin),
            [Custom() ? "stages" : "management"] = Custom() ? stages.ReadStages() : ReadDaily()
        };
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
