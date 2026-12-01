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
    private const int BattleDepthCount = 64;
    private static readonly double[] FirstBattleDepthHues = [255, 165, 30, 300, 210, 120, 345, 75];
    private static readonly double[] BattleDepthHueOffsets = [0, 22.5, 11.25, 33.75, 5.625, 28.125, 16.875, 39.375];
    private static readonly (string State, uint Light, uint LightTint, uint Dark, uint DarkTint)[] BattleStates =
    [
        ("Starting",    0xFF09677D, 0xFFDFF6FB, 0xFF83DDF0, 0xFF143442),
        ("Running",     0xFF1758A6, 0xFFE3EDFF, 0xFF95C3FF, 0xFF1B3050),
        ("Completed",   0xFF176440, 0xFFE2F4E9, 0xFF89DFAC, 0xFF173B2C),
        ("Failed",      0xFFA32735, 0xFFFCE7E9, 0xFFFF9DAB, 0xFF49242D),
        ("Waiting",     0xFF4D596C, 0xFFEDF0F5, 0xFFBEC8DA, 0xFF2A303B),
        ("NotStarted",  0xFF5D5A5D, 0xFFF3F1F2, 0xFFC8C2C6, 0xFF302D30),
        ("Skipped",     0xFF6E4B91, 0xFFF2EBFA, 0xFFD4ADEB, 0xFF342A42),
        ("Partial",     0xFF825600, 0xFFFFF1CB, 0xFFF3D47A, 0xFF423620),
        ("Unconfirmed", 0xFF954900, 0xFFFFEBDC, 0xFFFFBD88, 0xFF432F22),
        ("Stopping",    0xFF913867, 0xFFFBE8F1, 0xFFF0A6CE, 0xFF432839),
        ("Stopped",     0xFF824A42, 0xFFF9EDE8, 0xFFE6ADA0, 0xFF402C29),
        ("Cancelled",   0xFF61526D, 0xFFF0E9F3, 0xFFC6AFCF, 0xFF362E3C),
    ];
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

        for (var depth = 0; depth < BattleDepthCount; depth++)
        {
            // Each eight-column band adds a different offset between the original hue families.
            var hue = (FirstBattleDepthHues[depth % 8] + BattleDepthHueOffsets[depth / 8]) % 360;
            colors.Add(BattleDepthKey(depth), HslBrush(hue, dark ? .63 : .55, dark ? .77 : .30));
            colors.Add(BattleDepthKey(depth, tint: true), HslBrush(hue, dark ? .32 : .53, dark ? .16 : .95));
        }
        foreach (var (state, light, lightTint, night, nightTint) in BattleStates)
        {
            Add(light, night, $"Battle{state}Brush");
            Add(lightTint, nightTint, $"Battle{state}TintBrush");
        }
        Add(0xFF8390A7, 0xFF73829C, "BattleLinkBrush");
        colors.Add("BattleActivePathBrush", colors["BattleRunningBrush"]);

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
        var link = ContrastInk(SystemColors.HotTrackBrush, background, foreground);
        var highlight = ContrastInk(SystemColors.HighlightBrush, background, foreground);
        for (var depth = 0; depth < BattleDepthCount; depth++)
        {
            Brush ink = (depth % 3) switch { 0 => foreground, 1 => link, _ => highlight };
            colors.Add(BattleDepthKey(depth), ink);
            colors.Add(BattleDepthKey(depth, tint: true), background);
        }
        foreach (var (state, _, _, _, _) in BattleStates)
        {
            Brush ink = state switch
            {
                "Starting" or "Running" => link,
                "Failed" or "Partial" or "Unconfirmed" => highlight,
                _ => foreground
            };
            colors.Add($"Battle{state}Brush", ink);
            colors.Add($"Battle{state}TintBrush", background);
        }
        colors.Add("BattleLinkBrush", foreground);
        colors.Add("BattleActivePathBrush", link);
        return colors;
    }

    internal static string BattleDepthKey(int depth, bool tint = false) =>
        $"BattleDepth{Math.Max(0, depth) % BattleDepthCount}{(tint ? "TintBrush" : "Brush")}";

    private static SolidColorBrush HslBrush(double hue, double saturation, double lightness)
    {
        double chroma = (1 - Math.Abs(2 * lightness - 1)) * saturation;
        double sector = hue / 60;
        double secondary = chroma * (1 - Math.Abs(sector % 2 - 1));
        var (red, green, blue) = sector switch
        {
            < 1 => (chroma, secondary, 0d), < 2 => (secondary, chroma, 0d),
            < 3 => (0d, chroma, secondary), < 4 => (0d, secondary, chroma),
            < 5 => (secondary, 0d, chroma), _ => (chroma, 0d, secondary)
        };
        double offset = lightness - chroma / 2;
        uint Channel(double value) => (uint)Math.Round((value + offset) * 255);
        return Solid(0xFF000000u | Channel(red) << 16 | Channel(green) << 8 | Channel(blue));
    }

    private static Brush ContrastInk(SolidColorBrush candidate, Brush background, Brush fallback)
    {
        if (background is not SolidColorBrush surface)
            return fallback;
        static double Linear(byte channel)
        {
            double value = channel / 255d;
            return value <= .04045 ? value / 12.92 : Math.Pow((value + .055) / 1.055, 2.4);
        }
        static double Luminance(Color color) => .2126 * Linear(color.R) + .7152 * Linear(color.G) + .0722 * Linear(color.B);
        var ink = Luminance(candidate.Color);
        var paper = Luminance(surface.Color);
        return (Math.Max(ink, paper) + .05) / (Math.Min(ink, paper) + .05) >= 4.5 ? candidate : fallback;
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
