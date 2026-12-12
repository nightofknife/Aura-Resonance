using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

/// <summary>Display an observed run. Changing the view never sends a game action.</summary>
internal sealed partial class WitchesSceneView : Border
{
    private const string Accent = "SupportAccentBrush";
    private readonly Dictionary<int, JsonObject> _catalog = new();
    private readonly UniformGrid _metrics = new() { Rows = 1 };
    private readonly StackPanel _now = Stack(), _picture = Stack(), _recent = Stack();
    private readonly Dictionary<string, RadioButton> _views = new();
    private readonly CheckBox _follow = Check("跟随决策", true);
    private readonly Grid _body = new();
    private readonly StackPanel _info = Stack();
    private JsonObject _sample = new(), _data = new(), _decision = new();
    private string _view = "route";
    private bool _updating, _wide, _narrow;
    private int? _review;

    internal WitchesSceneView(string root)
    {
        try
        {
            var catalog = ReadCatalog(root, "data/meta/witches.json");
            foreach (var key in new[] { "books", "flames", "tea" })
                foreach (var item in Objects(catalog[key]))
                    if (Int(item["id"]) is int id) _catalog[id] = item;
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException or JsonException)
        {
            // The progress event includes names. The local catalog adds descriptions and icons.
        }
        AutomationProperties.SetName(this, "书林迷津实时决策");
        SetResourceReference(StyleProperty, "PanelStyle");
        Padding = new Thickness(0);
        CornerRadius = new CornerRadius(9);
        var content = Stack();
        Child = content;
        content.Children.Add(_metrics);
        var tabs = Buttons();
        tabs.Margin = new Thickness(12, 10, 10, 6);
        var group = Guid.NewGuid().ToString("N");
        foreach (var (key, title) in new[] { ("route", "路线"), ("book", "书板"), ("flame", "火焰"), ("boss", "首领") })
        {
            var option = new RadioButton { Content = title, GroupName = group, IsChecked = key == _view };
            option.SetResourceReference(StyleProperty, "ToolModeStyle");
            option.Click += (_, _) =>
            {
                _follow.IsChecked = false;
                _review = null;
                Show(key);
            };
            _views[key] = option;
            tabs.Children.Add(option);
        }
        _follow.Margin = new Thickness(10, 0, 0, 0);
        _follow.Checked += (_, _) => { if (!_updating) { _review = null; Show(ActiveView()); } };
        tabs.Children.Add(_follow);
        content.Children.Add(tabs);
        _body.Margin = new Thickness(12, 0, 12, 10);
        _body.Children.Add(_picture);
        _body.Children.Add(_info);
        _info.Children.Add(_now);
        _info.Children.Add(_recent);
        AutomationProperties.SetLiveSetting(_now, AutomationLiveSetting.Polite);
        content.Children.Add(_body);
        LayoutPanels();
        SizeChanged += (_, e) =>
        {
            if (!e.WidthChanged) return;
            var wide = e.NewSize.Width >= 785;
            var narrow = e.NewSize.Width < 540;
            if (_wide == wide && _narrow == narrow) return;
            _wide = wide;
            _narrow = narrow;
            LayoutPanels();
            if (_data.Count > 0) Show(_view);
        };
    }

    private void LayoutPanels()
    {
        _body.RowDefinitions.Clear();
        _body.ColumnDefinitions.Clear();
        _body.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        _body.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        _body.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        if (_wide)
            _body.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(.61, GridUnitType.Star) });
        Grid.SetColumn(_info, _wide ? 1 : 0);
        Grid.SetRow(_info, _wide ? 0 : 1);
        _info.Margin = _wide ? new Thickness(12, 0, 0, 0) : new Thickness(0, 9, 0, 0);
        _metrics.Rows = _narrow ? 2 : 1;
    }

    internal void Present(JsonObject? sample, string state)
    {
        Visibility = sample?["parade"] is JsonObject ? Visibility.Visible : Visibility.Collapsed;
        if (sample?["parade"] is not JsonObject data)
        {
            _sample = new();
            return;
        }
        var reset = _sample.Count == 0 || Field(sample, "cid") != Field(_sample, "cid")
                    || Int(sample["run_index"]) != Int(_sample["run_index"]);
        var changed = reset || !JsonNode.DeepEquals(_sample["decision"], sample["decision"]);
        var redraw = changed || !JsonNode.DeepEquals(data, _data) || sample["boss_times"]?.ToString() != _sample["boss_times"]?.ToString()
                     || !JsonNode.DeepEquals(sample["damage"], _sample["damage"]);
        _data = data;
        _sample = sample;
        _decision = sample["decision"] as JsonObject ?? new();
        if (reset)
        {
            _updating = true;
            _review = null;
            _follow.IsChecked = true;
            _updating = false;
        }
        _metrics.Children.Clear();
        void Metric(string label, string value, bool accent = false)
        {
            var col = Stack();
            col.Children.Add(Label(label, small: true));
            col.Children.Add(Label(value, bold: true, accent: accent, size: 17));
            _metrics.Children.Add(Tile(col, padding: 8, radius: 0, fill: accent ? "WorkflowSummaryBrush" : "ShellNavigationBrush"));
        }
        string Value(string key) => Display(sample[key]);
        Metric("当前层", $"{Value("floor")} / 20", true);
        Metric("行动点", Value("stamina"));
        Metric("精力", Value("energy"));
        Metric("书页", Value("coin"));
        Metric("装配 / 藏书", $"{Value("equipped")} / {Value("books")}");
        Metric("剩余许可", Value("tickets"));
        if (redraw) Show(_follow.IsChecked == true ? ActiveView() : _view);
        if (changed && state == "running" && !reset)
            SurfaceMotion.Reveal(_now);
    }

    private string ActiveView() => Field(_decision, "kind") switch
    {
        "book" => "book", "flame" => "flame", "boss" => "boss", _ => "route"
    };

    private void Show(string view)
    {
        _view = view;
        _views[view].IsChecked = true;
        _picture.Children.Clear();
        _now.Children.Clear();
        _recent.Children.Clear();
        switch (view)
        {
            case "book": DrawBooks(); break;
            case "flame": DrawFlames(); break;
            case "boss": DrawBoss(); break;
            default: DrawRoute(); break;
        }
        if (view != "flame") _picture.Children.Add(Flames(_data["seals"], _data["flame_effect"]));
        DrawDecision();
    }

    private void DrawDecision()
    {
        var active = Stack();
        var preset = Field(_data, "preset_name");
        var layer = Int(_decision["floor"]) is > 0 and var floor ? $"第 {floor} 层" : "巡游";
        active.Children.Add(Label($"{preset}   /   {layer}", small: true, accent: true, bold: true));
        var title = Label(First(Field(_decision, "title"), "等待首个决策"), true, size: 17);
        title.Margin = new Thickness(0, 5, 0, 4);
        active.Children.Add(title);
        active.Children.Add(Label(First(Field(_decision, "reason"), "读取地图和可选项后显示本步选择。")));
        _now.Children.Add(Tile(active, true, 12));
        var choices = Objects(_decision["choices"]).ToList();
        if (choices.Count > 0)
        {
            var options = Stack();
            foreach (var choice in choices)
            {
                var selected = Bool(choice["selected"]) == true;
                var row = new DockPanel();
                var item = Lookup(choice["id"]);
                if (item?["shape"] != null)
                {
                    var mark = WitchesStrategyEditor.BookMark(item);
                    mark.Margin = new Thickness(0, 0, 6, 0);
                    row.Children.Add(mark);
                }
                var copy = Stack();
                copy.Children.Add(Label((selected ? "✓  " : "") + Field(choice, "name"), selected, accent: selected));
                copy.Children.Add(Label(Field(choice, "detail"), small: true));
                row.Children.Add(copy);
                row.ToolTip = Field(item, "description");
                var panel = Tile(row, selected, 7);
                panel.Margin = new Thickness(0, 4, 0, 0);
                options.Children.Add(panel);
            }
            _now.Children.Add(new ScrollViewer
            {
                Content = options, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, MaxHeight = 216
            });
        }
        var history = Objects(_data["history"]).ToArray();
        if (history.Length == 0) return;
        _recent.Children.Add(Section("此前选择"));
        foreach (var entry in history)
        {
            var line = new DockPanel { Margin = new Thickness(0, 3, 0, 3), ToolTip = Field(entry, "reason") };
            var index = Label($"{Int(entry["floor"]):00}", true, true, true);
            index.Width = 29;
            line.Children.Add(index);
            line.Children.Add(Label(Field(entry, "title"), small: true));
            _recent.Children.Add(line);
        }
    }

    private JsonObject? Lookup(JsonNode? key) => _catalog.GetValueOrDefault(Int(key) ?? -1);

    private static TextBlock Label(string value, bool bold = false, bool small = false, bool accent = false, int size = 0)
    {
        var text = small ? Caption(value) : Text(value);
        text.Margin = new Thickness(0);
        if (bold) text.FontWeight = FontWeights.SemiBold;
        if (accent) text.SetResourceReference(TextBlock.ForegroundProperty, Accent);
        if (size > 0) text.SetResourceReference(TextBlock.FontSizeProperty, $"Aura.FontSize.{size}");
        return text;
    }

    private static TextBlock Section(string text)
    {
        var caption = Label(text, bold: true);
        caption.Margin = new Thickness(0, 10, 0, 6);
        return caption;
    }

    private static Border Tile(UIElement? child, bool active = false, double padding = 7, double radius = 7,
                               string? fill = null)
    {
        var tile = new Border { Padding = new Thickness(padding), CornerRadius = new CornerRadius(radius),
            BorderThickness = new Thickness(1), Child = child };
        tile.SetResourceReference(BackgroundProperty, fill ?? (active ? "WorkflowSummaryBrush" : "FieldBrush"));
        tile.SetResourceReference(BorderBrushProperty, active ? "SupportStrokeBrush" : "BorderBrush");
        return tile;
    }
}
