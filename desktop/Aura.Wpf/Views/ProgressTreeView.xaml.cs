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

    private readonly record struct LayoutKey(string Id, int Depth, bool HasChildren, bool Expanded);
    private sealed record NodeFace(string Label, string Status, string Glyph, string Chevron, string Depth,
        string Detail, string BranchCaption, string ChildrenCaption, string Tone, bool Current);
    private sealed record Edge(Border Line, string From, string To, bool IsStem);

    private readonly Dictionary<string, bool> _branchChoices = new();
    private readonly string _nodeAutomationPrefix;
    private readonly bool _keepAncestorsVisible;
    private readonly Dictionary<string, ContentControl> _cards = new();
    private readonly List<Edge> _edges = [];
    private readonly HashSet<string> _autoExpanded = new();
    private IReadOnlyList<ProgressTreeNode> _nodes = [];
    private List<LayoutKey> _layout = [];
    private List<ProgressTreeNode> _targetPath = [];
    private string _alignmentTarget = "";
    private bool _pendingReveal;
    private bool _revealQueued;

    internal ProgressTreeView(string scope, string name, bool keepAncestorsVisible = false)
    {
        InitializeComponent();
        _nodeAutomationPrefix = scope + "ProgressNode-";
        _keepAncestorsVisible = keepAncestorsVisible;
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
    }

    internal void SetNodes(IReadOnlyList<ProgressTreeNode> nodes, string activeNodeId = "")
    {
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
        if (target == null || !IsFollowing)
        {
            _pendingReveal = false;
            _cameraTimer.Stop();
            if (reflow && previousContent is Border prior) HoldBrowsingFrame(prior, anchors);
        }
        else if (reflow || target.Id != oldTarget?.Id || (target.State == "failed" && oldTarget?.State != "failed"))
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
        if (!_layout.SequenceEqual(nextLayout))
        {
            var focusedId = IsKeyboardFocusWithin ? (Keyboard.FocusedElement as Button)?.Tag as string : null;
            _layout = nextLayout;
            _cards.Clear();
            _edges.Clear();
            var scene = _nodes.Count == 0 ? null : BuildLane(_nodes);
            if (scene != null) scene.LayoutTransform = (Transform)FindResource("TreeDiagramScale");
            Diagram.Content = scene == null ? null : new Border { Padding = new Thickness(8), Child = scene };
            if (focusedId != null && _cards.TryGetValue(focusedId, out var focused))
                focused.Focus();
        }
        if (_keepAncestorsVisible)
        {
            if (IsFollowing) _alignmentTarget = _targetPath.LastOrDefault()?.Id ?? "";
            AlignBranches();
        }
        for (var index = 0; index < visible.Count; index++)
            UpdateFace(_cards[visible[index].Id], visible[index], nextLayout[index]);
        UpdateEdges(visible);

        void CollectVisible(IReadOnlyList<ProgressTreeNode> lane, int depth)
        {
            foreach (var node in lane)
            {
                bool expanded = IsExpanded(node);
                nextLayout.Add(new(node.Id, depth, node.Children.Count > 0, expanded));
                visible.Add(node);
                if (expanded)
                    CollectVisible(node.Children, depth + 1);
            }
        }
    }

    // Each lane uses fixed-width cards and reserves the full width of any expanded child lane.
    // Put the station above the action being followed, even for a late stop in a long lane.
    // The transforms keep the other visits' layout and the scroll camera's coordinate system stable.
    private void AlignBranches()
    {
        var shifts = new Dictionary<string, (double Offset, double Width)>();
        (double Width, double? Anchor) MeasureLane(IReadOnlyList<ProgressTreeNode> lane)
        {
            double x = 0;
            double? anchor = null;
            foreach (var node in lane)
            {
                var child = IsExpanded(node) ? MeasureLane(node.Children) : (Width: NodeWidth, Anchor: (double?)null);
                double offset = child.Anchor ?? 0;
                var card = _cards[node.Id];
                shifts[node.Id] = (offset, child.Width);
                Translate(card, offset);
                if (node.Id == _alignmentTarget || child.Anchor.HasValue)
                    anchor = x + offset;
                x += child.Width + ColumnGap;
            }
            return (Math.Max(NodeWidth, x - ColumnGap), anchor);
        }

        MeasureLane(_nodes);
        foreach (var edge in _edges)
        {
            var from = shifts[edge.From];
            if (edge.IsStem)
            {
                Translate(edge.Line, from.Offset);
                continue;
            }
            double span = from.Width - NodeWidth + ColumnGap;
            double scale = (span + shifts[edge.To].Offset - from.Offset) / span;
            var matrix = new Matrix(scale, 0, 0, 1, from.Offset, 0);
            if (edge.Line.RenderTransform.Value != matrix)
                edge.Line.RenderTransform = new MatrixTransform(matrix);
        }

        static void Translate(UIElement element, double x)
        {
            if (element.RenderTransform.Value.OffsetX != x)
                element.RenderTransform = x == 0 ? Transform.Identity : new TranslateTransform(x, 0);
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
        if (Equals(PathCaption.ToolTip, fullPath)) return;
        PathCaption.Text = path.Length > 5
            ? $"{lead}{path[0]} › {path[1]} › … › {path[^2]} › {path[^1]}" : fullPath;
        PathCaption.ToolTip = fullPath;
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
            card.SetResourceReference(StyleProperty, "TreeNodeStyle");
            card.SetResourceReference(ContentControl.ContentTemplateProperty, "TreeNodeFace");
            AutomationProperties.SetAutomationId(card, _nodeAutomationPrefix + node.Id);
            Grid.SetColumn(card, column);
            group.Children.Add(card);
            _cards.Add(node.Id, card);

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
            var to = edge.IsStem ? ObservedChild(from) : byId[edge.To];
            bool traversed = to is not null && WasVisited(from) && WasVisited(to);
            var brush = !traversed ? "BattleLinkBrush" :
                to!.State == "running" && _autoExpanded.Contains(to.Id) ? "BattleActivePathBrush" :
                $"Battle{Presentation(to.State).Tone}Brush";
            if (Equals(edge.Line.Tag, brush)) continue;
            edge.Line.Tag = brush;
            edge.Line.SetResourceReference(Border.BackgroundProperty, brush);
            if (edge.IsStem) edge.Line.Width = traversed ? 2.5 : 1;
            else edge.Line.Height = traversed ? 2.5 : 1;
        }
    }

    private void UpdateFace(ContentControl card, ProgressTreeNode node, LayoutKey layout)
    {
        var (status, tone, glyph) = Presentation(node.State);
        var depth = $"第 {layout.Depth + 1} 层";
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

        var face = new NodeFace(node.Label, status, glyph, layout.HasChildren ? (layout.Expanded ? "\uE70E" : "\uE76C") : "",
            depth, node.Detail, choice, children, tone, node.Id == _targetPath.LastOrDefault()?.Id);
        if (Equals(card.Content, face)) return;
        card.Content = face;
        card.SetResourceReference(ForegroundProperty, $"Battle{tone}Brush");
        card.SetResourceReference(BackgroundProperty, $"Battle{tone}TintBrush");
        card.SetResourceReference(BorderBrushProperty, FluentPalette.BattleDepthKey(layout.Depth));
        card.SetResourceReference(DepthTintProperty, FluentPalette.BattleDepthKey(layout.Depth, tint: true));
        AutomationProperties.SetName(card, node.Label + "，" + status);
        AutomationProperties.SetItemStatus(card, status);
        var hint = layout.HasChildren ? (layout.Expanded ? "收起下级步骤" : "展开下级步骤") : "";
        var description = string.Join("。", new[] { depth, node.Detail, choice, children, hint }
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
