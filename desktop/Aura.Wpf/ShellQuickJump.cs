using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;

namespace Aura.Wpf;

public partial class MainWindow
{
    private sealed record JumpTarget(string Destination, string Title, string Area, string Glyph, string Keywords = "")
    {
        public string AutomationId => $"QuickJump.{Destination}";
        public string AccessibleName => $"{Title}，{Area}";

        internal bool Matches(string term) => Title.Contains(term, StringComparison.OrdinalIgnoreCase) ||
            Area.Contains(term, StringComparison.OrdinalIgnoreCase) || Keywords.Contains(term, StringComparison.OrdinalIgnoreCase);
    }

    private static readonly JumpTarget[] JumpTargets =
    [
        new("workflow", "工作流程", "页面", "\uE9D5", "流程 队列 任务"),
        new("runtime", "运行状态", "页面", "\uE916", "进度 当前任务 执行 站内"),
        new("tools", "独立功能", "页面", "\uE90F", "工具 独立任务"),
        new("history", "运行历史", "页面", "\uE81C", "历史 日志 记录"),
        new("settings", "设置", "页面", "\uE713", "配置 选项"),
        new("trade", "货运参数", "工作流程", "\uE7B8", "跑商 运货 客运 编辑"),
        new("battle", "自动战斗参数", "工作流程", "\uE945", "自动作战 战斗 编辑"),
        new("player_data_refresh", "用户数据", "独立功能", "\uE77B", "玩家 刷新 快照 仓库 角色"),
        new("recruit_history", "抽卡数据统计", "独立功能", "\uE9D2", "招募 五星 卡池 称号 分享 导入 导出 JSON"),
        new("trade_preview", "货运试算", "独立功能", "\uE9D9", "跑商 方案 规划"),
        new("read_train_carriage_counts", "盘点列车车厢", "独立功能", "\uE7C0", "编组 挂载 数量 货运"),
        new("team_recommendation", "配队推荐", "独立功能", "\uE716", "编队 阵容"),
        new("consciousness_deep_dive", "识海深潜", "独立功能", "\uE773", "活动 关卡"),
        new("witches", "书林迷津", "独立功能", "\uE82D", "活动 奇妙巡游 撰文迷宫"),
        new("bstower", "冬之塔", "独立功能", "\uE809", "活动 黑之塔 魔塔 爬塔 观测者之魂"),
        new("calculation_recording", "虚演刻录", "独立功能", "\uE7BC", "活动 关卡"),
        new("eternal_scuffle", "无垠乱斗", "独立功能", "\uE945", "活动 挑战"),
        new("affix_refresh", "刷新词缀", "独立功能", "\uE72C", "词缀 刷词条"),
        new("daily_rewards", "日常奖励收集", "独立功能", "\uECA7", "每日任务 通行证 领奖"),
        new("game_settings", "游戏与启动", "设置", "\uE7FC", "路径 游戏窗口 自动启动"),
        new("hotkey_settings", "执行与快捷键", "设置", "\uE765", "热键 开始 停止 键盘"),
        new("tutorial", "跑商教程", "帮助", "\uE897", "货运 指南 说明 F1")
    ];

    private bool _pickerOpen;
    private IInputElement? _focusBeforePicker;
    private ListBoxItem? _pressedPickerResult;
    private Key _pickerConsumedKey;

    private void OpenPickerClicked(object sender, RoutedEventArgs e) => OpenPicker(PointerNavigation);

    private void OpenPicker(bool animate = false)
    {
        if (_closing || _promptOpen || IsRecordingShortcut || ComponentDispatcher.IsThreadModal)
            return;
        if (_pickerOpen)
        {
            if (!animate)
                SurfaceMotion.EndReveal(PickerSurface);
            PickerQuery.Focus();
            return;
        }

        _focusBeforePicker = Keyboard.FocusedElement;
        _pickerOpen = true;
        SurfaceMotion.EndReveal(PageHost);
        if (NavFor(_page)?.SelectionCue is { } cue)
            SurfaceMotion.EndReveal(cue);
        PickerOverlay.Visibility = Visibility.Visible;
        ShellContent.IsEnabled = false;
        if (PickerQuery.Text.Length == 0)
            FilterPicker();
        else
            PickerQuery.Clear();
        PickerQuery.Focus();
        if (animate)
            SurfaceMotion.Reveal(PickerSurface);
    }

    private void ClosePickerClicked(object sender, RoutedEventArgs e) => ClosePicker();

    private void PickerScrimClicked(object sender, MouseButtonEventArgs e)
    {
        e.Handled = true;
        ClosePicker();
    }

    private void ClosePicker()
    {
        if (!_pickerOpen)
            return;

        _pickerOpen = false;
        _pressedPickerResult = null;
        SurfaceMotion.EndReveal(PickerSurface);
        PickerOverlay.Visibility = Visibility.Collapsed;
        ShellContent.IsEnabled = true;

        var focus = _focusBeforePicker;
        _focusBeforePicker = null;
        if (IsActive)
        {
            if (focus is not null)
                Keyboard.Focus(focus);
            if (!ShellContent.IsKeyboardFocusWithin)
                PickerButton.Focus();
        }
    }

    private void PickerQueryChanged(object sender, TextChangedEventArgs e)
    {
        if (_pickerOpen)
            FilterPicker();
    }

    private void FilterPicker()
    {
        var query = PickerQuery.Text.Trim();
        var terms = query.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        var results = JumpTargets.Where(target => terms.All(target.Matches))
            .OrderByDescending(target => target.Title.StartsWith(query, StringComparison.OrdinalIgnoreCase))
            .ToArray();

        _pressedPickerResult = null;
        PickerResults.ItemsSource = results;
        PickerResults.SelectedIndex = results.Length == 0 ? -1 : 0;
        if (PickerResults.SelectedItem is { } first)
            PickerResults.ScrollIntoView(first);
        var empty = results.Length == 0;
        PickerEmpty.Visibility = empty ? Visibility.Visible : Visibility.Collapsed;
        SetLiveText(PickerEmpty, empty ? "没有匹配的页面或功能" : "", announce: empty);
    }

    private void PickerSelectionChanged(object sender, SelectionChangedEventArgs e) =>
        PickerOpenButton.IsEnabled = PickerResults.SelectedItem is JumpTarget;

    private void MovePickerSelection(int step)
    {
        var count = PickerResults.Items.Count;
        if (count == 0)
            return;
        var current = PickerResults.SelectedIndex;
        PickerResults.SelectedIndex = current < 0 ? (step > 0 ? 0 : count - 1) : Math.Clamp(current + step, 0, count - 1);
        var selected = PickerResults.SelectedItem;
        PickerResults.ScrollIntoView(selected);
        if (PickerResults.IsKeyboardFocusWithin && PickerResults.ItemContainerGenerator.ContainerFromItem(selected) is ListBoxItem item)
            item.Focus();
    }

    private void PickerResultPressed(object sender, MouseButtonEventArgs e) =>
        _pressedPickerResult = PickerItemAt(e.OriginalSource);

    private void PickerResultReleased(object sender, MouseButtonEventArgs e)
    {
        var pressed = _pressedPickerResult;
        _pressedPickerResult = null;
        if (pressed is not null && ReferenceEquals(pressed, PickerItemAt(e.OriginalSource)) &&
            PickerResults.ItemContainerGenerator.ItemFromContainer(pressed) is JumpTarget target)
        {
            e.Handled = true;
            CommitPicker(target, animate: true);
        }
    }

    private ListBoxItem? PickerItemAt(object source) => source is DependencyObject element
        ? ItemsControl.ContainerFromElement(PickerResults, element) as ListBoxItem : null;

    private void OpenPickerResultClicked(object sender, RoutedEventArgs e)
    {
        if (PickerResults.SelectedItem is JumpTarget target)
            CommitPicker(target, PointerNavigation);
    }

    private void CommitPicker(JumpTarget target, bool animate)
    {
        if (!_pickerOpen || _closing || _promptOpen || IsRecordingShortcut || ComponentDispatcher.IsThreadModal)
            return;
        var pageBeforeJump = _page;
        ClosePicker();
        Navigate(target.Destination, NavigationSource.Picker, animate);
        if (_page == pageBeforeJump)
            FocusPageTitle(_page, onlyIfFocusLost: true);
    }

    private bool HandlePickerKey(KeyEventArgs e, Key key)
    {
        if (_pickerConsumedKey != Key.None && key == _pickerConsumedKey)
        {
            if (e.IsRepeat)
                return e.Handled = true;
            _pickerConsumedKey = Key.None;
        }

        var modifiers = Keyboard.Modifiers;
        if (key == Key.K && modifiers == ModifierKeys.Control)
        {
            if (!e.IsRepeat)
                OpenPicker();
            return e.Handled = true;
        }
        if (!_pickerOpen)
            return false;

        if (modifiers == ModifierKeys.None)
        {
            switch (key)
            {
                case Key.Up:
                case Key.Down:
                    MovePickerSelection(key == Key.Up ? -1 : 1);
                    return e.Handled = true;
                case Key.Escape:
                case Key.Enter:
                    e.Handled = true;
                    _pickerConsumedKey = key;
                    if (key == Key.Escape || PickerCloseButton.IsKeyboardFocusWithin)
                        ClosePicker();
                    else if (PickerResults.SelectedItem is JumpTarget target)
                        CommitPicker(target, animate: false);
                    return true;
                case Key.F1:
                case Key.BrowserBack:
                    return e.Handled = true;
            }
        }
        if (key == Key.Left && modifiers == ModifierKeys.Alt)
            return e.Handled = true;
        return false;
    }

    private void WindowKeyUp(object sender, KeyEventArgs e)
    {
        if (_pickerConsumedKey == Key.None || e.Key != _pickerConsumedKey)
            return;
        e.Handled = true;
        _pickerConsumedKey = Key.None;
    }
}
