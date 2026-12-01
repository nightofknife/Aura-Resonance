using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed class IndependentDivePolicies
{
    private static readonly (string Key, string Label)[] Operations =
        [("revive", "队员复苏"), ("intensify", "推力强化"), ("awake", "觉醒升构"), ("recruit", "队员招募")];

    private sealed record IntervalRow(FrameworkElement Container, CheckBox Enabled, IntegerBox Limit,
        ComboBox? Order, CheckBox? RecommendedOnly, ComboBox? Mode, IntegerBox? Level, Button Up, Button Down, TextBlock Rank);

    private sealed record EventOption(int Id, JsonObject Raw, string Variant)
    {
        internal bool Supported => Bool(Raw["blocked"]) != true
            && (Bool(Raw["supported"]) != false || Raw["battle_level"] is not null);
    }

    private readonly string _root;
    private readonly FrameworkElement _owner;
    private readonly Dictionary<string, IntervalRow> _operations = new();
    private readonly StackPanel _rows = Stack();
    private readonly List<string> _order;
    private readonly CheckBox _fill;
    private readonly CheckBox _fixedParty;
    private readonly CheckBox _buy;
    private readonly CheckBox _recommended;
    private readonly ComboBox _shopOrder;
    private readonly IntegerBox _shopLimit;
    private readonly TextBlock _eventSummary = Caption();
    private JsonArray _eventPolicy;
    private Dictionary<string, List<EventOption>>? _groups;

    internal IndependentDivePolicies(Panel parent, string root, FrameworkElement owner, JsonNode? config, Action changed)
    {
        _root = root;
        _owner = owner;
        var interval = Get(config, "interval_policy");
        var order = Entries(Get(interval, "order")).Select(Str).ToArray();
        var operationKeys = Operations.Select(operation => operation.Key).ToHashSet(StringComparer.Ordinal);
        _order = order.Length == operationKeys.Count && operationKeys.SetEquals(order)
            ? order.ToList() : Operations.Select(operation => operation.Key).ToList();

        var intervalContent = Stack();
        intervalContent.Children.Add(Text("操作优先级", true));
        intervalContent.Children.Add(Text("按顺位从上到下执行，跳过未勾选的操作。"));
        intervalContent.Children.Add(_rows);
        foreach (var (key, label) in Operations)
        {
            var saved = Get(interval, key);
            var body = Stack();
            var top = Buttons();
            var rank = Caption();
            rank.Margin = new Thickness(0, 5, 7, 0);
            var enabled = Check(label, Bool(Get(saved, "enabled")) ?? true);
            top.Children.Add(rank);
            top.Children.Add(enabled);
            var up = Button("上移", () => MoveOperation(key, -1, changed));
            var down = Button("下移", () => MoveOperation(key, 1, changed));
            up.ToolTip = "提高" + label + "的优先级";
            down.ToolTip = "降低" + label + "的优先级";
            AutomationProperties.SetName(up, (string)up.ToolTip);
            AutomationProperties.SetName(down, (string)down.ToolTip);
            top.Children.Add(up);
            top.Children.Add(down);
            body.Children.Add(top);
            var limit = new IntegerBox("本次上限", 0, int.MaxValue, Int(Get(saved, "limit")) ?? 0);
            Row(body, "本次上限（0 不限）", limit);
            ComboBox? purchaseOrder = null;
            CheckBox? recommended = null;
            ComboBox? mode = null;
            IntegerBox? maxLevel = null;
            if (key == "intensify")
            {
                recommended = Check("只选择推荐推力", Bool(Get(saved, "recommended_only")) ?? true);
                body.Children.Add(recommended);
                ObserveCheck(recommended, changed);
            }
            if (key is "intensify" or "recruit")
            {
                var prefix = key == "intensify" ? "价格" : "等级";
                purchaseOrder = SortOrder(prefix, Field(saved, "order"));
                Row(body, key == "intensify" ? "购买顺序" : "招募顺序", purchaseOrder);
                purchaseOrder.SelectionChanged += (_, _) => changed();
            }
            if (key == "awake")
            {
                mode = Choice(new Option<string>[] { new("focused", "优先升级"), new("even", "平铺升级") }, Field(saved, "mode"));
                maxLevel = new IntegerBox("目标觉醒等级", 1, 5, Int(Get(saved, "max_level")) ?? 5);
                Row(body, "升构方式", mode);
                Row(body, "目标觉醒等级", maxLevel);
                mode.SelectionChanged += (_, _) => changed();
                maxLevel.Changed += changed;
            }
            ObserveCheck(enabled, changed);
            limit.Changed += changed;
            var container = new Border { BorderThickness = new Thickness(0, 0, 0, 1), Padding = new Thickness(3), Child = body };
            container.SetResourceReference(Border.BorderBrushProperty, "BorderBrush");
            _operations.Add(key, new IntervalRow(container, enabled, limit, purchaseOrder, recommended, mode, maxLevel, up, down, rank));
        }
        ShowOrder();

        var party = Buttons();
        _fill = Check("候补补员", Bool(Get(interval, "fill_party")) ?? true);
        _fill.ToolTip = "出战位有空缺时，按稀有度从高到低使用本局已有的存活候补。";
        _fixedParty = Check("一队打到死", Bool(Get(interval, "fixed_party")) ?? false);
        _fixedParty.ToolTip = "固定原始出战队伍。若无法通过复苏维持原阵容，结算并重开。";
        party.Children.Add(_fill);
        party.Children.Add(_fixedParty);
        intervalContent.Children.Add(Group("出战队伍设置", party));
        parent.Children.Add(Group("位面间隙设置", intervalContent));
        ObserveCheck(_fill, changed);
        ObserveCheck(_fixedParty, changed);

        var shop = Get(config, "shop_policy");
        var shopContent = Stack();
        var shopFields = Stack();
        _buy = Check("允许商店购买", Bool(Get(shop, "enabled")) ?? true);
        _recommended = Check("只买推荐商品", Bool(Get(shop, "recommended_only")) ?? true);
        _shopOrder = SortOrder("价格", Field(shop, "order"));
        _shopLimit = new IntegerBox("单次进店购买上限", 0, int.MaxValue, Int(Get(shop, "limit")) ?? 0);
        shopContent.Children.Add(_buy);
        shopContent.Children.Add(shopFields);
        shopFields.Children.Add(_recommended);
        Row(shopFields, "购买顺序", _shopOrder);
        Row(shopFields, "单次进店购买上限（0 不限）", _shopLimit);
        shopFields.IsEnabled = _buy.IsChecked == true;
        ObserveCheck(_buy, () =>
        {
            shopFields.IsEnabled = _buy.IsChecked == true;
            changed();
        });
        ObserveCheck(_recommended, changed);
        _shopOrder.SelectionChanged += (_, _) => changed();
        _shopLimit.Changed += changed;
        parent.Children.Add(Group("商店设置", shopContent));

        _eventPolicy = Get(config, "event_option_policy") is JsonArray savedEvents ? (JsonArray)savedEvents.DeepClone() : new JsonArray();
        var eventContent = Stack();
        eventContent.Children.Add(Button("编辑事件选项…", () =>
        {
            if (EditEvents())
                changed();
        }));
        eventContent.Children.Add(_eventSummary);
        UpdateEventSummary();
        parent.Children.Add(Group("事件选项优先级", eventContent));
    }

    internal JsonObject Collect()
    {
        var intervals = new JsonObject
        {
            ["order"] = ArrayOf(_order), ["fill_party"] = _fill.IsChecked == true, ["fixed_party"] = _fixedParty.IsChecked == true
        };
        foreach (var (key, row) in _operations)
        {
            var settings = new JsonObject { ["enabled"] = row.Enabled.IsChecked == true, ["limit"] = row.Limit.Value };
            if (row.Order is not null)
                settings["order"] = Pick<string>(row.Order);
            if (row.RecommendedOnly is not null)
                settings["recommended_only"] = row.RecommendedOnly.IsChecked == true;
            if (row.Mode is not null && row.Level is not null)
            {
                settings["mode"] = Pick<string>(row.Mode);
                settings["max_level"] = row.Level.Value;
            }
            intervals[key] = settings;
        }
        return new JsonObject
        {
            ["interval_policy"] = intervals,
            ["shop_policy"] = new JsonObject
            {
                ["enabled"] = _buy.IsChecked == true, ["recommended_only"] = _recommended.IsChecked == true,
                ["order"] = Pick<string>(_shopOrder), ["limit"] = _shopLimit.Value
            },
            ["event_option_policy"] = _eventPolicy.DeepClone()
        };
    }

    private static ComboBox SortOrder(string prefix, string value) =>
        Choice(new Option<string>[] { new("low", prefix + "从低到高"), new("high", prefix + "从高到低") }, value);

    private static void ObserveCheck(CheckBox check, Action changed)
    {
        check.Checked += (_, _) => changed();
        check.Unchecked += (_, _) => changed();
    }

    private void ShowOrder()
    {
        _rows.Children.Clear();
        for (var index = 0; index < _order.Count; index++)
        {
            var operation = _operations[_order[index]];
            operation.Rank.Text = $"第 {index + 1} 顺位";
            operation.Up.IsEnabled = index > 0;
            operation.Down.IsEnabled = index < _order.Count - 1;
            _rows.Children.Add(operation.Container);
        }
    }

    private void MoveOperation(string key, int offset, Action changed)
    {
        var index = _order.IndexOf(key);
        var next = index + offset;
        if (next < 0 || next >= _order.Count)
            return;
        var operation = _operations[key];
        var moveButton = offset < 0 ? operation.Up : operation.Down;
        var hadFocus = moveButton.IsKeyboardFocused;
        (_order[index], _order[next]) = (_order[next], _order[index]);
        ShowOrder();
        if (hadFocus)
            (moveButton.IsEnabled ? moveButton : offset < 0 ? operation.Down : operation.Up).Focus();
        changed();
    }

    private void UpdateEventSummary() => _eventSummary.Text = _eventPolicy.Count > 0
        ? $"已自定义 {_eventPolicy.Count} 个事件" : "使用默认顺序";

    private bool EditEvents()
    {
        Dictionary<string, List<EventOption>> groups;
        try
        {
            groups = _groups ??= ReadEvents(_root);
            if (groups.Count == 0)
                throw new InvalidDataException("事件目录为空。");
        }
        catch (Exception error) when (error is IOException or InvalidDataException or JsonException or UnauthorizedAccessException or ArgumentException)
        {
            MessageBox.Show(Window.GetWindow(_owner), "无法读取识海事件目录：" + error.Message,
                "事件选项优先级", MessageBoxButton.OK, MessageBoxImage.Warning);
            return false;
        }

        var policy = new Dictionary<string, (List<int> Order, HashSet<int> Disabled)>(StringComparer.Ordinal);
        foreach (var entry in Objects(_eventPolicy))
        {
            var name = Field(entry, "name");
            if (name.Length > 0)
                policy[name] = (Ids(entry["order"]).ToList(), Ids(entry["disabled"]).ToHashSet());
        }

        var window = Dialog(_owner, "识海事件选项优先级", 840, 550, 480, 350);
        var layout = new DockPanel { Margin = new Thickness(12) };
        var top = Stack();
        var eventSelect = Choice(groups.Keys.Select(name => new Option<string>(name, name)), groups.Keys.First());
        var mode = Caption();
        Row(top, "事件", eventSelect);
        top.Children.Add(mode);
        top.Children.Add(Caption("按列表顺序选择第一个已允许且可用的选项。"));
        DockPanel.SetDock(top, Dock.Top);
        layout.Children.Add(top);

        var all = new ListBox { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        AutomationProperties.SetName(all, "事件选项优先级");
        ScrollViewer.SetHorizontalScrollBarVisibility(all, ScrollBarVisibility.Disabled);
        var bar = Buttons();
        var up = Button("上移");
        var down = Button("下移");
        var reset = Button("恢复默认");
        AutomationProperties.SetName(up, "提高所选事件选项的优先级");
        AutomationProperties.SetName(down, "降低所选事件选项的优先级");
        AutomationProperties.SetName(reset, "恢复此事件的默认选项顺序");
        up.Click += (_, _) => Move(-1);
        down.Click += (_, _) => Move(1);
        reset.Click += (_, _) =>
        {
            policy.Remove(Pick<string>(eventSelect));
            Populate();
        };
        var save = Button("保存", () => window.DialogResult = true);
        save.SetResourceReference(FrameworkElement.StyleProperty, "PrimaryButtonStyle");
        save.IsDefault = true;
        bar.Children.Add(up);
        bar.Children.Add(down);
        bar.Children.Add(reset);
        bar.Children.Add(save);
        var cancel = Button("取消");
        cancel.IsCancel = true;
        bar.Children.Add(cancel);
        DockPanel.SetDock(bar, Dock.Bottom);
        layout.Children.Add(bar);
        layout.Children.Add(all);

        (List<int> Order, HashSet<int> Disabled) GetPolicy(string name)
        {
            if (!policy.TryGetValue(name, out var entry))
            {
                entry = ([], []);
                policy[name] = entry;
            }
            return entry;
        }

        void SyncButtons()
        {
            var index = all.SelectedIndex;
            up.IsEnabled = index > 0;
            down.IsEnabled = index >= 0 && index < all.Items.Count - 1;
            reset.IsEnabled = policy.TryGetValue(Pick<string>(eventSelect), out var entry) &&
                (entry.Order.Count > 0 || entry.Disabled.Count > 0);
        }

        void Populate()
        {
            var name = Pick<string>(eventSelect);
            policy.TryGetValue(name, out var saved);
            var order = saved.Order ?? [];
            var disabled = saved.Disabled ?? [];
            var options = groups[name].OrderBy(option =>
            {
                var rank = order.IndexOf(option.Id);
                return rank >= 0 ? rank : order.Count;
            }).ToArray();
            mode.Text = order.Count > 0 ? "自定义顺序" : "默认顺序";
            all.Items.Clear();
            for (var index = 0; index < options.Length; index++)
            {
                var option = options[index];
                var optionTitle = First(Field(option.Raw, "title"), option.Id.ToString());
                var row = new DockPanel { Margin = new Thickness(3) };
                var allowed = Check($"{index + 1}   允许", option.Supported && !disabled.Contains(option.Id));
                allowed.MinWidth = 80;
                allowed.IsEnabled = option.Supported;
                AutomationProperties.SetName(allowed, "允许选项 " + optionTitle);
                void ChangeAllowed()
                {
                    var entry = GetPolicy(name);
                    if (allowed.IsChecked == true)
                        entry.Disabled.Remove(option.Id);
                    else
                        entry.Disabled.Add(option.Id);
                    SyncButtons();
                }
                ObserveCheck(allowed, ChangeAllowed);
                DockPanel.SetDock(allowed, Dock.Left);
                row.Children.Add(allowed);
                var detail = Stack();
                detail.Children.Add(Text(optionTitle, true));
                detail.Children.Add(Text(First(Field(option.Raw, "description"), "—")));
                if (option.Variant.Length > 0)
                    detail.Children.Add(Caption(option.Variant));
                if (!option.Supported)
                {
                    var reason = Bool(option.Raw["blocked"]) == true ? "行动规则限制"
                        : First(string.Join("、", Entries(option.Raw["unsupported_reasons"]).Select(Str)), "尚未适配");
                    var warning = Text("不可用：" + reason);
                    warning.SetResourceReference(TextBlock.ForegroundProperty, "WarningBrush");
                    detail.Children.Add(warning);
                }
                row.Children.Add(detail);
                var item = new ListBoxItem { Tag = option.Id, Content = row, HorizontalContentAlignment = HorizontalAlignment.Stretch };
                AutomationProperties.SetName(item, $"第 {index + 1} 项，{optionTitle}");
                all.Items.Add(item);
            }
            SyncButtons();
        }

        void Move(int offset)
        {
            var index = all.SelectedIndex;
            var next = index + offset;
            if (index < 0 || next < 0 || next >= all.Items.Count)
                return;
            var moveButton = offset < 0 ? up : down;
            var hadFocus = moveButton.IsKeyboardFocused;
            var order = all.Items.Cast<ListBoxItem>().Select(item => (int)item.Tag).ToList();
            (order[index], order[next]) = (order[next], order[index]);
            var name = Pick<string>(eventSelect);
            policy[name] = (order, GetPolicy(name).Disabled);
            Populate();
            all.SelectedIndex = next;
            all.ScrollIntoView(all.SelectedItem);
            if (hadFocus)
                (moveButton.IsEnabled ? moveButton : offset < 0 ? down : up).Focus();
        }

        eventSelect.SelectionChanged += (_, _) => Populate();
        all.SelectionChanged += (_, _) => SyncButtons();
        Populate();
        window.Content = layout;
        if (window.ShowDialog() != true)
            return false;
        _eventPolicy = new JsonArray(policy.Where(pair => pair.Value.Order.Count > 0 || pair.Value.Disabled.Count > 0)
            .Select(pair => (JsonNode?)new JsonObject
            {
                ["name"] = pair.Key, ["order"] = ArrayOf(pair.Value.Order),
                ["disabled"] = ArrayOf(pair.Value.Disabled.Order())
            }).ToArray());
        UpdateEventSummary();
        return true;
    }

    private static IEnumerable<int> Ids(JsonNode? array) =>
        Entries(array).Select(Int).OfType<int>().Where(id => id > 0).Distinct();

    private static Dictionary<string, List<EventOption>> ReadEvents(string root)
    {
        var events = new Dictionary<int, JsonObject>();
        var options = new Dictionary<int, JsonObject>();
        var groups = new Dictionary<string, List<int>>(StringComparer.Ordinal);
        foreach (var relative in new[] { "data/deep_dive_events/healing.json", "data/deep_dive_vortex/catalog.json" })
        {
            var catalog = ReadCatalog(root, relative);
            foreach (var option in Objects(catalog["options"]))
                if (Int(option["id"]) is { } id)
                    options[id] = option;
            foreach (var page in Objects(catalog["events"]))
            {
                if (Int(page["id"]) is not { } pageId || Field(page, "name") is not { Length: > 0 } name)
                    continue;
                events[pageId] = page;
                if (!groups.TryGetValue(name, out var pages))
                    groups.Add(name, pages = []);
                pages.Add(pageId);
            }
        }

        var result = new Dictionary<string, List<EventOption>>(StringComparer.Ordinal);
        foreach (var (name, initial) in groups)
        {
            var pending = new Queue<int>(initial);
            var visited = new HashSet<int>();
            var rows = new Dictionary<int, EventOption>();
            while (pending.TryDequeue(out var page))
            {
                if (!visited.Add(page))
                    continue;
                var data = events[page];
                var candidates = Ids(data["options"]).Where(options.ContainsKey)
                    .Select(id => new EventOption(id, options[id], Field(data, "variant"))).ToArray();
                foreach (var option in Rank(candidates))
                {
                    rows.TryAdd(option.Id, option);
                    if (Int(option.Raw["next_event_id"]) is { } next && events.ContainsKey(next) && !visited.Contains(next))
                        pending.Enqueue(next);
                }
            }
            result[name] = rows.Values.ToList();
        }
        return result;
    }

    private static IEnumerable<EventOption> Rank(EventOption[] options)
    {
        var ranked = options.Select((option, index) => (Option: option, Index: index, Score: Classify(option.Raw)))
            .Where(candidate => candidate.Option.Supported).ToList();
        while (ranked.Count > 0)
        {
            var preferred = ranked.OrderBy(candidate => candidate.Score.Tier)
                .ThenBy(candidate => candidate.Score.Tier is 0 or 4 ? Int(candidate.Option.Raw["priority"]) ?? 10 : 0)
                .ThenBy(candidate => candidate.Index).First();
            if (preferred.Score.Resource.Length > 0)
            {
                var tier = preferred.Score.Tier;
                var resource = preferred.Score.Resource;
                preferred = ranked.Where(candidate => candidate.Score.Tier == tier && candidate.Score.Resource == resource)
                    .OrderBy(candidate => candidate.Score.Cost).ThenBy(candidate => candidate.Index).First();
            }
            ranked.Remove(preferred);
            yield return preferred.Option;
        }
        foreach (var option in options.Where(option => !option.Supported))
            yield return option;
    }

    private static (int Tier, string Resource, double Cost) Classify(JsonObject option)
    {
        if (option["effects"] is not JsonArray effects)
            return (4, "", 0);
        if (effects.Count == 0)
            return (1, "", 0);
        var rows = Objects(effects).ToArray();
        if (rows.Any(row => Field(row, "orderType") == "Level"))
            return (3, "", 0);
        var followup = false;
        var costs = new List<(string Resource, double Value)>();
        foreach (var effect in rows)
        {
            var type = Field(effect, "orderType");
            var parameter = Number(effect["param"]) ?? 0;
            switch (type)
            {
                case "Event" when option["next_event_id"] is not null && Field(option, "next_event_id") == Field(effect, "eventId"):
                    followup = true;
                    break;
                case "Recover":
                    if (parameter < 0)
                        costs.Add(("hp", -parameter));
                    break;
                case "LoseEquip": costs.Add(("dice", parameter)); break;
                case "LoseBuff": costs.Add(("thrust", parameter)); break;
                case "Discard":
                    costs.AddRange(Objects(effect["discardList"]).Select(item => ("item:" + Field(item, "id"), Number(item["num"]) ?? 0)));
                    break;
                case "Reward" or "Intensify": break;
                default: return (4, "", 0);
            }
        }
        if (costs.Count == 0 && !followup)
            return (0, "", 0);
        if (followup || costs.Select(cost => cost.Resource).Distinct(StringComparer.Ordinal).Count() != 1)
            return (2, "", 0);
        return (2, costs[0].Resource, costs.Sum(cost => cost.Value));
    }
}
