using System.Text.Json.Nodes;
using static Aura.Wpf.FreightProgress;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private static readonly string[] WorkflowStopPhrases =
        ["停止", "终止", "中止", "取消", "stopped", "terminated", "aborted", "canceled", "cancelled"];
    private static readonly string[] WorkflowNotRunPhrases =
        ["未执行", "未被执行", "没有执行", "未运行", "没有运行", "未开始", "没有开始", "未启动",
            "not run", "not executed", "not started", "never ran", "never executed", "never started", "did not run", "did not execute"];

    private readonly HashSet<string> retiredWorkflowIds = new(StringComparer.Ordinal);
    private readonly Dictionary<string, string> runtimeStepCids = new(StringComparer.Ordinal);
    private object? runtimeRunIdentity;
    private object? runtimeSubmissionIdentity;
    private string runtimeStopError = "";
    private bool runtimeStopRejected;
    private long runtimeFreightRevision;
    private bool runtimeHostStateSeen;

    internal event Action? RuntimeStatusChanged;
    internal long RuntimeFreightRevision => runtimeFreightRevision;
    internal object? RuntimeOperationIdentity =>
        submitting && !workflowActive && runtimeSubmissionIdentity is not null
            ? runtimeSubmissionIdentity
            : runtimeRunIdentity;

    private bool CanStopRuntimeWorkflow => workflowActive && workflowId.Length > 0 && !cancelling &&
        !shuttingDown && !session.IsShuttingDown && !session.HasExited &&
        (runtimeStopRejected && HasActiveWorkflowStep() || !stopping &&
            (Text(session.LastState["workflow_id"]) != workflowId || !Flag(session.LastState["stopping"])));

    internal Task StopFromRuntimeStatusAsync() => StopWorkflow();
    internal BattleProgress CreateHostBattleProgress() => battle.CreateProgress();

    internal void RestoreRuntimeState(JsonObject state)
    {
        if (!runtimeHostStateSeen) ApplyState(state);
    }

    internal RuntimeSnapshot? CaptureRuntimeStatus()
    {
        if (submitting && !workflowActive && !ReferenceEquals(runtimeSubmissionIdentity, runtimeRunIdentity))
            return new("workflow", "starting", "工作流程", "正在准备流程参数。", [], "", 0, 0,
                null, null, "", null, false, null);
        if (runtimeRunIdentity is null) return null;

        var top = stepRows.Where(entry => entry.Value.Parent.Length == 0).ToArray();
        var freight = stepRows.ContainsKey("trade") ? freightProgress : null;
        var currentStep = activeStep == "refresh_recovery" ? "trade" : activeStep;
        var awaitingConfirmation = stepRows.GetValueOrDefault(activeStep)?.State is "waiting_confirmation" or "awaiting_confirmation" ||
            activeStep == "trade" && freight?.State is ("waiting_confirmation" or "awaiting_confirmation");
        var state = workflowActive
            ? stopping || cancelling ? "stopping" : awaitingConfirmation ? "waiting_confirmation" : "running"
            : RuntimeWorkflowState(runOutcome, "starting");
        var detail = state switch
        {
            "stopping" when runtimeStopError.Length > 0 => "停止请求失败：" + runtimeStopError,
            "stopping" => "等待执行端停止确认。",
            "running" or "waiting_confirmation" when runtimeStopError.Length > 0 => "停止请求失败：" + runtimeStopError,
            "running" or "waiting_confirmation" => First(OperationText.Text, failureText, RunStatus.Text),
            "failed" => First(RunStatus.Text, failureText),
            _ => RunStatus.Text
        };

        var steps = top.Select(entry => new RuntimeStep(entry.Key, Titles.GetValueOrDefault(entry.Key, entry.Value.Label),
            entry.Value.State switch
            {
                "skipped" => WasNotRun(entry.Value) ? "not_started" : "skipped",
                "running" or "started" or "progress" or "stopping" when entry.Key == currentStep && state == "stopping" => "stopping",
                _ when entry.Key == currentStep && state == "waiting_confirmation" => "waiting_confirmation",
                _ => RuntimeWorkflowState(entry.Value.State, "waiting")
            })).ToArray();
        var units = currentStep == "trade" ? freight?.MeasuredUnits : null;
        return new("workflow", state, "工作流程", detail, steps, currentStep, top.Count(entry => CountsAsCompleted(entry.Value)),
            top.Length, units?.Done, units?.Total, units.HasValue ? "个执行单元" : "", freight,
            CanStopRuntimeWorkflow, "workflow_details", battleProgress?.Snapshot);
    }

    private bool AcceptWorkflowIdentity(string id)
    {
        if (id.Length == 0 || retiredWorkflowIds.Contains(id)) return false;
        if (id == workflowId) return runOutcome.Length == 0;
        if (workflowId.Length > 0 || runtimeSubmissionIdentity is null ||
            !ReferenceEquals(runtimeRunIdentity, runtimeSubmissionIdentity) || runOutcome.Length > 0)
        {
            ResetRun();
            followFirstStep = workspace == Workspace.Overview;
            animateRunEntry = false;
        }
        workflowId = id;
        return true;
    }

    private bool BindWorkflowStepCid(string step, string cid, JsonObject route)
    {
        if (cid.Length == 0) return true;
        if (runtimeStepCids.TryGetValue(step, out var known) && known != cid) return false;
        runtimeStepCids[step] = cid;
        if (step == "trade" && Text(route["task_ref"]) == TradeRef) freightProgress.BindCid(cid);
        return true;
    }

    private static bool CountsAsCompleted(StepRow row) => row.State is "success" or "completed" ||
        row.State == "skipped" && !WasNotRun(row);

    private static bool WasNotRun(StepRow row)
    {
        if (row.State != "skipped" || row.Tree.ToolTip is not string detail) return false;

        return WorkflowNotRunPhrases.Contains(detail.Trim().TrimEnd('。', '.'), StringComparer.OrdinalIgnoreCase) ||
            (WorkflowStopPhrases.Any(phrase => detail.Contains(phrase, StringComparison.OrdinalIgnoreCase)) &&
             WorkflowNotRunPhrases.Any(phrase => detail.Contains(phrase, StringComparison.OrdinalIgnoreCase)));
    }

    private bool HasActiveWorkflowStep() => stepRows.GetValueOrDefault(activeStep)?.State is
        "running" or "started" or "progress" or "stopping" or "waiting_confirmation" or "awaiting_confirmation";

    private static bool IsWorkflowTerminal(string state) => state is "success" or "completed" or "partial" or "failed" or "cancelled" or "stopped";

    private static string RuntimeWorkflowState(string state, string fallback) => state switch
    {
        "running" or "started" or "progress" => "running",
        "success" or "completed" => "completed",
        "cancelled" or "stopped" => "stopped",
        "waiting_confirmation" or "awaiting_confirmation" => "waiting_confirmation",
        "failed" or "error" or "timeout" or "blocked" => "failed",
        "stopping" or "skipped" or "partial" => state,
        _ => fallback
    };
}
