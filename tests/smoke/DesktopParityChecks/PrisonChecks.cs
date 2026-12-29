using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Aura.Wpf;

internal static partial class Program
{
    private static async Task CheckPrisonWorkflow(Window window, DesktopSession session, WorkflowView workflow)
    {
        window.Content = workflow;
        workflow.OpenShellRoot(animate: false, restoreFocus: false);
        window.UpdateLayout();
        var check = Controls<CheckBox>(workflow.TaskRail).Single(box =>
            AutomationProperties.GetName(box) == "本轮执行整顿中心自动经营");
        Require(check.IsEnabled && check.IsChecked == false,
            "Legacy participation enabled automatic spending without the new switch.");
        var entry = workflow.TaskRail.Items.Cast<ListBoxItem>().Single(item => Equals(item.Tag, "prison_management"));
        var warning = AutomationProperties.GetHelpText(entry);
        Require(new[] { "铁盟币", "工票", "货物", "疲劳", "澄明度", "逮捕令" }.All(warning.Contains),
            "Resource consumption was not disclosed before enabling automatic management.");
        check.IsChecked = true;
        await Until(() => Requests("save_config").Any(r => r["args"]?["value"]?["auto_prison_enabled"]?.GetValue<bool>() == true),
            "The automatic management switch was not explicitly persisted.");
        Require(!workflow.RunButton.IsEnabled && workflow.RunButton.ToolTip?.ToString()?.Contains("桥接") == true,
            "Automatic prison execution was offered without bridge input.");
        workflow.SelectTask("prison_management");
        window.UpdateLayout();
        Require(!workflow.SaveParameters.IsVisible && !Controls<CheckBox>(workflow.EditorHost).Any(c => c.IsVisible) &&
            !Controls<ComboBox>(workflow.EditorHost).Any(c => c.IsVisible) &&
            !Controls<TextBox>(workflow.EditorHost).Any(c => c.IsVisible),
            "The automatic workflow exposed manual parameter controls.");

        await WorkflowUi.Save(session, "game", new JsonObject { ["use_input_bridge"] = true });
        await Until(() => workflow.RunButton.IsEnabled, "Enabling the bridge did not release the workflow.");
        var before = Requests("run_workflow").Count();
        Click(workflow.RunButton);
        await Until(() => Requests("run_workflow").Count() == before + 1 && session.LastState["workflow_active"]?.GetValue<bool>() == true,
            "Automatic prison workflow was not submitted.");
        var step = LastArgs("run_workflow")["steps"]!.AsArray().Single(item => item!["id"]?.ToString() == "prison_management");
        Require(step?["inputs"] is JsonObject { Count: 0 }, "Automatic management leaked a manual or developer input.");
        await session.CallAsync("test_prison_progress");
        await Until(() => workflow.CaptureRuntimeStatus()?.Detail == "正在核对建设进度", "Prison progress did not reach the runtime view.");
        await session.CallAsync("test_prison_complete");
        await session.CallAsync("test_release");
        await Until(() => workflow.RunButton.IsEnabled && workflow.RunButton.Content?.ToString() == "运行流程",
            "Automatic prison workflow did not finish.");
        workflow.SelectTask("prison_management");
        window.UpdateLayout();
        Require(Controls<TextBlock>(workflow.EditorHost).Any(text => text.IsVisible &&
            text.Text.Contains("等待建设结束") && text.Text.Contains("-55,000")), "The wait and ledger were lost on return.");
        workflow.OpenShellRoot(animate: false, restoreFocus: false);
        check.IsChecked = false;
        await Until(() => Requests("save_config").Last()["args"]?["value"]?["auto_prison_enabled"]?.GetValue<bool>() == false,
            "Disabling automatic management failed to revoke the new switch.");

        var tools = new ToolsView(session);
        window.Content = tools;
        tools.SelectTask("prison_management");
        await Until(() => tools.RunButton.IsVisible && tools.RunButton.IsEnabled && tools.EditorHost.IsVisible &&
            tools.EditorHost.Content is not null, "Manual prison tool did not open.");
        window.UpdateLayout();
        var mode = Controls<ComboBox>(tools.EditorHost).Single(control => AutomationProperties.GetName(control) == "经营方式");
        Require(mode.SelectedItem?.ToString() == "自定义环节", "Legacy manual stage mode was lost.");
        var count = Requests("run_tool").Count();
        Click(tools.RunButton);
        await Until(() => Requests("run_tool").Count() == count + 1, "Manual visit not dispatched.");
        var request = LastArgs("run_tool");
        const string manual = "tasks:run_prison_management_pc.yaml:run_prison_management_pc";
        Require(request["task_ref"]?.ToString() == manual &&
            request["inputs"]?["stages"]?[0]?["operation"]?.ToString() == "inspect_people" &&
            request["inputs"]?["management"] is null, "The manual visit used an unauthorized entry or wrong draft.");
        await session.CallAsync("test_release", new { business = new { success = true, results = new object[0] } });
        await Until(() => tools.RunButton.IsVisible && tools.RunButton.IsEnabled, "Manual visit did not finish.");
        Click(tools.ReportToggle);
        Require(mode.IsVisible, "Returning from a manual report did not restore its editor.");
        mode.SelectedIndex = 0;
        Click(tools.RunButton);
        await Until(() => Requests("run_tool").Count() == count + 2, "Daily goals not dispatched.");
        request = LastArgs("run_tool");
        Require(request["task_ref"]?.ToString() == manual && request["inputs"]?["stages"] is null &&
            request["inputs"]?["management"]?["read_orders"]?.GetValue<bool>() == false &&
            request["inputs"]?["management"]?["collect_products"]?.GetValue<bool>() == true &&
            request["inputs"]?["management"]?["max_deliveries"]?.GetValue<int>() == 0,
            "Switching to the old collection-only draft expanded its scope.");
        await session.CallAsync("test_release");
        await Until(() => !tools.StopButton.IsVisible, "The manual tool still owned the task.");

        var history = new HistoryView(session);
        window.Content = history;
        await history.RefreshAsync();
        Require(history.Runs.Items.Count == 3, "Prison history did not load all three outcomes.");
        history.Runs.SelectedIndex = 0;
        window.UpdateLayout();
        Require(history.DetailTitle.Text == "整顿中心自动经营" && !history.TechnicalDetails.IsExpanded &&
            history.DetailSummary.Text.Contains("建设及解锁 55,000") && history.DetailSummary.Text.Contains("工票 +200"),
            "The normal history view hid the ledger or lost the automatic task label.");
        history.Runs.SelectedIndex = 1;
        Require(history.DetailSummary.Text.Contains("已取消") && !history.DetailsButton.IsVisible,
            "Cancellation was presented as an operational failure.");
        history.Runs.SelectedIndex = 2;
        Require(history.DetailSummary.Text.Contains("待复核操作") && history.DetailsButton.IsVisible,
            "An unresolved payment lost its warning in the history view.");
    }
}
