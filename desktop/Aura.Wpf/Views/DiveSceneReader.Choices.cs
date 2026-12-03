using System.Text.Json.Nodes;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class DiveSceneReader
{
    private static string NodeName(string kind) => kind switch
    {
        "vortex" or "adventure" => "莫测漩涡",
        "healing" => "回生空洞",
        "empty" => "空白节点",
        "battle" => "普通战斗",
        "elite_battle" => "精英战斗",
        "boss_battle" => "奇点战斗",
        "shop" => "商店",
        "item" or "reward" => "奖励节点",
        _ => "节点事件"
    };

    private DivePanel? ReadPanel(JsonObject? sample, bool last)
    {
        var prefix = last ? "last_" : "";
        var ev = Get(sample, prefix + "event") as JsonObject;
        var reward = Get(sample, prefix + "reward") as JsonObject;
        // Last receipts can have different owners when successive events share a tile.
        var eventPanel = ev is null ? null : MakePanel(ev, false, null);
        if (reward is null) return eventPanel;
        if (ev is not null && Field(ev, "owner_id") != Field(reward, "owner_id") && !last)
            return eventPanel;
        var context = ev is not null && Field(ev, "owner_id") == Field(reward, "owner_id") ? eventPanel : null;
        var rewardPanel = MakePanel(reward, true, context);
        if (last && eventPanel?.Receipt.Length > 0 && (rewardPanel.Receipt.Length == 0 ||
            Nonnegative(ev, "receipt_sequence") > Nonnegative(reward, "receipt_sequence").GetValueOrDefault(-1)))
            return eventPanel;
        return rewardPanel;
    }

    private DivePanel MakePanel(JsonObject raw, bool reward, DivePanel? parent)
    {
        var subject = Int(raw["id"]);
        var evt = reward ? null : catalog.Entry("events", subject);
        var kind = Field(raw, "kind");
        var state = Field(raw, "state");
        var selected = Ids("selected_ids");
        var confirmed = Ids("confirmed_ids");
        var claimed = Ids("claimed_ids");
        var selectedRows = Ids("selected_indices").ToHashSet();
        var confirmedRows = Ids("confirmed_indices").ToHashSet();
        var selectedCounts = selected.CountBy(id => id).ToDictionary();
        var confirmedCounts = confirmed.CountBy(id => id).ToDictionary();
        var claimedCounts = claimed.CountBy(id => id).ToDictionary();
        var rows = Objects(raw["options"]).ToArray();
        var group = reward ? "rewards" : "options";
        var occurrences = rows.Select(row => Int(row["id"])).OfType<int>().CountBy(id => id).ToDictionary();
        var choices = new List<DiveChoice>();
        var labels = new Dictionary<int, string>();
        foreach (var row in rows)
        {
            if (Int(row["id"]) is not int id || id <= 0) continue;
            var info = catalog.Entry(group, id);
            var name = First(Field(row, "name"), Field(info, "name"), $"{(reward ? "奖励" : "选项")} #{id}");
            var label = Nonnegative(row, "quantity") is > 0 and var count ? $"{name} × {count}" : name;
            labels[id] = name;
            var observedState = Field(row, "state");
            var index = Int(row["index"]);
            bool Matches(Dictionary<int, int> counts, HashSet<int> indices) => counts.TryGetValue(id, out int count) &&
                (occurrences[id] == count || (index.HasValue && indices.Count > 0 ? indices.Contains(index.Value) : observedState == "selected"));
            var selection = Matches(selectedCounts, selectedRows);
            var confirmation = Matches(confirmedCounts, confirmedRows);
            var received = claimedCounts.TryGetValue(id, out int amount) &&
                (occurrences[id] == 1 || occurrences[id] == amount || confirmedCounts.GetValueOrDefault(id) == amount && confirmation);
            var choiceState = received ? "claimed" :
                state == "discarded" && (selection || confirmation) ? "discarded" :
                confirmation ? "confirmed" : selection ? "selected" :
                observedState switch { "disabled" => "disabled", "normal" or "available" => "available", "selected" => "selected", _ => "unknown" };
            choices.Add(new(label, First(Field(row, "description"), Field(info, "description")), choiceState, Field(info, "category")));
        }
        string Labels(IReadOnlyList<int> ids) => string.Join("、", ids.Select(id => labels.GetValueOrDefault(id) ??
            First(Field(catalog.Entry(group, id), "name"), $"{(reward ? "奖励" : "选项")} #{id}")));
        var status = state switch
        {
            "offered" when choices.Count == 0 => "等待读取",
            "offered" => reward && Nonnegative(raw, "required_count") is > 0 and var n ? $"{choices.Count} 选 {n}" : "等待选择",
            "selected" => "已选中",
            "submitted" => "已提交，等待确认",
            "confirmed" when reward && Bool(raw["replacement"]) == true => "奖励栏已满，等待替换或放弃",
            "confirmed" => reward ? "已确认选择，等待领取结果" : "选择已确认",
            "discard_submitted" => "等待确认放弃",
            "discarded" => "已放弃",
            "claimed" => "已领取",
            _ => "等待确认"
        };
        string receipt = state switch
        {
            "discarded" => "已放弃" + (selected.Count > 0 ? "　" + Labels(selected) : "新奖励"),
            _ when claimed.Count > 0 => "已领取　" + Labels(claimed),
            "confirmed" when confirmed.Count > 0 => (reward ? "已确认选择　" : "最终选择　") + Labels(confirmed),
            _ => ""
        };
        var title = reward ? "领取奖励" : First(Field(raw, "name"), Field(evt, "name"), NodeName(kind));
        if (reward && kind == "opening_boon") title = "开局赠礼";
        else if (reward && choices.Count > 0 && choices.All(c => c.Category == "dice")) title = "蕴念骰子";
        else if (reward && choices.Count > 0 && choices.All(c => c.Category == "buff")) title = "推力奖励";
        var body = reward ? string.Join(" · ", new[] { parent?.Title, parent?.Receipt }.Where(s => !string.IsNullOrEmpty(s))) :
            First(Field(raw, "description"), Field(evt, "description"));
        if (reward && Nonnegative(raw, "feedback_id") is > 0 and var feedback && claimed.Count == 0)
        {
            var observed = "奖励反馈　" + Labels([feedback]);
            body = body.Length > 0 ? body + "\n" + observed : observed;
        }
        var identity = string.Join("/", Field(raw, "owner_id"), reward ? "reward" : "event", subject, Field(raw, "panel_key"));
        return new(reward ? "reward" : "event", title, body, status, choices, receipt, identity);

        List<int> Ids(string field) => Entries(raw[field]).Select(Int).OfType<int>().Where(i => i > 0).ToList();
    }
}
