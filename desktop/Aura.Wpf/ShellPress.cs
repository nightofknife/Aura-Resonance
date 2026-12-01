using System.Windows;
using System.Windows.Controls.Primitives;
using System.Windows.Input;

namespace Aura.Wpf;

public static class ShellPress
{
    public static readonly DependencyProperty FeedbackProperty = DependencyProperty.RegisterAttached(
        "Feedback", typeof(bool), typeof(ShellPress), new PropertyMetadata(false, FeedbackChanged));

    public static bool GetFeedback(DependencyObject element) => (bool)element.GetValue(FeedbackProperty);

    public static void SetFeedback(DependencyObject element, bool value) => element.SetValue(FeedbackProperty, value);

    public static readonly DependencyProperty HoverCueProperty = DependencyProperty.RegisterAttached(
        "HoverCue", typeof(bool), typeof(ShellPress), new PropertyMetadata(false, HoverCueChanged));

    public static bool GetHoverCue(DependencyObject element) => (bool)element.GetValue(HoverCueProperty);

    public static void SetHoverCue(DependencyObject element, bool value) => element.SetValue(HoverCueProperty, value);

    private static void HoverCueChanged(DependencyObject sender, DependencyPropertyChangedEventArgs e)
    {
        if (sender is not FrameworkElement glyph)
            return;

        var hovered = (bool)e.NewValue;
        if (InputManager.Current.MostRecentInputDevice is MouseDevice)
            SurfaceMotion.MoveHoverCue(glyph, hovered);
        else
            SurfaceMotion.EndReveal(glyph);
    }

    private static void FeedbackChanged(DependencyObject sender, DependencyPropertyChangedEventArgs e)
    {
        if (sender is not ButtonBase button)
            return;
        if ((bool)e.NewValue)
            button.PreviewMouseLeftButtonUp += Release;
        else
        {
            button.PreviewMouseLeftButtonUp -= Release;
            SurfaceMotion.EndReveal(button);
        }
    }

    private static void Release(object sender, MouseButtonEventArgs e)
    {
        if (sender is ButtonBase { IsPressed: true, IsMouseOver: true } button)
            SurfaceMotion.SettlePress(button);
    }
}
