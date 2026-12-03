using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Input;
using System.Windows.Media;
using V3 = System.Windows.Media.Media3D.Vector3D;

namespace Aura.Wpf;

internal sealed partial class DiveCubeCanvas : FrameworkElement
{
    // Solver faces U,R,F,D,L,B, transformed from its axes into (x,-y,-z).
    private readonly record struct Frame(V3 Normal, V3 U, V3 V);
    private readonly record struct Tile(int Slot, V3 Center, Frame Axes, bool Interior = false);
    private static readonly V3 X = new(1, 0, 0), Y = new(0, 1, 0), Z = new(0, 0, 1);
    private static readonly Frame[] Faces =
        [new(Y, X, Z), new(X, -Z, -Y), new(Z, X, -Y), new(-Y, X, -Z), new(-X, Z, -Y), new(-Z, -X, -Y)];
    private static readonly V3[] SolverAxes = [X, -Y, -Z];
    private const double DefaultYaw = .65, DefaultPitch = .53;
    private double yaw = DefaultYaw, pitch = DefaultPitch;
    private bool showCallouts = true;
    private Point? drag;
    private DiveBoard? board;
    private DiveAction? action;
    private string? animationId;
    private readonly Stopwatch motion = new();
    private double progress;
    private double duration;
    private bool manualOrbit;
    private readonly Stopwatch cameraMotion = new();
    private double fromYaw, fromPitch, toYaw, toPitch;

    private Dictionary<(string, Frame), DrawingGroup> previousPieces = [];
    public DiveCubeCanvas()
    {
        ClipToBounds = true;
        RenderOptions.SetBitmapScalingMode(this, BitmapScalingMode.HighQuality);
        Focusable = true;
        Cursor = Cursors.Hand;
        AutomationProperties.SetName(this, "识海深潜立体棋盘");
        AutomationProperties.SetHelpText(this, "拖动或按方向键旋转视角，按 Home 复位。");
        Unloaded += (_, _) => { Settle(); FinishCamera(); };
        IsVisibleChanged += (_, _) => { if (!IsVisible) { Settle(); FinishCamera(); } };
    }

    internal bool ShowCallouts
    {
        get => showCallouts;
        set { if (showCallouts != value) { showCallouts = value; InvalidateVisual(); } }
    }

    internal void Present(DiveBoard? board, DiveAction? action, bool animate, string rootPath)
    {
        LoadIcons(rootPath);
        var sameAction = this.board?.Key == board?.Key && this.action?.Id == action?.Id &&
                         this.action?.State == action?.State && this.action == action;
        bool changedBoard = this.board?.Key != board?.Key;
        bool firstBoard = this.board == null;
        this.board = board;
        this.action = action;
        if (!sameAction || board == null)
        {
            Settle();
            if (changedBoard || action == null) animationId = null;
            progress = 0;
            if (board != null && action is { State: "confirmed" } &&
                (action.Kind == "move" && action.From == board.Player ||
                 action.Kind == "rotate" && (action.From == null || action.From == board.Player)))
            {
                bool play = animate && SurfaceMotion.Enabled && IsVisible && animationId != action.Id;
                animationId = action.Id;
                progress = play ? 0 : 1;
                if (play)
                {
                    duration = action.Kind == "rotate" ? 850 : 540;
                    motion.Restart();
                    CompositionTarget.Rendering += FrameTick;
                }
            }
        }
        else if (!animate) Settle();
        if (!manualOrbit) FollowPlayer(reset: false, animate && !firstBoard);
        InvalidateVisual();
    }

    internal void ResetView()
    {
        manualOrbit = false;
        FollowPlayer(reset: true, animate: true);
    }

    private void FrameTick(object? sender, EventArgs e)
    {
        var t = Math.Clamp(motion.Elapsed.TotalMilliseconds / duration, 0, 1);
        progress = t * t * t * (t * (t * 6 - 15) + 10);
        if (t >= 1 || !SurfaceMotion.Enabled) Settle();
        InvalidateVisual();
    }

    private void Settle()
    {
        if (!motion.IsRunning) return;
        motion.Stop();
        CompositionTarget.Rendering -= FrameTick;
        progress = 1;
        InvalidateVisual();
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        if (board == null) return;
        Focus();
        if (e.ClickCount > 1) { ResetView(); e.Handled = true; return; }
        if (CaptureMouse()) { drag = e.GetPosition(this); e.Handled = true; }
    }
    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (drag is not { } origin || !IsMouseCaptured) return;
        var point = e.GetPosition(this);
        var delta = point - origin;
        drag = point;
        Orbit(delta.X * .009, delta.Y * .008);
        e.Handled = true;
    }
    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonUp(e);
        if (drag == null) return;
        ReleaseMouseCapture();
        e.Handled = true;
    }
    protected override void OnLostMouseCapture(MouseEventArgs e) { base.OnLostMouseCapture(e); drag = null; }
    protected override void OnKeyDown(KeyEventArgs e)
    {
        base.OnKeyDown(e);
        switch (e.Key)
        {
            case Key.Home: ResetView(); break;
            case Key.Left: Orbit(-.14, 0); break;
            case Key.Right: Orbit(.14, 0); break;
            case Key.Up: Orbit(0, .14); break;
            case Key.Down: Orbit(0, -.14); break;
            default: return;
        }
        e.Handled = true;
    }
    private void Orbit(double horizontal, double vertical)
    {
        if (horizontal == 0 && vertical == 0) return;
        manualOrbit = true;
        StopCamera();
        yaw = Math.IEEERemainder(yaw + horizontal, Math.Tau);
        pitch = Math.Clamp(pitch + vertical, -1.48, 1.48);
        previousPieces.Clear();
        InvalidateVisual();
    }

    private void FollowPlayer(bool reset, bool animate)
    {
        var current = new Camera(yaw, pitch, 1, new()).Eye;
        var preferred = reset ? new Camera(DefaultYaw, DefaultPitch, 1, new()).Eye : current;
        var faces = new List<V3>(2);
        if (board is { Size: >= 3 and <= 5 } b && IsSlot(b.Player, b.Size))
        {
            var player = SlotTile(b.Player!.Value, b.Size);
            faces.Add(player.Axes.Normal);
            if (action is { Kind: "rotate", Axis: >= 0 and <= 2, Layer: not null, Sign: -1 or 1 } turn &&
                turn.From == b.Player)
            {
                var axis = SolverAxes[turn.Axis.Value];
                double layer = turn.Layer.Value / (b.Size % 2 == 0 ? 2d : 1d);
                if (Math.Abs(Dot(player.Center, axis) - layer) < .001)
                    faces.Add(Rotate(player.Axes.Normal, axis, turn.Sign.Value * Math.PI / 2));
            }
        }
        bool Readable(V3 eye) => faces.All(n => Dot(eye, n) >= .30);
        if (!reset && cameraMotion.IsRunning && Readable(new Camera(toYaw, toPitch, 1, new()).Eye))
        {
            if (!animate || !SurfaceMotion.Enabled) FinishCamera();
            return;
        }
        if (!reset && Readable(current)) { StopCamera(); return; }
        // Preserve the existing three-quarter composition and only bring an edge-on or hidden face forward.
        if (!Readable(preferred))
            foreach (var normal in faces)
            {
                if (Math.Abs(normal.X) > .99) preferred.X = Math.CopySign(Math.Max(.55, Math.Abs(preferred.X)), normal.X);
                if (Math.Abs(normal.Y) > .99) preferred.Y = Math.CopySign(Math.Max(.55, Math.Abs(preferred.Y)), normal.Y);
                if (Math.Abs(normal.Z) > .99) preferred.Z = Math.CopySign(Math.Max(.55, Math.Abs(preferred.Z)), normal.Z);
            }
        preferred = Normalized(preferred);
        fromYaw = yaw; fromPitch = pitch;
        toYaw = yaw + Math.IEEERemainder(Math.Atan2(preferred.X, preferred.Z) - yaw, Math.Tau);
        toPitch = Math.Asin(Math.Clamp(preferred.Y, -1, 1));
        if (!animate || !IsVisible || !SurfaceMotion.Enabled || Math.Abs(toYaw - yaw) + Math.Abs(toPitch - pitch) < .004)
        {
            FinishCamera(force: true);
            return;
        }
        if (!cameraMotion.IsRunning) CompositionTarget.Rendering += CameraTick;
        cameraMotion.Restart();
    }

    private void CameraTick(object? sender, EventArgs e)
    {
        double t = Math.Min(1, cameraMotion.Elapsed.TotalMilliseconds / 520);
        if (t >= 1 || !SurfaceMotion.Enabled) { FinishCamera(); return; }
        double f = t * t * t * (t * (t * 6 - 15) + 10);
        yaw = fromYaw + (toYaw - fromYaw) * f;
        pitch = fromPitch + (toPitch - fromPitch) * f;
        previousPieces.Clear();
        InvalidateVisual();
    }
    private void StopCamera()
    {
        if (!cameraMotion.IsRunning) return;
        cameraMotion.Stop();
        CompositionTarget.Rendering -= CameraTick;
    }
    private void FinishCamera(bool force = false)
    {
        if (!force && !cameraMotion.IsRunning) return;
        StopCamera();
        yaw = Math.IEEERemainder(toYaw, Math.Tau);
        pitch = toPitch;
        previousPieces.Clear();
        InvalidateVisual();
    }

    private readonly struct Camera(double yaw, double pitch, double unit, Point center)
    {
        internal readonly V3 Right = new(Math.Cos(yaw), 0, -Math.Sin(yaw));
        internal readonly V3 Down = new(Math.Sin(yaw) * Math.Sin(pitch), -Math.Cos(pitch), Math.Cos(yaw) * Math.Sin(pitch));
        internal readonly V3 Eye = new(Math.Sin(yaw) * Math.Cos(pitch), Math.Sin(pitch), Math.Cos(yaw) * Math.Cos(pitch));
        internal readonly double Unit = unit;
        internal Point Project(V3 v) => new(center.X + Dot(v, Right) * Unit, center.Y + Dot(v, Down) * Unit);
        internal Matrix Surface(V3 c, Frame axes)
        {
            var p = Project(c);
            return new(Dot(axes.U, Right) * Unit, Dot(axes.U, Down) * Unit,
                Dot(axes.V, Right) * Unit, Dot(axes.V, Down) * Unit, p.X, p.Y);
        }
    }

    private static double Dot(V3 a, V3 b) => V3.DotProduct(a, b);
    private static V3 Normalized(V3 v) => v.Length > 1e-8 ? v / v.Length : new();
    private static V3 Rotate(V3 p, V3 axis, double angle) =>
        p * Math.Cos(angle) + V3.CrossProduct(axis, p) * Math.Sin(angle) + axis * (Dot(axis, p) * (1 - Math.Cos(angle)));
    private static Tile SlotTile(int slot, int size)
    {
        var area = size * size;
        var axes = Faces[slot / area];
        var half = (size - 1) * .5;
        return new(slot, axes.Normal * half + axes.U * (slot % size - half) +
            axes.V * (slot % area / size - half), axes);
    }
    private static Tile Turn(Tile t, V3 axis, double a) => a == 0 ? t :
        t with { Center = Rotate(t.Center, axis, a), Axes = new(Rotate(t.Axes.Normal, axis, a), Rotate(t.Axes.U, axis, a), Rotate(t.Axes.V, axis, a)) };
    private static bool IsSlot(int? slot, int size) => slot >= 0 && slot < 6 * size * size;

    protected override void OnRender(DrawingContext dc)
    {
        base.OnRender(dc);
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(RenderSize));
        if (board is not { Size: >= 3 and <= 5 } b || ActualWidth < 2 || ActualHeight < 2) return;
        int n = b.Size;
        var half = (n - 1) * .5;
        double unit = Math.Min(ActualWidth / (n * 1.58 + 1.5), ActualHeight / (n * 1.58 + 1.28));
        var cam = new Camera(yaw, pitch, unit, new(ActualWidth * .50, ActualHeight * .518));
        var shadowPoint = new Point(ActualWidth * .50, ActualHeight * .518 + unit * n * .67);
        dc.DrawEllipse(GroundShadow, null, shadowPoint, unit * n * .68, unit * n * .105);
        var a = action;
        bool showDirection = a?.State is "planned" or "submitted";
        bool rotate = a is { Kind: "rotate", State: "planned" or "submitted" or "confirmed", Axis: >= 0 and <= 2, Sign: 1 or -1, Layer: not null };
        var axis = rotate ? SolverAxes[a!.Axis!.Value] : default;
        var layer = rotate ? a!.Layer!.Value / (n % 2 == 0 ? 2d : 1d) : 0;
        rotate &= Math.Abs(layer) <= half && Math.Abs(layer + half - Math.Round(layer + half)) < .001;
        bool Selected(V3 center) => rotate && Math.Abs(Dot(center, axis) - layer) < .001;
        double angle = rotate && a!.State == "confirmed" ? a.Sign!.Value * Math.PI * .5 * progress : 0;
        bool moving = a is { Kind: "move", State: "planned" or "submitted" or "confirmed" } &&
            IsSlot(a.From, n) && IsSlot(a.To, n) && a.From == b.Player && a.From != a.To && a.From / (n * n) == a.To / (n * n);
        var surfaces = new List<(Tile Tile, bool Selected, double Depth)>();
        void AddSurface(Tile t)
        {
            bool selected = Selected(t.Center);
            var turned = selected ? Turn(t, axis, angle) : t;
            if (Dot(turned.Axes.Normal, cam.Eye) > .01)
                surfaces.Add((turned, selected, Dot(turned.Center + turned.Axes.Normal * .497, cam.Eye)));
        }
        for (int i = 0; i < n * n * 6; ++i) AddSurface(SlotTile(i, n));
        if (Math.Abs(Math.Sin(2 * angle)) > .002)
        {
            // Dark cut surfaces belong to the two cubies on either side of each exposed seam.
            foreach (var direction in Faces.Where(f => Math.Abs(Dot(f.Normal, axis)) > .99))
                for (int row = 0; row < n; row++) for (int col = 0; col < n; col++)
                        foreach (var level in new[] { layer, layer - Dot(direction.Normal, axis) })
                        {
                            if (Math.Abs(level) > half || Math.Abs(level + Dot(direction.Normal, axis)) > half) continue;
                            AddSurface(new(-1, axis * level + direction.U * (col - half) + direction.V * (row - half), direction, true));
                        }
        }
        foreach (var s in surfaces.OrderBy(x => x.Depth))
        {
            var t = s.Tile;
            string kind = t.Slot >= 0 && t.Slot < b.Nodes.Count ? b.Nodes[t.Slot] : "unknown";
            DrawTile(dc, cam, t, StyleFor(kind), s.Selected && (showDirection || motion.IsRunning),
                moving && showDirection && t.Slot == a!.To);
        }
        if (moving && a!.State != "confirmed") DrawMoveArrow(dc, cam, SlotTile(a.From!.Value, n), SlotTile(a.To!.Value, n));

        var tokens = new List<(string Kind, V3 Surface, Frame Axes, double Depth)>();
        void AddToken(string kind, int? slot)
        {
            if (!IsSlot(slot, n)) return;
            var t = SlotTile(slot!.Value, n);
            if (Selected(t.Center)) t = Turn(t, axis, angle);
            if (Dot(t.Axes.Normal, cam.Eye) < .075) return;
            var surface = t.Center + t.Axes.Normal * .508;
            if (kind == "player" && moving && a!.State == "confirmed" && a.From == slot)
                surface += (SlotTile(a.To!.Value, n).Center - t.Center) * progress;
            tokens.Add((kind, surface, t.Axes, Dot(surface, cam.Eye)));
        }
        foreach (var slot in b.Inspirations.Distinct()) AddToken("inspiration", slot);
        AddToken("singularity", b.Singularity);
        AddToken("player", b.Player);
        var labels = new List<(Point Anchor, string Text, Color Color, int Side, double Lift)>();
        var projectedPieces = new Dictionary<(string, Frame), DrawingGroup>();
        foreach (var token in tokens.OrderBy(t => t.Depth))
        {
            var key = (token.Kind, token.Axes);
            if (!projectedPieces.TryGetValue(key, out var mesh))
            {
                if (!previousPieces.TryGetValue(key, out mesh)) mesh = ProjectPiece(token.Kind, token.Axes, cam);
                projectedPieces[key] = mesh;
            }
            var p = cam.Project(token.Surface);
            dc.PushTransform(new MatrixTransform(unit, 0, 0, unit, p.X, p.Y));
            dc.DrawDrawing(mesh);
            dc.Pop();
            var anchor = cam.Project(token.Surface + token.Axes.Normal * (token.Kind == "player" ? .67 : .27));
            var label = token.Kind switch { "player" => "玩家", "singularity" => "奇点", _ => "灵感" };
            if (!labels.Any(other => other.Text == label))
                labels.Add((anchor, label, token.Kind switch { "player" => Ink(0x956283), "singularity" => Ink(0xab5063), _ => Ink(0x986d23) },
                    token.Kind == "singularity" ? 1 : -1, token.Kind == "player" ? -.48 : .12));
        }
        previousPieces = projectedPieces;
        if (rotate && (showDirection || motion.IsRunning)) DrawTurnArrow(dc, cam, axis, layer, a!.Sign!.Value, n);
        if (moving && a!.State != "confirmed")
        {
            var target = SlotTile(a.To!.Value, n);
            if (Dot(target.Axes.Normal, cam.Eye) > .075)
            {
                string name = target.Slot < b.Nodes.Count ? NodeLabel(StyleFor(b.Nodes[target.Slot])) : "";
                labels.Add((cam.Project(target.Center + target.Axes.Normal * .55), name.Length == 0 ? "目标" : "目标 · " + name,
                    Ink(0x85679d), 1, -.93));
            }
        }
        if (ShowCallouts && ActualWidth >= 500 && unit >= 34)
            DrawCallouts(dc, labels, unit);
    }
}
