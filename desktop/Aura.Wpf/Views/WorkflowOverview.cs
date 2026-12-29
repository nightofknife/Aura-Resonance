using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private enum Workspace { Overview, Editor, Runtime }

    private sealed record RailItem(string Id, ListBoxItem Item, CheckBox Check, TextBlock Order,
        Border Marker, Border Previous, Border Next, Border Card, TextBlock Summary, TextBlock Status,
        Button Edit, Button Up, Button Down)
    {
        internal string State { get; set; } = "waiting";
        internal string Position { get; set; } = "";
    }

    private static readonly FontFamily IconFont = new("Segoe Fluent Icons, Segoe MDL2 Assets");
    private static readonly FontFamily NumberFont = new("Segoe UI");
    private Workspace workspace;
    private long workspaceRevision;
    private UIElement? overviewReturnFocus;
    private bool pointerNavigation;
    private bool followFirstStep;
    private bool animateRunEntry;

    private void AddRailItem(string key, string title)
    {
        var number = new DecorativeNavigationGlyph
        {
            HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
            FontWeight = FontWeights.SemiBold
        };
        var marker = new Border
        {
            Width = 28, Height = 28, CornerRadius = new CornerRadius(14), BorderThickness = new Thickness(1),
            HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 14, 0, 0), Child = number, ToolTip = "拖动调整顺序"
        };
        var previous = new Border { Width = 2, Height = 14, VerticalAlignment = VerticalAlignment.Top };
        var next = new Border { Width = 2, Margin = new Thickness(0, 42, 0, 0) };
        var track = new Grid();
        track.Children.Add(previous);
        track.Children.Add(next);
        track.Children.Add(marker);

        var check = Check("参与");
        check.Margin = new Thickness(0, 0, 7, 0);
        AutomationProperties.SetName(check, $"本轮执行{title}");
        var action = key == "prison_management" ? "详情" : "编辑";
        var edit = Button(action, () => OpenStep(key, pointerNavigation, focus: true));
        edit.MinHeight = 36;
        edit.Margin = new Thickness(0, 0, 6, 0);
        edit.SetResourceReference(StyleProperty, "QuietButtonStyle");
        AutomationProperties.SetName(edit, key == "prison_management" ? $"查看{title}详情" : $"编辑{title}");
        var up = FlowIconButton("\uE74A", $"上移{title}", () => MoveStep(key, -1));
        var down = FlowIconButton("\uE74B", $"下移{title}", () => MoveStep(key, 1));
        var controls = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        controls.Children.Add(check);
        controls.Children.Add(edit);
        controls.Children.Add(up);
        controls.Children.Add(down);

        var summary = new TextBlock { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 2, 0, 0) };
        summary.SetResourceReference(StyleProperty, "CaptionStyle");
        var status = new TextBlock { TextWrapping = TextWrapping.Wrap };
        AppearanceTypography.UseSize(status, 12);
        var labels = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 8, 0) };
        var heading = new TextBlock { Text = title, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap };
        AppearanceTypography.UseSize(heading, 15);
        labels.Children.Add(heading);
        labels.Children.Add(summary);
        labels.Children.Add(status);
        var content = new Grid();
        content.ColumnDefinitions.Add(new ColumnDefinition());
        content.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        content.Children.Add(labels);
        Grid.SetColumn(controls, 1);
        content.Children.Add(controls);
        var card = new Border
        {
            Child = content, MinHeight = 60, Margin = new Thickness(0, 2, 1, 4),
            Padding = new Thickness(11, 6, 6, 6), BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(8)
        };

        var row = new Grid();
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(36) });
        row.ColumnDefinitions.Add(new ColumnDefinition());
        row.Children.Add(track);
        Grid.SetColumn(card, 1);
        row.Children.Add(card);
        var item = new ListBoxItem { Content = row, Tag = key };
        item.SetResourceReference(StyleProperty, "WorkflowStepStyle");
        AutomationProperties.SetName(item, title);
        rail.Add(key, new RailItem(key, item, check, number, marker, previous, next, card, summary, status, edit, up, down));
        WireTaskDrag(key, item, marker);

        Point? cardPress = null;
        bool OverControls(MouseEventArgs e) => new Rect(controls.RenderSize).Contains(e.GetPosition(controls));
        card.PreviewMouseLeftButtonDown += (_, e) =>
            cardPress = loadedConfig && !OverControls(e) ? e.GetPosition(card) : null;
        card.MouseLeave += (_, _) => cardPress = null;
        card.PreviewMouseLeftButtonUp += (_, e) =>
        {
            var pressedAt = cardPress;
            cardPress = null;
            if (!loadedConfig || pressedAt is not { } start || OverControls(e)) return;
            var offset = e.GetPosition(card) - start;
            if (Math.Abs(offset.X) >= SystemParameters.MinimumHorizontalDragDistance ||
                Math.Abs(offset.Y) >= SystemParameters.MinimumVerticalDragDistance) return;
            e.Handled = true;
            OpenStep(key, pointerNavigation, focus: true, returnFocus: item);
        };

        RoutedEventHandler participationChanged = async (_, _) =>
        {
            if (!loadedConfig || applyingWorkflowConfig || Locked) return;
            SyncControls();
            if (pointerNavigation) SurfaceMotion.Reveal(marker);
            await SaveWorkflowOrder();
        };
        check.Checked += participationChanged;
        check.Unchecked += participationChanged;
    }

    private static Button FlowIconButton(string glyph, string name, Action action)
    {
        var button = Button(name, action);
        button.Content = new DecorativeNavigationGlyph { Text = glyph, FontFamily = IconFont, FontSize = 13 };
        button.ToolTip = name;
        button.MinWidth = 34;
        button.MinHeight = 36;
        button.Margin = new Thickness(0);
        button.Padding = new Thickness(6, 4, 6, 4);
        button.SetResourceReference(StyleProperty, "QuietButtonStyle");
        AutomationProperties.SetName(button, name);
        return button;
    }

    private void RebuildRail()
    {
        TaskRail.Items.Clear();
        foreach (var id in order) TaskRail.Items.Add(rail[id].Item);
    }

    private void MoveStep(string id, int offset)
    {
        var index = order.IndexOf(id);
        ReorderTasks(index, index + offset);
    }

    private async void ReorderTasks(int from, int to)
    {
        if (!loadedConfig || Locked || from < 0 || to < 0 || from >= order.Count || to >= order.Count || from == to)
            return;
        var id = order[from];
        var item = rail[id];
        var focused = item.Item.IsKeyboardFocusWithin ? Keyboard.FocusedElement : null;
        var animate = pointerNavigation;
        order.RemoveAt(from);
        order.Insert(to, id);
        TaskRail.Items.RemoveAt(from);
        TaskRail.Items.Insert(to, item.Item);
        TaskRail.SelectedItem = item.Item;
        SyncControls();
        _ = Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
        {
            if (workspace != Workspace.Overview || TaskRail.SelectedItem != item.Item) return;
            item.Item.BringIntoView();
            if (focused is UIElement { IsEnabled: true }) Keyboard.Focus(focused);
            else if (focused != null) item.Item.Focus();
            if (animate && pointerNavigation) SurfaceMotion.Reveal(item.Card, backwards: to < from);
        }));
        await SaveWorkflowOrder();
    }

    private void TaskOrderKeyDown(object sender, KeyEventArgs e)
    {
        if (!loadedConfig) return;
        var row = ItemsControl.ContainerFromElement(TaskRail, e.OriginalSource as DependencyObject) as ListBoxItem;
        if (row?.Tag is not string id) return;
        if (Keyboard.Modifiers == ModifierKeys.Alt && e.SystemKey is Key.Up or Key.Down)
        {
            MoveStep(id, e.SystemKey == Key.Up ? -1 : 1);
            e.Handled = true;
        }
        else if (Keyboard.Modifiers == ModifierKeys.None && ReferenceEquals(e.OriginalSource, row))
        {
            if (e.Key == Key.Enter) OpenStep(id, animate: false, focus: true, returnFocus: row);
            else if (e.Key is Key.Up or Key.Down)
            {
                var destination = order.IndexOf(id) + (e.Key == Key.Up ? -1 : 1);
                if (destination >= 0 && destination < order.Count)
                {
                    var item = rail[order[destination]].Item;
                    TaskRail.SelectedItem = item;
                    item.Focus();
                    item.BringIntoView();
                }
            }
            else return;
            e.Handled = true;
        }
    }

    private void RefreshOverview(bool canEdit, int enabledCount)
    {
        var position = 0;
        for (int i = 0; i < order.Count; i++)
        {
            var item = rail[order[i]];
            item.Check.IsEnabled = canEdit;
            item.Edit.IsEnabled = loadedConfig;
            item.Up.IsEnabled = canEdit && i > 0;
            item.Down.IsEnabled = canEdit && i < order.Count - 1;
            item.Marker.Cursor = canEdit ? Cursors.Hand : Cursors.Arrow;
            item.Position = item.Check.IsChecked == true ? (++position).ToString() : "";
            Visible(item.Previous, i > 0);
            Visible(item.Next, i < order.Count - 1);
            RefreshRailStatus(item);
        }
        Announce(FlowCount, loadedConfig ? $"{enabledCount} 项参与" : "");
        RefreshStepSummaries();
    }

    private void RefreshStepSummaries()
    {
        if (!loadedConfig) return;
        var executable = Path.GetFileName(gamePath.Replace('\\', '/'));
        var rewards = rewardOptions.Where(option => option.Check.IsChecked == true)
            .Select(option => option.Summary).ToArray();
        SetSummary("startup", autoLaunch.IsChecked == true
            ? $"{(executable.Length > 0 ? executable : "未设置游戏路径")} · 自动启动 · 等待 {windowTimeout.Text} 秒"
            : $"使用已打开的游戏 · 等待 {windowTimeout.Text} 秒");
        SetSummary("trade", freight.IsReady ? freight.OverviewSummary : freightError.Length == 0 ? "正在读取货运设置…" : "货运设置读取失败");
        SetSummary("battle", battle.IsReady ? battle.OverviewSummary :
            parameterErrors.GetValueOrDefault("battle", "").Length == 0 ? "正在读取周计划…" : "周计划读取失败");
        SetSummary("rewards", rewards.Length > 0 ? string.Join(" → ", rewards) : "未选择奖励");
        SetSummary("prison_management", PrisonSummary());
        SetSummary("close", $"等待退出 {gracefulTimeout.Text} 秒 · {(forceClose.IsChecked == true ? "超时结束进程" : "超时保留进程")}");

        void SetSummary(string id, string summary)
        {
            var row = rail[id];
            if (row.Summary.Text == summary) return;
            row.Summary.Text = summary;
            AutomationProperties.SetHelpText(row.Item, summary);
        }
    }

    private void OpenStep(string id, bool animate, bool focus, UIElement? returnFocus = null)
    {
        var different = selected != id;
        selectionRequested = true;
        selected = id;
        var item = rail[id];
        overviewReturnFocus = returnFocus ?? item.Edit;
        TaskRail.SelectedItem = item.Item;
        foreach (var (key, editor) in editors) Visible(editor, key == id);
        Visible(TradePreviewButton, id == "trade");
        ShowWorkspace(Workspace.Editor, animate, changedContent: different);
        SyncControls();
        if (focus) BackToOverview.Focus();
    }

    private void ShowOverview(object sender, RoutedEventArgs e) => OpenShellRoot(pointerNavigation, restoreFocus: true);

    private void OpenRunDetails(object sender, RoutedEventArgs e) => session.Go("workflow_details");

    private void ShowWorkspace(Workspace target, bool animate, bool changedContent = false)
    {
        followFirstStep = false;
        var previous = workspace;
        if (target != previous || changedContent)
            workspaceRevision++;
        workspace = target;
        Visible(OverviewScroll, target == Workspace.Overview);
        Visible(EditorSurface, target == Workspace.Editor);
        Visible(RuntimeSurface, target == Workspace.Runtime);
        Visible(FlowLead, target == Workspace.Overview);
        Visible(DetailLead, target != Workspace.Overview);
        if (target != Workspace.Overview) DetailTitle.Text = target == Workspace.Editor ? Titles[selected] : "运行详情";
        Visible(RunDetails, hasRun && target != Workspace.Runtime);
        if (animate && IsVisible && (target != previous || changedContent))
        {
            FrameworkElement surface = target switch
            {
                Workspace.Overview => OverviewScroll, Workspace.Editor => EditorSurface, _ => RuntimeSurface
            };
            SurfaceMotion.Reveal(surface, backwards: target == Workspace.Overview);
        }
    }

    private void HandoffToActiveStep(StepRow row)
    {
        if (!followFirstStep) return;
        followFirstStep = false;
        row.Tree.IsSelected = true;
    }

    private void LocateActiveStep(object sender, RoutedEventArgs e)
    {
        if (!workflowActive || !stepRows.TryGetValue(activeStep, out var row)) return;
        row.Tree.IsSelected = true;
        row.Tree.BringIntoView();
        row.Tree.Focus();
    }

    private void OnContrastChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == nameof(SystemParameters.HighContrast))
            Visible(HeaderTint, !SystemParameters.HighContrast);
    }
}
