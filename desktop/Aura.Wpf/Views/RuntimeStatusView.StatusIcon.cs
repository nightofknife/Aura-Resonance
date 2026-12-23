using System.ComponentModel;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;

namespace Aura.Wpf;

internal partial class RuntimeStatusView
{
    private const string StatusCircle = "M 16,4 A 12,12 0 1 1 16,28 A 12,12 0 1 1 16,4 Z ";

    private Window? _statusWindow;
    private string? _iconState;
    private bool _statusNeedsActivityRing;

    private static string CurrentCardState(RuntimeSnapshot snapshot, bool showFreight)
    {
        if (!showFreight || snapshot.Freight is not { } freight || snapshot.State is not ("starting" or "running"))
            return snapshot.State;

        return freight.FrozenState switch
        {
            "blocked" or "waiting_confirmation" or "awaiting_confirmation" => "waiting_confirmation",
            "cancelled" or "stopped" => "stopped",
            "stopping" or "failed" or "disconnected" => freight.FrozenState,
            _ when freight.State == "completed" => "completed",
            _ => snapshot.State
        };
    }

    private void AttachCurrentStatusIcon()
    {
        _statusWindow = Window.GetWindow(this);
        if (_statusWindow is not null)
        {
            _statusWindow.StateChanged += CurrentStatusWindowStateChanged;
            _statusWindow.IsVisibleChanged += CurrentStatusVisibilityChanged;
        }
        SystemParameters.StaticPropertyChanged += CurrentStatusSystemParametersChanged;
    }

    private void DetachCurrentStatusIcon()
    {
        SystemParameters.StaticPropertyChanged -= CurrentStatusSystemParametersChanged;
        if (_statusWindow is not null)
        {
            _statusWindow.StateChanged -= CurrentStatusWindowStateChanged;
            _statusWindow.IsVisibleChanged -= CurrentStatusVisibilityChanged;
            _statusWindow = null;
        }
        _iconState = null;
        _statusNeedsActivityRing = false;
        UpdateCurrentStatusMotion();
    }

    private void UpdateCurrentStatusIcon(string state, bool hasMeasurement)
    {
        if (_iconState != state)
        {
            _iconState = state;
            CurrentStateGlyph.Data = Geometry.Parse(state switch
            {
                "starting" => StatusCircle + "M 16,9 V 16 L 21,19",
                "running" => StatusCircle + "M 13,10 L 22,16 L 13,22 Z",
                "reconnecting" or "waiting_manual_reconnect" or "waiting_confirmation" => StatusCircle + "M 13,11 V 21 M 19,11 V 21",
                "stopping" => "M 11,4 H 21 L 28,11 V 21 L 21,28 H 11 L 4,21 V 11 Z M 12,12 H 20 V 20 H 12 Z",
                "stopped" => "M 7,7 H 25 V 25 H 7 Z",
                "completed" => StatusCircle + "M 10,16 L 14,20 L 22,12",
                "blocked" or "failed" => "M 16,4 L 29,27 H 3 Z M 16,12 V 18 M 16,22 V 23",
                "disconnected" => "M 14,9 L 17,6 C 20,3 24,3 27,6 C 30,9 30,13 27,16 L 24,19 " +
                                  "M 18,23 L 15,26 C 12,29 8,29 5,26 C 2,23 2,19 5,16 L 8,13 M 6,6 L 26,26",
                _ => StatusCircle + "M 12,16 H 20"
            });
            UpdateCurrentStatusBrush();
        }

        _statusNeedsActivityRing = !hasMeasurement && state is ("starting" or "running");
        UpdateCurrentStatusMotion();
    }

    private void UpdateCurrentStatusBrush()
    {
        if (_iconState is { } state)
            CurrentStateGlyph.SetResourceReference(Shape.StrokeProperty,
                SystemParameters.HighContrast ? SystemColors.WindowTextBrushKey : StateBrush(state));
    }

    private void CurrentStatusSystemParametersChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is not (nameof(SystemParameters.ClientAreaAnimation) or nameof(SystemParameters.HighContrast)))
            return;

        if (Dispatcher.CheckAccess())
            RefreshCurrentStatusAppearance();
        else
            _ = Dispatcher.InvokeAsync(RefreshCurrentStatusAppearance);
    }

    private void RefreshCurrentStatusAppearance()
    {
        UpdateCurrentStatusBrush();
        UpdateCurrentStatusMotion();
    }

    private void CurrentStatusVisibilityChanged(object sender, DependencyPropertyChangedEventArgs e) => UpdateCurrentStatusMotion();

    private void CurrentStatusWindowStateChanged(object? sender, EventArgs e) => UpdateCurrentStatusMotion();

    private void UpdateCurrentStatusMotion()
    {
        var spin = _statusNeedsActivityRing && IsLoaded && CurrentStatusIcon.IsVisible && SurfaceMotion.Enabled &&
            _statusWindow is { IsVisible: true, WindowState: not WindowState.Minimized };
        if (spin == (CurrentActivityRing.Visibility == Visibility.Visible))
            return;

        CurrentActivityRotation.BeginAnimation(RotateTransform.AngleProperty, spin
            ? new DoubleAnimation(0, 360, new Duration(TimeSpan.FromSeconds(1.2))) { RepeatBehavior = RepeatBehavior.Forever }
            : null);
        CurrentActivityRing.Visibility = VisibleIf(spin);
        CurrentStateGlyph.Visibility = VisibleIf(!spin);
    }
}
