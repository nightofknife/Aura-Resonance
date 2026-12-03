using System.ComponentModel;
using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace Aura.Wpf;

public partial class DiveSceneView : UserControl
{
    private sealed record PartyEntry(string Name, ImageSource? Portrait);
    private sealed record ChoiceEntry(string Name, string Detail, string Category, string Label, bool Highlight);

    private static readonly DependencyProperty DockFractionProperty = DependencyProperty.Register(
        "DockFraction", typeof(double), typeof(DiveSceneView), new PropertyMetadata(0d,
            (owner, _) => ((DiveSceneView)owner).PositionBoard()));
    private readonly Dictionary<string, ImageSource?> _portraits = new(StringComparer.Ordinal);
    private IReadOnlyList<DiveMember> _party = [];
    private DivePanel? _shownPanel;
    private DivePanel? _heldReceipt;
    private readonly DispatcherTimer _receiptTimer;
    private string _observedPanelId = "", _lastHeldId = "";
    private bool _aimDocked, _rewardColumns;
    private DiveScene? _scene;
    private string _root = "";
    private bool _mayAnimate;
    private int _metricColumns;

    public DiveSceneView()
    {
        InitializeComponent();
        _receiptTimer = new DispatcherTimer(DispatcherPriority.Normal, Dispatcher) { Interval = TimeSpan.FromSeconds(1.4) };
        _receiptTimer.Tick += (_, _) =>
        {
            CancelHold();
            Present(_scene, _root);
        };
        foreach (var (key, label) in new[] { ("player", "玩家"), ("singularity", "奇点"), ("inspiration", "灵感") })
        {
            var entry = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 12, 0) };
            entry.Children.Add(new Image { Source = DiveCubeCanvas.LegendIcon(key), Width = 21, Height = 21 });
            var text = new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(3, 0, 0, 0) };
            text.SetResourceReference(StyleProperty, "CaptionStyle");
            entry.Children.Add(text);
            Legend.Children.Add(entry);
        }
        Loaded += LoadedScene;
        Unloaded += (_, _) =>
        {
            SystemParameters.StaticPropertyChanged -= MotionPolicyChanged;
            LeaveScene();
        };
        IsVisibleChanged += (_, args) =>
        {
            if (args.NewValue is false)
                LeaveScene();
            else if (IsLoaded)
                Present(_scene, _root);
        };
        SizeChanged += (_, _) => AdaptMetrics();
        AdaptMetrics();
        Present(null, "");
    }

    internal void Present(DiveScene? scene, string rootPath)
    {
        bool rootChanged = !string.Equals(rootPath, _root, StringComparison.OrdinalIgnoreCase);
        if (rootChanged)
        {
            _portraits.Clear();
            _root = rootPath;
        }
        bool sameRun = scene != null && scene.RunKey == _scene?.RunKey && !rootChanged;
        bool continuous = sameRun && _mayAnimate && IsVisible && IsLoaded;
        bool animate = continuous && SurfaceMotion.Enabled;
        if (!sameRun && _scene != null) Board.ResetView();
        var previousBoard = _scene?.Board;
        _scene = scene;
        if (!continuous)
        {
            CancelHold();
            _observedPanelId = _lastHeldId = "";
        }
        if (scene?.Panel is { } activePanel)
        {
            CancelHold();
            _observedPanelId = activePanel.Identity;
        }
        else if (continuous && scene?.LastReceipt is { Identity.Length: > 0 } last && last.Identity == _observedPanelId)
        {
            if (_heldReceipt != null)
                _heldReceipt = last;
            else if (_lastHeldId != last.Identity)
            {
                _lastHeldId = last.Identity;
                _heldReceipt = last;
                _receiptTimer.Start();
            }
        }
        var panel = scene?.Panel ?? _heldReceipt;
        _mayAnimate = IsVisible && IsLoaded && scene is not null;

        static string Number(int? value) => value?.ToString(CultureInfo.CurrentCulture) ?? "—";
        Wins.Content = scene?.Wins is int wins ? $"{wins} 次" : "—";
        Round.Content = scene?.Round is int round ? $"第 {round} 轮" : "—";
        Plane.Content = Number(scene?.Plane);
        Turns.Content = Number(scene?.RoundsLeft);
        Quotas.Content = $"移动 {Number(scene?.Moves)}  ·  层转 {Number(scene?.Rotations)}";
        Inspiration.Content = scene?.InspirationCount is null && scene?.InspirationTotal is null
            ? "—" : $"{Number(scene?.InspirationCount)} / {Number(scene?.InspirationTotal)}";
        Prediction.Text = string.IsNullOrWhiteSpace(scene?.Prediction) ? "暂无预测" : scene.Prediction;
        Probability.Text = scene?.Probability ?? "";
        Phase.Text = string.IsNullOrWhiteSpace(scene?.Phase) ? "识海深潜" : scene.Phase;
        RunStrategy.Text = ToolsView.DiveRunStrategies.TryGetValue(scene?.Strategy ?? "", out var strategy)
            ? $"打法　{strategy}" : "";
        Detail.Text = scene?.Detail ?? "";
        RecentReceipt.Text = panel == null && scene?.LastReceipt is { Receipt.Length: > 0 } lastReceipt
            ? $"最近结果 · {lastReceipt.Receipt}" : "";
        Visibility Show(bool visible) => visible ? Visibility.Visible : Visibility.Collapsed;
        Board.Visibility = Show(scene?.Board != null);
        ResetButton.Visibility = Show(scene?.Board != null && panel == null);
        BoardEmpty.Visibility = Show(scene?.Board == null && panel == null);
        Board.ShowCallouts = panel == null;
        Board.Present(scene?.Board, scene?.Action, animate && previousBoard != null, rootPath);

        if (panel != null)
        {
            if (_shownPanel is null || !_shownPanel.Equals(panel))
                UpdatePanel(panel);
            Sheet.Visibility = Visibility.Visible;
        }
        if (!sameRun || _aimDocked != (panel != null) || !animate)
            SetDock(panel != null, animate);
        else
            PositionBoard();

        var party = scene?.Party ?? [];
        if (rootChanged || !_party.SequenceEqual(party))
        {
            Party.ItemsSource = party.Select(member => new PartyEntry(
                string.IsNullOrWhiteSpace(member.Name) ? $"成员 {member.Id}" : member.Name,
                PortraitFor(member.Name))).ToArray();
            _party = party.ToArray();
        }
        PartyEmpty.Visibility = Show(party.Count == 0);
    }

    private void LoadedScene(object sender, RoutedEventArgs e)
    {
        SystemParameters.StaticPropertyChanged += MotionPolicyChanged;
        AdaptMetrics();
        _mayAnimate = false;
        Present(_scene, _root);
    }

    private void CancelHold()
    {
        _receiptTimer.Stop();
        _heldReceipt = null;
    }

    private void LeaveScene()
    {
        CancelHold();
        _mayAnimate = false;
        _observedPanelId = _lastHeldId = "";
        SetDock(_scene?.Panel != null, animate: false);
    }

    private void MotionPolicyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is not (nameof(SystemParameters.ClientAreaAnimation) or nameof(SystemParameters.HighContrast)) ||
            SurfaceMotion.Enabled) return;
        SetDock(_scene?.Panel != null || _heldReceipt != null, animate: false);
        Board.Present(_scene?.Board, _scene?.Action, false, _root);
    }

    private void ResetCamera(object sender, RoutedEventArgs e) => Board.ResetView();

    private void AdaptMetrics()
    {
        if (Metrics == null) return;
        var width = ActualWidth;
        int columns = width >= 900 ? 7 : width >= 660 ? 6 : width >= 390 ? 3 : 2;
        if (_metricColumns != columns)
        {
            _metricColumns = columns;
            Metrics.ColumnDefinitions.Clear();
            Metrics.RowDefinitions.Clear();
            double[] weights = columns == 7 ? [1, 1, .82, .88, 1.45, 1.05, 1.95] : Enumerable.Repeat(1d, columns).ToArray();
            foreach (double weight in weights) Metrics.ColumnDefinitions.Add(new() { Width = new(weight, GridUnitType.Star) });
            int rows = columns == 7 ? 1 : 6 / columns + 1;
            for (int row = 0; row < rows; row++)
                Metrics.RowDefinitions.Add(new() { Height = GridLength.Auto });
            for (int i = 0; i < Metrics.Children.Count; i++)
            {
                var item = Metrics.Children[i];
                Grid.SetRow(item, i / columns);
                Grid.SetColumn(item, i % columns);
                Grid.SetColumnSpan(item, i == 6 && columns < 7 ? columns : 1);
                if (item is Control metric)
                    metric.Padding = columns <= 3 ? new Thickness(8, 5, 6, 5) : new Thickness(12, 8, 8, 8);
            }
        }
        // The scene also lives inside vertically scrolling tool pages, where the parent measures with infinite height.
        Viewport.MaxHeight = width < 610 ? 415 : Math.Clamp(width * .43, 312, 470);
        Viewport.MinHeight = Math.Min(Viewport.MaxHeight, width < 610 ? 345 : 285);
        PositionBoard();
    }

    private void ViewportResized(object sender, SizeChangedEventArgs e) => PositionBoard();

    private void SetDock(bool dock, bool animate)
    {
        _aimDocked = dock;
        double from = (double)GetValue(DockFractionProperty);
        double to = dock ? 1 : 0;
        BeginAnimation(DockFractionProperty, null);
        SetValue(DockFractionProperty, to);
        if (animate && Math.Abs(to - from) > .001)
        {
            if (dock || _shownPanel != null) Sheet.Visibility = Visibility.Visible;
            BeginAnimation(DockFractionProperty, new DoubleAnimation(from, to, TimeSpan.FromMilliseconds(540))
            {
                EasingFunction = new CubicEase { EasingMode = EasingMode.EaseInOut },
                FillBehavior = FillBehavior.Stop
            });
        }
        PositionBoard();
    }

    private void PositionBoard()
    {
        if (Viewport == null || Sheet == null) return;
        double w = Viewport.ActualWidth, h = Viewport.ActualHeight;
        if (w < 1 || h < 1) return;
        bool narrow = w < 610;
        bool hasBoard = _scene?.Board != null;
        double dock = (double)GetValue(DockFractionProperty);
        double scale = 1 - dock * (narrow ? .75 : .68);
        MapScale.ScaleX = MapScale.ScaleY = scale;
        MapOffset.X = w * (narrow ? -.31 : -.36) * dock;
        MapOffset.Y = h * (narrow ? .35 : .27) * dock;
        Legend.Visibility = hasBoard && dock < .02 && !_aimDocked ? Visibility.Visible : Visibility.Collapsed;

        // In the narrow layout, reserve a band below the sheet for the miniature board.
        double left = !hasBoard || narrow ? 10 : Math.Max(w * .265, w - 725);
        double right = narrow ? 10 : Math.Max(14, w * .035);
        double bottom = hasBoard && narrow ? h * .29 : 8;
        Sheet.Margin = new Thickness(left, 6, right, bottom);
        Sheet.MaxHeight = Math.Max(36, h - 6 - bottom);
        if (_shownPanel is { } panel)
        {
            bool columns = panel.Kind == "reward" && panel.Choices.Count is > 1 and <= 4 &&
                (w - left - right - 30) / panel.Choices.Count >= 108;
            if (columns != _rewardColumns)
            {
                _rewardColumns = columns;
                Options.SetResourceReference(ItemsControl.ItemsPanelProperty, columns ? "RewardColumns" : "ChoiceStack");
            }
        }
        Sheet.Opacity = Math.Clamp((dock - .12) / .72, 0, 1);
        Sheet.IsHitTestVisible = _aimDocked && dock > .7;
        Sheet.Visibility = dock > .001 || _aimDocked ? Visibility.Visible : Visibility.Collapsed;
    }

    private void UpdatePanel(DivePanel panel)
    {
        bool changedEvent = panel.Identity != _shownPanel?.Identity || panel.Kind != _shownPanel?.Kind || panel.Title != _shownPanel.Title;
        PanelKind.Text = panel.Kind == "reward" ? "奖励选择" : "节点事件";
        PanelTitle.Text = panel.Title;
        PanelBody.Text = panel.Body;
        PanelStatus.Text = panel.Status;
        Receipt.Text = panel.Receipt;
        if (_shownPanel is null || !_shownPanel.Choices.SequenceEqual(panel.Choices))
            Options.ItemsSource = panel.Choices.Select(choice => new ChoiceEntry(choice.Name, choice.Detail, choice.Category,
                choice.State switch
                {
                    "available" => "候选", "disabled" => "不可选", "selected" => "已选中",
                    "confirmed" => "最终选择", "claimed" => "已领取", "discarded" => "已舍弃", "skipped" => "已跳过",
                    _ => "状态未知"
                }, choice.State is "selected" or "confirmed" or "claimed")).ToArray();
        if (changedEvent || panel.Receipt.Length > 0 && panel.Receipt != _shownPanel?.Receipt)
            ChoiceScroll.ScrollToTop();
        _shownPanel = panel;
    }

    private ImageSource? PortraitFor(string name)
    {
        if (_root.Length == 0 || string.IsNullOrWhiteSpace(name) || name is "." or ".." ||
            name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0) return null;
        if (_portraits.TryGetValue(name, out var existing)) return existing;
        ImageSource? portrait = null;
        try
        {
            var path = Path.Combine(_root, "plans", "resonance_pc", "templates", "characters", "portraits", name, "01.png");
            if (File.Exists(path))
            {
                using var input = File.OpenRead(path);
                var image = new BitmapImage();
                image.BeginInit();
                image.CacheOption = BitmapCacheOption.OnLoad;
                image.DecodePixelWidth = 72;
                image.StreamSource = input;
                image.EndInit();
                image.Freeze();
                portrait = image;
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException or FormatException) { }
        return _portraits[name] = portrait;
    }
}
