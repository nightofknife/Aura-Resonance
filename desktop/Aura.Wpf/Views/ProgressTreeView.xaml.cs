using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace Aura.Wpf;

internal partial class ProgressTreeView : UserControl
{
    private const double NodeWidth = 174;
    private const double ColumnGap = 18;
    private const double BranchGap = 18;

    public static readonly DependencyProperty DepthTintProperty = DependencyProperty.RegisterAttached(
        "DepthTint", typeof(Brush), typeof(ProgressTreeView));
    public static Brush? GetDepthTint(DependencyObject element) => (Brush?)element.GetValue(DepthTintProperty);
    public static void SetDepthTint(DependencyObject element, Brush value) => element.SetValue(DepthTintProperty, value);

    private readonly record struct LayoutKey(string Id, int Depth, bool HasChildren, bool Expanded, int Ordinal);
    private sealed record NodeFace(string Label, string Status, string Glyph, string Chevron, string Depth,
        string Detail, string BranchCaption, string ChildrenCaption, string Tone, bool Current, string Note);
    private sealed record Edge(Border Line, string From, string To, bool IsStem, System.Windows.Shapes.Path? Arrow = null, int? ChildDepth = null);

    private readonly Dictionary<string, bool> _branchChoices = new();
    private readonly string _nodeAutomationPrefix;
    private readonly bool _keepAncestorsVisible;
    private readonly Dictionary<string, ContentControl> _cards = new();
    private readonly List<Edge> _edges = [];
    private readonly HashSet<string> _autoExpanded = new();
    private IReadOnlyList<ProgressTreeNode> _nodes = [];
    private List<LayoutKey> _layout = [];
    private List<ProgressTreeNode> _targetPath = [];
    private FreightFocusSummary? _freightSummary;
    private bool _pendingReveal;
    private bool _revealQueued;

    internal ProgressTreeView(string scope, string name, bool keepAncestorsVisible = false, Func<bool>? revealEnabled = null)
    {
        _revealEnabled = revealEnabled ?? (() => SurfaceMotion.Enabled);
        InitializeComponent();
        _nodeAutomationPrefix = scope + "ProgressNode-";
        _keepAncestorsVisible = keepAncestorsVisible;
        if (keepAncestorsVisible)
        {
            TrackingBar.Padding = new Thickness(14, 9, 14, 10);
            TrackingBar.BorderThickness = new Thickness(0, 0, 0, 1);
            TrackingBar.SetResourceReference(Border.BorderBrushProperty, "BorderBrush");
            PathCaption.FontWeight = FontWeights.SemiBold;
            AppearanceTypography.UseSize(PathCaption, 20);
            PathCaption.TextTrimming = TextTrimming.None;
            AppearanceTypography.UseSize(NextCaption, 14);
            AutomationProperties.SetAutomationId(PathCaption, "FreightCurrentAction");
            AutomationProperties.SetAutomationId(NextCaption, "FreightNextAction");
            AutomationProperties.SetAutomationId(FreightEvidenceCaption, "FreightLastReceipt");
            AutomationProperties.SetAutomationId(FreightDetailCaption, "FreightStatusReason");
        }
        AutomationProperties.SetAutomationId(this, scope + "ProgressTree");
        AutomationProperties.SetName(this, name);
        AutomationProperties.SetName(Diagram, name + "，可滚动查看其他分支");
        AutomationProperties.SetAutomationId(ResumeTrackingButton, "Resume" + scope + "Tracking");
        FollowChanged += (_, _) => UpdateTrackingBar();
        _cameraTimer.Tick += CameraTick;
        Loaded += (_, _) => RequestCameraFrame();
        Diagram.AddHandler(ScrollBar.ScrollEvent, new ScrollEventHandler((_, _) => BrowseManually()), true);
        Diagram.PreviewKeyDown += (_, e) =>
        {
            if (e.Key is Key.Up or Key.Down or Key.Left or Key.Right or Key.PageUp or Key.PageDown or Key.Home or Key.End)
                BrowseManually();
        };
        IsVisibleChanged += (_, _) =>
        {
            if (!IsVisible) _cameraTimer.Stop();
            RequestCameraFrame();
        };
        Unloaded += (_, _) => _cameraTimer.Stop();
        Diagram.SizeChanged += (_, _) => RequestCameraFrame();
        if (_keepAncestorsVisible)
        {
            Diagram.ScrollChanged += (_, _) => UpdateSequenceContexts();
            _entranceTimer.Tick += (_, _) => PaintEntrances();
            Loaded += (_, _) => PresentFreightIfReady();
            IsVisibleChanged += (_, _) =>
            {
                if (IsVisible) PresentFreightIfReady();
                else EndEntrances();
            };
            Unloaded += (_, _) => EndEntrances();
        }
    }

    internal void SetNodes(IReadOnlyList<ProgressTreeNode> nodes, string activeNodeId = "", FreightFocusSummary? summary = null)
    {
        _freightSummary = summary;
        var anchors = nodes.Count > 0 ? CaptureAnchors() : [];
        var previousContent = Diagram.Content;
        if (nodes.Count == 0)
        {
            _branchChoices.Clear();
            SetFollowing(true);
            ResetCamera();
        }
        _nodes = nodes;
        var oldTarget = _targetPath.LastOrDefault();
        _targetPath = FindTargetPath(nodes, activeNodeId);
        var target = _targetPath.LastOrDefault();
        if (IsFollowing)
            ExpandTargetPath();
        RefreshDiagram();
        bool reflow = !ReferenceEquals(previousContent, Diagram.Content);
        bool lookaheadChanged = FreightLookaheadChanged();
        if (target == null || !IsFollowing)
        {
            _pendingReveal = false;
            _cameraTimer.Stop();
            if (reflow && previousContent is Border prior) HoldBrowsingFrame(prior, anchors);
        }
        else if (reflow || lookaheadChanged || target.Id != oldTarget?.Id || (target.State == "failed" && oldTarget?.State != "failed"))
        {
            if (anchors.Count > 0) _startAnchors = anchors;
            _pendingReveal = true;
            // Restore the old screen landmark before WPF paints the replacement tree.
            if (reflow && !_framing && IsVisible && IsLoaded && Diagram.ViewportWidth > 0)
                FrameTarget();
            else
                QueueReveal();
        }
    }

    // An outcome or cleanup summary can follow the actual failing step. Prefer the most specific failure.
    private static List<ProgressTreeNode> FindTargetPath(IReadOnlyList<ProgressTreeNode> nodes, string activeNodeId)
    {
        var path = new List<ProgressTreeNode>();
        if (activeNodeId.Length > 0 && Find(nodes, node => node.Id == activeNodeId))
            return path;
        if (Find(nodes, node => node.State is "running" or "stopping"))
            return path;
        var failure = new List<ProgressTreeNode>();
        FindFailure(nodes);
        return failure;

        bool Find(IReadOnlyList<ProgressTreeNode> lane, Predicate<ProgressTreeNode> matches)
        {
            for (int index = lane.Count - 1; index >= 0; index--)
            {
                var node = lane[index];
                path.Add(node);
                if (Find(node.Children, matches) || matches(node))
                    return true;
                path.RemoveAt(path.Count - 1);
            }
            return false;
        }

        void FindFailure(IReadOnlyList<ProgressTreeNode> lane)
        {
            foreach (var node in lane)
            {
                path.Add(node);
                if (node.State == "failed" && path.Count >= failure.Count)
                {
                    failure.Clear();
                    failure.AddRange(path);
                }
                FindFailure(node.Children);
                path.RemoveAt(path.Count - 1);
            }
        }
    }

    private void RefreshDiagram()
    {
        UpdateTrackingBar();
        var nextLayout = new List<LayoutKey>();
        var visible = new List<ProgressTreeNode>();
        CollectVisible(_nodes, 0);
        HashSet<string>? previousIds = null;
        if (!_layout.SequenceEqual(nextLayout))
        {
            var focusedId = IsKeyboardFocusWithin ? (Keyboard.FocusedElement as Button)?.Tag as string : null;
            if (_keepAncestorsVisible) previousIds = _cards.Keys.ToHashSet(StringComparer.Ordinal);
            _layout = nextLayout;
            _cards.Clear();
            _edges.Clear();
            _sequenceContexts.Clear();
            var scene = _nodes.Count == 0 ? null : _keepAncestorsVisible ? BuildSequence(_nodes) : BuildLane(_nodes);
            if (scene != null) scene.LayoutTransform = (Transform)FindResource("TreeDiagramScale");
            Diagram.Content = scene == null ? null : new Border { Padding = new Thickness(8), Child = scene };
            if (_keepAncestorsVisible && scene != null)
                Dispatcher.BeginInvoke(DispatcherPriority.Loaded, UpdateSequenceContexts);
            if (focusedId != null && _cards.TryGetValue(focusedId, out var focused))
                focused.Focus();
        }
        for (var index = 0; index < visible.Count; index++)
            UpdateFace(_cards[visible[index].Id], visible[index], nextLayout[index]);
        UpdateEdges(visible);
        if (previousIds != null) StartEntrances(previousIds);

        void CollectVisible(IReadOnlyList<ProgressTreeNode> lane, int depth)
        {
            int ordinal = 0;
            foreach (var node in lane)
            {
                bool expanded = IsExpanded(node);
                nextLayout.Add(new(node.Id, depth, node.Children.Count > 0, expanded, ++ordinal));
                visible.Add(node);
                if (expanded)
                    CollectVisible(node.Children, depth + 1);
            }
        }
    }

    private void ResumeTrackingClicked(object sender, RoutedEventArgs e) => ResumeFollow();

    private void UpdateTrackingBar()
    {
        ResumeTrackingButton.Visibility = IsFollowing ? Visibility.Collapsed : Visibility.Visible;
        var target = _targetPath.LastOrDefault();
        TrackingBar.Visibility = target is null && IsFollowing ? Visibility.Collapsed : Visibility.Visible;
        var path = _targetPath.Select(node => node.Label).ToArray();
        for (var i = 0; i < path.Length; i++)
        {
            var branch = _targetPath[i].Branch;
            if (!string.IsNullOrEmpty(branch) && branch != path[i] &&
                (i + 1 == path.Length || branch != path[i + 1]))
            {
                path[i] += $"（{branch}）";
                break;
            }
        }
        var lead = target is null ? "" : target.State == "failed" ? "失败位置　" : "当前位置　";
        var fullPath = lead + string.Join(" › ", path);
        if (_keepAncestorsVisible)
        {
            ShowFreightSummary(target, fullPath);
            return;
        }
        if (Equals(PathCaption.ToolTip, fullPath)) return;
        PathCaption.Text = path.Length > 5
            ? $"{lead}{path[0]} › {path[1]} › … › {path[^2]} › {path[^1]}" : fullPath;
        PathCaption.ToolTip = fullPath;
    }

    private void ShowFreightSummary(ProgressTreeNode? target, string fullPath)
    {
        var summary = _freightSummary;
        var state = summary?.State ?? target?.State ?? "";
        var next = NextInSequence();
        // Use ancestry for location and leave the last action to the headline.
        var location = string.Join("  ›  ", _targetPath.SkipLast(1).Select(n => n.Label));
        if (location.Length == 0 && target != null) location = "货运";
        var detail = summary?.Detail ?? "";
        bool needsExplanation = state is "failed" or "blocked" or "unconfirmed" or "disconnected"
            or "partial" or "partially_completed" or "cancelled" or "stopped" or "awaiting_confirmation" or "waiting_confirmation";
        // A routine status change must not push the whole diagram down by a line.
        // Keep its short qualifier alongside the location; errors get a full wrapping line.
        if (!needsExplanation && detail.Length > 0 && detail != location)
            location = location.Length > 0 ? $"{location}  ·  {detail}" : detail;
        SetLine(FreightContextCaption, location);
        PathCaption.Text = summary?.Action ?? target?.Label ?? "";
        PathCaption.ToolTip = fullPath;
        PathCaption.SetResourceReference(TextBlock.ForegroundProperty, state is "failed" or "blocked"
            ? $"Battle{Presentation(state).Tone}Brush" : "ForegroundBrush");
        // An unresolved itinerary is a placeholder, not an executable next action.
        // "Waiting to verify the flyer debit" already names the upcoming receipt.
        bool nextIsNamed = next != null && PathCaption.Text == "等待" + next.Label;
        SetLine(NextCaption, next == null || next.Id == "freight/route" || nextIsNamed ? "" :
            $"→  {(next.State == "preview" ? "后续预览" : "下一步")}　{next.Label}");
        NextCaption.ToolTip = next?.Label;
        SetLine(FreightEvidenceCaption, summary?.Evidence ?? "");
        SetLine(FreightDetailCaption, needsExplanation ? detail : "");

        static void SetLine(TextBlock text, string value)
        {
            if (text.Text != value) text.Text = value;
            text.Visibility = value.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        }
    }

    // A subtree occupies one auto-sized column. Its following sibling therefore starts
    // past its widest visible descendant lane, even when several branches are expanded.
    private Grid BuildLane(IReadOnlyList<ProgressTreeNode> lane)
    {
        var group = new Grid { HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top };
        group.RowDefinitions.Add(new() { Height = GridLength.Auto });
        group.RowDefinitions.Add(new() { Height = GridLength.Auto });
        for (int index = 0; index < lane.Count; index++)
        {
            int column = index * 2;
            var node = lane[index];
            group.ColumnDefinitions.Add(new() { Width = GridLength.Auto });
            if (index + 1 < lane.Count)
            {
                group.ColumnDefinitions.Add(new() { Width = new(ColumnGap) });
                var link = Connector();
                link.Height = 1.5;
                link.Margin = new Thickness(NodeWidth, 0, 0, 0);
                link.VerticalAlignment = VerticalAlignment.Center;
                Grid.SetColumn(link, column);
                Grid.SetColumnSpan(link, 2);
                group.Children.Add(link);
                _edges.Add(new(link, node.Id, lane[index + 1].Id, IsStem: false));
            }

            var card = CreateCard(node);
            Grid.SetColumn(card, column);
            group.Children.Add(card);

            if (IsExpanded(node))
            {
                var branch = new StackPanel();
                var stem = Connector();
                stem.Width = 1.5;
                stem.Height = BranchGap;
                stem.Margin = new Thickness((NodeWidth - stem.Width) / 2, 0, 0, 0);
                stem.HorizontalAlignment = HorizontalAlignment.Left;
                branch.Children.Add(stem);
                branch.Children.Add(BuildLane(node.Children));
                Grid.SetColumn(branch, column);
                Grid.SetRow(branch, 1);
                group.Children.Add(branch);
                _edges.Add(new(stem, node.Id, node.Id, IsStem: true));
            }
        }
        return group;
    }

    private ContentControl CreateCard(ProgressTreeNode node)
    {
        ContentControl card;
        if (node.Children.Count > 0)
        {
            var branch = new Button { Tag = node.Id, Cursor = Cursors.Hand };
            branch.Click += (_, _) =>
            {
                BrowseManually();
                _branchChoices[node.Id] = !_layout.First(key => key.Id == node.Id).Expanded;
                RefreshDiagram();
            };
            card = branch;
        }
        else
            card = new Label { Focusable = false };

        card.Width = NodeWidth;
        card.HorizontalAlignment = HorizontalAlignment.Left;
        card.SetResourceReference(StyleProperty, _keepAncestorsVisible ? "FreightStepStyle" : "TreeNodeStyle");
        card.SetResourceReference(ContentControl.ContentTemplateProperty, _keepAncestorsVisible ? "FreightStepFace" : "TreeNodeFace");
        AutomationProperties.SetAutomationId(card, _nodeAutomationPrefix + node.Id);
        _cards.Add(node.Id, card);
        return card;
    }

    private bool IsExpanded(ProgressTreeNode node) =>
        node.Children.Count > 0 && _branchChoices.GetValueOrDefault(node.Id,
            _autoExpanded.Contains(node.Id) ||
            (_targetPath.Count == 0 && _nodes.Count <= 3 && node.State == "completed" && node.Children.Count <= 4));

    private void BrowseManually()
    {
        _pendingReveal = false;
        _startAnchors = [];
        _cameraTimer.Stop();
        KeepManualPosition();
        SetFollowing(false);
        if (Diagram.Content is Border prior && Keyboard.FocusedElement is Button { Tag: string id } button &&
            _cards.GetValueOrDefault(id) == button)
        {
            // The clicked branch can rebuild the grid later in the same input event.
            var anchor = new CameraAnchor(id, CenterOf(button, Diagram), 0);
            Dispatcher.BeginInvoke(DispatcherPriority.Render, () =>
            {
                if (!IsFollowing && !ReferenceEquals(prior, Diagram.Content)) HoldBrowsingFrame(prior, [anchor]);
            });
        }
    }

    private void QueueReveal()
    {
        if (!_pendingReveal || _revealQueued || _framing || !IsFollowing || !IsLoaded || !IsVisible) return;
        _revealQueued = true;
        Dispatcher.BeginInvoke(DispatcherPriority.Render, () =>
        {
            _revealQueued = false;
            if (_pendingReveal && IsFollowing && IsVisible && IsLoaded)
                FrameTarget();
        });
    }

    private static Border Connector()
    {
        var link = new Border { IsHitTestVisible = false };
        link.SetResourceReference(Border.BackgroundProperty, "BattleLinkBrush");
        return link;
    }

    private static (string Label, string Tone, string Glyph) Presentation(string state) => state switch
    {
        "starting" => ("准备中", "Starting", "\uE823"),
        "running" => ("进行中", "Running", "\uE768"),
        "completed" => ("已完成", "Completed", "\uE73E"),
        "partial" or "partially_completed" => ("部分完成", "Partial", "\uE7BA"),
        "unconfirmed" => ("结束未确认", "Unconfirmed", "\uE9CE"),
        "waiting_confirmation" or "awaiting_confirmation" => ("等待确认", "Unconfirmed", "\uE9CE"),
        "disconnected" => ("连接中断", "Unconfirmed", "\uE9CE"),
        "blocked" => ("受阻", "Partial", "\uE7BA"),
        "preview" => ("后续预览", "Waiting", "\uE823"),
        "failed" => ("失败", "Failed", "\uE711"),
        "skipped" => ("已跳过", "Skipped", "\uE893"),
        "not_started" => ("未执行", "NotStarted", "\uE738"),
        "stopping" => ("正在停止", "Stopping", "\uE71A"),
        "cancelled" => ("已取消", "Cancelled", "\uE711"),
        "stopped" => ("已停止", "Stopped", "\uE71A"),
        _ => ("等待", "Waiting", "\uE823")
    };

    private static bool WasVisited(ProgressTreeNode node) =>
        node.State is "running" or "completed" or "failed" or "partial" or "partially_completed"
            or "stopping" or "stopped" or "cancelled" or "unconfirmed" or "blocked"
            or "waiting_confirmation" or "awaiting_confirmation" or "disconnected";

    private ProgressTreeNode? ObservedChild(ProgressTreeNode parent)
    {
        var index = _targetPath.FindIndex(node => node.Id == parent.Id);
        if (index >= 0 && index + 1 < _targetPath.Count && WasVisited(_targetPath[index + 1]))
            return _targetPath[index + 1];
        return parent.Children.LastOrDefault(WasVisited);
    }

    private void UpdateEdges(IReadOnlyList<ProgressTreeNode> visible)
    {
        if (_edges.Count == 0) return;
        var byId = visible.ToDictionary(node => node.Id, StringComparer.Ordinal);
        foreach (var edge in _edges)
        {
            var from = byId[edge.From];
            var to = edge.IsStem && edge.From == edge.To ? ObservedChild(from) : byId[edge.To];
            bool traversed = to is not null && WasVisited(from) && WasVisited(to);
            var brush = edge.ChildDepth is int depth ? FluentPalette.BattleDepthKey(depth) :
                !traversed ? "BattleLinkBrush" :
                to!.State == "running" && _autoExpanded.Contains(to.Id) ? "BattleActivePathBrush" :
                $"Battle{Presentation(to.State).Tone}Brush";
            if (Equals(edge.Line.Tag, brush)) continue;
            edge.Line.Tag = brush;
            edge.Line.SetResourceReference(Border.BackgroundProperty, brush);
            edge.Arrow?.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, brush);
            if (edge.IsStem) edge.Line.Width = traversed ? 2.5 : 1;
            else edge.Line.Height = traversed ? 2.5 : 1;
        }
    }

    private void UpdateFace(ContentControl card, ProgressTreeNode node, LayoutKey layout)
    {
        var (status, tone, glyph) = Presentation(node.State);
        var depth = $"第 {layout.Depth + 1} 层";
        if (_keepAncestorsVisible && node.State == "waiting") status = "待执行";
        string choice = node.Branch switch
        {
            null => "",
            "" when node.State is "not_started" or "skipped" => "未进入分支",
            "" when node.State is "failed" or "stopped" or "unconfirmed" or "completed" => "分支未确认",
            "" => "分支待定",
            var taken => "已走分支 · " + taken
        };
        var seen = ObservedChild(node);
        var children = node.Children.Count == 0 ? "" : $"{node.Children.Count} 个子节点";
        if (seen is not null && choice.Length == 0)
            children += seen.State is "running" or "stopping" ? $" · 当前 {seen.Label}" : $" · 已走 {seen.Label}";

        // The diagram carries succinct results; the complete detail, order and branch
        // history remain available to keyboard/screen-reader users and on hover.
        string note = status;
        if (node.State is "failed" or "blocked")
            note = string.IsNullOrWhiteSpace(node.Detail) ? status : $"{status} · {node.Detail}";
        else if (node.Branch != null && node.State != "skipped")
            note = node.Branch.Length > 0 ? $"{status} · {node.Branch}" : $"{status} · 分支待定";
        else if (node.Children.Count == 0 && node.State == "completed" && node.Detail.Length > 0)
            note = node.Detail;
        var face = new NodeFace(node.Label, status, glyph, layout.HasChildren ? (layout.Expanded ? "\uE70E" : "\uE76C") : "",
            depth, node.Detail, choice, children, tone, node.Id == _targetPath.LastOrDefault()?.Id, note);
        if (Equals(card.Content, face)) return;
        card.Content = face;
        card.SetResourceReference(ForegroundProperty, $"Battle{tone}Brush");
        card.SetResourceReference(BackgroundProperty, $"Battle{tone}TintBrush");
        card.SetResourceReference(BorderBrushProperty, FluentPalette.BattleDepthKey(layout.Depth));
        card.SetResourceReference(DepthTintProperty, FluentPalette.BattleDepthKey(layout.Depth, tint: true));
        AutomationProperties.SetName(card, node.Label + "，" + status);
        AutomationProperties.SetItemStatus(card, status);
        var hint = layout.HasChildren ? (layout.Expanded ? "收起下级步骤" : "展开下级步骤") : "";
        var order = _keepAncestorsVisible ? $"本层第 {layout.Ordinal} 步" : "";
        var description = string.Join("。", new[] { depth, order, node.Detail, choice, children, hint }
            .Where(text => !string.IsNullOrWhiteSpace(text)));
        AutomationProperties.SetHelpText(card, description);
        card.ToolTip = new TextBlock { MaxWidth = 360, TextWrapping = TextWrapping.Wrap,
            Text = node.Label + " · " + status + "\n" + description };
    }

    private void ScrollDiagram(object sender, MouseWheelEventArgs e)
    {
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift) && Diagram.ScrollableWidth > 0)
        {
            BrowseManually();
            Diagram.ScrollToHorizontalOffset(Diagram.HorizontalOffset - e.Delta);
            e.Handled = true;
            return;
        }
        if (e.Delta > 0 ? Diagram.VerticalOffset > 0 : Diagram.VerticalOffset < Diagram.ScrollableHeight)
        {
            BrowseManually();
            return;
        }
        // The status page has its own scroll viewer. Pass the wheel through at the diagram's edges.
        for (DependencyObject? parent = VisualTreeHelper.GetParent(this); parent != null; parent = VisualTreeHelper.GetParent(parent))
            if (parent is ScrollViewer outer)
            {
                outer.RaiseEvent(new MouseWheelEventArgs(e.MouseDevice, e.Timestamp, e.Delta) { RoutedEvent = MouseWheelEvent });
                e.Handled = true;
                break;
            }
    }
}
