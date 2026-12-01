using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Animation;

namespace Aura.Wpf;

internal static class SurfaceMotion
{
    internal const int SelectionCueMilliseconds = 150;

    private static readonly ConditionalWeakTable<FrameworkElement, RevealRun> Reveals = new();
    private static readonly ConditionalWeakTable<ProgressBar, ProgressMeter> Meters = new();

    public static bool Enabled => SystemParameters.ClientAreaAnimation && !SystemParameters.HighContrast;

    public static void Reveal(FrameworkElement element, bool backwards = false) =>
        MoveIn(element, backwards ? -8 : 8, 0, fade: true, duration: 175);

    internal static void SettlePress(FrameworkElement element) =>
        MoveIn(element, 0, 1.5, fade: false, duration: 130);

    internal static void GrowSelectionCue(FrameworkElement element)
    {
        EndReveal(element);
        if (!Enabled || !element.IsLoaded || !element.IsVisible)
            return;

        var height = double.IsNaN(element.Height) ? element.ActualHeight : element.Height;
        var scale = new ScaleTransform(1, 1, 0, height / 2);
        AnimateTransform(element, scale, ScaleTransform.ScaleYProperty, Ease(0.35, 1, SelectionCueMilliseconds));
    }

    internal static void MoveHoverCue(FrameworkElement element, bool hovered)
    {
        var from = Reveals.TryGetValue(element, out var run) && run.Transform is TranslateTransform previous
            ? previous.X : 0;
        EndReveal(element);
        if (!Enabled || !element.IsLoaded || !element.IsVisible || !element.IsEnabled || (!hovered && from == 0))
            return;

        var to = hovered ? 4 : 0;
        var translation = new TranslateTransform(to, 0);
        AnimateTransform(element, translation, TranslateTransform.XProperty, Ease(from, to, hovered ? 125 : 100),
            holdTransform: hovered);
    }

    private static void MoveIn(FrameworkElement element, double x, double y, bool fade, int duration)
    {
        var previous = Reveals.TryGetValue(element, out var run) ? run.Transform as TranslateTransform : null;
        var startX = previous?.X ?? x;
        var startY = previous?.Y ?? y;
        var startOpacity = element.Opacity;
        EndReveal(element);
        if (!Enabled || !element.IsLoaded || !element.IsVisible)
            return;

        if (fade)
        {
            var opacity = element.Opacity;
            element.BeginAnimation(UIElement.OpacityProperty, Ease(previous is not null ? startOpacity : opacity * 0.66, opacity, duration));
        }
        AnimateTransform(element, new TranslateTransform(), fade ? TranslateTransform.XProperty : TranslateTransform.YProperty,
            Ease(fade ? startX : startY, 0, duration), fade);
    }

    private static void AnimateTransform(FrameworkElement element, Transform transform, DependencyProperty property,
        DoubleAnimation animation, bool fade = false, bool holdTransform = false)
    {
        var overlay = TransformOverlay.Apply(element, transform);
        var run = new RevealRun(transform, property, overlay, fade);
        Reveals.Add(element, run);
        element.Unloaded += RevealUnloaded;
        element.IsVisibleChanged += RevealAvailabilityChanged;
        if (holdTransform)
            element.IsEnabledChanged += RevealAvailabilityChanged;

        animation.Completed += (_, _) =>
        {
            if (!Reveals.TryGetValue(element, out var current) || !ReferenceEquals(current, run))
                return;
            if (holdTransform)
                transform.BeginAnimation(property, null);
            else
                EndReveal(element);
        };
        transform.BeginAnimation(property, animation);
    }

    internal static void EndReveal(FrameworkElement element)
    {
        if (!Reveals.TryGetValue(element, out var run))
            return;
        Reveals.Remove(element);
        element.Unloaded -= RevealUnloaded;
        element.IsVisibleChanged -= RevealAvailabilityChanged;
        element.IsEnabledChanged -= RevealAvailabilityChanged;
        if (run.Fade)
            element.BeginAnimation(UIElement.OpacityProperty, null);
        run.Transform.BeginAnimation(run.Property, null);
        run.Overlay.Remove();
    }

    private static void RevealUnloaded(object sender, RoutedEventArgs e) => EndReveal((FrameworkElement)sender);

    private static void RevealAvailabilityChanged(object sender, DependencyPropertyChangedEventArgs e)
    {
        if (e.NewValue is false)
            EndReveal((FrameworkElement)sender);
    }

    internal static void SnapIfDisabled()
    {
        if (Enabled)
            return;
        foreach (var entry in Reveals)
            EndReveal(entry.Key);
        foreach (var entry in Meters)
            entry.Value.Stop();
    }

    public static void Progress(ProgressBar bar, double target, bool animate = true) =>
        Meters.GetValue(bar, owner => new ProgressMeter(owner)).Update(target, animate);

    private static DoubleAnimation Ease(double from, double to, int milliseconds) => new(from, to,
        new Duration(TimeSpan.FromMilliseconds(milliseconds)))
    {
        FillBehavior = FillBehavior.Stop,
        EasingFunction = new CubicEase { EasingMode = EasingMode.EaseOut }
    };

    private sealed record RevealRun(Transform Transform, DependencyProperty Property, TransformOverlay Overlay, bool Fade);

    private sealed class TransformOverlay(FrameworkElement element, Transform original, TransformGroup applied)
    {
        internal static TransformOverlay Apply(FrameworkElement element, Transform extra)
        {
            var original = element.RenderTransform;
            var applied = new TransformGroup();
            if (original != Transform.Identity)
                applied.Children.Add(original);
            applied.Children.Add(extra);
            // SetCurrentValue keeps a caller's binding or resource expression intact.
            element.SetCurrentValue(UIElement.RenderTransformProperty, applied);
            return new TransformOverlay(element, original, applied);
        }

        internal void Remove()
        {
            if (ReferenceEquals(element.RenderTransform, applied))
                element.SetCurrentValue(UIElement.RenderTransformProperty, original);
        }
    }

    private sealed class ProgressMeter
    {
        private static readonly DependencyPropertyDescriptor[] ModeProperties =
        [
            DependencyPropertyDescriptor.FromProperty(ProgressBar.IsIndeterminateProperty, typeof(ProgressBar)),
            DependencyPropertyDescriptor.FromProperty(RangeBase.MinimumProperty, typeof(ProgressBar)),
            DependencyPropertyDescriptor.FromProperty(RangeBase.MaximumProperty, typeof(ProgressBar))
        ];

        private readonly ProgressBar _bar;
        private FrameworkElement? _indicator;
        private ScaleTransform? _scale;
        private TransformOverlay? _overlay;
        private (double Minimum, double Maximum)? _range;
        private bool _committingValue;

        internal ProgressMeter(ProgressBar bar)
        {
            _bar = bar;
            _bar.IsVisibleChanged += (_, _) => Invalidate();
            _bar.Unloaded += (_, _) => Invalidate();
            _bar.SizeChanged += (_, _) => Stop();
            _bar.ValueChanged += (_, _) =>
            {
                if (!_committingValue)
                    Invalidate();
            };
        }

        internal void Update(double target, bool animate)
        {
            var previous = _bar.Value;
            var range = (_bar.Minimum, _bar.Maximum);
            var known = double.IsFinite(target) && !_bar.IsIndeterminate;
            var next = double.IsFinite(target) ? Math.Clamp(target, range.Minimum, range.Maximum) : range.Minimum;
            var canEase = animate && known && Enabled && _bar.IsLoaded && _bar.IsVisible && _range == range;
            if (canEase && next == previous)
                return;

            var indicator = canEase && next > previous && _bar.Orientation == Orientation.Horizontal
                ? _bar.Template?.FindName("PART_Indicator", _bar) as FrameworkElement : null;
            var width = indicator?.Width ?? double.NaN;
            if (indicator is not null && ReferenceEquals(_indicator, indicator) && _scale is not null)
                width *= _scale.ScaleX;
            Stop();
            _range = known && _bar.IsVisible ? range : null;
            _committingValue = true;
            try
            {
                // RangeValue and any text or bindings see the real sample immediately.
                _bar.SetCurrentValue(RangeBase.ValueProperty, next);
            }
            finally
            {
                _committingValue = false;
            }

            if (indicator is null || !double.IsFinite(width) || !double.IsFinite(indicator.Width) || indicator.Width <= width)
                return;

            var animation = Ease(width / indicator.Width, 1, 165);
            var scale = new ScaleTransform();
            _indicator = indicator;
            _scale = scale;
            _overlay = TransformOverlay.Apply(indicator, scale);
            animation.Completed += (_, _) =>
            {
                if (ReferenceEquals(_scale, scale))
                    Stop();
            };
            foreach (var property in ModeProperties)
                property.AddValueChanged(_bar, ModeChanged);
            scale.BeginAnimation(ScaleTransform.ScaleXProperty, animation);
        }

        private void ModeChanged(object? sender, EventArgs e) => Invalidate();

        private void Invalidate()
        {
            Stop();
            _range = null;
        }

        internal void Stop()
        {
            if (_scale is not { } scale)
                return;
            _indicator = null;
            _scale = null;
            foreach (var property in ModeProperties)
                property.RemoveValueChanged(_bar, ModeChanged);
            scale.BeginAnimation(ScaleTransform.ScaleXProperty, null);
            _overlay?.Remove();
            _overlay = null;
        }
    }
}
