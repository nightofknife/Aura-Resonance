using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;

namespace Aura.Wpf;

internal partial class RuntimeStatusView : UserControl
{
    private const double TwoColumnWidth = 816;
    private static readonly GridLength TimelineWidth = new(262);
    private static readonly GridLength CardGap = new(16);

    private readonly RunStatusModel _model;
    private readonly DesktopSession _session;
    private readonly ProgressTreeView _freightTree = new("Freight", "货运进度图", keepAncestorsVisible: true);
    private readonly ProgressTreeView _battleTree = new("Battle", "战斗进度图");
    private FreightProgress? _freightRun;
    private bool _freightFocused;
    private ProgressTreeSnapshot? _renderedFreight;
    private object? _battleIdentity;
    private bool _battleFocused;
    private ProgressTreeSnapshot? _renderedBattle;
    private readonly Dictionary<string, TimelineRow> _rows = new(StringComparer.Ordinal);
    private RuntimeSnapshot? _previous;
    private (string Kind, string Task, string Unit, FreightProgress? Freight, long? PlanRevision)? _meterScope;
    private (bool Workflow, bool Wide, bool TreeFirst)? _arrangement;
    private bool _stopPending;

    internal RuntimeStatusView(RunStatusModel model, DesktopSession session)
    {
        _model = model;
        _session = session;
        InitializeComponent();
        FreightHost.Content = _freightTree;
        BattleSection.Content = _battleTree;
        CurrentStatusIcon.IsVisibleChanged += CurrentStatusVisibilityChanged;
        Loaded += (_, _) =>
        {
            LayoutUpdated += FitTreeArea;
            AttachCurrentStatusIcon();
            _model.Changed += Refresh;
            Refresh();
        };
        Unloaded += (_, _) =>
        {
            LayoutUpdated -= FitTreeArea;
            _model.Changed -= Refresh;
            DetachCurrentStatusIcon();
            _previous = null;
            _meterScope = null;
        };
        IsVisibleChanged += (_, eventArgs) =>
        {
            if (eventArgs.NewValue is true)
                Refresh();
        };
    }

    private void Refresh()
    {
        if (!IsLoaded || !IsVisible)
            return;

        var snapshot = _model.Current;
        var previous = _previous;
        var workflow = snapshot.Kind == "workflow";
        var terminal = IsTerminal(snapshot.State);
        var idle = snapshot.Kind == "idle" && snapshot.State is ("idle" or "starting");

        IdleCard.Visibility = VisibleIf(idle);
        RuntimeLayout.Visibility = VisibleIf(!idle);
        WorkflowCard.Visibility = VisibleIf(workflow);
        StatusBadge.Visibility = VisibleIf(!idle);
        StopAfterRoundButton.Visibility = VisibleIf(snapshot.RoundStopLabel is not null);
        StopAfterRoundButton.Content = snapshot.RoundStopLabel;
        StopAfterRoundButton.IsEnabled = snapshot.CanStopAfterRound && !_stopPending;
        var stopLabel = snapshot.RoundStopLabel is null ? "停止运行" : "立即停止";
        StopButton.Content = stopLabel;
        AutomationProperties.SetName(StopButton, stopLabel);
        StopButton.Visibility = VisibleIf(snapshot.CanStop);
        StopButton.IsEnabled = snapshot.CanStop && !_stopPending;
        DetailsButton.Visibility = VisibleIf(HasDetails(snapshot.DetailsDestination));

        if (previous?.State != snapshot.State)
        {
            SetStatusBadge(snapshot.State, announce: previous is not null);
            if (terminal || idle || snapshot.State == "starting")
                SetStopNotice("");
        }

        if (workflow)
        {
            StepCountCard.Visibility = VisibleIf(snapshot.TotalSteps > 0);
            if (snapshot.TotalSteps > 0)
                SetText(StepCount, $"{snapshot.CompletedSteps} / {snapshot.TotalSteps}",
                    $"已完成 {snapshot.CompletedSteps} 步，共 {snapshot.TotalSteps} 步");
        }

        if (previous is null || previous.Kind != snapshot.Kind || previous.State != snapshot.State ||
            previous.ActiveStep != snapshot.ActiveStep || !ReferenceEquals(previous.Steps, snapshot.Steps))
        {
            var continuingWorkflow = workflow && previous is { Kind: "workflow", State: not "idle" } &&
                !(IsTerminal(previous.State) && snapshot.State is ("starting" or "running"));
            UpdateTimeline(workflow ? snapshot.Steps : Array.Empty<RuntimeStep>(), terminal ? "" : snapshot.ActiveStep,
                continuingWorkflow);
        }
        ArrangeCards(RuntimeLayout.ActualWidth);

        // Workflow snapshots retain freight after its step so the detail view can reopen it.
        var showFreight = !idle && snapshot.Freight is not null && (!workflow || snapshot.ActiveStep == "trade");
        if (!idle)
            UpdateTask(snapshot, showFreight);
        UpdateMeasurement(snapshot, previous, workflow);
        UpdateCurrentStatusIcon(CurrentCardState(snapshot, showFreight),
            CurrentMeasurement.Visibility == Visibility.Visible || WorkflowMeasurement.Visibility == Visibility.Visible);
        UpdateFreightTree(snapshot, showFreight);
        DiveHost.Visibility = VisibleIf(snapshot.Dive is not null);
        if (snapshot.Dive is { } scene)
        {
            if (DiveHost.Content is not DiveSceneView) DiveHost.Content = new DiveSceneView();
            ((DiveSceneView)DiveHost.Content).Present(scene, _session.RootPath);
        }
        else if (previous?.Dive is not null) DiveHost.Content = null;

        UpdateBattleTree(snapshot);
        _previous = snapshot;
    }

    private void UpdateFreightTree(RuntimeSnapshot snapshot, bool focused)
    {
        var freight = snapshot.Freight;
        var changedRun = !ReferenceEquals(freight, _freightRun);
        if (changedRun)
        {
            if (_renderedFreight is not null)
                _freightTree.SetNodes([]);
            _renderedFreight = null;
            _freightRun = freight;
        }
        FreightHost.Visibility = VisibleIf(freight != null && (focused || freight.Stage.Length > 0));
        var toggleSection = (changedRun || focused != _freightFocused) && FreightHost.IsExpanded != focused;
        _freightFocused = focused;
        if (toggleSection)
            FreightHost.IsExpanded = focused; // Expanded renders the latest snapshot.
        else if (Open(FreightHost))
            RenderFreight(snapshot);
    }

    private void FreightSectionExpanded(object sender, RoutedEventArgs e)
    {
        if (ReferenceEquals(e.OriginalSource, FreightHost))
            RenderFreight(_model.Current);
    }

    private void RenderFreight(RuntimeSnapshot snapshot)
    {
        if (!IsLoaded || !IsVisible || snapshot.Freight is not { } freight) return;
        var tree = freight.TreeSnapshot(_freightFocused ? CurrentCardState(snapshot, true) : freight.State);
        if (ReferenceEquals(_renderedFreight, tree)) return;
        _freightTree.SetNodes(tree.Nodes, tree.ActiveNodeId, tree.FreightSummary);
        _renderedFreight = tree;
    }

    private static bool FocusBattleTree(RuntimeSnapshot snapshot) =>
        snapshot.Kind != "workflow" || snapshot.ActiveStep == "battle" ||
        IsTerminal(snapshot.State) && snapshot.Steps.Any(step => step.Id == "battle" && step.State == "failed");

    private void UpdateBattleTree(RuntimeSnapshot snapshot)
    {
        var battle = snapshot.Battle;
        BattleSection.Visibility = VisibleIf(battle is { Nodes.Count: > 0 });
        var identity = battle is null ? null : _model.CurrentIdentity;
        var changedRun = !ReferenceEquals(identity, _battleIdentity);
        if (changedRun)
        {
            if (_renderedBattle is not null)
                _battleTree.SetNodes([]);
            _renderedBattle = null;
            _battleIdentity = identity;
        }
        if (battle is not { Nodes.Count: > 0 })
            return;

        var focusBattle = FocusBattleTree(snapshot);
        if (changedRun || focusBattle != _battleFocused)
            BattleSection.IsExpanded = focusBattle;
        _battleFocused = focusBattle;
        if (BattleSection.IsExpanded)
            RenderBattle(battle);
    }

    private void BattleSectionExpanded(object sender, RoutedEventArgs e)
    {
        if (ReferenceEquals(e.OriginalSource, BattleSection) && _model.Current.Battle is { } battle)
            RenderBattle(battle);
    }

    private void RenderBattle(ProgressTreeSnapshot battle)
    {
        if (!IsLoaded || !IsVisible || ReferenceEquals(_renderedBattle, battle)) return;
        _battleTree.SetNodes(battle.Nodes, battle.ActiveNodeId);
        _renderedBattle = battle;
    }

    private void SetStatusBadge(string state, bool announce)
    {
        var active = state is "starting" or "running";
        StatusBadge.SetResourceReference(Border.BackgroundProperty, active ? "ShellSelectionBrush" : "InsetBrush");
        StatusBadge.SetResourceReference(Border.BorderBrushProperty, active ? "ShellSelectionStrokeBrush" : "BorderBrush");
        StatusText.SetResourceReference(TextBlock.ForegroundProperty, StateBrush(state));
        var label = StateLabel(state);
        if (SetText(StatusText, label, $"运行状态，{label}") && announce)
            Announce(StatusText);
    }

    private void UpdateTask(RuntimeSnapshot snapshot, bool hasFreight)
    {
        var step = snapshot.Kind == "workflow" && (hasFreight || snapshot.ActiveStep == "battle" || !IsTerminal(snapshot.State))
            ? snapshot.Steps.FirstOrDefault(candidate => candidate.Id == snapshot.ActiveStep)?.Label : null;
        var title = !string.IsNullOrWhiteSpace(step) ? step : snapshot.Title;
        if (string.IsNullOrWhiteSpace(title))
            title = snapshot.Kind switch { "tool" => "独立任务", "idle" => "执行端", _ => "当前任务" };
        SetText(CurrentTitle, title);

        var detail = snapshot.Detail.Trim();
        if (snapshot.Kind == "workflow" && detail == $"正在运行：{title}")
            detail = "";
        if (hasFreight && snapshot.State is ("starting" or "running") &&
            !detail.StartsWith("停止请求失败", StringComparison.Ordinal))
            detail = "";
        if (detail.Length == 0 && !hasFreight)
            detail = snapshot.State switch
            {
                "starting" => "正在等待执行端启动任务。",
                "running" => "等待执行端报告当前操作。",
                "waiting_confirmation" => "请在游戏中完成确认。",
                "stopping" => "等待执行端确认停止。",
                "disconnected" => "无法从执行端接收运行进度。",
                _ => ""
            };
        CurrentDetail.Visibility = VisibleIf(detail.Length > 0 && detail != title && detail != StateLabel(snapshot.State));
        SetText(CurrentDetail, detail);
    }

    private void UpdateMeasurement(RuntimeSnapshot snapshot, RuntimeSnapshot? previous, bool workflow)
    {
        var done = ValidAmount(snapshot.Done);
        var total = ValidAmount(snapshot.Total);
        var show = snapshot.Kind != "idle" && (done.HasValue || total.HasValue);
        if (!show)
        {
            WorkflowMeasurement.Visibility = CurrentMeasurement.Visibility = Visibility.Collapsed;
            MeasurementBar.Visibility = Visibility.Collapsed;
            _meterScope = null;
            return;
        }

        var host = workflow ? WorkflowMeasurement : CurrentMeasurement;
        var otherHost = workflow ? CurrentMeasurement : WorkflowMeasurement;
        otherHost.Visibility = Visibility.Collapsed;
        if (!ReferenceEquals(host.Content, MeasurementPanel))
        {
            otherHost.Content = null;
            host.Content = MeasurementPanel;
        }
        host.Visibility = Visibility.Visible;

        var unit = snapshot.Unit.Trim();
        var freightUnit = workflow && unit.EndsWith("执行单元", StringComparison.Ordinal);
        var label = freightUnit ? "货运执行单元"
            : !workflow && !string.IsNullOrWhiteSpace(snapshot.ActiveStep) ? snapshot.ActiveStep : "累计进度";
        var suffix = freightUnit || unit.Length == 0 || unit == label ? "" : unit == "%" ? "%" : $" {unit}";
        var formatted = (done, total) switch
        {
            ({ } value, 100d) when unit == "%" => $"{value:0.##}%",
            ({ } value, { } maximum) => $"{value:0.##} / {maximum:0.##}{suffix}",
            ({ } value, null) => $"{value:0.##}{suffix}",
            _ => $"总量 {total:0.##}{suffix}"
        };
        SetText(MeasurementLabel, label);
        SetText(MeasurementValue, formatted, $"{label}，{formatted}");

        var knownRange = done.HasValue && total is > 0;
        MeasurementBar.Visibility = VisibleIf(knownRange);
        if (!knownRange)
        {
            _meterScope = null;
            return;
        }

        var freight = freightUnit ? snapshot.Freight : null;
        var scope = (snapshot.Kind, workflow ? snapshot.ActiveStep : $"{snapshot.Title}\n{snapshot.ActiveStep}", unit,
            freight, freight?.RuntimePlanRevision);
        var maximumValue = total.GetValueOrDefault();
        var target = Math.Clamp(done.GetValueOrDefault(), 0, maximumValue);
        var freshRun = previous is null || IsTerminal(previous.State) && !IsTerminal(snapshot.State);
        var reset = freshRun || _meterScope != scope || MeasurementBar.Maximum != maximumValue;
        if (reset)
            MeasurementBar.Maximum = maximumValue;
        _meterScope = scope;
        if (AutomationProperties.GetName(MeasurementBar) != label)
            AutomationProperties.SetName(MeasurementBar, label);
        var frozen = freightUnit && (snapshot.State == "stopping" || IsTerminal(snapshot.State) ||
            freight?.State is ("stopping" or "stopped" or "cancelled" or "failed" or "completed"));
        SurfaceMotion.Progress(MeasurementBar, target, animate: !reset && !frozen);
    }

    private void UpdateTimeline(IReadOnlyList<RuntimeStep> steps, string activeStep, bool animate)
    {
        if (_rows.Count > 0 && (steps.Count != _rows.Count || steps.Any(step => !_rows.ContainsKey(step.Id))))
        {
            var ids = steps.Select(step => step.Id).ToHashSet(StringComparer.Ordinal);
            foreach (var id in _rows.Keys.Where(id => !ids.Contains(id)).ToArray())
            {
                StepTimeline.Children.Remove(_rows[id]);
                _rows.Remove(id);
            }
        }

        for (var index = 0; index < steps.Count; index++)
        {
            var step = steps[index];
            var existing = _rows.TryGetValue(step.Id, out var row);
            if (row is null)
            {
                row = new TimelineRow(step.Id);
                _rows.Add(step.Id, row);
            }
            if (index >= StepTimeline.Children.Count || !ReferenceEquals(StepTimeline.Children[index], row))
            {
                if (existing)
                    StepTimeline.Children.Remove(row);
                StepTimeline.Children.Insert(index, row);
            }
            var current = activeStep == step.Id && !IsTerminal(step.State) && step.State is not ("skipped" or "not_started");
            row.Update(step, current, index == 0, index == steps.Count - 1, animate && existing);
        }
    }

    private void RuntimeLayoutSizeChanged(object sender, SizeChangedEventArgs e)
    {
        if (e.WidthChanged)
            ArrangeCards(e.NewSize.Width);
    }

    private void ArrangeCards(double width)
    {
        var workflow = WorkflowCard.Visibility == Visibility.Visible;
        var wide = workflow && width >= TwoColumnWidth;
        var treeFirst = workflow && !wide && (Open(FreightHost) || Open(BattleSection));
        if (_arrangement == (workflow, wide, treeFirst))
            return;
        _arrangement = (workflow, wide, treeFirst);
        TimelineColumn.Width = wide ? TimelineWidth : new GridLength(0);
        ColumnGap.Width = wide ? CardGap : new GridLength(0);
        RowGap.Height = workflow && !wide ? CardGap : new GridLength(0);
        Grid.SetColumnSpan(WorkflowCard, wide ? 1 : 3);
        Grid.SetRow(WorkflowCard, treeFirst ? 2 : 0);
        Grid.SetRow(CurrentCard, workflow && !wide && !treeFirst ? 2 : 0);
    }

    private static bool Open(Expander section) => section.IsExpanded && section.Visibility == Visibility.Visible;

    private void FitTreeArea(object? sender, EventArgs e)
    {
        if (!IsVisible || !RuntimeLayout.IsVisible || !TreeArea.IsArrangeValid) return;
        ArrangeCards(RuntimeLayout.ActualWidth);
        bool freight = Open(FreightHost), battle = Open(BattleSection);
        if (FreightRow.Height.IsStar != freight)
            FreightRow.Height = freight ? new GridLength(1, GridUnitType.Star) : GridLength.Auto;
        if (BattleRow.Height.IsStar != battle)
            BattleRow.Height = battle ? new GridLength(1, GridUnitType.Star) : GridLength.Auto;
        if (!freight && !battle)
        {
            if (!double.IsNaN(TreeArea.Height)) TreeArea.ClearValue(HeightProperty);
            return;
        }

        // The outer page is scrollable, so its stack measures children with infinite height.
        // Use the unscrolled position inside that stack: manual scrolling must not resize the tree.
        var top = TreeArea.TranslatePoint(new Point(), PageContent).Y + PageContent.Margin.Top;
        var bottom = PageContent.Margin.Bottom + CurrentCard.Padding.Bottom + CurrentCard.BorderThickness.Bottom;
        var available = PageScroll.ViewportHeight - top - bottom;
        // Even in a very short window keep one node readable per open section. The page can
        // then scroll to the remaining controls, including the workflow summary on narrow screens.
        static double Minimum(Expander section, bool open) => open ? 180 :
            section.Visibility == Visibility.Visible ? section.DesiredSize.Height : 0;
        var height = Math.Max(Math.Floor(available), Minimum(FreightHost, freight) + Minimum(BattleSection, battle));
        if (double.IsNaN(TreeArea.Height) || Math.Abs(TreeArea.Height - height) >= 1)
            TreeArea.Height = height;
    }

    private async void StopAfterRoundClicked(object sender, RoutedEventArgs e)
    {
        if (!IsVisible || _stopPending || !_model.Current.CanStopAfterRound)
            return;
        StopAfterRoundButton.IsEnabled = false;
        await _model.StopAfterRoundAsync();
        Refresh();
    }

    private async void StopClicked(object sender, RoutedEventArgs e)
    {
        if (!IsVisible || _stopPending || !_model.Current.CanStop)
            return;

        _stopPending = true;
        StopButton.IsEnabled = false;
        SetStopNotice("");
        try
        {
            await _model.StopAsync();
        }
        catch (Exception error)
        {
            SetStopNotice($"停止请求失败。{error.Message}");
        }
        finally
        {
            _stopPending = false;
            Refresh();
        }
    }

    private void SetStopNotice(string text)
    {
        StopNotice.Visibility = VisibleIf(text.Length > 0);
        if (SetText(StopNotice, text))
            Announce(StopNotice);
    }

    private void DetailsClicked(object sender, RoutedEventArgs e)
    {
        if (IsVisible && _model.Current.DetailsDestination is { } destination && HasDetails(destination))
            _session.Go(destination);
    }

    private void HistoryClicked(object sender, RoutedEventArgs e) => _session.Go("history");
    private void WorkflowClicked(object sender, RoutedEventArgs e) => _session.Go("workflow");
    private void ToolsClicked(object sender, RoutedEventArgs e) => _session.Go("tools");

    private static Visibility VisibleIf(bool condition) => condition ? Visibility.Visible : Visibility.Collapsed;
    private static bool HasDetails(string? destination) => destination is "workflow_details" or "tool_details";
    private static bool IsTerminal(string state) => state is "stopped" or "completed" or "partial" or "blocked" or "failed" or "disconnected";
    private static double? ValidAmount(double? value) => value is { } amount && double.IsFinite(amount) && amount >= 0 ? amount : null;

    private static bool SetText(TextBlock target, string text, string? accessibleName = null)
    {
        var changed = target.Text != text;
        if (changed)
            target.Text = text;
        var name = accessibleName ?? text;
        if (AutomationProperties.GetName(target) != name)
            AutomationProperties.SetName(target, name);
        return changed;
    }

    private static void Announce(TextBlock target)
    {
        if (target.IsVisible && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(target)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private static string StateLabel(string state) => state switch
    {
        "idle" => "空闲",
        "starting" => "准备中",
        "running" => "运行中",
        "reconnecting" => "正在重连",
        "waiting_manual_reconnect" => "等待手动重连",
        "waiting_confirmation" => "等待人工确认",
        "stopping" => "正在停止",
        "stopped" => "已停止",
        "completed" => "已完成",
        "partial" => "部分完成",
        "blocked" => "无法继续",
        "failed" => "运行失败",
        "disconnected" => "执行端已断开",
        "waiting" => "未开始",
        "not_started" => "未执行",
        "skipped" => "已跳过",
        _ => "状态待确认"
    };

    private static string StateBrush(string state) => state switch
    {
        "starting" or "running" => "ShellCueBrush",
        "completed" => "SuccessBrush",
        "reconnecting" or "waiting_manual_reconnect" or "waiting_confirmation" or "stopping" or "partial" or "blocked" => "WarningBrush",
        "failed" or "disconnected" => "ErrorBrush",
        _ => "CaptionBrush"
    };

    private sealed class TimelineRow : Grid
    {
        private readonly Border _surface = new() { BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(8) };
        private readonly Border _before = new() { Height = 19, VerticalAlignment = VerticalAlignment.Top };
        private readonly Border _after = new() { Margin = new Thickness(0, 19, 0, 0) };
        private readonly Border _marker = new()
        {
            Width = 20, Height = 20, CornerRadius = new CornerRadius(10), Margin = new Thickness(0, 9, 0, 0),
            VerticalAlignment = VerticalAlignment.Top, HorizontalAlignment = HorizontalAlignment.Center
        };
        private readonly DecorativeNavigationGlyph _glyph = new()
        {
            FontSize = 13, FontWeight = FontWeights.SemiBold,
            HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center
        };
        private readonly StackPanel _labels = new() { Margin = new Thickness(0, 7, 9, 8) };
        private readonly TextBlock _title = new() { FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap };
        private readonly DecorativeNavigationGlyph _stateLabel = new() { TextWrapping = TextWrapping.Wrap };
        private string? _state;
        private bool _current;

        internal TimelineRow(string id)
        {
            AppearanceTypography.UseSize(_stateLabel, 12);
            MinHeight = 53;
            ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(42) });
            ColumnDefinitions.Add(new ColumnDefinition());

            SetColumnSpan(_surface, 2);
            _surface.SetResourceReference(Border.BackgroundProperty, "ShellSelectionBrush");
            _surface.SetResourceReference(Border.BorderBrushProperty, "ShellSelectionStrokeBrush");
            Children.Add(_surface);

            foreach (var segment in new[] { _before, _after })
            {
                segment.Width = 2;
                segment.HorizontalAlignment = HorizontalAlignment.Center;
                segment.SetResourceReference(Border.BackgroundProperty, "ShellPickerStrokeBrush");
                Children.Add(segment);
            }

            _marker.SetResourceReference(Border.BackgroundProperty, "PanelBrush");
            _marker.Child = _glyph;
            Children.Add(_marker);

            SetColumn(_labels, 1);
            AutomationProperties.SetAutomationId(_title, $"RuntimeStep.{id}");
            _labels.Children.Add(_title);
            _labels.Children.Add(_stateLabel);
            Children.Add(_labels);
        }

        internal void Update(RuntimeStep step, bool current, bool first, bool last, bool animate)
        {
            _before.Visibility = VisibleIf(!first);
            _after.Visibility = VisibleIf(!last);
            var label = step.State == "running" ? "进行中" : StateLabel(step.State);
            SetText(_title, step.Label, $"{step.Label}，{label}");

            if (_state == step.State && _current == current)
                return;

            var brush = StateBrush(step.State);
            _surface.Visibility = VisibleIf(current);
            _marker.BorderThickness = new Thickness(current ? 2 : 1);
            _marker.SetResourceReference(Border.BorderBrushProperty, brush);
            _glyph.SetResourceReference(TextBlock.ForegroundProperty, brush);
            _glyph.Text = step.State switch
            {
                "completed" => "✓",
                "partial" or "failed" or "disconnected" => "!",
                "stopped" or "skipped" => "–",
                "starting" or "running" or "waiting_confirmation" or "stopping" => "•",
                _ => ""
            };
            _stateLabel.Text = label;
            _stateLabel.SetResourceReference(TextBlock.ForegroundProperty, brush);

            if (step.State == "not_started")
            {
                SurfaceMotion.EndReveal(_labels);
                SurfaceMotion.EndReveal(_marker);
            }
            else if (animate)
            {
                if (current && !_current)
                    SurfaceMotion.Reveal(_labels);
                if (step.State == "completed" && _state != "completed")
                    SurfaceMotion.Reveal(_marker);
            }

            _state = step.State;
            _current = current;
        }
    }
}
