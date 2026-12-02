using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;

namespace Aura.Wpf;

internal partial class ProgressTreeView
{
    // Only the template's visual surface moves. Layout, camera anchors and automation
    // bounds stay at the destination even while a branch and the camera are both moving.
    public static readonly DependencyProperty EntryOpacityProperty = DependencyProperty.RegisterAttached(
        "EntryOpacity", typeof(double), typeof(ProgressTreeView), new PropertyMetadata(1.0));
    public static double GetEntryOpacity(DependencyObject owner) => (double)owner.GetValue(EntryOpacityProperty);
    public static void SetEntryOpacity(DependencyObject owner, double value) => owner.SetValue(EntryOpacityProperty, value);
    public static readonly DependencyProperty EntryTransformProperty = DependencyProperty.RegisterAttached(
        "EntryTransform", typeof(Transform), typeof(ProgressTreeView), new PropertyMetadata(Transform.Identity));
    public static Transform GetEntryTransform(DependencyObject owner) => (Transform)owner.GetValue(EntryTransformProperty);
    public static void SetEntryTransform(DependencyObject owner, Transform value) => owner.SetValue(EntryTransformProperty, value);

    private const double EntranceMs = 315, StepDelayMs = 100, MaxStartDelayMs = 580, LinkMs = 155;
    private readonly Func<bool> _revealEnabled;
    private bool _awaitingFirstAppearance, _presentedFreight;
    private readonly DispatcherTimer _entranceTimer = new(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(16) };
    private sealed record Entrance(ContentControl Card, MatrixTransform Pose, RectangleGeometry Corridor, bool Down, double Start);
    private sealed record LinkEntrance(Grid Link, ScaleTransform Grow, bool Down, double Start);
    private readonly Dictionary<string, Entrance> _entrances = new(StringComparer.Ordinal);
    private readonly List<LinkEntrance> _linkEntrances = [];
    private static double MotionTime => (double)Stopwatch.GetTimestamp() * 1000 / Stopwatch.Frequency;

    private void StartEntrances(HashSet<string> previousIds)
    {
        if (_cards.Count == 0)
        {
            _awaitingFirstAppearance = _presentedFreight = false;
            EndEntrances();
            return;
        }
        if (!IsVisible || !IsLoaded)
        {
            // RuntimeStatusView can populate the tree just before its Expander opens.
            // Only defer its very first appearance, never replay history on a tab switch.
            _awaitingFirstAppearance = !_presentedFreight;
            EndEntrances();
            return;
        }
        if (!_presentedFreight) previousIds.Clear();
        _awaitingFirstAppearance = false;
        _presentedFreight = true;
        if (!_revealEnabled()) { EndEntrances(); return; }
        double now = MotionTime;
        // A structural receipt rebuilds the Grid. Rebind a surviving entrance using
        // its original start time, including any remaining delay; never rewind it.
        var retained = _entrances.Where(p => p.Value.Start + EntranceMs > now && _cards.ContainsKey(p.Key))
            .ToDictionary(p => p.Key, p => p.Value.Start, StringComparer.Ordinal);
        _entrances.Clear();
        _linkEntrances.Clear();
        var incoming = _edges.ToDictionary(e => e.To, StringComparer.Ordinal);
        var pending = new Dictionary<string, (double Barrier, double Delay)>(StringComparer.Ordinal);
        // Cards are emitted in visible tree order, so each predecessor has already been considered.
        foreach (var id in _cards.Keys)
        {
            if (previousIds.Contains(id) || !incoming.TryGetValue(id, out var edge)) continue;
            double step = edge.IsStem ? 135 : StepDelayMs;
            if (pending.TryGetValue(edge.From, out var parent))
                pending[id] = (parent.Barrier, parent.Delay + step);
            else
                pending[id] = (retained.TryGetValue(edge.From, out var started) ? Math.Max(0, started + step - now) : 0, 0);
        }
        // Keep short sequences distinct, but don't make a long route take seconds to appear.
        double rate = 1;
        foreach (var (barrier, delay) in pending.Values)
            if (delay > 0) rate = Math.Min(rate, Math.Max(StepDelayMs, MaxStartDelayMs - barrier) / delay);
        foreach (var (id, plan) in pending)
            retained[id] = now + plan.Barrier + plan.Delay * rate;
        foreach (var (id, start) in retained)
        {
            if (!incoming.TryGetValue(id, out var edge)) continue; // the first root is a stable anchor
            var card = _cards[id];
            var pose = new MatrixTransform();
            SetEntryTransform(card, pose);
            // Show the emerging surface inside its own row/connector, never on
            // top of the label of the parent or sibling it is emerging from.
            var corridor = new RectangleGeometry();
            card.Clip = corridor;
            _entrances[id] = new(card, pose, corridor, edge.IsStem, start);
        }
        foreach (var edge in _edges)
        {
            if (edge.Line.Parent is not Grid link) continue;
            bool entering = _entrances.TryGetValue(edge.To, out var to);
            if (!entering && !_entrances.ContainsKey(edge.From)) continue;
            double start = entering ? to!.Start : _entrances[edge.From].Start + StepDelayMs;
            if (start + LinkMs <= now) continue;
            var grow = new ScaleTransform();
            link.RenderTransformOrigin = edge.IsStem ? new Point(.5, 0) : new Point(0, .5);
            link.RenderTransform = grow;
            _linkEntrances.Add(new(link, grow, edge.IsStem, start));
        }
        PaintEntrances();
        if (_entrances.Count != 0 || _linkEntrances.Count != 0) _entranceTimer.Start();
    }

    private void PresentFreightIfReady()
    {
        if (_awaitingFirstAppearance && IsLoaded && IsVisible)
            StartEntrances(new(StringComparer.Ordinal));
    }

    private void PaintEntrances()
    {
        if (!_revealEnabled() || !IsVisible) { EndEntrances(); return; }
        double now = MotionTime;
        List<string>? finished = null;
        foreach (var (id, item) in _entrances)
        {
            double t = Math.Clamp((now - item.Start) / EntranceMs, 0, 1);
            if (t >= 1 || item.Card.IsKeyboardFocusWithin)
            {
                Finish(item);
                (finished ??= []).Add(id);
                continue;
            }
            // The first child's centre emerges from the parent's bottom port. Later
            // siblings enter from the preceding horizontal connector. A subtle scale
            // overshoot settles independently of translation (no camera bounce).
            double remaining = 1 - t;
            double rest = remaining * remaining * (1 + 2 * t);
            double scale = 1 + .30 * remaining * remaining * (1.7 - 2.7 * remaining);
            double height = Math.Max(48, item.Card.ActualHeight);
            double left = item.Down ? -4 : -SequenceGap, top = item.Down ? -SequenceDrop : -4;
            var clip = new Rect(left, top, NodeWidth - left + 4, height - top + 4);
            if (item.Corridor.Rect != clip) item.Corridor.Rect = clip;
            double x = item.Down ? 0 : -(NodeWidth * .5 + SequenceGap) * rest;
            double y = item.Down ? -(height * .5 + SequenceDrop) * rest : 0;
            item.Pose.Matrix = new Matrix(scale, 0, 0, scale, x, y);
            double fade = Math.Min(1, t * 1.9);
            SetEntryOpacity(item.Card, fade * fade * (3 - 2 * fade));
            item.Card.IsHitTestVisible = t >= .35;
        }
        if (finished != null) foreach (string id in finished) _entrances.Remove(id);
        for (int i = _linkEntrances.Count - 1; i >= 0; i--)
        {
            var item = _linkEntrances[i];
            double t = Math.Clamp((now - item.Start) / LinkMs, 0, 1);
            if (t >= 1) { Finish(item); _linkEntrances.RemoveAt(i); continue; }
            double length = t * (2 - t);
            if (item.Down) item.Grow.ScaleY = length; else item.Grow.ScaleX = length;
            item.Link.Opacity = length;
        }
        if (_entrances.Count == 0 && _linkEntrances.Count == 0) _entranceTimer.Stop();
    }

    private static void Finish(Entrance item)
    {
        item.Card.ClearValue(EntryOpacityProperty);
        item.Card.ClearValue(EntryTransformProperty);
        item.Card.ClearValue(ClipProperty);
        item.Card.ClearValue(IsHitTestVisibleProperty);
    }

    private static void Finish(LinkEntrance item)
    {
        item.Link.ClearValue(RenderTransformProperty);
        item.Link.ClearValue(RenderTransformOriginProperty);
        item.Link.ClearValue(OpacityProperty);
    }

    private void EndEntrances()
    {
        _entranceTimer.Stop();
        foreach (var item in _entrances.Values) Finish(item);
        foreach (var item in _linkEntrances) Finish(item);
        _entrances.Clear();
        _linkEntrances.Clear();
    }
}
