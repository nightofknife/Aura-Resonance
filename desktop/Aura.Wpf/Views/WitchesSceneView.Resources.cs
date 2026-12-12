using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class WitchesSceneView
{
    private static readonly string[] Spines = ["#306C91", "#95623F", "#6B548B", "#257267", "#A14B61", "#536B35", "#535A91", "#92511D"];

    private void DrawBooks()
    {
        var preview = Bool(_data["preview"]) == true;
        var board = Objects(_data["board"]).ToArray();
        var ids = board.Select(b => Int(b["id"])).Distinct().OrderBy(id => id).ToList();
        _picture.Children.Add(Section(preview ? "装配预览 · 待保存" : "已保存书板 · 12 × 5"));
        if (_data["board"] == null)
        {
            _picture.Children.Add(Label("尚未读取书板位置。", small: true));
        }
        else
        {
            var cells = new UniformGrid { Rows = 5, Columns = 12, Width = 540, Height = 225 };
            AutomationProperties.SetName(cells, "12 列 5 行书板");
            for (var n = 0; n < 60; n++)
            {
                var empty = Tile(null, padding: 0, radius: 4, fill: "ShellNavigationBrush");
                empty.Margin = new Thickness(1);
                cells.Children.Add(empty);
            }
            foreach (var book in board)
            {
                var index = ids.IndexOf(Int(book["id"]));
                var col = (Int(book["x"]) ?? 0) - 1;
                var row = (Int(book["y"]) ?? 0) - 1;
                if (col < 0 || row < 0) continue;
                // Shape comes from the current native rotation. Empty pixels can belong to another book.
                var shape = Entries(book["shape"]).Select(Str).ToArray();
                var color = Spine(index);
                var first = true;
                var focus = Int(book["id"]) == Int(_decision["id"]);
                var name = First(Field(Lookup(book["id"]), "name"), Field(book, "id"));
                for (var y = 0; y < shape.Length && row + y < 5; y++)
                for (var x = 0; x < shape[y].Length && col + x < 12; x++)
                {
                    if (shape[y][x] != '1') continue;
                    var tile = (Border)cells.Children[(row + y) * 12 + col + x];
                    tile.Background = color;
                    tile.BorderBrush = focus ? Brushes.White : color;
                    tile.BorderThickness = new Thickness(focus ? 2 : 1);
                    tile.ToolTip = $"{name}   Lv.{Display(book["level"])}\n第 {col + x + 1} 列 · 第 {row + y + 1} 行";
                    AutomationProperties.SetName(tile, tile.ToolTip.ToString());
                    var label = Label(first ? $"{index + 1}" : "·", true);
                    label.FontSize = first ? 19 : 15;
                    label.Opacity = first ? 1 : .48;
                    label.Foreground = Brushes.White;
                    label.HorizontalAlignment = HorizontalAlignment.Center;
                    label.VerticalAlignment = VerticalAlignment.Center;
                    tile.Child = label;
                    first = false;
                }
            }
            _picture.Children.Add(new Viewbox { Child = cells, Stretch = Stretch.Uniform, MaxHeight = 240 });
        }
        var legend = Buttons();
        foreach (var book in Objects(_data["books"]).OrderByDescending(b => ids.Contains(Int(b["id"]))))
        {
            var id = Int(book["id"]);
            var item = Lookup(book["id"]);
            var index = ids.IndexOf(id);
            var name = First(Field(item, "name"), Field(book, "id"));
            var entry = new DockPanel { Margin = new Thickness(2, 4, 8, 0), ToolTip = Field(item, "description") };
            if (index >= 0)
            {
                var number = Label((index + 1).ToString(), true, true);
                number.Foreground = Brushes.White;
                number.TextAlignment = TextAlignment.Center;
                number.VerticalAlignment = VerticalAlignment.Center;
                entry.Children.Add(new Border { CornerRadius = new CornerRadius(4), Width = 21, Height = 21,
                    Background = Spine(index), Child = number });
            }
            var level = Int(book["level"]) is int lv ? $" Lv.{lv}" : "";
            var state = index < 0 && Bool(book["equipped"]) != true ? " · 入库" : "";
            var label = Label(name + level + state, id == Int(_decision["id"]), true, id == Int(_decision["id"]));
            label.VerticalAlignment = VerticalAlignment.Center;
            entry.Children.Add(label);
            legend.Children.Add(entry);
        }
        _picture.Children.Add(legend);
    }

    private static Brush Spine(int index)
    {
        var brush = (SolidColorBrush)new BrushConverter().ConvertFromString(Spines[index % Spines.Length])!;
        brush.Freeze();
        return brush;
    }

    private void DrawFlames()
    {
        if (_decision["before"] is JsonArray && _decision["after"] is JsonArray)
        {
            _picture.Children.Add(Section("替换前"));
            _picture.Children.Add(Flames(_decision["before"], _decision["before_effect"], detailed: true));
            var change = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(8, 8, 0, 0) };
            change.Children.Add(Label("↓   新获得  ", true, true));
            change.Children.Add(WitchesStrategyEditor.FlameMark(Int(_decision["incoming"]) ?? 0));
            change.Children.Add(Label(Int(_decision["id"]) == 0 ? "  放弃替换" : $"  换入第 {Int(_decision["id"])} 位", true, true, true));
            _picture.Children.Add(change);
            _picture.Children.Add(Flames(_decision["after"], _decision["after_effect"], detailed: true, selected: true));
        }
        else
        {
            _picture.Children.Add(Section("当前组合"));
            _picture.Children.Add(Flames(_data["seals"], _data["flame_effect"], detailed: true));
        }
    }

    private FrameworkElement Flames(JsonNode? node, JsonNode? effect, bool detailed = false, bool selected = false)
    {
        var seals = Entries(node).Take(4).ToArray();
        var item = Lookup(effect);
        var line = new DockPanel();
        var slots = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        for (var i = 0; i < 4; i++)
        {
            var mark = i < seals.Length ? WitchesStrategyEditor.FlameMark(Int(seals[i]) ?? 0) : (FrameworkElement)Label("·", true);
            var icon = new Viewbox { Child = mark, Width = detailed ? 23 : 15, Height = detailed ? 30 : 19 };
            var position = Tile(icon, selected && i + 1 == Int(_decision["id"]), 3, 6, "ShellNavigationBrush");
            position.Margin = new Thickness(0, 0, 3, 0);
            slots.Children.Add(position);
        }
        line.Children.Add(slots);
        var copy = Stack();
        copy.VerticalAlignment = VerticalAlignment.Center;
        copy.Margin = new Thickness(6, 0, 0, 0);
        copy.Children.Add(Label(First(Field(item, "name"), $"火焰 {seals.Length} / 4"), true, !detailed, selected));
        if (detailed && Field(item, "description") is { Length: > 0 } effectText)
            copy.Children.Add(Label(effectText, small: true));
        line.Children.Add(copy);
        line.ToolTip = Field(item, "description");
        var tile = Tile(line, selected, 8);
        tile.Margin = new Thickness(0, 8, 0, 0);
        return tile;
    }

    private void DrawBoss()
    {
        var stop = Field(_data, "boss_mode") == "target";
        var target = stop ? Number(_data["boss_target"]) ?? 10_000_000_000 : 10_000_000_000;
        var best = Number(_sample["damage"]) ?? 0;
        var max = Int(_data["boss_attempts"]) ?? 3;
        var used = Int(_sample["boss_times"]) is int remaining ? Math.Clamp(3 - remaining, 0, 3) : 0;
        var mode = stop ? $"达到 {target:N0} 即停" : "尽量冲高分";
        var main = Stack();
        main.Children.Add(Label("本局最高伤害", small: true));
        main.Children.Add(Label($"{best:N0}", true, accent: true, size: 26));
        main.Children.Add(Label($"{mode}   ·   已挑战 {used} 次，设定上限 {max} 次", small: true));
        var thresholds = new UniformGrid { Rows = 1, Margin = new Thickness(0, 12, 0, 0) };
        double start = 0;
        string next = "";
        foreach (var (threshold, label) in new (long, string)[] { (20_000_000, "2000 万"), (100_000_000, "1 亿"),
            (500_000_000, "5 亿"), (1_000_000_000, "10 亿"), (5_000_000_000, "50 亿"), (10_000_000_000, "100 亿") })
        {
            var segment = Stack();
            var progress = new ProgressBar { Minimum = start, Maximum = threshold, Value = Math.Clamp(best, start, threshold),
                Height = 7, Margin = new Thickness(1, 0, 2, 5) };
            AutomationProperties.SetName(progress, $"首领奖励档位 {label}");
            segment.Children.Add(progress);
            var text = Label(label, threshold == target, true, best >= threshold || threshold == target);
            text.TextAlignment = TextAlignment.Center;
            segment.Children.Add(text);
            segment.ToolTip = best >= threshold ? "已达标" : $"还差 {threshold - best:N0}";
            if (next.Length == 0 && best < threshold) next = $"距 {label} 档还差 {threshold - best:N0}";
            thresholds.Children.Add(segment);
            start = threshold;
        }
        main.Children.Add(thresholds);
        if (best < target) main.Children.Add(Section(next));
        else main.Children.Add(Section("已达到伤害目标"));
        _picture.Children.Add(Tile(main, padding: 14));
        if (Field(_sample, "reward_text") is { Length: > 0 } rewards)
        {
            _picture.Children.Add(Section("巡游结算奖励"));
            _picture.Children.Add(Label(rewards));
        }
    }
}
