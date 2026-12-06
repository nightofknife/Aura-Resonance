using System.Text.Json.Nodes;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private const string IslandRestockRef = "tasks:island_decoration_pc.yaml:restock_island_decoration_pc";
    private const string IslandRecycleRef = "tasks:island_decoration_pc.yaml:recycle_island_decoration_pc";

    private static string IslandName(int number) => number == 1 ? "主岛" : $"副岛 {number - 1}";

    private ToolPage BuildIslandDecoration(JsonNode? saved)
    {
        var body = Stack();
        var preset = Choice<string>([new("non_garbage", "非垃圾流"), new("garbage", "垃圾流")],
            Field(saved, "preset") == "garbage" ? "garbage" : "non_garbage");
        Row(body, "装修方案", preset);

        var selected = saved?["islands"] is JsonArray values
            ? Entries(values).Select(Int).OfType<int>().ToHashSet()
            : Enumerable.Range(1, 6).ToHashSet();
        var islands = new WrapPanel();
        var boxes = Enumerable.Range(1, 6).Select(number => Check(IslandName(number), selected.Contains(number))).ToArray();
        foreach (var box in boxes)
            islands.Children.Add(box);
        Row(body, "铺设范围", islands);
        body.Children.Add(Caption("仅在已开放且勾选的岛补货和铺设。库存不足时仍会铺设现有家具。"));

        var recycle = Check("启用一键回收");
        body.Children.Add(recycle);
        body.Children.Add(Caption("出售仓库中未列入所选方案且商店接受回收的家具。"));

        int[] Selected() => Enumerable.Range(1, boxes.Length).Where(number => boxes[number - 1].IsChecked == true).ToArray();
        bool CanRestock() => boxes.Any(box => box.IsChecked == true);
        bool CanRecycle() => recycle.IsChecked == true;
        JsonObject Options() => new() { ["preset"] = Pick<string>(preset), ["islands"] = ArrayOf(Selected()) };
        JsonObject RecycleOptions()
        {
            var options = Options();
            options["recycle_enabled"] = recycle.IsChecked == true;
            return options;
        }
        void SettingsChanged()
        {
            QueueConfig(Island, Options);
            RefreshActions();
        }

        preset.SelectionChanged += (_, _) => SettingsChanged();
        foreach (var box in boxes)
        {
            box.Checked += (_, _) => SettingsChanged();
            box.Unchecked += (_, _) => SettingsChanged();
        }
        recycle.Checked += (_, _) => RefreshActions();
        recycle.Unchecked += (_, _) => RefreshActions();

        return new ToolPage("蜃息岛装修", Scroll(body),
            new ToolAction("补货并铺设", IslandRestockRef, "restock", Options, "正在补货并铺设可用家具……", Valid: CanRestock),
            new ToolAction("一键回收", IslandRecycleRef, "recycle", RecycleOptions, "正在按实例核对并回收……", Valid: CanRecycle));
    }

    private async Task StartIslandActionAsync(int index)
    {
        if (!CanRun || _selected != Island || !_pages.TryGetValue(Island, out var page) ||
            page.Actions[index].Valid?.Invoke() != true)
            return;
        ChangeMode(index, animate: false);
        await StartAsync(Island, page.Action, PointerNavigation);
    }

    private static Report IslandReport(string mode, JsonObject receipt, string framework, string failure)
    {
        var recycle = mode == "recycle";
        var operation = recycle ? "回收" : "补货与铺设";
        if (framework == "cancelled")
            return new Report("cancelled", operation + "已取消", failure);

        var finished = framework == "success" && Bool(receipt["success"]) == true;
        var headline = !finished ? operation + "已停止" : Field(receipt, "status") switch
        {
            "partial" => "已铺设可用家具，仍有缺口",
            "nothing_to_do" => "没有已开放的所选岛屿",
            _ => operation + "完成",
        };
        var reason = First(failure, Field(receipt, "message"), Field(receipt, "reason"));
        var facts = new List<(string, string)>();
        var groups = new List<DetailGroup>();
        if (receipt.ContainsKey("rows"))
        {
            if (!recycle)
            {
                var islandLabels = Entries(receipt["islands"]).Select(Int).OfType<int>().Select(IslandName);
                facts.Add(("本次岛屿", First(string.Join("、", islandLabels), "无")));
                var skipped = Entries(receipt["skipped_islands"]).Select(Int).OfType<int>().Select(IslandName).ToArray();
                if (skipped.Length > 0)
                    facts.Add(("未开放", string.Join("、", skipped)));
                var completed = Objects(receipt["arrangements"]).ToArray();
                facts.Add(("已就位", completed.Sum(room => Entries(room["placed"]).Count()) + " 件"));
                var rooms = Objects(receipt["preparation"]).Concat(completed).ToArray();
                facts.Add(("已移位原生设施", rooms.Sum(room => Entries(room["moved"]).Count()) + " 件"));
                facts.Add(("已收回仓库", rooms.Sum(room => Entries(room["stored"]).Count()) + " 件"));

                var roomDetails = rooms.GroupBy(room => Int(room["island"])).Select(group =>
                {
                    var arranged = completed.FirstOrDefault(room => Int(room["island"]) == group.Key);
                    var placed = Entries(arranged?["placed"]).Count();
                    var moved = group.Sum(room => Entries(room["moved"]).Count());
                    var stored = group.Sum(room => Entries(room["stored"]).Count());
                    var gaps = Objects((arranged ?? group.Last())["missing"])
                        .GroupBy(item => First(Field(item, "message"), Field(item, "reason")))
                        .Select(items => $"{items.Key} {items.Sum(item => Int(item["quantity"]) ?? 0)} 件");
                    var counts = $"就位 {placed} · 移位 {moved} · 回仓 {stored}";
                    var applied = group.Where(room => Field(room, "status") == "applied").ToArray();
                    if (applied.Length > 0 && applied.All(room => Bool(room["save_verified"]) == true))
                        counts += " · 已应用并核对";
                    return (IslandName(group.Key.GetValueOrDefault()), string.Join(" · ", new[] { counts }.Concat(gaps)));
                }).ToList();
                if (roomDetails.Count > 0)
                    groups.Add(new DetailGroup("逐岛结果", roomDetails));
            }
            facts.Add((recycle ? "已回收" : "已买入", Display(receipt[recycle ? "sold" : "bought"]) + " 件"));
            var wallet = receipt["wallet_delta"];
            facts.Add(("铁盟币变动", NumericText(Get(wallet, "gold"))));
            facts.Add(("资材券变动", NumericText(Get(wallet, "vouchers"))));
        }
        if (Field(receipt, "request_id") is { Length: > 0 } requestId)
            facts.Add(("待核对请求", requestId));
        if (Int(receipt["placement_operation_id"]) is int operationId)
            facts.Add(("待核对装修保存", operationId.ToString()));
        var details = Objects(receipt["rows"]).Select(row =>
        {
            var amounts = recycle
                ? $"已回收 {Display(row["sold"])} · 剩余 {Display(row["remaining"])}"
                : $"目标 {Display(row["target"])} · 已购 {Display(row["bought"])} · 缺 {Display(row["remaining"])}";
            var message = First(Field(row, "message"), Field(row, "reason"));
            return (Field(row, "name"), message.Length > 0 ? amounts + " · " + message : amounts);
        }).ToList();
        if (details.Count > 0)
            groups.Add(new DetailGroup("家具明细", details));
        return new Report(finished ? "success" : "failed", headline, reason, facts,
            Groups: groups.Count > 0 ? groups : null);
    }
}
