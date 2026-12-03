using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using V3 = System.Windows.Media.Media3D.Vector3D;

namespace Aura.Wpf;

internal sealed partial class DiveCubeCanvas
{
    private sealed record TileStyle(string Name, Color Ink, Color Light, Color Shade, double Extent);
    private static Color Ink(int hex) => Color.FromRgb((byte)(hex >> 16), (byte)(hex >> 8), (byte)hex);
    private static TileStyle Material(string name, int ink, int light, int shade, double extent) =>
        new(name, Ink(ink), Ink(light), Ink(shade), extent);
    private static readonly TileStyle Plain = Material("empty", 0x53799b, 0xdff2ff, 0xaacde9, .35),
        Vortex = Material("adventure", 0x6739a4, 0xe5d0ff, 0xb69ae7, .56),
        Battle = Material("fight_normal", 0x9b423a, 0xffd7ca, 0xf6ac9a, .56),
        Elite = Material("fight_difficult", 0x99421f, 0xffd8ab, 0xeb9f66, .56),
        Boss = Material("fight_boss", 0x8a2846, 0xffc4d0, 0xe798a6, .56),
        Rest = Material("rest", 0x196f60, 0xbff4dd, 0x79d2b3, .54),
        Reward = Material("reward", 0x85551b, 0xffe797, 0xf4c666, .55),
        Shop = Material("store", 0x215b82, 0xc1edff, 0x81c3df, .55),
        Unknown = Material("", 0x657384, 0xecf0f1, 0xc4cdd3, .35);
    private static TileStyle StyleFor(string kind) => kind switch
    {
        "empty" or "plain" => Plain,
        "adventure" or "vortex" => Vortex,
        "battle" or "normal_battle" or "fight_normal" => Battle,
        "elite_battle" or "fight_difficult" => Elite,
        "boss_battle" or "fight_boss" => Boss,
        "rest" or "healing" => Rest,
        "item" or "reward" => Reward,
        "store" or "shop" or "special_shop" => Shop,
        _ => Unknown
    };
    private static string NodeLabel(TileStyle style) => style.Name switch
    {
        "adventure" => "莫测漩涡",
        "fight_normal" => "普通战斗",
        "fight_difficult" => "精英战斗",
        "fight_boss" => "首领战斗",
        "rest" => "恢复",
        "reward" => "奖励",
        "store" => "商店",
        _ => ""
    };
    private static T Frozen<T>(T item) where T : Freezable { item.Freeze(); return item; }
    private static SolidColorBrush Paint(Color c) => Frozen(new SolidColorBrush(c));
    private static Pen Stroke(Brush brush, double size) => Frozen(new Pen(brush, size)
    { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round, LineJoin = PenLineJoin.Round });
    private static readonly Brush Cubie = Paint(Ink(0x8499ad)), Cut = Paint(Ink(0x53667e));
    private static readonly Pen Seam = Stroke(Paint(Ink(0x70869e)), .012),
        LayerStroke = Stroke(Paint(Ink(0x476cc3)), .035), TargetStroke = Stroke(Paint(Ink(0x7548aa)), .027);
    private static readonly Brush GroundShadow = Frozen(new RadialGradientBrush(Color.FromArgb(49, 48, 61, 87), Colors.Transparent));
    private static readonly Brush PieceShadow = Frozen(new RadialGradientBrush(Color.FromArgb(85, 36, 31, 56), Colors.Transparent));
    private readonly Dictionary<string, BitmapSource> icons = new(StringComparer.Ordinal);
    private readonly Dictionary<(TileStyle, int), DrawingGroup> tileArt = [];
    private string? artRoot;

    private void LoadIcons(string root)
    {
        if (StringComparer.OrdinalIgnoreCase.Equals(artRoot, root)) return;
        artRoot = root;
        icons.Clear();
        tileArt.Clear();
        var folder = Path.Combine(root, "plans", "resonance_pc", "templates", "deep_dive", "deep_dive_planned_run");
        foreach (var style in new[] { Plain, Vortex, Battle, Elite, Boss, Rest, Reward, Shop })
        {
            var file = Path.Combine(folder, "icon_" + style.Name + ".png");
            try
            {
                using var stream = File.OpenRead(file);
                var image = BitmapDecoder.Create(stream, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad).Frames[0];
                var rgba = new FormatConvertedBitmap(image, PixelFormats.Bgra32, null, 0);
                var width = rgba.PixelWidth; var height = rgba.PixelHeight;
                var data = new byte[checked(width * height * 4)];
                rgba.CopyPixels(data, width * 4, 0);
                int left = width, right = -1, top = height, bottom = -1;
                for (int y = 0; y < height; y++)
                    for (int x = 0; x < width; x++)
                    {
                        int i = (y * width + x) * 4, alpha = data[i + 3];
                        if (alpha == 0) continue;
                        left = Math.Min(left, x); right = Math.Max(right, x);
                        top = Math.Min(top, y); bottom = Math.Max(bottom, y);
                        data[i] = style.Ink.B; data[i + 1] = style.Ink.G; data[i + 2] = style.Ink.R;
                    }
                if (right < left) continue;
                var mask = BitmapSource.Create(width, height, 96, 96, PixelFormats.Bgra32, null, data, width * 4);
                var cropped = new CroppedBitmap(mask, new Int32Rect(left, top, right - left + 1, bottom - top + 1));
                double scale = Math.Min(1, 144d / Math.Max(cropped.PixelWidth, cropped.PixelHeight));
                icons[style.Name] = Frozen(new TransformedBitmap(cropped, new ScaleTransform(scale, scale)));
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException or NotSupportedException or FileFormatException)
            {
                // A partial installation can still show the measured board and distinct materials.
            }
        }
    }
    private static Color Blend(Color a, Color b, double t)
    {
        t = Math.Clamp(t, 0, 1);
        return Color.FromRgb((byte)Math.Round(a.R + (b.R - a.R) * t), (byte)Math.Round(a.G + (b.G - a.G) * t), (byte)Math.Round(a.B + (b.B - a.B) * t));
    }
    private DrawingGroup TileArt(TileStyle style, double light)
    {
        int level = (int)Math.Round(light * 22);
        if (tileArt.TryGetValue((style, level), out var result)) return result;
        var group = new DrawingGroup();
        using (var d = group.Open())
        {
            light = level / 22d;
            Color Enamel(double exposure, double polish = 0) => Blend(Blend(style.Shade, style.Light, exposure), Colors.White, polish);
            var glaze = new LinearGradientBrush { StartPoint = new(0, 0), EndPoint = new(1, 1) };
            glaze.GradientStops.Add(new(Enamel(light + .12, .12), 0)); glaze.GradientStops.Add(new(Enamel(light), .58));
            glaze.GradientStops.Add(new(Enamel(light - .14), 1));
            d.DrawRoundedRectangle(Cubie, Seam, new(-.499, -.499, .998, .998), .040, .040);
            d.DrawRoundedRectangle(glaze, Stroke(Paint(Enamel(light, .35)), .012), new(-.475, -.475, .95, .95), .055, .055);
            if (icons.TryGetValue(style.Name, out var icon))
            {
                double scale = style.Extent * .945 / Math.Max(icon.PixelWidth, icon.PixelHeight);
                double w = icon.PixelWidth * scale, h = icon.PixelHeight * scale;
                d.DrawImage(icon, new(-w / 2, -h / 2, w, h));
            }
            else if (style == Unknown)
            {
                var ink = Paint(style.Ink);
                var question = Geometry.Parse("M -0.083,-0.068 C -0.085,-0.192 0.121,-0.190 0.099,-0.051 C 0.094,-0.003 0.010,0.011 0.010,0.088");
                d.DrawGeometry(null, Stroke(ink, .035), question);
                d.DrawEllipse(ink, null, new(.010, .148), .024, .024);
            }
        }
        return tileArt[(style, level)] = Frozen(group);
    }
    private void DrawTile(DrawingContext dc, Camera cam, Tile t, TileStyle style, bool selected, bool target)
    {
        var n = t.Axes.Normal;
        dc.PushTransform(new MatrixTransform(cam.Surface(t.Center + n * .497, t.Axes)));
        if (t.Interior) dc.DrawRoundedRectangle(Cut, Seam, new(-.499, -.499, .998, .998), .04, .04);
        else
        {
            var light = .10 + .88 * Math.Max(0, n.Y) + .47 * Math.Max(0, n.Z) + .19 * Math.Max(0, -n.X);
            dc.DrawDrawing(TileArt(style, light));
            if (selected) dc.DrawRoundedRectangle(null, LayerStroke, new(-.475, -.475, .95, .95), .055, .055);
            if (target)
                for (int i = 0; i < 4; i++)
                {
                    dc.PushTransform(new RotateTransform(i * 90));
                    dc.DrawGeometry(null, TargetStroke, TargetCorner);
                    dc.Pop();
                }
        }
        dc.Pop();
    }
    private static readonly Geometry TargetCorner = Frozen(Geometry.Parse("M -.405,-.248 L -.405,-.341 Q -.405,-.405 -.341,-.405 L -.248,-.405"));
    private static StreamGeometry PathThrough(IReadOnlyList<Point> points, bool closed)
    {
        var g = new StreamGeometry();
        using (var c = g.Open())
        {
            c.BeginFigure(points[0], closed, closed);
            for (int i = 1; i < points.Count; i++) c.LineTo(points[i], true, false);
        }
        return Frozen(g);
    }
    private static readonly Brush ArrowInk = Paint(Ink(0x2b54ac));
    private static void Arrow(DrawingContext dc, List<Point> points, double unit)
    {
        var last = points[^1];
        var tangent = last - points[^2];
        if (tangent.Length < .01) return;
        tangent.Normalize();
        double thickness = Math.Clamp(unit * .073, 1.1, 6.6), head = thickness * 2.85;
        Vector side = new(-tangent.Y, tangent.X);
        var shaft = points.GetRange(0, points.Count - 1);
        while (shaft.Count > 1 && (shaft[^1] - last).Length < head * .72) shaft.RemoveAt(shaft.Count - 1);
        shaft.Add(last - tangent * (head * .55));
        var path = PathThrough(shaft, false);
        dc.DrawGeometry(null, Stroke(Brushes.White, thickness + Math.Min(2.6, thickness * .56)), path);
        dc.DrawGeometry(null, Stroke(ArrowInk, thickness), path);
        dc.DrawGeometry(ArrowInk, Stroke(Brushes.White, Math.Min(1.4, thickness * .33)),
            PathThrough([last, last - tangent * head + side * (head * .57), last - tangent * head - side * (head * .57)], true));
    }
    private static void DrawMoveArrow(DrawingContext dc, Camera cam, Tile from, Tile to)
    {
        if (Dot(from.Axes.Normal, cam.Eye) < .06) return;
        var delta = to.Center - from.Center;
        var unit = Normalized(delta);
        var raise = from.Axes.Normal * .588;
        Arrow(dc, [cam.Project(from.Center + raise + unit * .17), cam.Project(to.Center + raise - unit * .12)], cam.Unit);
    }
    private static void DrawTurnArrow(DrawingContext dc, Camera cam, V3 axis, double layer, int sign, int size)
    {
        var radial = cam.Eye - axis * Dot(cam.Eye, axis);
        if (radial.Length < .12) radial = cam.Down - axis * Dot(cam.Down, axis);
        radial = Normalized(radial) * (size * .707 + .16);
        var points = new List<Point>(37);
        for (int i = 0; i <= 36; i++)
        {
            double angle = sign * (-.69 + 1.38 * i / 36);
            points.Add(cam.Project(axis * layer + Rotate(radial, axis, angle)));
        }
        Arrow(dc, points, cam.Unit);
    }
    private void DrawCallouts(DrawingContext dc, List<(Point Anchor, string Text, Color Color, int Side, double Lift)> labels, double unit)
    {
        var blocks = new List<Rect>();
        var dpi = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        foreach (var label in labels.OrderBy(x => x.Text == "玩家" ? 0 : x.Text.StartsWith("目标", StringComparison.Ordinal) ? 1 : 2))
        {
            var text = new FormattedText(label.Text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight,
                new Typeface("Microsoft YaHei UI"), Math.Clamp(ActualWidth * .012, 11, 14), Paint(Ink(0x26364f)), dpi);
            double w = text.Width + 15, h = text.Height + 5;
            var bend = label.Anchor + new Vector(label.Side * unit * .53, label.Lift * unit);
            var end = bend + new Vector(label.Side * unit * .30, 0);
            var rect = new Rect(Math.Clamp(end.X - (label.Side < 0 ? w : 0), 3, Math.Max(3, ActualWidth - w - 3)),
                Math.Clamp(end.Y - h / 2, 3, Math.Max(3, ActualHeight - h - 3)), w, h);
            if (blocks.Any(r => r.IntersectsWith(rect)))
            {
                rect.Offset(0, h + 4);
                if (rect.Bottom > ActualHeight || blocks.Any(r => r.IntersectsWith(rect))) continue;
            }
            blocks.Add(rect);
            var pen = Stroke(Paint(label.Color), .9);
            var edge = new Point(label.Side < 0 ? rect.Right : rect.Left, rect.Y + h / 2);
            dc.DrawGeometry(null, pen, PathThrough([label.Anchor, new(bend.X, edge.Y), edge], false));
            dc.DrawEllipse(pen.Brush, null, label.Anchor, 1.7, 1.7);
            dc.DrawRoundedRectangle(Brushes.White, pen, rect, 4, 4);
            dc.DrawText(text, new(rect.X + 7.5, rect.Y + 2));
        }
    }
}
