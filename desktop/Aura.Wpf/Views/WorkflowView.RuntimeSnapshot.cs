using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private WorkflowRuntimeState runtimeState = new();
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

    private WorkflowExecution CurrentExecution => new(workflowId, activeStep, runOutcome, runtimeStopError,
        Active: workflowActive, Stopping: stopping, Cancelling: cancelling, StopRejected: runtimeStopRejected,
        HostUnavailable: shuttingDown || session.IsShuttingDown || session.HasExited,
        HostStopping: Text(session.LastState["workflow_id"]) == workflowId && Flag(session.LastState["stopping"]));

    private bool CanStopRuntimeWorkflow => runtimeState.CanStop(CurrentExecution);
    private bool HasActiveWorkflowStep() => runtimeState.HasActiveStep(activeStep);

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
        return runtimeRunIdentity is null ? null : runtimeState.Capture(CurrentExecution, freightProgress, battleProgress?.Snapshot);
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

    private static bool IsWorkflowTerminal(string state) => state is "success" or "completed" or "partial" or "failed" or "cancelled" or "stopped";
}
