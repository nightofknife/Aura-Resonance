using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Data;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class WitchesStrategyEditor : StackPanel
{
    private const string Route = "route_priority", Book = "book_priority", Upgrade = "upgrade_priority";
    private const string Blocked = "blocked_books", Fire = "flame_priority", Tea = "tea_priority";
    private static readonly Option<long>[] Targets =
    [
        new(20_000_000L, "2000 万"), new(100_000_000L, "1 亿"), new(500_000_000L, "5 亿"),
        new(1_000_000_000L, "10 亿"), new(5_000_000_000L, "50 亿"), new(10_000_000_000L, "100 亿")
    ];

    private readonly Dictionary<string, JsonObject> _presets = new();
    private readonly Dictionary<string, RadioButton> _switches = new();
    private readonly Dictionary<string, IReadOnlyList<Entry>> _catalog = new();
    private readonly Dictionary<string, TextBlock> _summaries = new();
    private readonly TextBlock _hint = Caption();
    private JsonObject _value;
    private JsonObject? _custom;

    private sealed record Entry(string Id, string Name, string Effect, JsonObject Data)
    {
        internal bool Safe => Bool(Data["safe"]) != false;
        internal string Colors => string.Concat(Entries(Data["colors"]).Select(n => Flame(Int(n) ?? 0).Name));
        internal string Label => Data["colors"] is null ? Name : $"{Name} · {Colors}";
    }

    internal WitchesStrategyEditor(string root, JsonNode? config)
    {
        _value = config?.DeepClone() as JsonObject ?? new();
        try
        {
            var profiles = ReadCatalog(root, "data/meta/witches_presets.json");
            var catalog = ReadCatalog(root, "data/meta/witches.json");
            foreach (var row in Objects(profiles["presets"]))
            {
                var id = Field(row, "id");
                if (id.Length == 0 || row["strategy"] is not JsonObject settings ||
                    Field(settings, "preset") != id || !_presets.TryAdd(id, row))
                    throw new InvalidDataException("巡游预设格式不正确。");
            }
            if (!_presets.ContainsKey("balanced"))
                throw new InvalidDataException("缺少智能均衡预设。");
            _catalog[Route] = ReadEntries(profiles["routes"], route: true);
            _catalog[Book] = _catalog[Upgrade] = _catalog[Blocked] = ReadEntries(catalog["books"]);
            _catalog[Fire] = ReadEntries(catalog["flames"]);
            _catalog[Tea] = ReadEntries(catalog["tea"]);
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException or JsonException)
        {
            var warning = Caption("暂时无法编辑巡游策略，已保留原有设置。请检查书林迷津的数据文件。");
            warning.ToolTip = ex.Message;
            Children.Add(Group("巡游策略", warning));
            return;
        }

        var initial = Field(config, "preset");
        _value = Profile(_presets.ContainsKey(initial) ? initial : "balanced");
        if (config is JsonObject saved)
        {
            var current = Collect();
            Merge(current, saved);
            if (!JsonNode.DeepEquals(current, _value))
            {
                current["preset"] = "custom";
                _custom = _value = current;
            }
        }

        var body = Stack();
        var heading = new DockPanel();
        var reset = Button("恢复默认", () => Apply(Profile("balanced")));
        reset.ToolTip = "将全部巡游设置恢复为智能均衡。";
        DockPanel.SetDock(reset, Dock.Right);
        heading.Children.Add(reset);
        var title = Heading("巡游策略");
        title.VerticalAlignment = VerticalAlignment.Center;
        heading.Children.Add(title);
        body.Children.Add(heading);

        var choices = Buttons();
        var group = Guid.NewGuid().ToString("N");
        AutomationProperties.SetName(choices, "策略预设");
        foreach (var key in _presets.Keys.Append("custom"))
        {
            var custom = key == "custom";
            var radio = new RadioButton
            {
                GroupName = group, Content = custom ? "自定义" : Field(_presets[key], "name"),
                ToolTip = custom ? "返回本次编辑的自定义策略" : Field(_presets[key], "description")
            };
            radio.SetResourceReference(StyleProperty, "ToolModeStyle");
            radio.Checked += (_, _) =>
            {
                if (Field(_value, "preset") == key) return;
                var selected = custom ? _custom : Profile(key);
                if (selected is not null) Apply(selected);
            };
            choices.Children.Add(radio);
            _switches[key] = radio;
        }
        body.Children.Add(choices);
        AutomationProperties.SetLiveSetting(_hint, AutomationLiveSetting.Polite);
        body.Children.Add(_hint);
        AddModule(body, Route, "路线事件", "\uE707");
        AddModule(body, Book, "书籍与装帧", "\uE82D");
        AddModule(body, Fire, "火焰组合", "\uE945");
        AddModule(body, Tea, "茶歇增益", "\uE734");
        AddModule(body, "boss", "首领挑战", "\uE7C1");
        Children.Add(Group("", body));
        Present();
    }

    internal event Action? Changed;
    internal JsonObject Collect() => (JsonObject)_value.DeepClone();

    private JsonObject Profile(string id) => (JsonObject)_presets[id]["strategy"]!.DeepClone();

    private static List<Entry> ReadEntries(JsonNode? entries, bool route = false)
    {
        var list = new List<Entry>();
        var ids = new HashSet<string>();
        foreach (var row in Objects(entries))
        {
            var id = Field(row, "id");
            var name = Field(row, "name");
            if (name.Length == 0 || id.Length == 0 || !ids.Add(id) || (!route && Int(row["id"]) is not > 0))
                throw new InvalidDataException("巡游目录条目无效。");
            list.Add(new Entry(id, name, Field(row, "description"), row));
        }
        if (list.Count == 0) throw new InvalidDataException("巡游目录为空。");
        return list;
    }

    private void AddModule(Panel parent, string key, string label, string glyph)
    {
        var button = Button("", () => Edit(key, label));
        button.HorizontalContentAlignment = HorizontalAlignment.Stretch;
        button.Margin = new Thickness(0, 1, 0, 1);
        button.Padding = new Thickness(9, 6, 9, 6);
        AutomationProperties.SetName(button, "编辑" + label);
        var line = new DockPanel();
        var icon = Glyph(glyph);
        icon.SetResourceReference(TextBlock.ForegroundProperty, "AccentBrush");
        icon.Margin = new Thickness(0, 0, 12, 0);
        line.Children.Add(icon);
        var arrow = Glyph("\uE76C");
        arrow.FontSize = 12;
        DockPanel.SetDock(arrow, Dock.Right);
        line.Children.Add(arrow);
        var copy = Stack();
        var name = Text(label, true);
        name.Margin = new Thickness(0);
        copy.Children.Add(name);
        var summary = Caption();
        summary.Margin = new Thickness(0, 2, 9, 0);
        copy.Children.Add(summary);
        _summaries[key] = summary;
        button.SetBinding(AutomationProperties.HelpTextProperty, new Binding(nameof(TextBlock.Text)) { Source = summary });
        line.Children.Add(copy);
        button.Content = line;
        var divider = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Child = button };
        divider.SetResourceReference(Border.BorderBrushProperty, "BorderBrush");
        parent.Children.Add(divider);
    }

    private static TextBlock Glyph(string glyph)
    {
        var text = new TextBlock { Text = glyph, IsHitTestVisible = false };
        text.SetResourceReference(StyleProperty, "ShellGlyphStyle");
        return text;
    }

    private void Apply(JsonObject next)
    {
        if (JsonNode.DeepEquals(next, _value)) return;
        _value = next;
        if (Field(next, "preset") == "custom") _custom = next;
        Present();
        Changed?.Invoke();
    }

    private void Present()
    {
        var selected = Field(_value, "preset");
        _switches["custom"].Visibility = _custom is null ? Visibility.Collapsed : Visibility.Visible;
        _switches[selected].IsChecked = true;
        LiveText(_hint, selected == "custom" ? "按你的优先顺序选择，未指定的项目继续智能判断。"
            : Field(_presets[selected], "description"));
        string Summary(string key, string fallback)
        {
            var names = Entries(_value[key]).Select(Str)
                .Select(id => _catalog[key].FirstOrDefault(item => item.Id == id)?.Label)
                .Where(label => label is not null).ToArray();
            var cap = key == Fire ? 1 : 3;
            return names.Length == 0 ? fallback : string.Join("  →  ", names.Take(cap)) +
                (names.Length > cap ? $" 等 {names.Length} 项" : "");
        }

        LiveText(_summaries[Route], Summary(Route, "综合考虑路线、精力与事件收益"));
        var books = Summary(Book, "智能选书");
        var upgrade = Bool(_value["upgrade_follow_books"]) != false ? "装帧跟随选书" :
            Entries(_value[Upgrade]).Any() ? "独立装帧顺序" : "智能装帧";
        var blocked = Entries(_value[Blocked]).Count();
        var refresh = Bool(_value["free_refresh"]) != false ? "允许免费换书" : "不换书";
        LiveText(_summaries[Book], $"{books} · {upgrade} · {refresh}" + (blocked > 0 ? $" · 禁装 {blocked} 本" : ""));
        LiveText(_summaries[Fire], Summary(Fire, "根据现有火焰比较组合效果"));
        LiveText(_summaries[Tea], Summary(Tea, "优先选择通用回复效果"));
        var boss = Field(_value, "boss_mode") == "target" ? $"达到 {Target(_value).Label} 后停止" : "尽量冲高分";
        LiveText(_summaries["boss"], $"{boss} · 最多 {Int(_value["boss_attempts"]) ?? 3} 次");
    }

    private void Edit(string key, string label)
    {
        var draft = Collect();
        var window = key == "boss" ? Dialog(this, label, 510, 344, 386, 315)
            : Dialog(this, label, 930, 710, 610, 465);
        AutomationProperties.SetIsDialog(window, true);
        var layout = new DockPanel { Margin = new Thickness(14) };
        var footer = Buttons();
        footer.Margin = new Thickness(0, 10, 0, 0);
        footer.HorizontalAlignment = HorizontalAlignment.Right;
        var cancel = Button("取消");
        cancel.IsCancel = true;
        var apply = Button("应用", () => window.DialogResult = true);
        apply.MinWidth = 82;
        apply.SetResourceReference(StyleProperty, "PrimaryButtonStyle");
        footer.Children.Add(cancel);
        footer.Children.Add(apply);
        DockPanel.SetDock(footer, Dock.Bottom);
        layout.Children.Add(footer);
        layout.Children.Add(key switch
        {
            "boss" => BossOptions(draft),
            Book => BookOptions(draft),
            _ => new PriorityPane(key, _catalog[key], draft)
        });
        window.Content = layout;
        if (window.ShowDialog() != true || JsonNode.DeepEquals(draft, _value)) return;
        draft["preset"] = "custom";
        Apply(draft);
    }

    private static Option<long> Target(JsonObject draft)
    {
        long.TryParse(Field(draft, "boss_target"), NumberStyles.Integer, CultureInfo.InvariantCulture, out var value);
        return Targets.FirstOrDefault(t => t.Value == value) ?? Targets[^1];
    }

    private static FrameworkElement BossOptions(JsonObject draft)
    {
        var fields = Stack();
        var attempts = Choice(Enumerable.Range(1, 3).Select(i => new Option<int>(i, $"{i} 次")),
            Int(draft["boss_attempts"]) ?? 3);
        var mode = Choice<string>([new("score", "尽量冲高分"), new("target", "达标即停")], Field(draft, "boss_mode"));
        var target = Choice(Targets, Target(draft).Value);
        var hint = Caption();
        Row(fields, "最多挑战", attempts);
        Row(fields, "挑战方式", mode);
        Row(fields, "本局最高伤害目标", target);
        fields.Children.Add(hint);
        fields.Children.Add(Caption("次数包含第一次挑战，只使用本局剩余的免费挑战机会。"));
        void Explain()
        {
            target.IsEnabled = Pick<string>(mode) == "target";
            hint.Text = target.IsEnabled
                ? $"本局最高伤害达到 {Target(draft).Label} 或用完设定次数后结算。"
                : "尽量提高最高伤害，达到最高奖励档或用完设定次数后结算。";
        }
        Explain();
        attempts.SelectionChanged += (_, _) => draft["boss_attempts"] = Pick<int>(attempts);
        mode.SelectionChanged += (_, _) => { draft["boss_mode"] = Pick<string>(mode); Explain(); };
        target.SelectionChanged += (_, _) => { draft["boss_target"] = Pick<long>(target); Explain(); };
        return Scroll(Group("结算条件", fields));
    }

    private FrameworkElement BookOptions(JsonObject draft)
    {
        var tabs = new TabControl();
        tabs.Resources.MergedDictionaries.Add(new ResourceDictionary
        {
            Source = new Uri("/Aura.Wpf;component/Views/WorkflowControls.xaml", UriKind.Relative)
        });
        tabs.SetResourceReference(StyleProperty, "WorkflowTabsStyle");
        AutomationProperties.SetName(tabs, "书籍策略");
        var follow = Check("装帧顺序跟随优先获取", Bool(draft["upgrade_follow_books"]) != false);
        var refresh = Check("候选较弱时允许免费换书，每格最多一次", Bool(draft["free_refresh"]) != false);
        var acquire = new PriorityPane(Book, _catalog[Book], draft);
        var upgrade = new PriorityPane(Upgrade, _catalog[Upgrade].Where(entry => entry.Safe).ToArray(), draft);
        var blocked = new PriorityPane(Blocked, _catalog[Blocked], draft);
        void Add(string title, PriorityPane list, CheckBox? check = null)
        {
            var layout = new DockPanel();
            if (check is not null)
            {
                DockPanel.SetDock(check, Dock.Top);
                layout.Children.Add(check);
            }
            layout.Children.Add(list);
            tabs.Items.Add(new TabItem { Header = title, Content = layout });
        }
        Add("优先获取", acquire, refresh);
        Add("装帧顺序", upgrade, follow);
        Add("禁止装配", blocked);
        void Sync()
        {
            draft["upgrade_follow_books"] = follow.IsChecked == true;
            draft["free_refresh"] = refresh.IsChecked == true;
            if (tabs.SelectedIndex == 1) upgrade.ShowItems(follow.IsChecked == true);
            else if (tabs.SelectedIndex == 0) acquire.ShowItems();
        }
        follow.Click += (_, _) => Sync();
        refresh.Click += (_, _) => draft["free_refresh"] = refresh.IsChecked == true;
        tabs.SelectionChanged += (_, e) => { if (ReferenceEquals(e.Source, tabs)) Sync(); };
        return tabs;
    }
}
