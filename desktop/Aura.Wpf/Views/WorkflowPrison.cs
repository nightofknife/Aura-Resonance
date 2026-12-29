using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private const string AutoPrisonProgress = "task.resonance_pc_auto_prison_management_progress";
    private const string AutoPrisonCosts = "可能消耗铁盟币、工票、货物、疲劳、澄明度和逮捕令。";
    private readonly TextBlock prisonActivity = Label("尚无本次会话的经营记录。");

    private UIElement BuildPrisonManagement()
    {
        var panel = EditorPanel("从列车主界面开始。请在「设置 → 游戏与启动」中开启「使用桥接输入器」。");
        panel.Children.Add(Label("启用后会做什么", true));
        panel.Children.Add(Label("优先提升整顿中心等级，满级后按可用疲劳安排经营，追求铁盟币净收益。"));
        panel.Children.Add(Label(AutoPrisonCosts + "旧版日常目标和自定义环节保留在独立工具中。"));
        panel.Children.Add(Label("进度与账本", true));
        AutomationProperties.SetLiveSetting(prisonActivity, AutomationLiveSetting.Polite);
        panel.Children.Add(prisonActivity);
        panel.Children.Add(Label("有在途事项时会保存进度，下次运行再核对。可在运行历史查看各轮记录。关闭开关会保留进度。"));
        return Scroll(panel);
    }

    private string PrisonSummary() =>
        (Flag(game["use_input_bridge"]) ? "优先升级，满级后优化净收益。" : "需要桥接输入器。") + AutoPrisonCosts;
}
