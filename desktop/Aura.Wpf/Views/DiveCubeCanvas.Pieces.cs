using System.Windows;
using System.Windows.Media;
using V3 = System.Windows.Media.Media3D.Vector3D;

namespace Aura.Wpf;

internal sealed partial class DiveCubeCanvas
{
    // Piece coordinates use local Y out of the sticker, with X and Z along its two tangents.
    private sealed record Facet(V3[] Vertices, V3 Normal, V3 Center, Color Tint);
    private static readonly Dictionary<string, List<Facet>> Meshes = new()
    {
        ["player"] = PawnMesh(),
        ["singularity"] = SingularityMesh(),
        ["inspiration"] = InspirationMesh()
    };
    private static readonly Dictionary<string, DrawingImage> Legends = [];
    private static readonly V3 Lamp = new(-.36, .84, .40);

    internal static DrawingImage LegendIcon(string key)
    {
        if (!Meshes.ContainsKey(key)) return new DrawingImage();
        if (Legends.TryGetValue(key, out var image)) return image;
        var g = new DrawingGroup();
        using (var dc = g.Open())
        {
            dc.DrawRectangle(Brushes.Transparent, null, new(0, 0, 72, 72));
            var cam = new Camera(.40, key == "inspiration" ? 1.02 : .32, 1, new());
            double scale = key == "player" ? 72 : 65;
            double center = key == "player" ? .42 : key == "inspiration" ? .22 : .37;
            dc.PushTransform(new MatrixTransform(scale, 0, 0, scale, 36, 36 + center * scale * Math.Cos(key == "inspiration" ? 1.02 : .32)));
            dc.DrawDrawing(ProjectPiece(key, new(new(0, 1, 0), new(1, 0, 0), new(0, 0, 1)), cam));
            dc.Pop();
        }
        return Legends[key] = Frozen(new DrawingImage(g));
    }

    private static void Faceted(List<Facet> mesh, Color color, V3 outward, params V3[] vertices)
    {
        var normal = Normalized(V3.CrossProduct(vertices[1] - vertices[0], vertices[2] - vertices[0]));
        if (Dot(normal, outward) < 0) normal = -normal;
        V3 center = new();
        foreach (var v in vertices) center += v;
        mesh.Add(new(vertices, normal, center / vertices.Length, color));
    }

    private static List<Facet> PawnMesh()
    {
        var mesh = new List<Facet>();
        var plum = Ink(0x84487e); var rose = Ink(0xd981b7); var pearl = Ink(0xefaecc);
        (double H, double R, Color C)[] profile =
        [(.016,.175,plum),(.032,.204,plum),(.058,.215,rose),(.079,.209,pearl),
         (.092,.182,plum),(.105,.183,rose),(.118,.196,pearl),(.140,.184,rose),(.170,.155,rose),
         (.236,.142,rose),(.346,.100,rose),(.408,.074,rose),(.449,.066,rose),(.465,.092,plum),
         (.481,.108,pearl),(.498,.110,rose),(.515,.076,plum),(.535,.065,rose)];
        const int segments = 24;
        V3 PointAt(int j, int i)
        {
            var a = Math.Tau * i / segments;
            return new(Math.Cos(a) * profile[j].R, profile[j].H, Math.Sin(a) * profile[j].R);
        }
        for (int j = 1; j < profile.Length; j++) for (int i = 0; i < segments; i++)
            {
                var a = Math.Tau * (i + .5) / segments;
                Faceted(mesh, profile[j].C, new(Math.Cos(a), 0, Math.Sin(a)), PointAt(j - 1, i), PointAt(j - 1, i + 1), PointAt(j, i + 1), PointAt(j, i));
            }
        return mesh;
    }

    private static List<Facet> SingularityMesh()
    {
        var mesh = new List<Facet>();
        var wine = Ink(0x852042); var ruby = Ink(0xc1264b); var scarlet = Ink(0xf14450);
        void Shard(V3 start, V3 dir, double r, Color color)
        {
            var axis = Normalized(dir);
            var side = Normalized(V3.CrossProduct(axis, Math.Abs(axis.Y) > .82 ? new(1, 0, 0) : new(0, 1, 0)));
            var other = V3.CrossProduct(axis, side);
            var ridge = start + dir * .24;
            V3 Vertex(int i)
            {
                var a = Math.Tau * i / 4 + .19;
                return ridge + side * (Math.Cos(a) * r) + other * (Math.Sin(a) * r * .80);
            }
            for (int i = 0; i < 4; i++)
            {
                var a = Vertex(i); var b = Vertex(i + 1); var outward = a + b - 2 * ridge;
                Faceted(mesh, color, outward, a, b, start + dir);
                Faceted(mesh, wine, outward, a, b, start - dir * .16);
            }
        }
        V3 core = new(0, .37, 0);
        (V3 Dir, double Radius, Color Tint)[] rays =
        [(new(-.40,.16,-.14),.105,wine),(new(.14,.48,-.03),.080,scarlet),(new(.31,.22,.28),.082,ruby),
         (new(-.16,.16,.46),.098,scarlet),(new(-.27,-.18,.20),.069,wine),(new(.27,-.18,-.26),.081,ruby),
         (new(.39,.02,-.13),.070,scarlet),(new(-.10,-.27,-.28),.086,ruby),(new(-.18,.04,-.41),.084,wine),
         (new(.02,-.30,.21),.062,scarlet),(new(-.12,.33,.08),.062,ruby)];
        foreach (var ray in rays) Shard(core, ray.Dir, ray.Radius, ray.Tint);
        Shard(new(-.30, .67, -.13), new(-.04, .085, -.035), .025, scarlet);
        Shard(new(.27, .56, .26), new(.069, .037, .06), .023, ruby);
        for (int i = 0; i < 4; i++)
        {
            V3 Belt(int j) => core + new V3(Math.Cos(j * Math.PI / 2) * .125, 0, Math.Sin(j * Math.PI / 2) * .13);
            var a = Belt(i); var b = Belt(i + 1); var away = a + b - 2 * core;
            Faceted(mesh, ruby, away + new V3(0, .1, 0), a, b, core + new V3(0, .145, 0));
            Faceted(mesh, wine, away - new V3(0, .1, 0), a, b, core - new V3(0, .12, 0));
        }
        return mesh;
    }

    private static List<Facet> InspirationMesh()
    {
        var mesh = new List<Facet>();
        var amber = Ink(0xefac2c); var gold = Ink(0xfbc74c);
        const double r = .305, tube = .033, tilt = .36;
        static V3 Lift(double x, double y, double z) =>
            new(x, .24 + y * Math.Cos(tilt) + z * Math.Sin(tilt), z * Math.Cos(tilt) - y * Math.Sin(tilt));
        static V3 Hoop(double a, double b)
        {
            var d = r + tube * Math.Cos(b);
            return Lift(d * Math.Cos(a), tube * Math.Sin(b), d * Math.Sin(a));
        }
        const int segments = 32, sides = 6;
        double da = Math.Tau / segments, db = Math.Tau / sides;
        for (int i = 0; i < segments; i++) for (int j = 0; j < sides; j++)
            {
                var a = da * i; var b = db * j;
                var center = Lift(r * Math.Cos(a + da / 2), 0, r * Math.Sin(a + da / 2));
                Faceted(mesh, gold, Hoop(a + da / 2, b + db / 2) - center, Hoop(a, b), Hoop(a + da, b), Hoop(a + da, b + db), Hoop(a, b + db));
            }
        foreach (var (angle, size) in new[] { (-.79, .109), (2.35, .169) })
        {
            double x = r * Math.Cos(angle), z = r * Math.Sin(angle);
            V3 Star(int i)
            {
                double s = i % 2 == 0 ? size : size * .41, a = i * Math.PI / 4 + .1;
                return Lift(x + s * Math.Cos(a), .030, z + s * Math.Sin(a));
            }
            var tip = Lift(x, .107, z); var bottom = Lift(x, -.029, z); var center = Lift(x, 0, z);
            for (int i = 0; i < 8; i++)
            {
                Faceted(mesh, i % 2 == 0 ? Ink(0xffeca9) : gold, tip - center, Star(i), Star(i + 1), tip);
                Faceted(mesh, amber, bottom - center, Star(i), Star(i + 1), bottom);
            }
        }
        return mesh;
    }

    private static DrawingGroup ProjectPiece(string kind, Frame frame, Camera cam)
    {
        var group = new DrawingGroup();
        V3 Local(V3 world) => new(Dot(world, frame.U), Dot(world, frame.Normal), Dot(world, frame.V));
        var right = Local(cam.Right); var down = Local(cam.Down);
        var eye = Local(cam.Eye); var lamp = Local(Lamp); var halfway = Normalized(eye + lamp);
        Point P(V3 point) => new(Dot(point, right), Dot(point, down));
        using (var d = group.Open())
        {
            var alongU = P(new(1, 0, 0)); var alongV = P(new(0, 0, 1));
            d.PushTransform(new MatrixTransform(alongU.X, alongU.Y, alongV.X, alongV.Y, 0, 0));
            double radius = kind == "player" ? .30 : .35;
            d.DrawEllipse(PieceShadow, null, new(), radius, radius);
            d.Pop();
            if (kind == "singularity")
                d.DrawEllipse(new RadialGradientBrush(Color.FromArgb(77, 232, 66, 83), Colors.Transparent), null, P(new(0, .37, 0)), .44, .44);
            var palette = new Dictionary<Color, (Brush Fill, Pen Edge)>();
            foreach (var f in Meshes[kind].Where(f => Dot(f.Normal, eye) > 0).OrderBy(f => Dot(f.Center, eye)))
            {
                double diffuse = .63 + .40 * Math.Max(0, Dot(f.Normal, lamp));
                double spec = Math.Pow(Math.Max(0, Dot(f.Normal, halfway)), 16) * 51;
                byte Shade(byte v) => (byte)Math.Min(255, Math.Round(v * diffuse + spec));
                var tint = Color.FromRgb(Shade(f.Tint.R), Shade(f.Tint.G), Shade(f.Tint.B));
                if (!palette.TryGetValue(tint, out var paint))
                {
                    var brush = Paint(tint);
                    palette[tint] = paint = (brush, Stroke(brush, .005));
                }
                d.DrawGeometry(paint.Fill, paint.Edge, PathThrough(f.Vertices.Select(P).ToArray(), true));
            }
            if (kind == "player")
            {
                var head = new RadialGradientBrush { GradientOrigin = new(.32, .26), Center = new(.52, .53), RadiusX = .56, RadiusY = .56 };
                foreach (var (offset, c) in new[] { (0d, 0xfff2fc), (.19, 0xf0b9de), (.5, 0xd281b7), (.79, 0xae5d97), (1, 0x793964) })
                    head.GradientStops.Add(new(Ink(c), offset));
                d.DrawEllipse(head, Stroke(Paint(Ink(0x7c416f)), .012), P(new(0, .662, 0)), .161, .161);
            }
        }
        return Frozen(group);
    }
}
