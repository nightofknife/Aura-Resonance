using System.Collections.Specialized;
using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;

namespace Aura.Wpf;

public partial class App
{
    private FluentPalette? _palette;

    private void ApplyFluentPalette(object sender, StartupEventArgs e) => _palette = new FluentPalette(this);

    private void ReleaseFluentPalette(object sender, ExitEventArgs e) => _palette?.Dispose();
}

internal sealed class FluentPalette : IDisposable
{
    private const string NativeThemePath = "PresentationFramework.Fluent;component/Themes/Fluent";
    private static readonly IReadOnlyDictionary<string, Brush> LightColors = CreateColors(dark: false);
    private static readonly IReadOnlyDictionary<string, Brush> DarkColors = CreateColors(dark: true);
    private static readonly IReadOnlyDictionary<string, Brush> NoColors = new Dictionary<string, Brush>();

    private readonly Application _app;
    private readonly PaletteScope _applicationScope;
    private readonly Dictionary<Window, PaletteScope> _windows = new();
    private readonly Dictionary<object, Style?> _nativeStyles = new();
    private DispatcherOperation? _pendingRefresh;

    internal FluentPalette(Application app)
    {
        _app = app;
        _applicationScope = new PaletteScope(app.Resources, ThemeDictionariesChanged);
        Refresh();
        SystemParameters.StaticPropertyChanged += SystemParametersChanged;
    }

    private void WindowLoaded(object sender, RoutedEventArgs e)
    {
        if (sender is not Window window || _windows.ContainsKey(window))
            return;

        _windows.Add(window, new PaletteScope(window.Resources, ThemeDictionariesChanged));
        window.Closed += WindowClosed;
        QueueRefresh();
    }

    private void WindowClosed(object? sender, EventArgs e)
    {
        if (sender is Window window && _windows.Remove(window, out var scope))
        {
            window.Closed -= WindowClosed;
            scope.Dispose();
        }
    }

    private void ThemeDictionariesChanged(object? sender, NotifyCollectionChangedEventArgs e) => QueueRefresh();

    private void SystemParametersChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(SystemParameters.HighContrast) or nameof(SystemParameters.ClientAreaAnimation))
            QueueRefresh();
    }

    private void QueueRefresh()
    {
        if (_pendingRefresh?.Status is not (DispatcherOperationStatus.Pending or DispatcherOperationStatus.Executing))
            _pendingRefresh = _app.Dispatcher.InvokeAsync(Refresh, DispatcherPriority.DataBind);
    }

    private void Refresh()
    {
        SurfaceMotion.SnapIfDisabled();
        var highContrast = SystemParameters.HighContrast;
        var native = _applicationScope.NativeTheme;
        // WPF can retain the current Fluent dictionary when only contrast changes.
#pragma warning disable WPF0001
        var windows = _windows.Select(pair => (pair.Key, pair.Value, pair.Key.ThemeMode)).ToArray();
        var appMode = _app.ThemeMode;
        if (appMode != ThemeMode.None && native is not null && IsContrastTheme(native) != highContrast)
        {
            _app.ThemeMode = appMode;
            native = _applicationScope.NativeTheme;
        }
        _applicationScope.Apply(ColorsFor(native, highContrast));
#pragma warning restore WPF0001

        SetStyle(typeof(Window), "DefaultWindowStyle", typeof(Window), style =>
        {
            style.Setters.Add(new EventSetter(FrameworkElement.LoadedEvent, new RoutedEventHandler(WindowLoaded)));
            style.Setters.Add(new Setter(Control.FontFamilyProperty, new DynamicResourceExtension("ShellFontFamily")));
            style.Setters.Add(new Setter(Control.FontSizeProperty, new DynamicResourceExtension(AppearanceTypography.BodySizeResourceKey)));
            style.Setters.Add(new Setter(FrameworkElement.UseLayoutRoundingProperty, true));
        });
        // Menus can open outside the window tree, and Fluent gives tooltips a system font size.
        SetStyle(typeof(ContextMenu), "DefaultContextMenuStyle", typeof(ContextMenu), style =>
            style.Setters.Add(new Setter(Control.FontSizeProperty, new DynamicResourceExtension(AppearanceTypography.BodySizeResourceKey))));
        SetStyle(typeof(ToolTip), "DefaultToolTipStyle", typeof(ToolTip), style =>
            style.Setters.Add(new Setter(Control.FontSizeProperty, new DynamicResourceExtension(AppearanceTypography.SizeResourceKey(12)))));
        SetStyle(typeof(Button), "DefaultButtonStyle", typeof(Button), SetButtonMetrics);
        SetStyle("PrimaryButtonStyle", "AccentButtonStyle", typeof(Button), style =>
        {
            SetButtonMetrics(style);
            style.Setters.Add(new Setter(Control.FontWeightProperty, FontWeights.SemiBold));
            style.Setters.Add(new Setter(ShellPress.FeedbackProperty, true));
        });

        foreach (var (window, scope, mode) in windows)
        {
            if (highContrast)
                scope.Apply(NoColors);

            // Fluent.HC is shared by all WPF modes. Preserve a window's explicit mode across resource invalidations.
            var windowNative = scope.NativeTheme;
#pragma warning disable WPF0001
            if (mode != ThemeMode.None && (window.ThemeMode != mode ||
                windowNative is not null && IsContrastTheme(windowNative) != highContrast))
                window.ThemeMode = mode;
#pragma warning restore WPF0001

            if (!highContrast)
                scope.Apply(scope.NativeTheme is { } theme ? ColorsFor(theme, highContrast: false) : NoColors);
        }
    }

    private static bool HasSource(ResourceDictionary? dictionary, string file) =>
        dictionary?.Source?.OriginalString.EndsWith("/" + file, StringComparison.OrdinalIgnoreCase) == true;

    private static bool IsContrastTheme(ResourceDictionary dictionary) => HasSource(dictionary, "Fluent.HC.xaml");

    private static IReadOnlyDictionary<string, Brush> ColorsFor(ResourceDictionary? native, bool highContrast)
    {
        if (highContrast)
            return CreateContrastColors(native);

        // System mode merges a separate Light.xaml or Dark.xaml into Fluent.xaml.
        var dark = HasSource(native, "Fluent.Dark.xaml") ||
            native?.MergedDictionaries.Any(dictionary => HasSource(dictionary, "Dark.xaml")) == true;
        return dark ? DarkColors : LightColors;
    }

    private static IReadOnlyDictionary<string, Brush> CreateColors(bool dark)
    {
        var colors = new Dictionary<string, Brush>();
        void Add(uint light, uint night, params string[] keys) => AddBrush(colors, Solid(dark ? night : light), keys);

        Add(0xFFF4F6FA, 0xFF151923, "AppBackgroundBrush");
        Add(0xFFFFFFFF, 0xFF1D2330, "PanelBrush");
        Add(0xFFF8FAFD, 0xFF202838, "FieldBrush");
        Add(0xFFECF0F7, 0xFF171D28, "InsetBrush");
        Add(0xFFE8EDF8, 0xFF111725, "ShellNavigationBrush");
        Add(0xFFE5EBF8, 0xFF273249, "HoverBrush");
        Add(0xFFC8D2E6, 0xFF3B4860, "BorderBrush", "ShellDividerBrush");
        Add(0xFF7B8DB4, 0xFF6B80A8, "ShellPickerStrokeBrush");
        Add(0xFF17213A, 0xFFF2F5FF, "ForegroundBrush");
        Add(0xFF465570, 0xFFB8C5DF, "CaptionBrush");
        Add(0xFF223DAF, 0xFFBAC8FF, "AccentBrush", "ShellCueBrush", "ShellSelectionForegroundBrush",
            "AccentTextFillColorPrimaryBrush", "AccentTextFillColorSecondaryBrush", "AccentTextFillColorTertiaryBrush",
            "HyperlinkForeground", "HyperlinkForegroundPointerOver", "HyperlinkButtonForeground",
            "HyperlinkButtonForegroundPointerOver", "HyperlinkButtonForegroundPressed");
        Add(0xFFCFDCFF, 0xFF2B3C69, "SelectionBrush");
        Add(0xFFDBE5FF, 0xFF233258, "ShellSelectionBrush");
        Add(0xFF8DA5E9, 0xFF657FC6, "ShellSelectionStrokeBrush", "RuntimeActivityTrackBrush");
        Add(0x5C111D3D, 0x99060812, "ShellScrimBrush");

        // Teal identifies workflow summaries and measured progress.
        Add(0xFF006367, 0xFF80DFD7, "SupportAccentBrush");
        Add(0xFFD6EFEB, 0xFF204149, "SupportTintBrush");
        Add(0xFF7BB4AE, 0xFF508489, "SupportStrokeBrush");
        Add(0xFFEEF7F7, 0xFF1A2B33, "WorkflowSummaryBrush");
        Add(0xFF17633F, 0xFF8BE4B2, "SuccessBrush");
        Add(0xFF854600, 0xFFFFCF7D, "WarningBrush");
        Add(0xFFA52948, 0xFFFFA7B9, "ErrorBrush");

        // Native Fluent templates use different dynamic keys for each control and state.
        Add(0xFF304BD2, 0xFF91A7FF, "AccentButtonBackground", "AccentFillColorDefaultBrush",
            "AccentFillColorSelectedTextBackgroundBrush", "ProgressBarForeground", "TextControlFocusedBorderBrush",
            "TextControlBorderBrushFocused", "CheckBoxCheckBackgroundFillChecked", "CheckBoxCheckBackgroundStrokeChecked",
            "CheckBoxCheckBackgroundFillIndeterminate", "CheckBoxCheckBackgroundStrokeIndeterminate",
            "RadioButtonOuterEllipseCheckedFill", "RadioButtonOuterEllipseCheckedStroke");
        Add(0xFF2842BF, 0xFFA5B9FF, "AccentButtonBackgroundPointerOver", "AccentFillColorSecondaryBrush",
            "CheckBoxCheckBackgroundFillCheckedPointerOver", "CheckBoxCheckBackgroundStrokeCheckedPointerOver",
            "CheckBoxCheckBackgroundFillIndeterminatePointerOver", "CheckBoxCheckBackgroundStrokeIndeterminatePointerOver",
            "RadioButtonCheckOuterEllipseCheckedFillPointerOver", "RadioButtonOuterEllipseCheckedStrokePointerOver");
        Add(0xFF2235A4, 0xFF7C95F9, "AccentButtonBackgroundPressed", "AccentFillColorTertiaryBrush",
            "CheckBoxCheckBackgroundFillCheckedPressed", "CheckBoxCheckBackgroundStrokeCheckedPressed",
            "CheckBoxCheckBackgroundFillIndeterminatePressed", "CheckBoxCheckBackgroundStrokeIndeterminatePressed",
            "RadioButtonCheckOuterEllipseCheckedFillPressed", "RadioButtonCheckOuterEllipseCheckedStrokePressed");
        Add(0xFFFFFFFF, 0xFF0B1330, "AccentButtonForeground", "AccentButtonForegroundPointerOver",
            "AccentButtonForegroundPressed", "TextOnAccentFillColorPrimaryBrush", "TextOnAccentFillColorSecondaryBrush",
            "TextOnAccentFillColorSelectedTextBrush", "CheckBoxCheckGlyphForeground", "CheckBoxCheckGlyphForegroundPressed",
            "RadioButtonCheckGlyphFill");

        return colors;
    }

    private static IReadOnlyDictionary<string, Brush> CreateContrastColors(ResourceDictionary? native)
    {
        var colors = new Dictionary<string, Brush>();
        var background = native?["SystemColorWindowColorBrush"] as Brush ?? SystemColors.WindowBrush;
        var foreground = native?["SystemColorWindowTextColorBrush"] as Brush ?? SystemColors.WindowTextBrush;
        AddBrush(colors, background, "AppBackgroundBrush", "PanelBrush", "FieldBrush", "InsetBrush", "ShellNavigationBrush",
            "ShellSelectionBrush", "ShellScrimBrush", "SupportTintBrush", "WorkflowSummaryBrush",
            "RuntimeActivityTrackBrush", "HoverBrush", "SelectionBrush");
        AddBrush(colors, foreground, "BorderBrush", "ShellDividerBrush", "ForegroundBrush", "CaptionBrush",
            "AccentBrush", "ShellCueBrush", "ShellSelectionForegroundBrush", "ShellSelectionStrokeBrush",
            "ShellPickerStrokeBrush", "SupportAccentBrush", "SupportStrokeBrush", "SuccessBrush", "WarningBrush", "ErrorBrush");
        return colors;
    }

    private static void AddBrush(Dictionary<string, Brush> colors, Brush brush, params string[] keys)
    {
        foreach (var key in keys)
            colors.Add(key, brush);
    }

    private static SolidColorBrush Solid(uint argb)
    {
        var brush = new SolidColorBrush(Color.FromArgb((byte)(argb >> 24), (byte)(argb >> 16), (byte)(argb >> 8), (byte)argb));
        brush.Freeze();
        return brush;
    }

    private void SetStyle(object key, string nativeKey, Type target, Action<Style> customize)
    {
        var native = _app.TryFindResource(nativeKey) as Style;
        if (_nativeStyles.TryGetValue(key, out var previous) && ReferenceEquals(previous, native))
            return;
        var style = new Style(target, native);
        customize(style);
        _nativeStyles[key] = native;
        _app.Resources[key] = style;
    }

    private static void SetButtonMetrics(Style style)
    {
        style.Setters.Add(new Setter(FrameworkElement.MinHeightProperty, 32d));
        style.Setters.Add(new Setter(FrameworkElement.HorizontalAlignmentProperty, HorizontalAlignment.Stretch));
        style.Setters.Add(new Setter(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Stretch));
    }

    public void Dispose()
    {
        foreach (var (window, scope) in _windows)
        {
            window.Closed -= WindowClosed;
            scope.Dispose();
        }
        _windows.Clear();
        _applicationScope.Dispose();
        SystemParameters.StaticPropertyChanged -= SystemParametersChanged;
        _pendingRefresh?.Abort();
    }

    private sealed class PaletteScope : IDisposable
    {
        private readonly ResourceDictionary _resources;
        private readonly INotifyCollectionChanged? _dictionaries;
        private readonly NotifyCollectionChangedEventHandler _onChange;
        private IReadOnlyDictionary<string, Brush> _colors = NoColors;

        internal PaletteScope(ResourceDictionary resources, NotifyCollectionChangedEventHandler onChange)
        {
            _resources = resources;
            _onChange = onChange;
            _dictionaries = resources.MergedDictionaries as INotifyCollectionChanged;
            if (_dictionaries is not null)
                _dictionaries.CollectionChanged += _onChange;
        }

        internal ResourceDictionary? NativeTheme => _resources.MergedDictionaries.LastOrDefault(dictionary =>
            dictionary.Source?.OriginalString.Contains(NativeThemePath, StringComparison.OrdinalIgnoreCase) == true);

        internal void Apply(IReadOnlyDictionary<string, Brush> colors)
        {
            if (ReferenceEquals(_colors, colors))
                return;

            // Update individual keys without changing WPF's merged theme dictionaries.
            foreach (var key in _colors.Keys)
                if (!colors.ContainsKey(key))
                    _resources.Remove(key);

            foreach (var (key, brush) in colors)
                if (!_colors.TryGetValue(key, out var previous) || !ReferenceEquals(brush, previous))
                    _resources[key] = brush;

            _colors = colors;
        }

        public void Dispose()
        {
            if (_dictionaries is not null)
                _dictionaries.CollectionChanged -= _onChange;
        }
    }
}
