using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Input;

namespace Aura.Wpf;

public partial class TutorialView : UserControl
{
    private static readonly Step[] Steps =
    [
        new(1, "准备游戏", "\uE7FC", "回到有「启程」的城市主界面",
            "启动雷索纳斯 PC 客户端并登录，关闭弹窗。将游戏设为 1280 × 720 窗口模式。",
            "运行期间保持窗口尺寸和显示缩放，游戏窗口保持可见。"),
        new(2, "连接窗口", "\uE8A7", "确认 Aura 找到游戏窗口",
            "点击顶部窗口状态旁的刷新按钮，看到游戏窗口标题后继续。",
            "如果显示「未连接窗口」，确认游戏已打开且未最小化，再刷新一次。"),
        new(3, "选择货运", "\uE73A", "本轮只勾选「货运」",
            "在「工作流程」的任务顺序中勾选「货运」，取消勾选其余任务。",
            "选中「货运」这一行可以编辑参数。勾选框决定本轮执行哪些任务。"),
        new(4, "填写参数", "\uE713", "填写线路、预算与交易设置",
            "在「线路与预算」中填写实际疲劳预算和货舱容量。首次可选「不定线路」，用「编辑城市与到达次数」选至少两个已解锁、可到达且可交易的城市，终点可自动选择。",
            "在「交易」中核对声望、税率和商品解锁情况。首次可选「不用书」，附加选项按需开启。"),
        new(5, "保存运行", "\uE768", "保存货运参数后，手动运行流程",
            "点击「保存参数」，确认只勾选了货运，再点「运行流程」。任务会识别城市、计算线路并操作游戏，期间请让出鼠标和键盘。",
            "在「运行进度」查看当前操作。需要中断时点「停止流程」，等停止完成后再操作游戏。")
    ];

    private readonly DesktopSession _session;
    private int _stepIndex;

    public TutorialView(DesktopSession session)
    {
        _session = session;
        InitializeComponent();
        StepList.ItemsSource = Steps;
        StepList.SelectedIndex = 0;
        DisplayStep(0);
        StepList.SelectionChanged += StepChanged;
        Loaded += (_, _) => SurfaceMotion.Progress(StepProgress, _stepIndex + 1);
    }

    private void StepChanged(object sender, SelectionChangedEventArgs e)
    {
        if (ReferenceEquals(e.Source, StepList) && StepList.SelectedIndex >= 0)
            DisplayStep(StepList.SelectedIndex,
                InputManager.Current.MostRecentInputDevice is MouseDevice or TouchDevice or StylusDevice);
    }

    private void DisplayStep(int index, bool reveal = false)
    {
        var step = Steps[index];
        bool backwards = index < _stepIndex;
        _stepIndex = index;
        StepTitle.Text = step.Title;
        StepGlyph.Text = step.Glyph;
        StepInstructions.Text = step.Instructions;
        StepNote.Text = step.Note;
        StepScroll.ScrollToHome();
        StepPosition.Text = $"第 {step.Number} 步，共 {Steps.Length} 步";
        bool focusWasOnPrevious = PreviousButton.IsKeyboardFocused;
        PreviousButton.IsEnabled = index > 0;
        bool last = index == Steps.Length - 1;
        NextButton.Content = last ? "打开货运参数" : "下一步";
        AutomationProperties.SetHelpText(NextButton, last ? "打开工作流程的货运参数页面。" : $"前往「{Steps[index + 1].Label}」。");
        if (focusWasOnPrevious && !PreviousButton.IsEnabled)
            NextButton.Focus();
        if (StepPosition.IsVisible && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(StepPosition)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);

        if (reveal)
        {
            SurfaceMotion.Progress(StepProgress, step.Number);
            SurfaceMotion.Reveal(StepContent, backwards);
        }
        else
        {
            StepProgress.Value = step.Number;
        }
    }

    private void PreviousClicked(object sender, RoutedEventArgs e)
    {
        if (_stepIndex > 0)
            StepList.SelectedIndex = _stepIndex - 1;
    }

    private void NextClicked(object sender, RoutedEventArgs e)
    {
        if (_stepIndex == Steps.Length - 1)
            _session.Go("trade");
        else
            StepList.SelectedIndex = _stepIndex + 1;
    }

    private void StepListKeyDown(object sender, KeyEventArgs e)
    {
        int target = e.Key switch
        {
            Key.Left => Math.Max(0, _stepIndex - 1),
            Key.Right => Math.Min(Steps.Length - 1, _stepIndex + 1),
            Key.Home => 0,
            Key.End => Steps.Length - 1,
            _ => -1
        };
        if (target < 0)
            return;
        StepList.SelectedIndex = target;
        (StepList.ItemContainerGenerator.ContainerFromIndex(target) as ListBoxItem)?.Focus();
        e.Handled = true;
    }

    private sealed record Step(int Number, string Label, string Glyph, string Title, string Instructions, string Note)
    {
        public string AccessibleName => $"第 {Number} 步，{Label}";
    }
}
