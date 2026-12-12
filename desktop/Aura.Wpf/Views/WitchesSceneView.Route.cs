using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Shapes;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class WitchesSceneView
{
    private void DrawRoute()
    {
        var visited = Objects(_data["visited"]).ToArray();
        var fork = _data["fork"] as JsonObject ?? new();
        var current = Int(_sample["floor"]);
        var arrived = Bool(_data["arrived"]) == true;
        var options = Objects(fork["options"]).ToArray();
        var chosen = options.FirstOrDefault(o => Bool(o["selected"]) == true);
        var destination = Int(chosen?["floor"]);
        var strip = new UniformGrid { Columns = _narrow ? 10 : 20, Margin = new Thickness(0, 0, 0, 5) };
        for (var i = 1; i <= 20; i++)
        {
            var number = i;
            var cell = visited.LastOrDefault(c => Int(c["floor"]) == number);
            var selected = i == (_review ?? current);
            var next = i == destination && !arrived;
            var label = $"第 {i} 层 · " + (cell is not null ? Field(cell, "name") : next ? Field(chosen, "name") + "（待确认）" : "未记录");
            var text = Label(i.ToString(), cell != null || next, true, cell != null || next);
            text.HorizontalAlignment = HorizontalAlignment.Center;
            var chip = Tile(text, selected || next, 0, 4, cell != null ? "WorkflowSummaryBrush" : null);
            chip.MinHeight = 26;
            chip.Margin = new Thickness(1);
            text.VerticalAlignment = VerticalAlignment.Center;
            chip.ToolTip = label;
            if (selected)
            {
                chip.SetResourceReference(BorderBrushProperty, Accent);
                chip.BorderThickness = new Thickness(1, 1, 1, 3);
            }
            if (cell == null)
            {
                strip.Children.Add(chip);
                continue;
            }
            var button = new Button
            {
                Content = chip, BorderThickness = new Thickness(0), Padding = new Thickness(0),
                Background = Brushes.Transparent, MinWidth = 0, MinHeight = 0, ToolTip = label,
                HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch
            };
            AutomationProperties.SetName(button, label + "，查看这一层");
            button.Click += (_, _) =>
            {
                _review = _review == number ? null : number;
                _follow.IsChecked = _review is null;
                Show("route");
            };
            strip.Children.Add(button);
        }
        _picture.Children.Add(strip);
        if (_review is int focus && visited.FirstOrDefault(c => Int(c["floor"]) == focus) is { } prior)
        {
            var review = Stack();
            var heading = new DockPanel();
            var back = Button("回到实时", () => _follow.IsChecked = true);
            DockPanel.SetDock(back, Dock.Right);
            heading.Children.Add(back);
            heading.Children.Add(Section($"第 {focus} 层 · 已走路线"));
            review.Children.Add(heading);
            foreach (var step in visited.Where(c => Math.Abs(Int(c["floor"])!.Value - focus) <= 2))
                review.Children.Add(Node(step, step == prior, $"第 {Field(step, "floor")} 层", Cost(step)));
            _picture.Children.Add(Tile(review, padding: 10));
            return;
        }
        if (options.Length == 0)
        {
            _picture.Children.Add(Tile(Label("等待读取下一层的可选路线。已走过的层数可点开回看。", small: true), padding: 12));
            return;
        }
        var from = fork["source"] as JsonObject ?? new();
        var graph = new Grid { Margin = new Thickness(0, 5, 0, 7) };
        graph.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(.31, GridUnitType.Star) });
        graph.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(.14, GridUnitType.Star) });
        graph.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(.55, GridUnitType.Star) });
        var origin = Stack();
        origin.VerticalAlignment = VerticalAlignment.Center;
        var icon = Symbol(Field(from, "category"), 35, !arrived);
        icon.HorizontalAlignment = HorizontalAlignment.Center;
        icon.Margin = new Thickness(0, 3, 0, 6);
        origin.Children.Add(icon);
        var name = Label(First(Field(from, "name"), "起点"), true);
        name.TextAlignment = TextAlignment.Center;
        origin.Children.Add(name);
        var phase = Label($"{(arrived ? "出发" : "当前")} · 第 {Int(from["floor"]) ?? 0} 层", small: true);
        phase.TextAlignment = TextAlignment.Center;
        origin.Children.Add(phase);
        var start = Tile(origin, !arrived);
        start.VerticalAlignment = VerticalAlignment.Center;
        graph.Children.Add(start);

        var branches = new UniformGrid { Columns = 1 };
        var links = new Canvas { Width = 100, Height = 100 * options.Length };
        for (var i = 0; i < options.Length; i++)
        {
            var item = options[i];
            var select = Bool(item["selected"]) == true;
            var y = i * 100 + 50;
            var center = options.Length * 50;
            var path = new Path
            {
                Data = Geometry.Parse($"M0,{center} C48,{center} 52,{y} 100,{y}"),
                StrokeThickness = select ? 4 : 2.3, StrokeDashArray = select ? null : new DoubleCollection { 4, 4 }
            };
            path.SetResourceReference(Shape.StrokeProperty, select ? Accent : "CaptionBrush");
            links.Children.Add(path);
            var state = select ? (arrived ? "已到达" : "已选") : Bool(item["extra"]) == true ? "需提灯" : "备选";
            var tags = new List<string> { Cost(item) };
            if (Bool(item["intercept"]) == true) tags.Add("车队");
            if (Int(item["rank"]) is int rank) tags.Add($"优先级 #{rank}");
            if (Bool(item["reachable"]) == false)
                tags.Add(item["energy"] == null ? "无法到达终点" : "超出预算");
            else if (Int(item["energy"]) is int energy) tags.Add($"到终点 {energy}");
            if (Number(item["score"]) is double score) tags.Add($"评分 {score:0.##}");
            var node = Node(item, select, $"{state} · {Field(item, "order")} 号位", string.Join(" · ", tags));
            branches.Children.Add(node);
        }
        var connectors = new Viewbox { Child = links, Stretch = Stretch.Fill, IsHitTestVisible = false };
        // A stretched vector layer must not dictate the height of the text rows.
        connectors.SetBinding(HeightProperty, new System.Windows.Data.Binding("ActualHeight") { Source = branches });
        Grid.SetColumn(connectors, 1);
        Grid.SetColumn(branches, 2);
        graph.Children.Add(connectors);
        graph.Children.Add(branches);
        _picture.Children.Add(graph);
        var pathText = Objects(fork["projected"]).Select(n => $"{Field(n, "floor")} 层 {Field(n, "name")}").ToArray();
        if (pathText.Length > 0)
            _picture.Children.Add(Label("预计后续   " + string.Join("   →   ", pathText), small: true));
    }

    private static string Cost(JsonObject cell) =>
        Int(cell["cost"]) is > 0 and var cost ? $"精力 −{cost}" : "无需精力";

    private static Border Node(JsonObject cell, bool highlight, string prefix, string detail)
    {
        var line = new DockPanel();
        var symbol = Symbol(Field(cell, "category"), 23, highlight);
        symbol.VerticalAlignment = VerticalAlignment.Center;
        symbol.Margin = new Thickness(2, 0, 10, 0);
        line.Children.Add(symbol);
        var fields = Stack();
        fields.Children.Add(Label(prefix, true, true, highlight));
        fields.Children.Add(Label(Field(cell, "name"), true, accent: highlight));
        fields.Children.Add(Label(detail, small: true));
        line.Children.Add(fields);
        var node = Tile(line, highlight);
        node.Margin = new Thickness(0, 2, 0, 2);
        node.ToolTip = $"第 {Field(cell, "floor")} 层 · {prefix} · {Field(cell, "name")} · {detail}";
        AutomationProperties.SetName(node, node.ToolTip.ToString());
        return node;
    }

    private static Path Symbol(string category, double size, bool accent)
    {
        var shape = category switch
        {
            "book" or "upgrade" => "M2 4 Q7 2 12 6 Q17 2 22 4 V20 Q17 18 12 22 Q7 18 2 20 Z M12 6 V22 M5 8 L9 9 M15 9 L19 8 M5 12 L9 13",
            "tea" => "M3 8 H18 V13 Q18 19 11 19 Q3 19 3 13 Z M18 10 Q25 9 21 15 L18 15 M3 22 H21 M8 5 L7 2 M13 5 L12 2",
            "cauldron" => "M4 7 H20 Q26 21 12 21 Q-2 21 4 7 M2 7 H22 M7 20 L5 23 M17 20 L19 23 M9 4 L8 2 M15 4 L17 1",
            "treasure" => "M2 10 V8 Q2 4 7 4 H17 Q22 4 22 8 V20 H2 Z M2 11 H22 M10 10 H14 V14 H10 Z M6 4 V20 M18 4 V20",
            "npc" => "M7 7 A5 5 0 1 0 17 7 A5 5 0 1 0 7 7 M3 22 C3 11 21 11 21 22 Z",
            "lantern" or "broken_lantern" => "M8 6 C7 0 17 0 16 6 M5 6 H19 L21 18 H3 Z M7 6 L8 18 M17 6 L16 18 M9 22 H15",
            "shop" => "M2 10 L5 3 H19 L22 10 Q19 14 16 10 Q12 14 8 10 Q5 14 2 10 M4 12 V21 H20 V12 M10 21 V15 H14 V21",
            "boss" => "M2 5 L7 10 L12 2 L17 10 L22 5 L19 18 H5 Z M6 22 H18 M12 11 V14",
            "common" or "chain" or "timed" => "M12 2 L21 6 V11 Q20 18 12 22 Q4 18 3 11 V6 Z M8 11 L11 14 L17 8",
            "gate" => "M3 22 V11 A9 9 0 0 1 21 11 V22 M7 22 V11 A5 5 0 0 1 17 11 V22 M1 22 H23 M11 2 H13 V6 H11 Z",
            _ => "M12 1 L22 12 L12 23 L2 12 Z M12 7 L16 12 L12 17 L8 12 Z"
        };
        var path = new Path { Width = size, Height = size, StrokeThickness = 1.6, StrokeLineJoin = PenLineJoin.Round,
            StrokeEndLineCap = PenLineCap.Round, StrokeStartLineCap = PenLineCap.Round,
            Data = Geometry.Parse(shape), Stretch = Stretch.Uniform };
        path.SetResourceReference(Shape.StrokeProperty, accent ? Accent : "ForegroundBrush");
        return path;
    }
}
