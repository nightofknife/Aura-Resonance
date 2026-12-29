using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;
using static Aura.Wpf.FreightProgress;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private sealed record StepRow(TreeViewItem Tree, string Label, string Parent);

    private readonly Dictionary<string, StepRow> stepRows = new();
    private readonly Queue<string> logLines = new();
    private FreightProgress freightProgress = new(new(), desktopPreflight: true);
    private BattleProgress? battleProgress;
    private string workflowId = "";
    private string activeStep = "";
    private string runOutcome = "";
    private string runAttention = "";
    private JsonObject? failurePayload;
    private string operationIdentity = "";
    private DateTimeOffset? operationStart;
    private int logCount;

    private string RunStatusMessage
    {
        get => runtimeState.Status;
        set
        {
            if (runtimeState.Status == value) return;
            RunStatus.Text = runtimeState.Status = value;
        }
    }

    private string OperationMessage
    {
        get => runtimeState.Operation;
        set
        {
            if (runtimeState.Operation == value) return;
            OperationText.Text = runtimeState.Operation = value;
        }
    }

    private void Receive(JsonObject message)
    {
        var kind = Text(message["event"]);
        var data = Object(message["data"]);
        switch (kind)
        {
            case "state":
                ApplyState(data);
                break;
            case "workflow_step":
                HandleStep(data);
                RuntimeStatusChanged?.Invoke();
                break;
            case "progress":
                if (OwnsWorkflow(data) && HasActiveWorkflowStep() && ApplyProgress(data)) RuntimeStatusChanged?.Invoke();
                break;
            case "result":
            case "failure":
                if (OwnsWorkflow(data) && ApplyResult(data, kind == "failure")) RuntimeStatusChanged?.Invoke();
                break;
            case "log":
                if (workflowActive && Text(data["workflow_id"]) == workflowId) AppendLog(Text(data["message"]));
                break;
        }
    }

    private bool OwnsWorkflow(JsonObject data)
    {
        if (!workflowActive || workflowId.Length == 0) return false;
        var eventId = Text(data["workflow_id"]);
        if (eventId.Length > 0 && eventId != workflowId) return false;
        var step = Text(data["step"]);
        if (step.Length == 0 || step != activeStep || !stepRows.ContainsKey(step)) return false;
        var cid = Text(data["cid"]);
        var known = runtimeStepCids.GetValueOrDefault(step, "");
        if (known.Length > 0) return cid == known;
        return eventId.Length > 0 && (cid.Length == 0 || Text(data["phase"]) == "dispatched");
    }

    private void ApplyState(JsonObject data)
    {
        var wasActive = workflowActive;
        var wasStopping = stopping;
        var id = Text(data["workflow_id"]);
        var incomingActive = Flag(data["workflow_active"]);
        var previousIdentity = runtimeRunIdentity;
        var cached = runtimeHostStateSeen && data.ContainsKey("root_path");
        if (cached && (!workflowActive || !incomingActive || id != workflowId)) return;
        if (incomingActive && !AcceptWorkflowIdentity(id)) return;

        runtimeHostStateSeen = true;
        if (!cached)
        {
            hostBusy = Flag(data["busy"]);
            shuttingDown = Flag(data["shutting_down"]);
        }
        if (incomingActive)
        {
            workflowActive = true;
            if (!cached) stopping |= Flag(data["stopping"]);
            var step = Text(data["step"]);
            var restoring = !wasActive || !ReferenceEquals(previousIdentity, runtimeRunIdentity);
            if (restoring)
                foreach (var row in Objects(data["workflow_steps"])) HandleStep(row, restoring: true);
            if (data["workflow_results"]?["battle"] is JsonObject pastBattle &&
                Text(pastBattle["workflow_id"]) == workflowId && stepRows.ContainsKey("battle") &&
                Text(pastBattle["cid"]) == runtimeStepCids.GetValueOrDefault("battle", ""))
            {
                battleProgress ??= battle.CreateProgress();
                battleProgress.ObserveResult(pastBattle);
                battleProgress.Finish(runtimeState.StateOf("battle"));
            }
            if (!cached && (restoring || activeStep.Length == 0 || activeStep == step) &&
                (Titles.ContainsKey(step) || step == "refresh_recovery") && BindWorkflowStepCid(step, Text(data["cid"]), data))
                activeStep = step;
            if (data["latest_progress"] is JsonObject progress && OwnsWorkflow(progress) && HasActiveWorkflowStep())
                ApplyProgress(progress, restore: restoring || cached);
            if (restoring && data["last_result"] is JsonObject result && OwnsWorkflow(result)) ApplyResult(result, false);
        }
        else if (workflowActive)
        {
            // A matching workflow terminal row can settle the run during recovery.
            var terminal = Objects(data["workflow_steps"]).FirstOrDefault(row =>
                Text(row["id"]) == "workflow" && Text(row["workflow_id"]) == workflowId &&
                IsWorkflowTerminal(Text(row["state"])));
            if (terminal is not null) HandleStep(terminal, restoring: true);
        }
        if (stopping && !wasStopping) MarkStopping();
        if (wasActive && !workflowActive)
        {
            operationStart = null;
            UpdateElapsed();
        }
        SyncControls();
        RuntimeStatusChanged?.Invoke();
    }

    private void PrepareRun(IEnumerable<string> steps, JsonObject? trade, JsonObject? battleInputs)
    {
        ResetRun(trade, fromSubmission: true);
        if (battleInputs is not null) battleProgress = battle.CreateProgress(battleInputs);
        foreach (var (id, index) in steps.Select((key, i) => (key, i + 1)))
        {
            var title = $"{index}  {Titles[id]}";
            CreateStep(id, title, "");
            MarkRail(id, "waiting");
            if (id == "trade" && FreightEditor.HasStartupProfileRefresh(trade))
                CreateStep("refresh_recovery", "准备：货运前数据刷新", "trade");
        }
        RunStatusMessage = "正在提交流程。";
        OperationMessage = "等待执行端接受流程";
        UpdateTaskProgress();
        SetInnerProgress(null);
    }

    private void ResetRun(JsonObject? trade = null, bool fromSubmission = false)
    {
        if (workflowId.Length > 0) retiredWorkflowIds.Add(workflowId);
        runtimeRunIdentity = fromSubmission ? runtimeSubmissionIdentity ?? new() : new();
        runtimeStepCids.Clear();
        runtimeStopError = "";
        runtimeStopRejected = false;
        hasRun = true;
        runOutcome = "";
        runAttention = "";
        RunStatusMessage = OperationMessage = "";
        runtimeState = new();
        workflowId = activeStep = operationIdentity = "";
        stopping = false;
        operationStart = null;
        SetFailure("");
        logCount = 0;
        logLines.Clear();
        LogOutput.Clear();
        UpdateLogLabels();
        freightTreeDirty = false;
        RunTree.Items.Clear();
        stepRows.Clear();
        foreach (var key in Titles.Keys) MarkRail(key, "not_started");
        freightProgress = new(trade ?? new(), desktopPreflight: true);
        battleProgress = null;
        SetInnerProgress(null);
        Visible(ProgressMetrics, false);
        ResourcesText.Text = ElapsedText.Text = MarketWarning.Text = "";
        Visible(MarketWarning, false);
        RenderRuntimePlan();
        PlanScroll.ScrollToTop();
        ProgressScroll.ScrollToTop();
    }

    private void HandleStep(JsonObject data, bool restoring = false)
    {
        var id = First(Text(data["id"]), Text(data["step"]));
        var state = Text(data["state"], "waiting");
        var message = Text(data["detail"]);
        var incomingId = Text(data["workflow_id"]);
        if (id is "" or "workflow")
        {
            if (state == "running")
            {
                if (!restoring && workflowActive && incomingId == workflowId) return;
                if (!AcceptWorkflowIdentity(incomingId)) return;
                workflowActive = true;
                hasRun = true;
                RunStatusMessage = First(message, "正在准备执行。");
                if (!restoring) AppendLog(RunStatusMessage);
                SyncControls();
            }
            else if (IsWorkflowTerminal(state))
            {
                if (!workflowActive || incomingId.Length == 0 || incomingId != workflowId) return;
                hasRun = true;
                workflowActive = false;
                stopping = false;
                followFirstStep = false;
                runOutcome = state;
                operationStart = null;
                operationIdentity = "";
                RunStatusMessage = First(message, StateLabel(state));
                var successful = state is "success" or "completed";
                var passenger = PassengerAttention(Object(freightProgress.Summary["passenger"]), !successful);
                runAttention = passenger;
                if (passenger.Length > 0 && !RunStatusMessage.Contains(passenger, StringComparison.Ordinal))
                    RunStatusMessage += "\n" + passenger;
                if (state == "failed")
                {
                    var result = data["result"] as JsonObject;
                    SetFailure(First(DetailText(result ?? new(), includePayload: true), runtimeState.Failure, message), result);
                }
                UpdateTaskProgress();
                SetInnerProgress(null);
                OperationMessage = "";
                ElapsedText.Text = "";
                if (!restoring) AppendLog(RunStatusMessage);
                SyncControls();
            }
            return;
        }
        if (!workflowActive || incomingId.Length == 0 || incomingId != workflowId) return;
        if (!Titles.ContainsKey(id) && id != "refresh_recovery") return;
        string parent = Text(data["parent"], id == "refresh_recovery" ? "trade" : "");
        if (parent.Length > 0 && !stepRows.ContainsKey(parent)) CreateStep(parent, Titles.GetValueOrDefault(parent, parent), "");
        var row = stepRows.GetValueOrDefault(id) ?? CreateStep(id, Text(data["label"], Titles.GetValueOrDefault(id, "货运前数据刷新")), parent);
        var previous = runtimeState.StateOf(id);
        if (IsWorkflowTerminal(previous) || previous == "skipped" || previous != "waiting" && state == "waiting") return;
        if (previous == "stopping" && !IsWorkflowTerminal(state) && state != "stopping") return;
        if (!BindWorkflowStepCid(id, Text(data["cid"]), data)) return;
        var step = runtimeState.ApplyStep(id, state, message);
        if (id == "prison_management" && message.Length > 0 && state is not ("waiting" or "skipped"))
            Announce(prisonActivity, First(Text((data["result"] as JsonObject)?["result_text"]), message));
        if (id == "refresh_recovery" && parent == "trade" && freightProgress.ObserveWorkflowProfile(state, message))
            runtimeFreightRevision++;
        if (id == "battle" && (state != "waiting" || battleProgress is not null))
        {
            battleProgress ??= battle.CreateProgress();
            if (data["result"] is JsonObject result) battleProgress.ObserveResult(result);
            battleProgress.Finish(state);
        }
        if (state == "stopping" && workflowActive && !stopping)
        {
            stopping = true;
            MarkStopping();
            SyncControls();
        }
        SetTreeHeader(row.Tree, row.Label, state, message);
        MarkRail(id, step.NotStarted ? "not_started" : state);
        if (previous != state && state == "running" && workspace == Workspace.Overview && IsVisible &&
            animateRunEntry && rail.TryGetValue(id, out var marker))
            SurfaceMotion.Reveal(marker.Marker);
        if (message.Length > 0 && state != "waiting" && state != previous && !restoring)
            AppendLog($"{StateLabel(state)} · {message}");
        UpdateTaskProgress();
        if (state is "running" or "progress" or "started")
        {
            activeStep = id;
            RunStatusMessage = $"正在运行：{Titles.GetValueOrDefault(id, "货运准备")}";
            if (previous != state)
            {
                operationStart = DateTimeOffset.UtcNow;
                operationIdentity = "";
                OperationMessage = First(message, StateLabel(state));
                if (id is not ("trade" or "refresh_recovery")) ResourcesText.Text = "";
                SetInnerProgress(null);
                if (id == "trade") row.Tree.IsExpanded = true;
                if (id == "battle") battle.BeginRun();
            }
            HandoffToActiveStep(row);
        }
        else if (state is "success" or "completed" or "skipped" or "partial")
        {
            if (id == "trade" && state != "skipped")
            {
                freightProgress.Complete();
                RenderFreightTree();
                runtimeFreightRevision++;
            }
            if (parent.Length == 0 && activeStep == id)
            {
                OperationMessage = First(message, StateLabel(state));
                SetInnerProgress(null);
            }
        }
        else if (state is "failed" or "cancelled" or "stopping" or "stopped")
        {
            if (state == "failed")
            {
                var result = data["result"] as JsonObject;
                SetFailure(First(DetailText(result ?? new(), includePayload: true), message), result);
            }
            if (id == "trade")
            {
                freightProgress.StopActive(state, message);
                RenderFreightTree();
                runtimeFreightRevision++;
            }
            if (activeStep == id || id == "refresh_recovery")
            {
                OperationMessage = First(message, StateLabel(state));
                SetInnerProgress(null);
            }
        }
        UpdateRunSummary();
        LocateStep.IsEnabled = workflowActive && stepRows.ContainsKey(activeStep);
    }

    private bool ApplyProgress(JsonObject data, bool restore = false)
    {
        var step = Text(data["step"]);
        var task = Text(data["task_ref"]);
        var phase = Text(data["phase"]);
        var changed = false;
        if (phase == "cancel_requested")
        {
            changed = !stopping || runtimeStopRejected;
            runtimeStopRejected = false;
            runtimeStopError = "";
            if (changed)
            {
                stopping = true;
                MarkStopping();
                SyncControls();
            }
        }
        if (phase == "dispatched") BindWorkflowStepCid(step, Text(data["cid"]), data);
        if (step == "prison_management" && phase == "event" && Text(data["name"]) == AutoPrisonProgress && !stopping)
        {
            var message = Text((data["payload"] as JsonObject)?["message"]);
            if (message.Length == 0 || message == OperationMessage) return changed;
            OperationMessage = message;
            Announce(prisonActivity, message);
            if (!restore) AppendLog(message);
            return true;
        }
        if (step == "battle" || task == BattleRef)
        {
            battleProgress ??= battle.CreateProgress();
            changed |= battleProgress.Observe(data, restore);
            var editorDetail = phase == "snapshot" ? battle.UpdateRun(data, terminal: false) : "";
            var detail = First(battleProgress.CurrentDetail(), editorDetail);
            if (!stopping && activeStep == "battle" && detail.Length > 0 && detail != OperationMessage)
            {
                OperationMessage = detail;
                changed = true;
            }
            return changed;
        }
        if (step != "trade" && task != TradeRef) return changed;
        if (!freightProgress.Apply(data, stopping)) return changed;
        var operation = freightProgress.CurrentOperation;
        var part = freightProgress.Cities.FirstOrDefault(x => x.Index == freightProgress.ActiveCity);
        string caption;
        if (stopping)
            caption = First(PassengerAttention(Object(freightProgress.Summary["passenger"]), true), "等待执行端停止确认");
        else if (operation.Count > 0)
        {
            var detail = operation["detail"] is JsonValue ? Text(operation["detail"]) : Message(Object(operation["detail"]));
            var city = part == null ? "" : $"第 {part.Index + 1} 站 · {part.Name}";
            var opState = Text(operation["state"]);
            caption = string.Join(" · ", new[] { city, First(Text(operation["label"]), Text(operation["key"])),
                opState.Length > 0 ? StateLabel(opState) : "", detail }.Where(x => x.Length > 0));
        }
        else caption = freightProgress.CurrentLabel;
        caption = First(caption, "货运");
        OperationMessage = caption;
        if (operationIdentity != freightProgress.OperationIdentity)
        {
            operationIdentity = freightProgress.OperationIdentity;
            operationStart = DateTimeOffset.TryParse(freightProgress.OperationStarted, out var start) ? start : DateTimeOffset.UtcNow;
        }
        SetInnerProgress(stopping ? null : freightProgress.MeasuredUnits);
        RenderFreightTree();
        RenderFreightEvidence();
        AppendLog($"{StageLabel(freightProgress.Stage)} · {caption}");
        runtimeFreightRevision++;
        return true;
    }

    private bool ApplyResult(JsonObject data, bool failure)
    {
        var step = Text(data["step"]);
        var task = Text(data["task_ref"]);
        if (failure)
        {
            string stage = Text(data["stage"]);
            if (stage is not ("" or "run_task" or "run_pc_task" or "run_pc_trade" or "run_pc_battle" or "cancel_task"))
                return false;
            var message = First(DetailText(data, includePayload: false), "执行中断。");
            AppendLog(message);
            if (stage == "cancel_task")
            {
                runtimeStopError = message;
                runtimeStopRejected = true;
                RunStatusMessage = message;
                SetFailure(message, data);
                SyncControls();
                return true;
            }
            SetFailure(DetailText(data, includePayload: true), data);
        }
        else if (Text(data["failure_text"]).Length > 0)
            SetFailure(DetailText(data, includePayload: true), data);
        if (step == "trade" || task == TradeRef)
        {
            freightProgress.ApplyResult(data);
            RenderFreightTree();
            RenderFreightEvidence();
            runtimeFreightRevision++;
        }
        if (step == "battle" || task == BattleRef)
        {
            battleProgress ??= battle.CreateProgress();
            battleProgress.ObserveResult(data);
            battle.UpdateRun(data, terminal: true);
            return true;
        }
        return failure || Text(data["failure_text"]).Length > 0 || step == "trade" || task == TradeRef;
    }

    private StepRow CreateStep(string id, string title, string parent)
    {
        if (stepRows.TryGetValue(id, out var existing)) return existing;
        var tree = new TreeViewItem { Tag = id };
        if (id == "trade") tree.Expanded += FreightStepExpanded;
        SetTreeHeader(tree, title, "waiting");
        var row = new StepRow(tree, title, parent);
        stepRows.Add(id, row);
        runtimeState.AddStep(id, Titles.GetValueOrDefault(id, title), parent.Length == 0);
        if (stepRows.TryGetValue(parent, out var found))
        {
            if (id == "refresh_recovery") found.Tree.Items.Insert(0, tree);
            else found.Tree.Items.Add(tree);
            found.Tree.IsExpanded = true;
        }
        else RunTree.Items.Add(tree);
        return row;
    }

    private void UpdateTaskProgress()
    {
        var total = runtimeState.TotalSteps;
        var complete = runtimeState.CompletedSteps;
        TaskProgress.Maximum = Math.Max(total, 1);
        Visible(ProgressMetrics, total > 0);
        TaskProgressText.Text = $"已完成 {complete} / {total} 项（含跳过）";
        SetMeasuredProgress(TaskProgress, complete, workflowActive && !stopping);
    }

    private void MarkRail(string key, string state)
    {
        if (!rail.TryGetValue(key, out var item)) return;
        item.State = state;
        RefreshRailStatus(item);
    }

    private void RefreshRailStatus(RailItem item)
    {
        var ran = stepRows.ContainsKey(item.Id);
        var enabled = item.Check.IsChecked == true;
        var (label, brush, glyph) = (ran ? item.State : "") switch
        {
            "running" or "started" or "progress" => ("执行中", "AccentBrush", "\uE768"),
            "success" or "completed" => ("完成", "SuccessBrush", "\uE73E"),
            "failed" or "error" or "timeout" or "blocked" => (StateLabel(item.State), "ErrorBrush", "\uE783"),
            "cancelled" or "stopped" or "stopping" => (StateLabel(item.State), "WarningBrush", "\uE71A"),
            "skipped" => ("跳过", "CaptionBrush", "\uE893"),
            "partial" => ("部分完成", "WarningBrush", "\uE7BA"),
            "not_started" => ("未执行", "CaptionBrush", ""),
            _ when item.Id == "trade" && !workflowActive && enabled && freightError.Length > 0
                => ("参数需修正", "WarningBrush", "\uE7BA"),
            _ when ran && workflowActive => ("等待执行", "CaptionBrush", ""),
            _ => ("", enabled ? "AccentBrush" : "CaptionBrush", "")
        };
        if (ran && !workflowActive && runOutcome.Length > 0 && label.Length > 0 && label != "参数需修正")
            label = $"上次：{label}";
        if (item.Status.Text != label) item.Status.Text = label;
        Visible(item.Status, label.Length > 0);
        item.Status.ToolTip = item.Id == "trade" && label == "参数需修正" ? freightError : label;
        var itemStatus = enabled ? $"本轮第 {item.Position} 项" : "本轮未参与";
        AutomationProperties.SetItemStatus(item.Item, label.Length > 0 ? $"{itemStatus}，{label}" : itemStatus);
        item.Status.SetResourceReference(TextBlock.ForegroundProperty, brush);
        var showGlyph = glyph.Length > 0 && (workflowActive || !enabled);
        item.Order.Text = showGlyph ? glyph : enabled ? item.Position : "·";
        item.Order.FontFamily = showGlyph ? IconFont : NumberFont;
        item.Order.SetResourceReference(TextBlock.ForegroundProperty, brush);
        item.Marker.SetResourceReference(Border.BorderBrushProperty, enabled || ran ? brush : "BorderBrush");
        item.Marker.SetResourceReference(Border.BackgroundProperty, enabled || ran ? "SelectionBrush" : "PanelBrush");
        var active = workflowActive && ran && item.State is ("running" or "started" or "progress" or "stopping");
        item.Card.SetResourceReference(Border.BorderBrushProperty, active ? brush : "BorderBrush");
        item.Card.SetResourceReference(Border.BackgroundProperty, active ? "SelectionBrush" : "PanelBrush");
        item.Previous.SetResourceReference(Border.BackgroundProperty, active ? brush : "ShellDividerBrush");
        item.Next.SetResourceReference(Border.BackgroundProperty,
            ran && item.State is ("success" or "completed") ? "SuccessBrush" : "ShellDividerBrush");
    }

    private void UpdateRunSummary()
    {
        var step = activeStep == "refresh_recovery" ? "货运准备" : Titles.GetValueOrDefault(activeStep, "");
        var active = step.Length > 0 ? $" · {step}" : "";
        var (label, color) = (workflowActive, runOutcome) switch
        {
            (true, _) when stopping || cancelling => ($"正在停止{active}", "WarningBrush"),
            (true, _) when runtimeState.Failure.Length > 0 => ($"运行异常{active}", "ErrorBrush"),
            (true, _) => ($"运行中{active}", "AccentBrush"),
            (_, "failed") => ("流程失败", "ErrorBrush"),
            (_, "cancelled" or "stopped") => ("流程已停止", "WarningBrush"),
            (_, "success" or "completed") when runtimeState.StateOf("prison_management") == "partial"
                => ("流程已结束 · 整顿中心部分完成", "WarningBrush"),
            (_, "success" or "completed") => ("流程已完成", "SuccessBrush"),
            _ when submitting => ("正在准备流程…", "AccentBrush"),
            _ when hostBusy => ("其他任务执行中", "CaptionBrush"),
            _ when !loadedConfig => (loadingConfig ? "正在读取设置…" : "流程设置尚未加载", "CaptionBrush"),
            _ => ("待运行", "ForegroundBrush")
        };
        RunSummary.SetResourceReference(TextBlock.ForegroundProperty, color);
        RunSummary.ToolTip = hasRun ? RunStatusMessage : null;
        Announce(RunSummary, label);
    }

    private void UpdateRunNotice(string reason = "")
    {
        var message = workflowActive ? MarketWarning.Text : First(runAttention, reason);
        Visible(RunNotice, message.Length > 0);
        Announce(RunNotice, message);
    }

    private void MarkStopping()
    {
        RunStatusMessage = "停止中 · 等待执行端停止确认";
        OperationMessage = "等待执行端停止确认";
        MarkRail(activeStep, "stopping");
        if (activeStep == "trade")
        {
            freightProgress.StopActive("stopping", "等待执行端停止确认");
            RenderFreightTree();
            runtimeFreightRevision++;
        }
        SetInnerProgress(null);
    }

    private void SetInnerProgress((long Done, long Total)? units)
    {
        Visible(InnerProgress, units.HasValue);
        Visible(InnerProgressText, units.HasValue);
        if (units is not { } measured)
        {
            SetMeasuredProgress(InnerProgress, 0, animate: false);
            return;
        }
        InnerProgress.Maximum = measured.Total;
        InnerProgressText.Text = $"货运已完成 {measured.Done} / {measured.Total} 个执行单元";
        SetMeasuredProgress(InnerProgress, measured.Done, workflowActive && !stopping);
    }

    private static void SetMeasuredProgress(ProgressBar bar, double target, bool animate)
    {
        if (animate && bar.IsVisible) SurfaceMotion.Progress(bar, target);
        else
        {
            bar.BeginAnimation(ProgressBar.ValueProperty, null);
            bar.Value = target;
        }
    }

    private void UpdateElapsed()
    {
        if (operationStart == null || !workflowActive)
        {
            ElapsedText.Text = "";
            return;
        }
        var elapsed = DateTimeOffset.UtcNow - operationStart.Value;
        if (elapsed < TimeSpan.Zero) elapsed = TimeSpan.Zero;
        ElapsedText.Text = elapsed.TotalHours >= 1
            ? $"当前操作耗时 {(int)elapsed.TotalHours:00}:{elapsed.Minutes:00}:{elapsed.Seconds:00}"
            : $"当前操作耗时 {elapsed.Minutes:00}:{elapsed.Seconds:00}";
    }

    private void RenderFreightEvidence()
    {
        var warning = freightProgress.MarketWarning();
        Visible(MarketWarning, warning.Length > 0);
        Announce(MarketWarning, warning);
        if (workflowActive) UpdateRunNotice();
        var resources = freightProgress.Resources;
        var pieces = new List<string>();
        if (resources["confirmed_books_used"] != null) pieces.Add($"已确认用书 {Int(resources["confirmed_books_used"])} 本");
        if (resources["confirmed_negotiation_fatigue"] != null)
            pieces.Add($"协商已耗疲劳 {Int(resources["confirmed_negotiation_fatigue"])}（不含行车）");
        ResourcesText.Text = string.Join(" · ", pieces);
        if (freightProgress.PlanChanged && RuntimeTabs.SelectedItem == PlanTab) RenderRuntimePlan();
    }

    internal static string StateLabel(string state) => state switch
    {
        "" => "等待", "waiting" or "queued" or "idle" => "等待",
        "running" or "started" or "progress" => "执行中", "success" or "completed" => "完成",
        "skipped" => "跳过", "partial" => "部分完成", "not_started" => "未执行", "updated" => "已调整",
        "stopping" => "停止中", "stopped" or "cancelled" => "已停止", "failed" or "error" => "失败",
        "timeout" => "超时", "blocked" or "waiting_confirmation" or "awaiting_confirmation" => "等待确认",
        _ => state
    };

    private static string StatusBrush(string state) => state switch
    {
        "partial" => "WarningBrush",
        "success" or "completed" => "SuccessBrush",
        "running" or "started" or "progress" => "AccentBrush",
        "stopping" or "stopped" or "cancelled" or "waiting_confirmation" or "awaiting_confirmation" => "WarningBrush",
        "failed" or "error" or "timeout" or "blocked" => "ErrorBrush",
        _ => "CaptionBrush"
    };

    private void AppendLog(string text)
    {
        if (string.IsNullOrWhiteSpace(text)) return;
        var line = $"{DateTime.Now:HH:mm:ss}  {text.Trim()}{Environment.NewLine}";
        logCount++;
        logLines.Enqueue(line);
        if (logLines.Count > 1500)
        {
            var removed = logLines.Dequeue();
            var selectionStart = LogOutput.SelectionStart;
            var selectionEnd = selectionStart + LogOutput.SelectionLength;
            LogOutput.Select(0, removed.Length);
            LogOutput.SelectedText = "";
            var start = Math.Max(0, selectionStart - removed.Length);
            LogOutput.Select(start, Math.Max(0, selectionEnd - removed.Length) - start);
        }
        LogOutput.AppendText(line);
        if (RuntimeTabs.SelectedItem == LogTab && FollowLog.IsChecked == true) LogOutput.ScrollToEnd();
        UpdateLogLabels();
    }

    private void UpdateLogLabels()
    {
        CopyLogButton.IsEnabled = logCount > 0;
        Visible(LogEmpty, logCount == 0);
        LogTab.Header = logCount > 0 ? $"日志 · {logCount:N0}" : "运行日志";
    }

    private void SetFailure(string message, JsonObject? payload = null)
    {
        runtimeState.Failure = message;
        failurePayload = message.Length == 0 ? null : payload ?? failurePayload;
        Visible(FailureDetails, runtimeState.Failure.Length > 0);
        UpdateRunSummary();
    }

    private void OpenFailure(object sender, RoutedEventArgs e) =>
        ShowDetails(this, "失败详情", runtimeState.Failure, session, failurePayload);

    internal static void ShowDetails(DependencyObject parent, string title, string details,
        DesktopSession? diagnosticsSession = null, JsonObject? failure = null)
    {
        if (details.Length == 0) return;
        var dialog = EditorWindow(parent, title, 720, 540);
        var root = new DockPanel { Margin = new Thickness(16) };
        var actions = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 10, 0, 0) };
        actions.Children.Add(Button("复制详情", () =>
        {
            try { Clipboard.SetText(details); }
            catch (Exception ex) { Error(dialog, "详情未复制", ex); }
        }));
        if (diagnosticsSession is not null)
            HistoryDiagnostics.AddFileActions(dialog, actions, diagnosticsSession, failure);
        var close = Button("关闭", dialog.Close);
        close.IsCancel = true;
        close.SetResourceReference(StyleProperty, "PrimaryButtonStyle");
        actions.Children.Add(close);
        DockPanel.SetDock(actions, Dock.Bottom);
        root.Children.Add(actions);
        var content = new TextBox
        {
            Text = details, IsReadOnly = true, TextWrapping = TextWrapping.Wrap, AcceptsReturn = true,
            VerticalContentAlignment = VerticalAlignment.Top, VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };
        AutomationProperties.SetName(content, title);
        root.Children.Add(content);
        dialog.Content = root;
        dialog.ShowDialog();
    }

    internal static string DetailText(JsonObject data, bool includePayload = false)
    {
        var detail = First(Text(data["failure_text"]), Text(data["failure_detail"]), Text(Object(data["failure"])["text"]),
            Text(data["message"]), data["detail"] is JsonValue ? Text(data["detail"]) : "", Text(data["error"]));
        if (!includePayload) return detail;
        var displayed = First(Text(data["result_text"]), detail);
        if (data.Count == 0) return displayed;
        var payload = ResultObject(data);
        var json = Pretty(payload.Count > 0 && !ReferenceEquals(data, payload) ? payload : data);
        if (displayed.Contains(json, StringComparison.Ordinal)) return displayed;
        return displayed.Length == 0 ? json : $"{displayed}\n\n{json}";
    }

    internal static JsonObject ResultObject(JsonObject data)
    {
        if (data["battle_cleanup"] is JsonObject { Count: > 0 } cleanup) return cleanup;
        if (data["business"] is JsonObject business) return business;
        var current = data;
        var cid = Text(data["cid"]);
        for (int i = 0; i < 7; i++)
        {
            if (current["user_data"] is JsonObject user) return user;
            if (Object(current["framework_data"])["battle_plan_progress"] is JsonObject partial &&
                Text(partial["schema"]) == "resonance_pc.battle_plan_progress.v1" && cid.Length > 0 &&
                Text(partial["cid"]) == cid && partial["result"] is JsonObject snapshot) return snapshot;
            var next = current["final_result"] as JsonObject ?? Object(current["run"])["detail"] as JsonObject ??
                current["detail"] as JsonObject ?? current["payload"] as JsonObject;
            if (next == null) return current;
            current = next;
        }
        return current;
    }
}
