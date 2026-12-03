using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace Aura.Wpf;

internal partial class ProgressTreeView
{
    private readonly record struct CameraAnchor(string Id, Point Screen, double Distance);
    private readonly DispatcherTimer _cameraTimer = new(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(16) };
    private readonly TranslateTransform _edgeShift = new();
    private List<CameraAnchor> _startAnchors = [];
    private Point _cameraFrom, _cameraTo;
    private Vector _initialVelocity, _velocity;
    private long _cameraStart;
    private double _cameraDuration;
    private bool _framing;
    private Point? _panOrigin;
    private Point _scrollOrigin;
    private string? _framedFreightSection;
    private string? _framedFreightNext;
    private Size _framedFreightSize;

    private void StartPan(object sender, MouseButtonEventArgs e)
    {
        _panOrigin = null;
        // The native scrollbar handles its own dragging.
        for (var source = e.OriginalSource as Visual; source != null && source != Diagram;
             source = VisualTreeHelper.GetParent(source) as Visual)
            if (source is ScrollBar) return;
        _panOrigin = e.GetPosition(Diagram);
    }

    private void PanDiagram(object sender, MouseEventArgs e)
    {
        if (_panOrigin is not { } origin || e.LeftButton != MouseButtonState.Pressed)
        {
            _panOrigin = null;
            return;
        }
        var distance = e.GetPosition(Diagram) - origin;
        if (!Diagram.IsMouseCaptured)
        {
            if (Math.Abs(distance.X) < SystemParameters.MinimumHorizontalDragDistance &&
                Math.Abs(distance.Y) < SystemParameters.MinimumVerticalDragDistance) return;
            if (!Diagram.CaptureMouse()) return;
            BrowseManually();
            _scrollOrigin = new Point(Diagram.HorizontalOffset, Diagram.VerticalOffset);
            Diagram.Cursor = Cursors.ScrollAll;
        }
        Diagram.ScrollToHorizontalOffset(_scrollOrigin.X - distance.X);
        Diagram.ScrollToVerticalOffset(_scrollOrigin.Y - distance.Y);
        e.Handled = true;
    }

    private void EndPan(object sender, MouseButtonEventArgs e)
    {
        _panOrigin = null;
        if (!Diagram.IsMouseCaptured) return;
        Diagram.ReleaseMouseCapture();
        e.Handled = true;
    }

    private void PanCaptureLost(object sender, MouseEventArgs e)
    {
        if (!ReferenceEquals(e.OriginalSource, Diagram)) return;
        _panOrigin = null;
        Diagram.ClearValue(CursorProperty);
    }

    internal bool IsFollowing { get; private set; } = true;
    internal event EventHandler? FollowChanged;

    private void SetFollowing(bool value)
    {
        if (IsFollowing == value) return;
        IsFollowing = value;
        FollowChanged?.Invoke(this, EventArgs.Empty);
    }

    internal void ResumeFollow()
    {
        _startAnchors = CaptureAnchors();
        _framedFreightSection = null;
        SetFollowing(true);
        foreach (var node in _targetPath)
            if (_branchChoices.TryGetValue(node.Id, out bool expanded) && !expanded)
                _branchChoices.Remove(node.Id);
        ExpandTargetPath();
        RefreshDiagram();
        RequestCameraFrame();
    }

    private void ExpandTargetPath()
    {
        _autoExpanded.Clear();
        foreach (var node in _targetPath) _autoExpanded.Add(node.Id);
    }

    private void ResetCamera()
    {
        _panOrigin = null;
        if (Diagram.IsMouseCaptured) Diagram.ReleaseMouseCapture();
        _cameraTimer.Stop();
        _edgeShift.X = _edgeShift.Y = 0;
        _startAnchors = [];
        _pendingReveal = false;
        _framedFreightSection = _framedFreightNext = null;
    }

    private bool FreightLookaheadChanged() =>
        _keepAncestorsVisible && NextInSequence()?.Id != _framedFreightNext;

    private void RequestCameraFrame()
    {
        if (_framing || !IsFollowing || _targetPath.Count == 0) return;
        _pendingReveal = true;
        QueueReveal();
    }

    // Save positions in viewport coordinates, including any movement currently in flight.
    // If the old active leaf vanishes during reflow, a surviving nearby card anchors the new layout.
    private List<CameraAnchor> CaptureAnchors()
    {
        var anchors = new List<CameraAnchor>();
        if (!IsVisible || !IsLoaded) return anchors;
        var center = new Point(Diagram.ViewportWidth / 2, Diagram.ViewportHeight / 2);
        foreach (var (id, card) in _cards)
        {
            if (!card.IsArrangeValid || !card.IsDescendantOf(Diagram)) continue;
            var point = CenterOf(card, Diagram);
            anchors.Add(new(id, point, (point - center).LengthSquared));
        }
        anchors.Sort((a, b) => a.Distance.CompareTo(b.Distance));
        return anchors;
    }

    private static Point CenterOf(FrameworkElement card, Visual relativeTo) =>
        card.TransformToAncestor(relativeTo).Transform(new Point(card.ActualWidth / 2, card.ActualHeight / 2));

    private static Rect BoundsOf(FrameworkElement element, Visual relativeTo) =>
        element.TransformToAncestor(relativeTo).TransformBounds(new Rect(element.RenderSize));

    private static double CameraGutter(double viewport, double scene, double card)
    {
        // Center a scene that fits. A larger scene gets enough space to center an edge card.
        double extent = scene + 16 <= viewport ? scene : card;
        return Math.Max(8, Math.Floor((viewport - extent) / 2));
    }

    private void FrameTarget()
    {
        if (Diagram.Content is not Border { Child: FrameworkElement scene } content) return;
        var target = _targetPath.LastOrDefault(node => _cards.ContainsKey(node.Id));
        if (target == null) return;
        _framing = true;
        try
        {
            Diagram.UpdateLayout();
            if (Diagram.ViewportWidth <= 0 || Diagram.ViewportHeight <= 0) return;
            _pendingReveal = false;
            if (_startAnchors.Count == 0) _startAnchors = CaptureAnchors();
            bool moving = _cameraTimer.IsEnabled;
            var incomingVelocity = moving ? _velocity : new Vector();
            if (!ReferenceEquals(content.RenderTransform, _edgeShift))
            {
                _edgeShift.X = _edgeShift.Y = 0;
                content.RenderTransform = _edgeShift;
            }

            // Only the scene is scaled. All offsets, gutters and transformed bounds below use viewport DIPs.
            var card = _cards[target.Id];
            var sceneSize = BoundsOf(scene, content).Size;
            var cardSize = BoundsOf(card, content).Size;
            double xPad = _keepAncestorsVisible ? 12 : CameraGutter(Diagram.ViewportWidth, sceneSize.Width, cardSize.Width);
            double yPad = _keepAncestorsVisible ? 16 : CameraGutter(Diagram.ViewportHeight, sceneSize.Height, cardSize.Height);
            content.Padding = new Thickness(xPad, yPad, xPad, yPad);
            Diagram.UpdateLayout();

            var start = AlignedPosition(_startAnchors);
            _startAnchors.Clear();
            var focus = CenterOf(card, content);
            var top = focus.Y - Diagram.ViewportHeight / 2;
            var left = focus.X - Diagram.ViewportWidth / 2;
            if (_keepAncestorsVisible)
            {
                double width = Diagram.ViewportWidth, height = Diagram.ViewportHeight;
                var leaf = BoundsOf(card, content);
                var required = leaf;
                var next = NextInSequence();
                if (next != null && _cards.TryGetValue(next.Id, out var upcoming))
                    required = IncludeIfItFits(required, BoundsOf(upcoming, content), width, height);

                // A station (or travel leg) is one continuous sequence. If both actions already
                // fit, highlighting the next card need not change the reader's point of view.
                var section = _targetPath[0].Id;
                bool sameView = _framedFreightSection == section && _framedFreightSize == Diagram.RenderSize;
                _framedFreightSection = section;
                _framedFreightSize = Diagram.RenderSize;
                _framedFreightNext = next?.Id;
                // ScrollViewer rounds offsets to layout pixels. A subpixel at the edge is still visible.
                bool InView(Point pose) => new Rect(pose.X - .5, pose.Y - .5, width + 1, height + 1).Contains(required);
                if (sameView && start.X >= 0 && start.X <= Diagram.ScrollableWidth &&
                    start.Y >= 0 && start.Y <= Diagram.ScrollableHeight && InView(start))
                {
                    var currentPose = new Point(Diagram.HorizontalOffset - _edgeShift.X, Diagram.VerticalOffset - _edgeShift.Y);
                    if (moving && (currentPose - start).Length < 1 && InView(_cameraTo)) return;
                    _cameraTimer.Stop();
                    MoveCamera(start);
                    return;
                }

                // Keep some space ahead. Ancestors join the frame when their cards also fit.
                for (int i = _targetPath.Count - 2; i >= 0; i--)
                {
                    if (!_cards.TryGetValue(_targetPath[i].Id, out var parent)) continue;
                    required = IncludeIfItFits(required, BoundsOf(parent, content), width, height);
                }
                left = FrameSpan(focus.X - width * .40, required.Left, required.Right, width);
                top = FrameSpan(required.Top - 16, required.Top, required.Bottom, height);
            }
            _cameraTimer.Stop();
            _cameraTo = new Point(Math.Clamp(left, 0, Diagram.ScrollableWidth),
                Math.Clamp(top, 0, Diagram.ScrollableHeight));
            double distance = (_cameraTo - start).Length;
            if (!SurfaceMotion.Enabled || distance < 1)
            {
                MoveCamera(_cameraTo);
                return;
            }
            _cameraFrom = start;
            _cameraDuration = Math.Clamp(320 + 8 * Math.Sqrt(distance), 350, 720);
            // Carry motion across rapid events. Limit the initial tangent for a nearby target
            // so an about-face does not swing the viewport past a short destination.
            double tangent = incomingVelocity.Length * _cameraDuration;
            _initialVelocity = tangent > distance * 2 ? incomingVelocity * (distance * 2 / tangent) : incomingVelocity;
            _velocity = _initialVelocity;
            MoveCamera(start);
            _cameraStart = Stopwatch.GetTimestamp();
            _cameraTimer.Start();
        }
        finally { _framing = false; }
    }

    private static Rect IncludeIfItFits(Rect required, Rect candidate, double width, double height)
    {
        var union = Rect.Union(required, candidate);
        bool horizontal = union.Width <= width, vertical = union.Height <= height;
        return new Rect(horizontal ? union.X : required.X, vertical ? union.Y : required.Y,
            horizontal ? union.Width : required.Width, vertical ? union.Height : required.Height);
    }

    private static double FrameSpan(double preferred, double start, double end, double viewport)
    {
        var room = viewport - (end - start);
        if (room < 0) return start;
        double margin = Math.Min(8, room / 2);
        return Math.Clamp(preferred, end - viewport + margin, start - margin);
    }

    private void CameraTick(object? sender, EventArgs e)
    {
        if (!IsVisible || !IsFollowing) { _cameraTimer.Stop(); return; }
        double t = SurfaceMotion.Enabled ? Math.Min(1, Stopwatch.GetElapsedTime(_cameraStart).TotalMilliseconds / _cameraDuration) : 1;
        var travel = _cameraTo - _cameraFrom;
        double remaining = 1 - t;
        // Quintic Hermite easing gives the camera zero acceleration at both ends.
        // Its second weight carries the velocity of a move interrupted by a new target.
        double remainingSquared = remaining * remaining;
        double progress = t * t * t * (10 - 15 * t + 6 * t * t);
        double carry = t * remainingSquared * remaining * (1 + 3 * t);
        double progressRate = 30 * t * t * remainingSquared / _cameraDuration;
        double carryRate = remainingSquared * (1 - 3 * t) * (1 + 5 * t);
        _velocity = travel * progressRate + _initialVelocity * carryRate;
        MoveCamera(_cameraFrom + travel * progress + _initialVelocity * (_cameraDuration * carry));
        if (t >= 1) _cameraTimer.Stop();
    }

    private void MoveCamera(Point pose)
    {
        double x = Math.Clamp(pose.X, 0, Diagram.ScrollableWidth);
        double y = Math.Clamp(pose.Y, 0, Diagram.ScrollableHeight);
        // A collapsing subtree can leave the former camera outside the new scroll range.
        // The translation carries only that residual until the camera re-enters the scene.
        _edgeShift.X = x - pose.X;
        _edgeShift.Y = y - pose.Y;
        Diagram.ScrollToHorizontalOffset(x);
        Diagram.ScrollToVerticalOffset(y);
    }

    private Point AlignedPosition(List<CameraAnchor> anchors)
    {
        var start = new Point(Diagram.HorizontalOffset - _edgeShift.X, Diagram.VerticalOffset - _edgeShift.Y);
        foreach (var anchor in anchors)
            if (_cards.TryGetValue(anchor.Id, out var surviving))
                return start + (CenterOf(surviving, Diagram) - anchor.Screen);
        return start;
    }

    private void HoldBrowsingFrame(Border prior, List<CameraAnchor> anchors)
    {
        if (!IsVisible || anchors.Count == 0 || Diagram.Content is not Border content) return;
        content.Padding = prior.Padding;
        content.RenderTransform = _edgeShift;
        Diagram.UpdateLayout();
        MoveCamera(AlignedPosition(anchors));
        Diagram.UpdateLayout();
        KeepManualPosition();
    }

    private void KeepManualPosition()
    {
        if (Diagram.Content is not Border content || (_edgeShift.X == 0 && _edgeShift.Y == 0)) return;
        var pad = content.Padding;
        var shift = new Vector(_edgeShift.X, _edgeShift.Y);
        content.Padding = new Thickness(pad.Left + Math.Max(0, shift.X), pad.Top + Math.Max(0, shift.Y),
            pad.Right + Math.Max(0, -shift.X), pad.Bottom + Math.Max(0, -shift.Y));
        var position = new Point(Diagram.HorizontalOffset + Math.Max(0, -shift.X), Diagram.VerticalOffset + Math.Max(0, -shift.Y));
        _edgeShift.X = _edgeShift.Y = 0;
        Diagram.UpdateLayout();
        MoveCamera(position);
    }
}
