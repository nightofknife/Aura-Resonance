using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace Aura.Wpf;

public partial class SettingsView
{
    private SettingMatch[] _settingMatches = [];
    private bool _selectingCategory;
    private int _focusRequest;

    private static bool PointerNavigation => InputManager.Current.MostRecentInputDevice is MouseDevice or TouchDevice or StylusDevice;

    private void InitializeSettingsSearch()
    {
        _settingMatches =
        [
            new("自动启动游戏路径", GameCategory, "游戏与启动", GamePath, "游戏程序路径 安装位置 exe 可执行文件"),
            new("检测游戏程序", GameCategory, "自动启动游戏路径", DetectButton, "自动查找 注册表 安装路径"),
            new("浏览游戏程序", GameCategory, "自动启动游戏路径", BrowseButton, "选择文件 安装路径"),
            new("指定连接目标", GameCategory, "游戏与启动", TargetExecutablePath, "游戏进程 双开 可执行文件 exe"),
            new("自动启动游戏", GameCategory, "启动行为", LaunchIfNeeded, "未运行 打开"),
            new("关闭方式", GameCategory, "关闭游戏", CloseMode, "超时 结束进程 强制 正常退出"),
            new("等待退出时间", GameCategory, "关闭游戏", CloseTimeout, "关闭 超时 秒"),
            new("流程失败后仍关闭游戏", GameCategory, "关闭游戏", CloseOnFailure, "结束 退出"),
            new("窗口等待上限", GameCategory, "窗口与识别设置", WindowTimeout, "窗口超时 秒", StartupAdvanced),
            new("识别轮次", GameCategory, "窗口与识别设置", SettleRounds, "轮数 上限", StartupAdvanced),
            new("启动任务快捷键", ExecutionCategory, "全局快捷键", StartShortcut, "热键 按键 录制 开始 运行 hotkey"),
            new("停止任务快捷键", ExecutionCategory, "全局快捷键", StopShortcut, "热键 按键 录制 中断 取消 hotkey"),
            new("货运到站等待上限", ExecutionCategory, "货运等待设置", TradeTimeout, "跑商 到站超时 分钟 到达", ExecutionAdvanced),
            new("使用桥接输入器", BridgeCategory, "立即生效", UseBridge, "启用 开关 bridge 输入"),
            new("刷新桥接状态", BridgeCategory, "加载状态", BridgeRefresh, "检测 bridge"),
            new("重装桥接器", BridgeCategory, "加载状态", BridgeReinstall, "重新安装 更新 bridge"),
            new("游戏内宿主版本", BridgeCategory, "宿主版本", BridgeLoaded, "已加载 哈希 hash bridge", BridgeVersions),
            new("本包宿主版本", BridgeCategory, "宿主版本", BridgeBundled, "内置 哈希 hash bridge", BridgeVersions),
            new("界面主题", AppearanceCategory, "主题", AppearanceTheme,
                "跟随系统 日间模式 夜间模式 浅色模式 深色模式 暗色 亮色 颜色 theme light dark"),
            new("字体大小", AppearanceCategory, "字号", AppearanceFontSize,
                "文字大小 正文大小 文本 字体尺寸 小 标准 大 特大 font size"),
            new("软件更新", UpdateCategory, "版本与渠道", UpdateHeading, "版本 便携版 重启 安装 update"),
            new("更新渠道", UpdateCategory, "版本与渠道", UpdateChannel, "正式版 稳定版 测试版 实验版 stable experimental"),
            new("更新方式", UpdateCategory, "版本与渠道", UpdateMethod, "增量更新 完整包更新 全包下载 incremental full"),
            new("检查更新", UpdateCategory, "更新状态", UpdateCheck, "检测 最新版本 检查版本 check")
        ];
        SettingsSearch.TextChanged += (_, _) => ApplySettingsSearch();
    }

    private void ApplySettingsSearch()
    {
        _focusRequest++;
        var tokens = SettingsSearch.Text.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        bool searching = tokens.Length > 0;
        ClearSettingsSearch.Visibility = SettingsSearch.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        Categories.Visibility = searching ? Visibility.Collapsed : Visibility.Visible;
        SettingsSearchPanel.Visibility = searching ? Visibility.Visible : Visibility.Collapsed;
        if (!searching)
        {
            SettingsMatches.ItemsSource = null;
            return;
        }

        var previous = SettingsMatches.SelectedItem as SettingMatch;
        var query = SettingsSearch.Text.Trim();
        var matches = _settingMatches.Where(match => match.Matches(tokens))
            .OrderBy(match => match.Rank(query)).ToList();
        SettingsMatches.ItemsSource = matches;
        SettingsMatches.SelectedItem = previous is not null && matches.Contains(previous) ? previous : matches.FirstOrDefault();
        SettingsMatches.Visibility = matches.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        bool wasEmpty = SearchEmpty.IsVisible;
        SearchEmpty.Visibility = matches.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        if (!wasEmpty && matches.Count == 0)
            Announce(SearchEmpty);
    }

    private void ClearSettingsSearchClicked(object sender, RoutedEventArgs e)
    {
        SettingsSearch.Focus();
        SettingsSearch.Clear();
    }

    private void SettingsKeyDown(object sender, KeyEventArgs e)
    {
        if (IsRecording)
            return;
        if (e.Key == Key.F && Keyboard.Modifiers == ModifierKeys.Control)
        {
            SettingsSearch.Focus();
            SettingsSearch.SelectAll();
            e.Handled = true;
        }
        else if (e.Key == Key.Escape && SettingsSearch.Text.Length > 0 &&
                 (SettingsSearch.IsKeyboardFocused || SettingsMatches.IsKeyboardFocusWithin))
        {
            SettingsSearch.Focus();
            SettingsSearch.Clear();
            e.Handled = true;
        }
        else if (e.Key == Key.Enter && (SettingsSearch.IsKeyboardFocused || SettingsMatches.IsKeyboardFocusWithin)
                 && SettingsMatches.SelectedItem is SettingMatch chosen)
        {
            OpenSetting(chosen.Category, chosen.Field, chosen.Expander);
            e.Handled = true;
        }
        else if (e.Key == Key.Down && SettingsSearch.IsKeyboardFocused && SettingsMatches.SelectedItem is SettingMatch first)
        {
            SettingsMatches.ScrollIntoView(first);
            SettingsMatches.UpdateLayout();
            if (SettingsMatches.ItemContainerGenerator.ContainerFromItem(first) is ListBoxItem item)
                item.Focus();
            e.Handled = true;
        }
    }

    private void SettingsMatchClicked(object sender, RoutedEventArgs e)
    {
        if (sender is Button { DataContext: SettingMatch chosen })
            OpenSetting(chosen.Category, chosen.Field, chosen.Expander, reveal: PointerNavigation);
    }

    private void SelectCategory(int category)
    {
        _selectingCategory = true;
        try { Categories.SelectedIndex = category; }
        finally { _selectingCategory = false; }
    }

    private void OpenSetting(int category, FrameworkElement field, Expander? expander = null, bool reveal = false)
    {
        SettingsSearch.Clear();
        SelectCategory(category);
        if (expander is not null)
            expander.IsExpanded = true;

        int request = ++_focusRequest;
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
        {
            if (!_active || _focusRequest != request || !field.IsVisible)
                return;
            field.BringIntoView();
            bool focused = field switch
            {
                SettingsNumberBox number => number.FocusEntry(),
                SettingsHotkeyBox hotkey => hotkey.FocusEntry(),
                _ => field.Focus()
            };
            if (!focused)
            {
                FrameworkElement? fallback = ReferenceEquals(field, UseBridge)
                    ? BridgeSwitchHeading : Categories.SelectedItem as TabItem;
                fallback?.Focus();
                field.BringIntoView();
            }
            if (reveal)
                SurfaceMotion.Reveal(field);
        }));
    }

    private sealed record SettingMatch(string Label, int Category, string Section, FrameworkElement Field, string Keywords,
        Expander? Expander = null)
    {
        public string Context => $"{CategoryLabel} / {Section}";
        public string AccessibleName => $"{Label}，{CategoryLabel}，{Section}";
        public string InvokeName => $"定位到{Label}";
        public string AutomationId => $"SettingMatch_{Field.Name}";
        private string CategoryLabel => Category switch
        {
            GameCategory => "游戏与启动",
            ExecutionCategory => "执行与快捷键",
            AppearanceCategory => "外观",
            UpdateCategory => "软件更新",
            _ => "桥接器"
        };

        public bool Matches(string[] tokens)
        {
            var text = $"{Label} {CategoryLabel} {Section} {Keywords}";
            return tokens.All(token => text.Contains(token, StringComparison.OrdinalIgnoreCase));
        }

        public int Rank(string query)
        {
            if (Label.Equals(query, StringComparison.OrdinalIgnoreCase))
                return 0;
            return Label.Contains(query, StringComparison.OrdinalIgnoreCase) ? 1 : 2;
        }
    }
}
