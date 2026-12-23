using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows.Threading;
using static Aura.Wpf.ShellJson;

namespace Aura.Wpf;

internal sealed record RuntimeStep(string Id, string Label, string State);

internal sealed record RuntimeSnapshot(string Kind, string State, string Title, string Detail,
    IReadOnlyList<RuntimeStep> Steps, string ActiveStep, int CompletedSteps, int TotalSteps,
    double? Done, double? Total, string Unit, FreightProgress? Freight, bool CanStop, string? DetailsDestination,
    ProgressTreeSnapshot? Battle = null, DiveScene? Dive = null,
    string? RoundStopLabel = null, bool CanStopAfterRound = false);

internal sealed class RunStatusModel
{
    private sealed record Operation(object Identity, long Order, RuntimeSnapshot Snapshot, bool Active, long FreightRevision);

    private sealed class HostTool(string taskId, string taskRef, string mode)
    {
        internal string TaskId { get; } = taskId;
        internal string TaskRef { get; } = taskRef;
        internal string Mode { get; } = mode;
        internal string Cid { get; set; } = "";
        internal bool HasLiveProgress { get; set; }
        internal BattleProgress? Battle { get; set; }
        internal DiveSceneReader? Dive { get; set; }

        internal bool MatchesRoute(JsonObject data) => Text(data, "task_id") == TaskId &&
            Text(data, "task_ref") == TaskRef && Text(data, "mode") == Mode;
    }

    private readonly WorkflowView _workflow;
    private readonly ToolsView _tools;
    private readonly Dispatcher _dispatcher;
    private readonly HashSet<string> _hostCids = new(StringComparer.Ordinal);
    private Operation? _workflowOperation;
    private Operation? _toolOperation;
    private Operation? _hostOperation;
    private Operation? _lastTerminal;
    private HostTool? _hostTool;
    private long _order;
    private bool _connected;
    private bool _preparing;
    private string _startupError = "";
    private bool _hostBusy;
    private bool _connectionLost;
    private bool _notificationPending;
    private string _activeCid = "";
    private long _pauseSequence = -1;
    private string _reconnectState = "";
    private string _connectionIssue = "";
    private Operation? _presented;
    private RuntimeSnapshot _notified;

    internal RunStatusModel(DesktopSession session, WorkflowView workflow, ToolsView tools)
    {
        _workflow = workflow;
        _tools = tools;
        _dispatcher = workflow.Dispatcher;
        Current = _notified = ConnectionStatus();

        workflow.RuntimeStatusChanged += WorkflowChanged;
        tools.RuntimeStatusChanged += ToolChanged;
        session.Subscribe(Receive, "state", "progress", "result", "failure");
        session.ErrorReported += (operation, _) =>
        {
            if (operation != "后端连接中断") return;
            _connectionIssue = "执行端连接已中断。";
            ConnectionFailed();
        };

        if (HasHostState(session.LastState))
        {
            _workflow.RestoreRuntimeState(session.LastState);
            ApplyHostState(session.LastState);
        }
        WorkflowChanged();
        ToolChanged();
        _presented = SelectOperation();
        _notified = Current;
    }

    internal RuntimeSnapshot Current { get; private set; }
    internal object? CurrentIdentity => SelectOperation()?.Identity;
    internal event Action? Changed;

    internal async Task StopAsync()
    {
        _dispatcher.VerifyAccess();
        var selected = SelectOperation();
        if (_connectionLost || selected is null || !selected.Snapshot.CanStop ||
            !ReferenceEquals(selected.Identity, _presented?.Identity)) return;

        // Selection can change before a queued repaint. Stop only the operation
        // represented by the button and let its original page guard the request.
        if (ReferenceEquals(selected.Identity, _workflow.RuntimeOperationIdentity))
            await _workflow.StopFromRuntimeStatusAsync();
        else if (ReferenceEquals(selected.Identity, _tools.RuntimeOperationIdentity))
            await _tools.StopFromRuntimeStatusAsync();
    }

    internal Task StopAfterRoundAsync()
    {
        _dispatcher.VerifyAccess();
        var selected = SelectOperation();
        if (_connectionLost || selected is null || !selected.Snapshot.CanStopAfterRound ||
            !ReferenceEquals(selected.Identity, _presented?.Identity) ||
            !ReferenceEquals(selected.Identity, _tools.RuntimeOperationIdentity)) return Task.CompletedTask;
        return _tools.StopAfterRoundAsync();
    }

    internal void ConnectionFailed()
    {
        _dispatcher.VerifyAccess();
        _connectionLost = true;
        Refresh();
    }

    private void WorkflowChanged()
    {
        var snapshot = _workflow.CaptureRuntimeStatus();
        Track(ref _workflowOperation, _workflow.RuntimeOperationIdentity, snapshot,
            snapshot?.State is "starting" or "running" or "waiting_confirmation" or "stopping", _workflow.RuntimeFreightRevision);
        Refresh();
    }

    private void ToolChanged()
    {
        Track(ref _toolOperation, _tools.RuntimeOperationIdentity, _tools.CaptureRuntimeStatus(), _tools.RuntimeOperationIsActive);
        Refresh();
    }

    private void Track(ref Operation? slot, object? identity, RuntimeSnapshot? snapshot, bool active, long freightRevision = 0)
    {
        if (identity is null || snapshot is null)
        {
            slot = null;
            return;
        }
        var previous = ReferenceEquals(slot?.Identity, identity) ? slot :
            ReferenceEquals(_lastTerminal?.Identity, identity) ? _lastTerminal : null;
        slot = new(identity, previous?.Order ?? ++_order, snapshot, active, freightRevision);
        if (!active && (_lastTerminal is null || slot.Order >= _lastTerminal.Order)) _lastTerminal = slot;
    }

    private Operation? SelectOperation()
    {
        Operation? selected = null;
        foreach (var operation in new[] { _workflowOperation, _toolOperation, _hostOperation })
        {
            if (operation is not { Active: true }) continue;
            if (selected is null || Priority(operation) > Priority(selected) ||
                Priority(operation) == Priority(selected) && operation.Order > selected.Order)
                selected = operation;
        }
        return selected ?? _lastTerminal;
    }

    private static int Priority(Operation operation) => operation.Snapshot.State == "starting" ? 0 : 1;

    private void Refresh()
    {
        _dispatcher.VerifyAccess();
        var selected = SelectOperation();
        Current = _connectionLost
            ? (selected?.Snapshot ?? Status("disconnected", "执行端未连接", "")) with
            {
                State = "disconnected", CanStop = false, RoundStopLabel = null, CanStopAfterRound = false,
                Detail = First(_connectionIssue, "无法连接执行端。")
            }
            : selected?.Snapshot ?? ConnectionStatus();
        if (!_connectionLost && selected is { Active: true } && Current.State is ("running" or "waiting_confirmation"))
        {
            Current = _reconnectState switch
            {
                "reconnecting" => Current with { State = _reconnectState, Detail = "正在重连" },
                "waiting_manual_reconnect" => Current with { State = _reconnectState, Detail = "等待手动重连" },
                _ => Current
            };
        }

        if (_notificationPending || !NeedsNotification(selected)) return;
        _notificationPending = true;
        _dispatcher.InvokeAsync(Publish, DispatcherPriority.Background);
    }

    private void Publish()
    {
        _notificationPending = false;
        var selected = SelectOperation();
        if (!NeedsNotification(selected)) return;
        _presented = selected;
        _notified = Current;
        Changed?.Invoke();
    }

    private bool NeedsNotification(Operation? selected) =>
        !ReferenceEquals(_presented?.Identity, selected?.Identity) ||
        _presented?.FreightRevision != selected?.FreightRevision ||
        (_notified with { Steps = Current.Steps }) != Current || !_notified.Steps.SequenceEqual(Current.Steps);

    private RuntimeSnapshot ConnectionStatus() => !_connected
        ? Status("starting", "正在连接执行端", "等待执行端报告状态。")
        : _preparing ? Status("starting", "正在准备执行端", "可以先编辑工作流和工具参数。")
        : _startupError.Length > 0 ? Status("failed", "执行端初始化失败", $"请点击刷新目标重试。{_startupError}")
        : _hostBusy ? Status("running", "执行端忙碌", "等待执行端报告当前任务。")
        : Status("idle", "当前空闲", "等待运行工作流程或独立工具。");

    private void Receive(JsonObject message)
    {
        if (_connectionLost || message["data"] is not JsonObject data) return;
        var name = Text(message, "event");
        if (name == "state" && HasHostState(data))
        {
            ApplyHostState(data);
        }
        else if (name is "progress" or "result" or "failure")
        {
            var pauseChanged = ApplyRunPause(name, data);
            if (!ApplyHostObservation(name, data) && !pauseChanged) return;
        }
        else return;
        Refresh();
    }

    private static bool HasHostState(JsonObject data) => data["busy"] is JsonValue busy && busy.TryGetValue<bool>(out _) &&
        data["workflow_active"] is JsonValue active && active.TryGetValue<bool>(out _);

    private void ApplyHostState(JsonObject data)
    {
        if (data.ContainsKey("runtime_preparing"))
        {
            _preparing = Flag(data, "runtime_preparing");
            _startupError = Text(data, "runtime_error");
        }
        ApplyRunPause("state", data);
        var fromSnapshot = _connected && data.ContainsKey("root_path");
        if (!fromSnapshot) _hostBusy = Flag(data, "busy") || Flag(data, "workflow_active");
        _connected = true;

        // ToolsView supplies the full native report for runs it started. The
        // routed host inspector also works before any tool editor has loaded.
        if (Flag(data, "busy") && IsStandalone(data))
        {
            if (_tools.RuntimeOwnsHostRoute(data))
            {
                if (!fromSnapshot) ClearHostTool();
                return;
            }
            var taskId = Text(data, "task_id");
            var taskRef = Text(data, "task_ref");
            var mode = Text(data, "mode");
            var cid = Text(data, "cid");
            if (_hostTool is not { } host || !host.MatchesRoute(data) ||
                cid.Length > 0 && host.Cid.Length > 0 && host.Cid != cid)
            {
                if (cid.Length > 0 && (_hostCids.Contains(cid) || _tools.HasObservedRuntimeCid(cid))) return;
                // A cached get_state can enrich a matching run, but it must not
                // replace an operation already observed on the live stream.
                if (fromSnapshot) return;
                _hostTool = host = new(taskId, taskRef, mode);
                if (ToolsView.IsDiveRoute(taskId, taskRef, mode))
                    host.Dive = _tools.CreateDiveReader();
            }
            else if (_hostOperation is { Active: false } || host.Cid.Length > 0 && cid.Length == 0) return;
            if (fromSnapshot && host.Cid.Length == 0) return;

            if (!BindHostCid(host, cid)) return;
            var current = ReferenceEquals(host, _hostOperation?.Identity) ? _hostOperation?.Snapshot : null;
            if (!fromSnapshot)
            {
                var state = Flag(data, "stopping") ? "stopping" : "running";
                var title = First(current?.Title ?? "", ToolsView.RuntimeHostToolTitle(taskId, mode),
                    Text(data, "active_kind") == "battle_run" ? "自动战斗" : "独立工具");
                var detail = state == "stopping" ? "等待执行端确认停止。" : current?.Detail ?? "执行端正在运行任务。";
                Track(ref _hostOperation, host, (current ?? Status(state, title, detail, "tool")) with
                {
                    State = state, Detail = detail,
                    Dive = current?.Dive ?? host.Dive?.Read(new(), mode == "loop", cid)
                }, active: true);
            }
            if (host.Cid.Length > 0 && data["latest_progress"] is JsonObject progress)
                ApplyHostObservation("progress", progress, fromSnapshot: true);
            if (host.Cid.Length > 0 && data["last_result"] is JsonObject liveResult)
                ApplyHostObservation("result", liveResult, fromSnapshot: true);
            return;
        }

        if (_hostTool is not { } previous || Flag(data, "busy") && !Flag(data, "workflow_active")) return;
        if (previous.Cid.Length > 0 && data["last_result"] is JsonObject result)
            ApplyHostObservation("result", result, fromSnapshot: true);
        if (fromSnapshot) return;
        ClearHostTool();
    }

    private bool ApplyRunPause(string name, JsonObject data)
    {
        var previous = _reconnectState;
        var cid = Text(data, "cid");
        if ((name == "state" && !Flag(data, "busy")) || (name == "result" && cid == _activeCid) ||
            (name == "state" && cid != _activeCid) || Text(data, "phase") == "dispatched" && cid != _activeCid)
        {
            _activeCid = name == "result" ? "" : cid;
            _pauseSequence = -1;
            _reconnectState = "";
        }

        if (cid.Length > 0 && cid == _activeCid && data["pause"] is JsonObject pause &&
            Text(pause, "cid") == cid && pause["sequence"] is JsonValue number &&
            number.TryGetValue<long>(out var sequence) && sequence > _pauseSequence)
        {
            _pauseSequence = sequence;
            _reconnectState = Text(pause, "state");
        }
        return previous != _reconnectState;
    }

    private void ClearHostTool()
    {
        _hostOperation = null;
        _hostTool = null;
    }

    private bool ApplyHostObservation(string name, JsonObject data, bool fromSnapshot = false)
    {
        if (_hostTool is not { } host || _hostOperation is not { Active: true } operation ||
            !IsStandalone(data) || !host.MatchesRoute(data) || _tools.RuntimeOwnsHostRoute(data)) return false;

        var cid = Text(data, "cid");
        var phase = Text(data, "phase");
        if (host.Cid.Length > 0 && host.Cid != cid || fromSnapshot && cid.Length == 0) return false;
        if (host.Cid.Length == 0 && cid.Length > 0 &&
            (name != "progress" || phase != "dispatched" || !BindHostCid(host, cid))) return false;
        if (name == "progress" && cid.Length == 0 && phase is not ("started" or "cancel_requested")) return false;
        if (name == "progress" && fromSnapshot && host.HasLiveProgress) return false;

        var stage = Text(data, "stage");
        var cancelFailed = name == "failure" && stage == "cancel_task";
        if (name == "failure" && !cancelFailed && stage is not ("run_task" or "run_pc_task" or "run_pc_battle" or "preview_pc_trade")) return false;

        var view = data["view"] as JsonObject;
        var fallback = operation.Snapshot;
        var finish = name == "result" || name == "failure" && !cancelFailed;
        var state = finish ? HostResultState(data, name == "failure") : cancelFailed ? "running" :
            phase == "cancel_requested" || fallback.State == "stopping" ? "stopping" : "running";
        var reason = First(Text(data, "failure_text"), Text(view, "note"), Text(data, "error"), Text(data, "message"));
        var detail = state switch
        {
            "stopping" => "等待执行端确认停止。",
            "blocked" => First(Text(view, "note"), reason, Text(view, "headline"), "任务无法继续。"),
            "failed" => First(reason, Text(view, "headline"), "任务执行失败。"),
            "stopped" => First(Text(view, "headline"), reason, "任务已停止。"),
            "completed" => First(Text(view, "headline"), "任务已完成。"),
            "waiting_confirmation" => First(Text(view, "note"), "已命中目标词缀，请在游戏中确认替换。"),
            _ when cancelFailed => "停止请求失败：" + First(reason, "执行端未接受停止请求。"),
            _ => First(Text(view, "headline"), reason, fallback.Detail)
        };
        var title = First(Text(data, "label"), Text(data["item"] as JsonObject, "label"), fallback.Title);
        if (host.Dive is not null) detail = ToolsView.DiveReason(detail);
        var next = fallback with { State = state, Title = title, Detail = detail };
        bool hasSample = name == "progress" && phase is "event" or "snapshot";
        if (host.Dive is { } dive)
        {
            bool loop = host.Mode == "loop";
            var resultKey = loop ? "deep_dive_loop" : "deep_dive_planned_run";
            var eventName = Text(data, "name");
            JsonObject? sample = null;
            if (phase == "event" && eventName == (loop ? "task.resonance_pc_deep_dive_loop_progress" : "task.resonance_pc_deep_dive_planned_run_progress"))
                sample = data["payload"] as JsonObject;
            else if (finish || phase == "snapshot")
                sample = ToolsView.FinalData(data)[resultKey] as JsonObject ?? (finish ? data["task_result"] as JsonObject : null);
            hasSample = sample != null && (Text(sample, "cid").Length == 0 || Text(sample, "cid") == host.Cid);
            if (sample != null && hasSample)
                next = next with { Dive = dive.Read(sample, loop, host.Cid, state) };
            else if (finish && dive.Current is { } previous)
                next = next with { Dive = previous with { Phase = detail, Action = null } };
        }
        if (Text(data, "active_kind") == "battle_run")
        {
            var battle = host.Battle ??= _workflow.CreateHostBattleProgress();
            if (finish)
            {
                battle.ObserveResult(data);
                battle.Finish(state);
            }
            else battle.Observe(data, fromSnapshot);
            next = next with { Battle = battle.Snapshot };
        }
        if (view is not null)
        {
            var meter = view["meter"] as JsonArray;
            var done = NumberAt(meter, 1);
            var total = NumberAt(meter, 2);
            var measured = done >= 0 && total > 0 && done <= total;
            next = next with
            {
                ActiveStep = measured ? Text(meter![0]) : "", Done = measured ? done : null,
                Total = measured ? total : null, Unit = measured && meter!.Count > 3 ? Text(meter[3]) : ""
            };
        }
        if (!fromSnapshot && name == "progress" && hasSample) host.HasLiveProgress = true;
        Track(ref _hostOperation, host, next, !finish);
        return true;
    }

    private bool BindHostCid(HostTool host, string cid)
    {
        if (cid.Length == 0 || host.Cid == cid) return true;
        if (host.Cid.Length > 0 || _tools.HasObservedRuntimeCid(cid) || !_hostCids.Add(cid)) return false;
        host.Cid = cid;
        return true;
    }

    private static bool IsStandalone(JsonObject data) => !Flag(data, "workflow_active") &&
        Text(data, "workflow_id").Length == 0 && Text(data, "task_ref").Length > 0 &&
        (Text(data, "active_kind") == "battle_run" || Text(data, "task_id").Length > 0 && Text(data, "mode").Length > 0);

    private static string HostResultState(JsonObject data, bool failure)
    {
        var raw = First(Text(data, "status"), Text(data["summary"] as JsonObject, "status"));
        var view = Text(data, "view_state");
        if (failure || Flag(data, "gui_timeout_cancelled")) return "failed";
        if (raw == "cancelled" || view == "cancelled" || Flag(data, "gui_soft_stop_requested")) return "stopped";
        if (view == "blocked" && Text(data, "task_id") == "bstower") return "blocked";
        if (view == "success" && Text(data, "task_id") == "affix_refresh" && Text(data, "mode") == "run" &&
            data["task_result"] is JsonObject result && Flag(result, "matched") && Text(result, "status") == "completed" &&
            Text(result, "reason") == "target_found") return "waiting_confirmation";
        if (view.Length > 0) return view == "success" ? "completed" : "failed";
        return raw is ("success" or "completed") && Text(data, "failure_text").Length == 0 ? "completed" : "failed";
    }

    private static double? NumberAt(JsonArray? values, int index) => values is not null && values.Count > index &&
        double.TryParse(Text(values[index]), NumberStyles.Float, CultureInfo.InvariantCulture, out var number) && double.IsFinite(number)
        ? number : null;

    private static RuntimeSnapshot Status(string state, string title, string detail, string kind = "idle") =>
        new(kind, state, title, detail, [], "", 0, 0, null, null, "", null, false, null);
}
