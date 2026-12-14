using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Text.Json;

namespace Aura.Wpf;

/// <summary>Offline share cards. Only aggregate numbers and the supplied picture leave this class.</summary>
internal sealed class RecruitCardRenderer
{
    // Recreate the embedded drawing data with tools/share_cards/collection.ps1 -ExportArtwork.
    private sealed record Design(string Theme, string Icon, string AccentIcon, bool Sad);
    private sealed record Layer(string Path, string? Fill, string? Stroke, double Width, string? Matrix);
    private sealed record Book(Dictionary<string, Design> Styles, Dictionary<string, string> Schemes,
        Dictionary<string, string[]> Sections, Dictionary<string, Layer[]> Art);
    private static readonly Lazy<Book> Artwork = new(() =>
    {
        using var file = typeof(RecruitCardRenderer).Assembly.GetManifestResourceStream("Aura.Recruit.artwork.json")
            ?? throw new InvalidDataException("缺少分享卡片图案。");
        return JsonSerializer.Deserialize<Book>(file) ?? throw new InvalidDataException("分享卡片图案为空。");
    });
    private static readonly CultureInfo Numbers = CultureInfo.InvariantCulture;
    private static readonly CultureInfo Chinese = CultureInfo.GetCultureInfo("zh-CN");
    private readonly DrawingContext dc;
    private readonly RecruitAward award;
    private readonly ImageSource? avatar;
    private readonly Design design;
    private readonly string[] section;
    private readonly Brush ink, accent, paper, muted, shine;
    private readonly LinearGradientBrush foil = new() { StartPoint = new(0, .2), EndPoint = new(1, .8) };
    private readonly int total, five;
    private readonly string caption;
    private readonly bool rank, form;

    private RecruitCardRenderer(DrawingContext context, RecruitAward award, int total, int five,
        ImageSource? avatar, string caption)
    {
        dc = context;
        this.award = award;
        this.total = total;
        this.five = five;
        this.avatar = avatar;
        this.caption = (award.Foil ? "闪光款  /  " : "") + (award.Unlocked ? caption : "样卡 · 未解锁");
        var book = Artwork.Value;
        design = book.Styles[award.Id];
        section = book.Sections[award.Category];
        var colors = book.Schemes[design.Theme].Split(' ').Select(s => Paint("#" + s)).ToArray();
        (ink, accent, paper, muted, shine) = (colors[0], colors[1], colors[2], colors[3], colors[4]);
        rank = award.Id.StartsWith("rank", StringComparison.Ordinal);
        form = award.Category == "pity" || award.Id is "rank10" or "rank11" or "rank12" or "rank13";
        string[] spectrum = ["#FFCC74","#FFF8D0","#91FFFA","#D6C7FF","#FFADDD","#FFF4C2","#94F8FF","#B4CAFF","#FFD0FD"];
        for (int i = 0; i < spectrum.Length; i++)
            foil.GradientStops.Add(new GradientStop(Paint(spectrum[i]).Color, (double)i / (spectrum.Length - 1)));
    }

    internal static BitmapSource Render(RecruitAward award, int total, int five, ImageSource? avatar = null,
        string caption = "可查记录")
    {
        var visual = new DrawingVisual();
        using (var context = visual.RenderOpen())
            new RecruitCardRenderer(context, award, total, five, avatar, caption).Draw();
        var bitmap = new RenderTargetBitmap(1080, 1440, 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(visual);
        bitmap.Freeze();
        return bitmap;
    }

    internal static void SavePng(BitmapSource image, string path)
    {
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(image));
        using var output = File.Create(path);
        encoder.Save(output);
    }

    private static SolidColorBrush Paint(string hex) => new((Color)ColorConverter.ConvertFromString(hex)!);
    private Brush? Resolve(string? color) => color switch
    {
        null => null, "paper" => paper, "accent" => accent, "shine" => shine, _ => Paint(color)
    };

    private void Art(string key, double x, double y, double scale)
    {
        dc.PushTransform(new TranslateTransform(x, y));
        dc.PushTransform(new ScaleTransform(scale, scale));
        foreach (var layer in Artwork.Value.Art[key])
        {
            if (layer.Matrix != null) dc.PushTransform(new MatrixTransform(Matrix.Parse(layer.Matrix)));
            var pen = Resolve(layer.Stroke) is Brush color ? new Pen(color, layer.Width) : null;
            dc.DrawGeometry(Resolve(layer.Fill), pen, Geometry.Parse(layer.Path));
            if (layer.Matrix != null) dc.Pop();
        }
        dc.Pop();
        dc.Pop();
    }

    private void Box(double x, double y, double w, double h, Brush? fill, Brush? border = null, double width = 1) =>
        dc.DrawRectangle(fill, border == null ? null : new Pen(border, width), new Rect(x, y, w, h));

    private void Circle(double x, double y, double r, Brush? fill, Brush? border = null, double width = 1) =>
        dc.DrawEllipse(fill, border == null ? null : new Pen(border, width), new Point(x, y), r, r);

    private void Line(double x, double y, double endX, double endY, Brush color, double width = 2) =>
        dc.DrawLine(new Pen(color, width), new Point(x, y), new Point(endX, endY));

    private void Text(string text, double x, double y, double size, Brush color,
        string family = "Microsoft YaHei", double limit = 920, bool bold = false)
    {
        var type = new Typeface(new FontFamily(family), FontStyles.Normal,
            bold ? FontWeights.Bold : FontWeights.Normal, FontStretches.Normal);
        var line = new FormattedText(text, Chinese, FlowDirection.LeftToRight, type, size, color, 1);
        if (line.Width > limit) line.SetFontSize(size * limit / line.Width);
        dc.DrawText(line, new Point(x - line.Width / 2, y - line.Height / 2));
    }

    private void Star(double x, double y, double radius, Brush color)
    {
        dc.PushTransform(new TranslateTransform(x, y));
        dc.PushTransform(new ScaleTransform(radius / 20, radius / 20));
        dc.DrawGeometry(color, null, Geometry.Parse("M0,-20 Q1,-2 13,0 Q1,2 0,20 Q-1,2 -13,0 Q-1,-2 0,-20Z"));
        dc.Pop();
        dc.Pop();
    }

    private void Avatar(double x, double y, double radius)
    {
        dc.PushClip(new EllipseGeometry(new Point(x, y), radius, radius));
        Circle(x, y, radius, shine);
        if (avatar is { Width: > 0, Height: > 0 })
        {
            double scale = 2 * radius / Math.Min(avatar.Width, avatar.Height);
            double w = avatar.Width * scale, h = avatar.Height * scale;
            dc.DrawImage(avatar, new Rect(x - w / 2, y - h / 2, w, h));
        }
        else Art(design.Sad ? "sad" : "happy", x - radius, y - radius, radius / 200);
        dc.Pop();
        Circle(x, y, radius, null, award.Foil ? foil : accent, award.Foil ? 7 : 5);
    }

    private void Seal(double x, double y, double r, string icon)
    {
        Circle(x, y, r, paper, accent, 4);
        Circle(x, y, r * .91, null, accent);
        Art(icon, x - r * .82, y - r * .82, r * .0082);
    }

    private void Draw()
    {
        Box(0, 0, 1080, 1440, paper);
        if (form) DrawForm();
        else
        {
            Box(24, 24, 1032, 1392, null, accent, 3);
            Box(37, 37, 1006, 1366, null, muted);
            foreach (var x in new[] { 66, 1014 })
                foreach (var y in new[] { 66, 1374 }) Star(x, y, 17, accent);
            Art("emblem", 540, 94, 1);
            Text("A U R A    R E S O N A N C E", 254, 94, 18, ink, "Georgia", 290);
            Text(section[1], 830, 94, 20, ink, "Georgia", 295, true);
            Line(82, 154, 998, 154, accent);
            Line(100, 161, 980, 161, accent, 1);
            Text(section[0], 540, 232, rank ? 64 : 52, ink, "SimSun", 900, true);
            if (rank) DrawCertificate();
            else DrawTicket();
            for (int x = 44; x < 1040; x += 24) Line(x, 1212, x + 11, 1212, muted);
            foreach (int x in new[] { 24, 1056 }) Circle(x, 1212, 17, paper, accent, 3);
            var rng = new Random(132);
            for (int x = 420; x < 660;)
            {
                int width = rng.Next(1, 6);
                Box(x, 1327, width, 33, accent);
                x += width + rng.Next(2, 6);
            }
        }
        Text(award.Quote, 540, form ? 1248 : 1273, 39, ink, "KaiTi", 905);
        Text("AR   /   " + award.Id.ToUpperInvariant(), 217, 1343, 23, muted, "Consolas", 250, true);
        Text(caption, 848, 1342, 23, muted, "Microsoft YaHei", 305);
        if (award.Foil) DrawFoil();
    }

    private void DrawStats(int y)
    {
        string average = five > 0 ? ((double)total / five).ToString("F2", Numbers) : "—";
        string rate = total > 0 ? (five * 100d / total).ToString("F2", Numbers) + "%" : "—";
        Text(average, 496, y + 64, 136, accent, "Times New Roman", 460, true);
        Text("抽", 767, y + 81, 49, accent, "SimSun", 100, true);
        Text("平 均 每 个 五 星 所 需 抽 数", 540, y + 160, 28, ink);
        Line(105, y + 204, 975, y + 204, muted, 1);
        string[] values = [total.ToString("N0", Numbers), five.ToString("N0", Numbers), rate];
        string[] labels = ["累计招募", "五星乘员", "五星出货率"];
        for (int i = 0; i < 3; i++)
        {
            int x = 240 + 300 * i;
            Text(values[i], x, y + 253, 48, ink, "Times New Roman", 260, true);
            Text(labels[i], x, y + 310, 25, muted);
            if (i < 2) Line(x + 150, y + 230, x + 150, y + 328, muted, 1);
        }
    }

    private void Rays(int x, int y, int radius)
    {
        for (int i = 0; i < 96; i++)
        {
            dc.PushTransform(new RotateTransform(i * 3.75, x, y));
            Line(x, y - radius, x, y - radius + (i % 4 == 0 ? 17 : 7), accent);
            dc.Pop();
        }
    }

    private void DrawCertificate()
    {
        Rays(740, 539, 227);
        Circle(740, 539, 233, null, accent, 2);
        Avatar(740, 539, 206);
        Seal(896, 691, 70, design.Icon);
        Seal(280, 394, 68, design.AccentIcon);
        Text(award.Rank, 280, 545, 144, award.Foil ? foil : accent, "Georgia", 362, true);
        Text(award.Title, 280, 683, 77, ink, "SimSun", 410, true);
        Line(97, 796, 983, 796, accent);
        Star(540, 796, 23, accent);
        DrawStats(831);
    }

    private void DrawTicket()
    {
        if (award.Foil)
        {
            var rng = new Random(117 * int.Parse(award.Id[^2..], Numbers));
            for (int i = 0; i < 93; i++)
            {
                int x = rng.Next(62, 1018), y = rng.Next(298, 794);
                if (x > 295 && x < 785) continue;
                dc.PushOpacity(rng.Next(2, 8) / 10d);
                Star(x, y, rng.Next(2, 11), foil);
                dc.Pop();
            }
        }
        Rays(540, 549, 234);
        foreach (int direction in new[] { -1, 1 })
        {
            dc.PushTransform(new TranslateTransform(540, 549));
            dc.PushTransform(new ScaleTransform(direction, 1));
            dc.DrawGeometry(accent, null, Geometry.Parse("M205,-67 H438 L401,-31 H219 Z M224,-18 H389 L360,11 H224 Z M221,24 H343 L316,49 H214Z"));
            Star(340, -132, 27, accent);
            Star(277, -176, 11, ink);
            Star(290, 121, 16, accent);
            dc.Pop();
            dc.Pop();
        }
        Circle(540, 549, 205, null, accent, 4);
        Avatar(540, 549, 193);
        Seal(706, 679, 86, design.Icon);
        Text(award.Title, 540, 870, 94, award.Foil ? foil : ink, "SimSun", 900, true);
        Line(100, 974, 980, 974, accent);
        Box(399, 944, 282, 60, paper);
        Text("解 锁 条 件", 540, 973, 31, muted, "Microsoft YaHei", 260, true);
        Text(award.Rule, 540, 1077, 52, ink, "Microsoft YaHei", 888, true);
        Star(540, 1163, 16, accent);
        Line(345, 1163, 505, 1163, muted, 1);
        Line(575, 1163, 735, 1163, muted, 1);
    }

    private void DrawForm()
    {
        Box(27, 24, 1026, 1392, null, muted);
        foreach (int x in new[] { 49, 1031 })
            for (int y = 59; y < 1400; y += 49) Circle(x, y, 7, Brushes.Transparent, muted);
        Art("emblem", 540, 86, 1);
        Text("铁路乘员招募保障委员会", 540, 167, 42, ink, "SimSun", 900, true);
        Line(78, 212, 1002, 212, accent, 6);
        Line(78, 224, 1002, 224, accent);
        Text(rank ? "特困列车长救济申请表" : "保底受害者认定书", 540, 299, 78, ink, "SimSun", 925, true);
        Box(80, 373, 920, 806, null, ink, 4);
        Line(678, 373, 678, 690, ink);
        Line(80, 482, 678, 482, ink);
        Text("认定称号", 235, 426, 37, ink, "SimSun", 205, true);
        Text(rank ? "评级  " + award.Rank : "档案  " + award.Id[^2..], 527, 426, 32, accent, "Microsoft YaHei", 239, true);
        Text(award.Title, 379, 582, 76, accent, "SimSun", 546, true);
        dc.PushTransform(new RotateTransform(-4, 837, 529));
        Box(709, 390, 270, 287, Paint("#40000000"));
        Box(701, 383, 270, 287, Paint("#FFFBEE"), muted);
        Avatar(836, 526, 120);
        dc.PushTransform(new RotateTransform(-16, 724, 396));
        Box(669, 375, 135, 35, Paint("#A4D3BF94"));
        dc.Pop();
        dc.Pop();
        Line(80, 690, 1000, 690, ink, 3);
        if (rank)
        {
            DrawStats(751);
            dc.PushTransform(new RotateTransform(-13, 868, 788));
            Box(788, 737, 160, 102, null, accent, 5);
            Box(795, 744, 146, 88, null, accent);
            Text("情况属实", 868, 769, 31, accent, "SimSun", 136, true);
            Text("建议救济", 868, 807, 31, accent, "SimSun", 136, true);
        }
        else
        {
            Text("申 请 事 由", 540, 752, 34, ink, "SimSun", 700, true);
            Text(award.Rule, 540, 852, 57, ink, "KaiTi", 836);
            Line(80, 940, 1000, 940, ink);
            Seal(203, 1058, 79, design.Icon);
            Text("审核意见", 466, 1019, 32, muted, "FangSong");
            Text("情况属实", 466, 1093, 50, ink, "KaiTi");
            dc.PushTransform(new RotateTransform(-10, 810, 1061));
            Box(665, 995, 290, 132, null, accent, 6);
            Box(673, 1003, 274, 116, null, accent, 2);
            Text("建议救济", 810, 1057, 56, accent, "SimSun", 245, true);
        }
        dc.Pop();
        Line(84, 1307, 996, 1307, muted);
        Text("AURA RESONANCE", 540, 1343, 21, ink, "Georgia", 300, true);
    }

    private void DrawFoil()
    {
        Box(12, 12, 1056, 1416, null, foil, 16);
        Box(32, 32, 1016, 1376, null, foil, 3);
        dc.PushOpacity(.11);
        dc.DrawGeometry(foil, null, Geometry.Parse("M32,380 L384,32 H538 L32,538Z M32,591 L591,32 H620 L32,620Z M1048,490 V777 L417,1408 H130Z M1048,803 V826 L466,1408 H443Z"));
        dc.Pop();
        var glow = new RadialGradientBrush(Color.FromArgb(204, 255, 255, 255), Color.FromArgb(0, 160, 221, 255));
        (int X, int Y, int Radius)[] flares = [(63,258,38),(986,156,49),(1030,958,35),(82,1197,38),(1009,1385,18),(438,44,19),(688,1398,29)];
        foreach (var (x, y, size) in flares)
        {
            Circle(x, y, size * 1.7, glow);
            Star(x, y, size, Brushes.White);
            dc.PushTransform(new RotateTransform(45, x, y));
            Star(x, y, size * .55, Brushes.White);
            dc.Pop();
        }
        if (form) return;
        var (cx, cy, radius) = rank ? (740, 539, 207) : (540, 549, 194);
        foreach (int angle in new[] { 224, 250, 321, 92, 135 })
        {
            dc.PushTransform(new RotateTransform(angle, cx, cy));
            Circle(cx + radius, cy, 51, glow);
            Star(cx + radius, cy, 36, Brushes.White);
            dc.Pop();
        }
    }
}
