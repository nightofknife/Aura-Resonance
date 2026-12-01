using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed class PrisonStageEditor : StackPanel
{
    private static readonly (string Key, string Label, string Example)[] Operations =
    [
        ("capture", "限额抓捕", """{"route_id":"","max_sweeps":1,"warrant_budget":1}"""),
        ("inspect_people", "查看人员状态", "{}"),
        ("admit", "办理入住", "{}"),
        ("facility", "管理设施", """{"room_name":"财务中心","operation":"inspect"}"""),
        ("procurement", "原料采购", """{"target_products":[],"max_starts":0,"max_claims":0}"""),
        ("collect_raw", "领取原料", """{"room_name":"植物纤维原料车间"}"""),
        ("maintain_raw", "维护四间原料车间", "{}"),
        ("staff", "成品车间补人", """{"room_name":"1号生产车间"}"""),
        ("collect_products", "领取成品", "{}"),
        ("schedule", "安排成品生产", """{"room_name":"1号生产车间","recipe":"","duration_hours":8}"""),
        ("verify_production", "核对开工工位", """{"room_name":"1号生产车间","recipe":"牛仔裤","duration_hours":2,"slots":[{"row":1,"column":1}]}"""),
        ("read_orders", "查看普通订单", "{}"),
        ("deliver_orders", "交付普通订单", """{"allowed_products":[],"reserve_quantities":{},"max_deliveries":1}"""),
        ("weekly_orders", "管理周订单", """{"target_products":[],"accept_orders":false,"deliver_batches":0,"claim_rewards":false}"""),
        ("inventory", "盘点可见成品", "{}"),
        ("withdraw", "成品取货到列车", """{"goods":[],"quantity_threshold":1}""")
    ];

    private static readonly JsonSerializerOptions Pretty = new(JsonSerializerOptions.Default)
    {
        WriteIndented = true, Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };

    private readonly TextBox editor = new()
    {
        AcceptsReturn = true, MinLines = 6, MaxLines = 16, MinWidth = 260, TextWrapping = TextWrapping.Wrap,
        VerticalScrollBarVisibility = ScrollBarVisibility.Auto
    };

    internal event Action? Changed;
    internal static string LabelFor(string key) => Operations.FirstOrDefault(item => item.Key == key).Label ?? key;

    internal PrisonStageEditor(params string[] initial)
    {
        var operation = Choice(Operations.Select(item => new Option<string>(item.Key, item.Label)), "admit");
        Row(this, "经营环节", operation);
        AutomationProperties.SetName(editor, "监狱经营执行顺序与参数");
        var example = new JsonArray(initial.Select(key => (JsonNode)new JsonObject { ["operation"] = key }).ToArray());
        SetDraft(example);
        var note = Caption("");
        var buttons = Buttons();
        buttons.Children.Add(Button("加入执行顺序", () =>
        {
            try
            {
                var stages = ReadStages(allowEmpty: true);
                var item = Operations.First(value => value.Key == Pick<string>(operation));
                if (item.Key == "capture" && stages.Any(value => Field(value, "operation") == "capture"))
                    throw new InvalidOperationException("执行顺序中已有抓捕环节。");
                var stage = new JsonObject { ["operation"] = item.Key };
                if (item.Example != "{}") stage["inputs"] = JsonNode.Parse(item.Example);
                if (item.Key == "capture") stages.Insert(0, stage);
                else stages.Add(stage);
                SetDraft(stages);
            }
            catch (InvalidOperationException ex) { note.Text = ex.Message; }
        }));
        buttons.Children.Add(Button("载入示例", () => SetDraft(example)));
        Children.Add(buttons);
        Children.Add(Text("执行顺序与参数", true));
        Children.Add(editor);
        Children.Add(note);
        Children.Add(Caption("按数组顺序执行。可编辑参数、调整顺序或删除环节。取货需要列车停在云岫桥。"));
        editor.TextChanged += (_, _) => { note.Text = ""; Changed?.Invoke(); };
    }

    internal void SetDraft(JsonArray stages) => editor.Text = stages.ToJsonString(Pretty);

    internal JsonArray ReadStages(bool allowEmpty = false)
    {
        JsonArray stages;
        try
        {
            stages = JsonNode.Parse(editor.Text) as JsonArray
                ?? throw new InvalidOperationException("经营环节必须是 JSON 数组。");
            if (stages.Count == 0 && !allowEmpty)
                throw new InvalidOperationException("自定义经营至少需要一个环节。");
            for (var index = 0; index < stages.Count; index++)
            {
                if (stages[index] is not JsonObject row ||
                    row.Any(entry => entry.Key is not ("operation" or "inputs")) ||
                    row["operation"] is not JsonValue name || !name.TryGetValue<string>(out var key) ||
                    !Operations.Any(item => item.Key == key) ||
                    (row.ContainsKey("inputs") && row["inputs"] is not JsonObject))
                    throw new InvalidOperationException($"第 {index + 1} 个环节需要有效的 operation，参数须放在 inputs 对象中。");
                if (key == "capture" && index != 0)
                    throw new InvalidOperationException("抓捕须放在执行顺序的首位。");
            }
        }
        catch (JsonException ex) { throw new InvalidOperationException($"经营环节的 JSON 无效：{ex.Message}", ex); }
        catch (ArgumentException ex) { throw new InvalidOperationException($"经营环节中有重复字段：{ex.Message}", ex); }
        return stages;
    }
}
