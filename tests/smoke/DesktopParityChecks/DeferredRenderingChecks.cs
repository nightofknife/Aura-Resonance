using System.Collections;
using System.Reflection;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Aura.Wpf;

internal static partial class Program
{
    private static async Task CheckDeferredRendering(Window window, DesktopSession session, WorkflowView workflow, ToolsView tools)
    {
        CheckWorkflowProjection();
        CheckAffixBuffer();

        // CheckWorkflow just stopped freight while the overview was visible.
        var trade = workflow.RunTree.Items.Cast<TreeViewItem>().Single(row => Equals(row.Tag, "trade"));
        bool HasPreparation() => trade.Items.Cast<TreeViewItem>().Any(row => Equals(row.Tag, "prep"));
        Require(!workflow.RunTree.IsVisible && !HasPreparation() && workflow.CaptureRuntimeStatus()?.Freight is not null,
            "The hidden freight detail tree should retain the model without building its children.");
        workflow.OpenShellRunDetails(animate: false);
        await Until(() => workflow.RunTree.IsVisible && HasPreparation(), "Opening freight details did not replay hidden updates");
        workflow.OpenShellRoot(animate: false, restoreFocus: false);

        const BindingFlags flags = BindingFlags.Instance | BindingFlags.NonPublic;
        var pages = (IDictionary)typeof(ToolsView).GetField("_pages", flags)!.GetValue(tools)!;
        Require(pages.Count == 1 && pages.Contains("read_train_carriage_counts"),
            "Opening one tool constructed other editors.");
        var states = Requests("get_state").Count();
        var saves = Requests("save_config").Count();
        window.Content = tools;
        tools.SelectTask("affix_refresh");
        await Until(() => tools.EditorHost.IsVisible, "Affix editor did not open");
        window.UpdateLayout();
        var editor = tools.EditorHost.Content;
        var search = Controls<TextBox>(tools).Single(control => AutomationProperties.GetName(control) == "搜索词缀");
        search.Text = "未提交的搜索";
        tools.SelectTask("read_train_carriage_counts");
        tools.SelectTask("affix_refresh");
        Require(pages.Count == 2 && ReferenceEquals(tools.EditorHost.Content, editor) && search.Text == "未提交的搜索" &&
            !tools.HasUpdateBlockingDraft && Requests("save_config").Count() == saves && Requests("get_state").Count() == states,
            "Reopening affix editing lost the draft, touched unrelated pages, or wrote settings on construction.");

        window.UpdateLayout();
        Controls<RadioButton>(tools.ModeBar).Single(button => Equals(button.Content, "只读当前界面")).IsChecked = true;
        Require(tools.RunButton.IsEnabled, "The read-only affix action should be available while idle.");
        var publish = typeof(DesktopSession).GetMethod("Publish", flags)!;
        void Preparing(bool value) => publish.Invoke(session, [new JsonObject
        {
            ["event"] = "state", ["data"] = new JsonObject { ["runtime_preparing"] = value }
        }]);
        Preparing(true);
        Require(search.IsEnabled && !tools.RunButton.IsEnabled && tools.FooterState.Text == session.RuntimeBlockReason &&
            session.RuntimeBlockReason.Length > 0, "Startup should allow editing and explain why execution is unavailable.");
        Preparing(false);
        Require(tools.RunButton.IsEnabled, "The read-only action was not restored after startup.");
    }

    private static void CheckWorkflowProjection()
    {
        var model = new WorkflowRuntimeState { Status = "正在准备", Operation = "更新货运数据" };
        model.AddStep("trade", "货运", true);
        model.AddStep("refresh_recovery", "货运准备", false);
        model.AddStep("battle", "战斗", true);
        model.AddStep("rewards", "奖励", true);
        model.ApplyStep("refresh_recovery", "running", "");
        var run = new WorkflowExecution("offline", "refresh_recovery", "", "", Active: true, Stopping: false,
            Cancelling: false, StopRejected: false, HostUnavailable: false, HostStopping: false);
        var freight = new FreightProgress(new JsonObject());
        var before = model.Capture(run, freight, null);
        model.Operation = "更新已收到";
        var after = model.Capture(run, freight, null);
        Require(after.ActiveStep == "trade" && after.TotalSteps == 3 && after.Detail == "更新已收到" &&
            ReferenceEquals(before.Steps, after.Steps) && after.CanStop,
            "Operation updates should keep the timeline and freight preparation ownership.");
        Require(!model.CanStop(run with { HostStopping = true }) &&
            model.CanStop(run with { StopRejected = true, HostStopping = true }) &&
            !model.CanStop(run with { Cancelling = true }) && !model.CanStop(run with { HostUnavailable = true }),
            "Stop eligibility lost a host, retry, or pending-request guard.");
        model.ApplyStep("refresh_recovery", "success", "");
        model.ApplyStep("trade", "success", "");
        model.ApplyStep("battle", "skipped", "流程已停止，未执行。");
        model.ApplyStep("rewards", "skipped", "奖励已领取。");
        var terminal = model.Capture(run with { Active = false, Outcome = "stopped" }, freight, null);
        Require(terminal.CompletedSteps == 2 && !terminal.CanStop && terminal.State == "stopped" &&
            terminal.Steps.Select(step => step.State).SequenceEqual(["completed", "not_started", "skipped"]),
            "A cancelled workflow counted an unstarted or nested task as completed.");
    }

    private static void CheckAffixBuffer()
    {
        var buffer = new AffixLogBuffer();
        const string first = "[AffixRefreshOCR] [cid:offline] 词缀";
        var bytes = Encoding.UTF8.GetBytes(first + "\r\n");
        buffer.Consume(bytes.AsSpan(0, bytes.Length - 3), "offline");
        Require(buffer.TakeText() is null, "A partial UTF-8 line was painted.");
        buffer.Consume(bytes.AsSpan(bytes.Length - 3), "offline");
        Require(buffer.TakeText() == first && buffer.TakeText() is null, "A complete line was lost or painted twice.");
        buffer.Consume("[AffixRefreshOCR] [cid:other] ignored\nno OCR\ntruncated"u8, "offline");
        Require(buffer.TakeText() is null, "An unrelated line produced an unnecessary paint.");
        buffer.DiscardPartial();
        buffer.Consume("[AffixRefreshOCR] cid=offline next\n"u8, "offline");
        Require(buffer.TakeText() == first + Environment.NewLine + "[AffixRefreshOCR] cid=offline next",
            "A truncated partial line leaked into the next complete receipt.");
    }
}
