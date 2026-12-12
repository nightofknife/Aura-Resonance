using static Aura.Wpf.FreightProgress;

namespace Aura.Wpf;

// Identity and host flags are sampled together on the UI thread. Neither the
// snapshot nor the stop decision depends on the visibility of a view.
internal readonly record struct WorkflowExecution(
    string Id, string ActiveStep, string Outcome, string StopError,
    bool Active, bool Stopping, bool Cancelling, bool StopRejected, bool HostUnavailable, bool HostStopping);

internal sealed class WorkflowRuntimeState
{
    private static readonly string[] WorkflowStopPhrases =
        ["停止", "终止", "中止", "取消", "stopped", "terminated", "aborted", "canceled", "cancelled"];
    private static readonly string[] WorkflowNotRunPhrases =
        ["未执行", "未被执行", "没有执行", "未运行", "没有运行", "未开始", "没有开始", "未启动",
            "not run", "not executed", "not started", "never ran", "never executed", "never started", "did not run", "did not execute"];

    internal readonly record struct Step(string Label, bool TopLevel, string State, bool NotStarted)
    {
        internal bool CountsAsCompleted => State is "success" or "completed" || State == "skipped" && !NotStarted;
    }

    private readonly Dictionary<string, Step> _steps = new(StringComparer.Ordinal);
    private IReadOnlyList<RuntimeStep>? _timeline;
    private string _timelineStep = "";
    private string _timelineState = "";

    internal string Status { get; set; } = "";
    internal string Operation { get; set; } = "";
    internal string Failure { get; set; } = "";
    internal int TotalSteps { get; private set; }
    internal int CompletedSteps { get; private set; }

    internal void AddStep(string id, string label, bool topLevel)
    {
        _steps.Add(id, new(label, topLevel, "waiting", false));
        if (topLevel) TotalSteps++;
        _timeline = null;
    }

    internal string StateOf(string id) => _steps.TryGetValue(id, out var step) ? step.State : "";

    internal Step ApplyStep(string id, string state, string detail)
    {
        var previous = _steps[id];
        var updated = previous with { State = state, NotStarted = state == "skipped" && WasNotRun(detail) };
        if (previous == updated) return previous;
        if (updated.TopLevel && updated.CountsAsCompleted != previous.CountsAsCompleted)
            CompletedSteps += updated.CountsAsCompleted ? 1 : -1;
        _steps[id] = updated;
        _timeline = null;
        return updated;
    }

    internal bool HasActiveStep(string id) => StateOf(id) is
        "running" or "started" or "progress" or "stopping" or "waiting_confirmation" or "awaiting_confirmation";

    internal bool CanStop(WorkflowExecution run) => run.Active && run.Id.Length > 0 && !run.Cancelling &&
        !run.HostUnavailable && (run.StopRejected && HasActiveStep(run.ActiveStep) || !run.Stopping && !run.HostStopping);

    internal RuntimeSnapshot Capture(WorkflowExecution run, FreightProgress progress, ProgressTreeSnapshot? battle)
    {
        var freight = _steps.ContainsKey("trade") ? progress : null;
        var currentStep = run.ActiveStep == "refresh_recovery" ? "trade" : run.ActiveStep;
        var awaitingConfirmation = StateOf(run.ActiveStep) is "waiting_confirmation" or "awaiting_confirmation" ||
            run.ActiveStep == "trade" && freight?.State is ("waiting_confirmation" or "awaiting_confirmation");
        var state = run.Active
            ? run.Stopping || run.Cancelling ? "stopping" : awaitingConfirmation ? "waiting_confirmation" : "running"
            : RuntimeWorkflowState(run.Outcome, "starting");
        var detail = state switch
        {
            "stopping" or "running" or "waiting_confirmation" when run.StopError.Length > 0 => "停止请求失败：" + run.StopError,
            "stopping" => "等待执行端停止确认。",
            "running" or "waiting_confirmation" => First(Operation, Failure, Status),
            "failed" => First(Status, Failure),
            _ => Status
        };

        var steps = Timeline(currentStep, state);
        var units = currentStep == "trade" ? freight?.MeasuredUnits : null;
        return new("workflow", state, "工作流程", detail, steps, currentStep, CompletedSteps,
            TotalSteps, units?.Done, units?.Total, units.HasValue ? "个执行单元" : "", freight,
            CanStop(run), "workflow_details", battle);
    }

    private IReadOnlyList<RuntimeStep> Timeline(string currentStep, string state)
    {
        // Operation and meter updates do not change the workflow timeline.
        if (_timeline is not null && _timelineStep == currentStep && _timelineState == state) return _timeline;
        var steps = new List<RuntimeStep>(TotalSteps);
        foreach (var (id, row) in _steps)
        {
            if (!row.TopLevel) continue;
            var stepState = row.State switch
            {
                "skipped" => row.NotStarted ? "not_started" : "skipped",
                "running" or "started" or "progress" or "stopping" when id == currentStep && state == "stopping" => "stopping",
                _ when id == currentStep && state == "waiting_confirmation" => "waiting_confirmation",
                _ => RuntimeWorkflowState(row.State, "waiting")
            };
            steps.Add(new(id, row.Label, stepState));
        }
        _timelineStep = currentStep;
        _timelineState = state;
        return _timeline = steps;
    }

    private static bool WasNotRun(string detail) =>
        WorkflowNotRunPhrases.Contains(detail.Trim().TrimEnd('。', '.'), StringComparer.OrdinalIgnoreCase) ||
            (WorkflowStopPhrases.Any(phrase => detail.Contains(phrase, StringComparison.OrdinalIgnoreCase)) &&
             WorkflowNotRunPhrases.Any(phrase => detail.Contains(phrase, StringComparison.OrdinalIgnoreCase)));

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
