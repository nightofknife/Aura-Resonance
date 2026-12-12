using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using static Aura.Wpf.IndependentUi;
using Path = System.Windows.Shapes.Path;
using Rectangle = System.Windows.Shapes.Rectangle;

namespace Aura.Wpf;

internal sealed partial class WitchesStrategyEditor
{
    // A light keyline around the dark cover keeps the silhouette readable on either theme.
    private static readonly Brush[] Covers =
    [
        Solid(0x315a93), Solid(0x156c67), Solid(0x78477e),
        Solid(0x91502e), Solid(0x715388), Solid(0x265c76)
    ];
    private static readonly Brush Ink = Solid(0x273248);
    private static readonly Brush Paper = Solid(0xfff4db);
    private static readonly Brush Ribbon = Solid(0xffcc70);
    private static readonly Brush Amber = Solid(0xf3b72e);
    private static readonly Brush Scarlet = Solid(0xee6061);
    private static readonly Brush Iris = Solid(0xa581ed);
    private static readonly Brush Azure = Solid(0x479be5);

    private static Brush Solid(int rgb)
    {
        var brush = new SolidColorBrush(Color.FromRgb((byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb));
        brush.Freeze();
        return brush;
    }

    private static Path MarkPath(string shape, Brush fill, Brush? stroke = null, double thickness = 1) =>
        new()
        {
            Data = Geometry.Parse(shape), Fill = fill, Stroke = stroke,
            StrokeThickness = thickness, StrokeLineJoin = PenLineJoin.Round
        };

    internal static FrameworkElement BookMark(JsonObject book)
    {
        var id = Int(book["id"]) ?? 0;
        var safe = Bool(book["safe"]) != false;
        var panel = new Canvas { Width = 36, Height = 40 };
        panel.Children.Add(MarkPath("M7,4 Q3,4 3,8 V34 Q3,38 7,38 H32 V4 Z", Ink, Paper));
        panel.Children.Add(MarkPath("M8,32 H31 V36 H8 Q4,34 8,32 Z", Paper));
        panel.Children.Add(MarkPath("M7,2 Q3,2 3,6 V34 Q4,31 8,31 H32 V2 Z",
            safe ? Covers[Math.Abs(id % Covers.Length)] : Ink, Paper));
        panel.Children.Add(MarkPath("M7,3 H9 V30 H7 Z", Ink));
        panel.Children.Add(MarkPath("M13,6 H28 V7 H13 Z", Ribbon));
        panel.Children.Add(MarkPath("M23,32 H28 V39 L25.5,37 L23,39 Z", safe ? Ribbon : Scarlet, Ink, .6));

        // The grid is the actual footprint of the book in its starting orientation.
        var shape = Entries(book["shape"]).Select(Str).ToArray();
        var width = shape.FirstOrDefault()?.Length ?? 0;
        if (width is > 0 and <= 12 && shape.Length <= 12 && shape.All(row => row.Length == width))
        {
            var pitch = Math.Min(7, 17d / Math.Max(width, shape.Length));
            for (var y = 0; y < shape.Length; y++)
            for (var x = 0; x < width; x++)
            {
                var cell = new Rectangle
                {
                    Width = pitch * .82, Height = pitch * .82, RadiusX = .6, RadiusY = .6,
                    Fill = shape[y][x] == '1' ? Paper : Brushes.Transparent, Stroke = Paper, StrokeThickness = .5
                };
                Canvas.SetLeft(cell, 20.5 + (x - width * .5) * pitch);
                Canvas.SetTop(cell, 18.5 + (y - shape.Length * .5) * pitch);
                panel.Children.Add(cell);
            }
        }
        var name = Field(book, "name");
        var label = width == 0 ? name : $"{name} · 占位 {width} × {shape.Length}";
        AutomationProperties.SetName(panel, label);
        panel.ToolTip = label;
        return panel;
    }

    private static (string Name, Brush Color) Flame(int itemId) => itemId switch
    {
        11401241 => ("蓝", Azure),
        11401242 => ("红", Scarlet),
        11401249 => ("紫", Iris),
        11401250 => ("黄", Amber),
        _ => ("未知", Brushes.Gray)
    };

    internal static FrameworkElement FlameMark(int itemId)
    {
        var (name, color) = Flame(itemId);
        var panel = new Canvas { Width = 14, Height = 18, ToolTip = name + "火" };
        const string contour = "M5,1 C11,4 8,7 11,8 L12,6 C15,13 11,17 7,17 C1,17 0,11 3,7 C3,9 4,9 4,9 C7,5 5,3 5,1 Z";
        panel.Children.Add(MarkPath(contour, color, Paper, 1.7));
        panel.Children.Add(MarkPath(contour, color, Ink, .8));
        panel.Children.Add(MarkPath("M7,9 Q11,15 7,15 Q3,15 7,9 Z", Paper));
        AutomationProperties.SetName(panel, name + "火");
        return panel;
    }
}
