using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private bool _runtimeHostStateSeen;
    private readonly HashSet<string> _runtimeToolCids = new(StringComparer.Ordinal);

    internal event Action? RuntimeStatusChanged;

    internal object? RuntimeOperationIdentity => _run ?? _lastOperation;
    internal bool RuntimeOperationIsActive => _run is not null;

    internal static string RuntimeHostToolTitle(string taskId, string mode) =>
        taskId == Dive && mode is ("scan" or "plan") ? DeveloperLabel
            : ToolList.FirstOrDefault(tool => tool.Id == taskId)?.Label ?? "";

    internal bool RuntimeOwnsHostRoute(JsonObject data)
    {
        var run = _run ?? _lastOperation;
        if (run is null || !run.RequestSent || IsWorkflowRoute(data) || !MatchesToolRoute(run, data))
            return false;

        var cid = Field(data, "cid");
        if (_run is null)
            return cid.Length > 0 && cid == run.Cid;
        return run.Cid.Length > 0 ? cid == run.Cid : cid.Length == 0 || !HasObservedRuntimeCid(cid);
    }

    internal bool HasObservedRuntimeCid(string cid) => _runtimeToolCids.Contains(cid);

    internal RuntimeSnapshot? CaptureRuntimeStatus()
    {
        var run = _run ?? _lastOperation;
        if (run is null || !_pages.TryGetValue(run.PageId, out var page))
            return null;

        var report = run.TerminalReport ?? page.ReportFor(run.Action);
        var state = ToolRuntimeState(run, report, _run is not null);
        var headline = report?.Headline ?? run.Action.InitialHeadline;
        var reason = report?.Reason ?? "";
        var detail = state switch
        {
            "starting" => "正在准备任务。",
            "stopping" => "等待执行端确认停止。",
            "blocked" or "failed" or "disconnected" => First(reason, headline),
            "running" => First(run.CancelError, run.RoundStopNotice, reason, headline),
            _ => First(headline, reason)
        };
        var meter = report?.Meter;
        if (meter is not { Total: > 0, Done: >= 0 } value || value.Done > value.Total ||
            !double.IsFinite(value.Done) || !double.IsFinite(value.Total))
            meter = null;

        return new RuntimeSnapshot("tool", state, page.Title, detail, [], meter?.Label ?? "", 0, 0,
            meter?.Done, meter?.Total, meter?.Unit ?? "", null, CanStopCurrentTool(),
            CanOpenTool(run.PageId) ? "tool_details" : null, Dive: report?.Dive,
            RoundStopLabel: _run?.RoundStopLabel, CanStopAfterRound: CanStopAfterRound());
    }

    internal Task StopFromRuntimeStatusAsync() => StopAsync();

    private static string ToolRuntimeState(ToolRun run, Report? report, bool active)
    {
        if (run.IsDisconnected)
            return "disconnected";
        if (active && run.IsStopping)
            return "stopping";
        if (report?.AwaitingGameConfirmation == true)
            return "waiting_confirmation";
        if (active)
            return run.CanCancel ? "running" : "starting";
        return report?.State switch
        {
            "success" or "no_plan" => "completed",
            "cancelled" or "stopped" => "stopped",
            "blocked" when run.PageId == BsTower => "blocked",
            _ => "failed"
        };
    }

    private bool CanStopCurrentTool() => _run?.CanStop(_hostWorkflowActive || _hostShuttingDown ||
        _session.IsShuttingDown || _session.HasExited) == true;

    private void SetTerminalReport(ToolRun run, Report report)
    {
        if (report.Dive is null && run.DiveReader?.Current is { } previous)
            report = report with { Dive = previous with { Phase = report.Headline, Action = null } };
        run.TerminalReport = report;
        _pages[run.PageId].SetReport(run.Action, report);
    }

    private bool OwnsEvent(ToolRun run, string name, JsonObject data)
    {
        var payload = data["payload"];
        if (!run.RequestSent || IsWorkflowRoute(data))
            return false;

        var taskRef = TaskReference(data);
        var payloadTaskRef = Field(payload, "task_ref");
        var mode = Field(data, "mode");
        var taskId = Field(data, "task_id");
        if (taskRef.Length > 0 && taskRef != run.Action.TaskRef ||
            payloadTaskRef.Length > 0 && payloadTaskRef != run.Action.TaskRef ||
            mode.Length > 0 && mode != run.Action.Mode ||
            taskId.Length > 0 && taskId != run.HostTaskId)
            return false;

        var cid = EventCid(data);
        var payloadCid = Field(payload, "cid");
        if (payloadCid.Length > 0 && payloadCid != cid)
            return false;
        if (run.Cid.Length > 0)
            return cid == run.Cid;

        // The host publishes a routed busy state before assigning the dispatch CID.
        if (!MatchesToolRoute(run, data))
            return false;
        var isBusyState = name == "state" && Bool(data["busy"]) == true;
        if (!run.HostAccepted)
            return isBusyState && cid.Length == 0;
        if (cid.Length > 0)
            return !HasObservedRuntimeCid(cid) && (isBusyState || name == "progress" && Field(data, "phase") == "dispatched");

        // Before dispatch, a routed failure or cancellation can end the run without a CID.
        return isBusyState || name == "log" || name == "progress" && Field(data, "phase") == "started" ||
            name == "failure" && Field(data, "stage") is ("run_task" or "run_pc_task" or "preview_pc_trade") ||
            name == "result" && RunnerStatus(data) == "cancelled";
    }

    private static bool IsWorkflowRoute(JsonObject data) => Bool(data["workflow_active"]) == true ||
        First(Field(data, "workflow_id"), Field(data["payload"], "workflow_id")).Length > 0;

    private static bool MatchesToolRoute(ToolRun run, JsonObject data) =>
        Field(data, "task_ref") == run.Action.TaskRef && Field(data, "mode") == run.Action.Mode &&
        Field(data, "task_id") == run.HostTaskId;

    private void SetRunIdentity(ToolRun run, JsonObject data)
    {
        if (run.Cid.Length > 0) return;
        var cid = EventCid(data);
        if (cid.Length > 0 && _runtimeToolCids.Add(cid)) run.Cid = cid;
    }

    private static string EventCid(JsonObject data) => First(
        Field(data, "cid"), Field(data, "run_id"), Field(data["payload"], "cid"),
        Field(data["dispatch"], "cid"), Field(data["summary"], "cid"),
        Field(Get(data["run"], "summary"), "cid"));
}
