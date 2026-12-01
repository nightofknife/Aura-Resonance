using System.Text.Json.Nodes;
using static Aura.Wpf.ShellJson;

namespace Aura.Wpf;

// One instance belongs to one execution. Only the host can confirm which day's plan actually ran.
internal sealed class BattleProgress
{
    private sealed record Execution(IReadOnlyList<ProgressTreeNode> Steps, IReadOnlyList<ProgressTreeNode> Closed);
    private readonly record struct Decision(string Mode, string Exit)
    {
        internal string Label => Mode.Length == 0 ? Exit : Exit.Length == 0 ? Mode : $"{Mode} → {Exit}";
        internal static readonly Decision Pending = new("", "");
    }
    private readonly record struct JobView(string Status, string Reason, int Requested, int Started, int Won, int Lost,
        int Swept, int Revision, int CurrentRound, string Action, string Terminal);
    private sealed class Job(string route, int requested)
    {
        internal string Route { get; } = route;
        internal int Requested { get; set; } = requested;
        internal string Status = "not_started", Reason = "";
        internal int Won, Lost, Swept, Started;
        internal readonly SortedDictionary<int, string> Outcomes = [];
        internal readonly Dictionary<int, Decision> Decisions = [];
        internal readonly SortedDictionary<int, Execution> Executions = [];
        internal int Revision;
        internal JobView View;
        internal ProgressTreeNode? Node;
        internal string ActiveId = "";
    }

    private readonly Func<string, string> routeLabel, structuralLabel;
    private readonly SortedDictionary<int, Job> jobs = [];
    private string[] types = [];
    private IReadOnlyList<ProgressTreeNode> structuralSteps = [];
    private JsonObject? structuralResult, cleanup;
    private bool prepared, receivedFinal;
    private string cid = "", stage = "", lastAction = "", terminal = "";
    private int jobIndex = -1, runIndex = -1, sequence = -1, revision = -1;
    internal ProgressTreeSnapshot? Snapshot { get; private set; }
    internal string CurrentDetail()
    {
        if (terminal.Length > 0) return "";
        if (stage == "prepared") return "已读取当天作战计划";
        if (stage == "returning_to_main") return "返回主界面";
        if (stage.StartsWith("structural_", StringComparison.Ordinal))
            return Join("构析探索", DeepestActive(structuralSteps)?.Label ?? ActionLabel(lastAction));
        if (!jobs.TryGetValue(jobIndex, out var job) || runIndex < 0) return "";
        var detail = stage == "battle_returned" ? Reason(job.Outcomes.GetValueOrDefault(runIndex, "")) :
            DeepestActive(job.Executions.GetValueOrDefault(runIndex)?.Steps ?? [])?.Label ?? ActionLabel(lastAction);
        return Join($"{routeLabel(job.Route)} · 第 {runIndex + 1}/{job.Requested} 次", detail);
    }

    internal BattleProgress(Func<string, string> routeLabel, Func<string, string> structuralLabel, JsonObject? plan = null)
    {
        this.routeLabel = routeLabel;
        this.structuralLabel = structuralLabel;
        if (plan is null) return;
        foreach (var row in Rows(plan["jobs"]))
            jobs[jobs.Count] = new(Text(row, "route_id"), Integer(row, "run_count", 1));
        types = ReadTypes(plan["structural_types"]);
        Rebuild();
    }

    internal bool Observe(JsonObject envelope, bool restore = false)
    {
        if (envelope["battle_progress"] is not JsonObject progress ||
            Text(progress, "schema") != "resonance_pc.battle_plan_progress.v1") return false;
        var incomingCid = Text(progress, "cid");
        var nextSequence = Integer(progress, "sequence", -1);
        var nextRevision = Integer(progress, "revision", 0);
        if (receivedFinal || incomingCid.Length == 0 || incomingCid != Text(envelope, "cid") ||
            (cid.Length > 0 && cid != incomingCid) || nextSequence < 0 || nextSequence < sequence ||
            nextSequence == sequence && (nextRevision < revision || nextRevision == revision && !restore)) return false;
        cid = incomingCid;
        sequence = nextSequence;
        revision = nextRevision;
        stage = Text(progress, "stage");
        if (IsTerminal(stage)) terminal = stage;
        var current = progress["current"] as JsonObject;
        var action = First(Text(current, "stage"), stage);
        if (action is "ordinary_enter" or "ordinary_challenge" or "ordinary_sweep" or "structural_enter" or
            "structural_running" or "returning_to_main") lastAction = action;
        if (current is not null)
        {
            jobIndex = Integer(current, "job_index", -1);
            runIndex = Integer(current, "run_index", -1);
        }
        var result = progress["result"] as JsonObject;
        ReadEvidence(result ?? progress);
        if (progress["structural_types"] is JsonArray) types = ReadTypes(progress["structural_types"]);
        ReadReceipts(progress["latest_result"]);
        foreach (var execution in Rows(progress["executions"]))
        {
            if (Text(execution, "phase") == "structural")
                structuralSteps = ReadSteps("structural", execution["steps"]);
            else if (jobs.TryGetValue(Integer(execution, "job_index", -1), out var job))
            {
                int j = Integer(execution, "job_index", -1), r = Integer(execution, "run_index", -1);
                if (r >= 0 && r < job.Requested && execution["steps"] is JsonArray { Count: > 0 } raw)
                {
                    var selected = job.Decisions.GetValueOrDefault(r, Decision.Pending);
                    var observed = execution["branch_receipt"] is JsonObject receipt ? ReceiptDecision(receipt) : Decision.Pending;
                    // A complete dispatcher receipt remains authoritative when restoring an older task snapshot.
                    selected = new(First(selected.Mode, observed.Mode, Text(execution, "branch") == "combat" ? "实战" : ""),
                        First(selected.Exit, observed.Exit));
                    if (selected != Decision.Pending) job.Decisions[r] = selected;
                    var steps = ReadSteps(RunId(j, r), raw, selected);
                    job.Executions[r] = new(steps, CloseSteps(steps));
                    job.Revision++;
                }
            }
        }
        Rebuild();
        return true;
    }

    internal void ObserveResult(JsonObject envelope)
    {
        Observe(envelope, restore: true);
        if (receivedFinal || cid.Length > 0 && cid != Text(envelope, "cid")) return;
        var result = WorkflowView.ResultObject(envelope);
        if (Text(result, "schema") != "resonance_pc.battle_plan_result.v1") return;
        receivedFinal = true;
        ReadEvidence(result);
        var status = Text(envelope["business"] as JsonObject, "status");
        // Interrupted attempts may only return an in-flight cleanup snapshot.
        // Their internal result starts as "completed" even before the first round.
        if (IsTerminal(stage)) terminal = stage;
        else if (Flag(envelope, "gui_timeout_cancelled") || Text(envelope, "failure_text").Length > 0)
            terminal = "failed";
        else if (Flag(envelope, "gui_soft_stop_requested") || Text(envelope, "status") == "cancelled")
            terminal = "cancelled";
        else if (IsTerminal(status)) terminal = status;
        Rebuild();
    }

    internal void Finish(string state)
    {
        if (terminal.Length > 0) return;
        var finish = state switch
        {
            "success" or "completed" => "completed",
            "stopped" or "cancelled" => "cancelled",
            "failed" or "skipped" => state,
            _ => ""
        };
        if (finish.Length == 0) return;
        terminal = finish;
        Rebuild();
    }

    private void ReadEvidence(JsonObject data)
    {
        if (data["job_results"] is JsonArray jobResults)
        {
            prepared = true;
            var present = new HashSet<int>();
            foreach (var row in jobResults.OfType<JsonObject>())
            {
                int i = Integer(row, "job_index", -1), count = Integer(row, "requested", 0);
                if (i < 0 || count <= 0) continue;
                present.Add(i);
                string route = Text(row, "route_id");
                if (!jobs.TryGetValue(i, out var job) || job.Route != route) jobs[i] = job = new(route, count);
                job.Requested = count;
                job.Status = Text(row, "status");
                job.Reason = Text(row, "stop_reason");
                job.Won = Integer(row, "won", 0);
                job.Lost = Integer(row, "lost", 0);
                job.Started = Integer(row, "started", 0);
                job.Swept = Integer(row, "swept", 0);
            }
            foreach (var index in jobs.Keys.Where(index => !present.Contains(index)).ToArray()) jobs.Remove(index);
        }
        if (data["structural"] is JsonObject result)
        {
            structuralResult = result;
            if (types.Length == 0) types = ReadTypes(result["configured_types"]);
        }
        if (data["cleanup"] is JsonObject cleanupEvidence) cleanup = cleanupEvidence;
        ReadReceipts(data["results"]);
    }

    private void ReadReceipts(JsonNode? receipts)
    {
        foreach (var row in Rows(receipts))
        {
            var r = Integer(row, "run_index", -1);
            if (Text(row, "phase") != "ordinary" || !jobs.TryGetValue(Integer(row, "job_index", -1), out var job)
                || r < 0 || r >= job.Requested) continue;
            if (Text(row, "outcome") is { Length: > 0 } outcome && job.Outcomes.GetValueOrDefault(r) != outcome)
            {
                job.Outcomes[r] = outcome;
                job.Revision++;
            }
            var old = job.Decisions.GetValueOrDefault(r, Decision.Pending);
            var observed = ReceiptDecision(row);
            var selected = new Decision(First(observed.Mode, old.Mode), First(observed.Exit, old.Exit));
            if (selected == old) continue;
            job.Decisions[r] = selected;
            job.Revision++;
            if (job.Executions.TryGetValue(r, out var execution))
            {
                var updated = RefreshBranches(execution.Steps, selected);
                job.Executions[r] = new(updated, CloseSteps(updated));
            }
        }
    }

    private static Decision ReceiptDecision(JsonObject row)
    {
        // A challenge phase still probes for sweep support. Only an execution receipt
        // can establish the path and the later settlement decision independently.
        return Text(row, "branch") switch
        {
            "sweep" => new("扫荡", ""), "sweep_insufficient_stamina" => new("扫荡", "体力不足取消"),
            "next_step" => new("实战", "下一步"), "capture" => new("实战", "抓捕"),
            "capture_unavailable" => new("实战", "无法抓捕"), "defeat_next" => new("实战", "战败后下一步"),
            "defeat_observed" => new("实战", "战败停止"), "returned_before_outcome" => new("实战", "确认战果前返回"),
            "stamina_cancel" => new("实战", "体力不足取消"), "cancelled" => new("", "取消"),
            "stage_entry" => new("", Text(row, "outcome") == "stage_attempts_exhausted" ? "挑战次数用尽" : "关卡进入受阻"),
            _ when Text(row, "outcome") == "swept" && row["battle_started"] is JsonValue swept &&
                swept.TryGetValue<bool>(out var started) && !started => new("扫荡", ""),
            _ when Text(row, "outcome") is "victory" or "defeat" && Flag(row, "battle_started") => new("实战", ""),
            _ => Decision.Pending
        };
    }

    private static string? SelectedBranch(string point, string state, Decision selection) =>
        state == "skipped" ? null : point switch
        {
            "mode" => selection.Mode,
            "settlement" => selection.Mode == "实战" ? selection.Exit : "",
            _ => null
        };

    private static ProgressTreeNode[] RefreshBranches(IReadOnlyList<ProgressTreeNode> steps, Decision selection) =>
        steps.Select(step => step with { Branch = SelectedBranch(step.BranchPoint, step.State, selection),
            Children = RefreshBranches(step.Children, selection) }).ToArray();

    private static ProgressTreeNode[] ReadSteps(string parent, JsonNode? steps, Decision? decision = null) => Rows(steps).Select(step =>
    {
        var key = Text(step, "id");
        var id = parent + "/step/" + Uri.EscapeDataString(key);
        var state = Text(step, "state") switch
        {
            "success" or "completed" => "completed", "cancelled" => "stopped",
            "failed" => "failed", "skipped" => "skipped", "running" => "running", _ => "waiting"
        };
        var point = Text(step, "branch_point");
        return new ProgressTreeNode(id, First(Text(step, "label"), key), state, Text(step, "detail"),
            ReadSteps(id, step["children"], decision), SelectedBranch(point, state, decision ?? Decision.Pending)) { BranchPoint = point };
    }).ToArray();

    private void Rebuild()
    {
        var nodes = new List<ProgressTreeNode>();
        string active = "";
        foreach (var (i, job) in jobs)
        {
            var currentJob = jobIndex == i && lastAction.StartsWith("ordinary_", StringComparison.Ordinal);
            var view = new JobView(job.Status, job.Reason, job.Requested, job.Started, job.Won, job.Lost,
                job.Swept, job.Revision, currentJob ? runIndex : -1, currentJob ? lastAction : "", terminal);
            if (job.Node is not null && job.View == view)
            {
                nodes.Add(job.Node);
                if (job.ActiveId.Length > 0) active = job.ActiveId;
                continue;
            }
            var state = job.Status switch
            {
                "completed" => "completed", "incomplete" => "partial", "failed" => "failed",
                "cancelled" or "stopped" => "stopped",
                _ when currentJob || job.Status == "running" => ActiveState(),
                _ => PendingState()
            };
            string detail = $"计划 {job.Requested} 次";
            if (job.Started + job.Swept > 0) detail += $" · 胜 {job.Won} / 败 {job.Lost} · 扫荡 {job.Swept}";
            if (Reason(job.Reason) is { Length: > 0 } reason) detail += " · " + reason;
            job.ActiveId = "";
            var children = MakeRounds(i, job, currentJob, ref job.ActiveId);
            if (job.ActiveId.Length > 0) active = job.ActiveId;
            job.View = view;
            job.Node = new($"job/{i}", routeLabel(job.Route), state, detail, children);
            nodes.Add(job.Node);
        }
        bool structuralActive = lastAction is "structural_enter" or "structural_running";
        if (types.Length > 0 || structuralResult is not null || structuralActive || structuralSteps.Count > 0)
        {
            var (resultState, resultText) = Outcome(Text(structuralResult, "outcome"));
            var detail = string.Join(" → ", types.Select(structuralLabel));
            if (resultText.Length > 0) detail = Join(detail, resultText);
            if (structuralResult?["observed"] is JsonObject observed)
                detail = Join(detail, $"已观测胜 {Integer(observed, "won", 0)} / 败 {Integer(observed, "lost", 0)}");
            var state = resultState.Length > 0 ? resultState : structuralActive ? ActiveState() : PendingState();
            if (state == "running")
            {
                active = DeepestActive(structuralSteps)?.Id ?? "structural";
                detail = Join(detail, ActionLabel(lastAction));
            }
            nodes.Add(new("structural", "构析探索", state, detail,
                terminal.Length == 0 && resultState.Length == 0 ? structuralSteps : CloseSteps(structuralSteps)));
        }
        if (stage == "returning_to_main" || terminal.Length > 0 && (Flag(cleanup, "required") || lastAction == "returning_to_main"))
        {
            bool returned = Flag(cleanup, "returned_to_main");
            var error = cleanup?["error"] as JsonObject;
            string state = terminal.Length == 0 ? "running" : returned ? "completed" :
                error is not null && Text(error, "type") != "NativeStopUnconfirmed" ? "failed" :
                terminal == "cancelled" ? "stopped" : "unconfirmed";
            if (state == "running") active = "return";
            var detail = state is "failed" or "unconfirmed" ? First(Text(error, "message"), "未确认返回主界面") : "";
            nodes.Add(new("return", "返回主界面", state, detail, []));
        }
        if (nodes.Count == 0)
            nodes.Add(new("plan", prepared && terminal == "skipped" ? "今日未安排作战" : "读取当天作战计划",
                terminal == "skipped" ? "skipped" : ActiveState(), "", []));
        Snapshot = new(nodes, terminal.Length == 0 ? active : "");
    }

    private List<ProgressTreeNode> MakeRounds(int i, Job job, bool currentJob, ref string active)
    {
        var nodes = new List<ProgressTreeNode>();
        int lastGroupStart = 0;
        var spans = new List<(int Start, int End)>();
        var boundaries = new SortedSet<int> { 0, job.Requested, Math.Clamp(job.Started + job.Swept, 0, job.Requested) };
        if (job.Requested <= 12)
            for (int r = 1; r < job.Requested; r++) boundaries.Add(r);
        foreach (var index in job.Outcomes.Keys.Concat(job.Executions.Keys).Concat(job.Decisions.Keys).Append(currentJob ? runIndex : -1))
            if (index >= 0 && index < job.Requested) { boundaries.Add(index); boundaries.Add(index + 1); }
        var stops = boundaries.ToArray();
        for (int n = 0; n + 1 < stops.Length; n++)
        {
            int r = stops[n], end = stops[n + 1];
            string id = RunId(i, r);
            var branch = job.Decisions.GetValueOrDefault(r, Decision.Pending).Label;
            var (state, detail) = Outcome(job.Outcomes.GetValueOrDefault(r, ""));
            var execution = job.Executions.GetValueOrDefault(r);
            var steps = execution?.Steps ?? [];
            if (state.Length == 0)
            {
                if (r < job.Started + job.Swept) (state, detail) = ("completed", "已执行");
                else if (currentJob && r == runIndex)
                {
                    state = ActiveState();
                    detail = ActionLabel(lastAction);
                }
                else state = job.Status == "incomplete" ? "not_started" : PendingState();
            }
            if (state == "running") active = DeepestActive(steps)?.Id ?? id;
            var visibleSteps = terminal.Length == 0 && state == "running" ? steps : execution?.Closed ?? [];
            // Keep short schedules individually readable and long unobserved stretches compact.
            if (job.Requested > 12 && nodes.Count > 0 && steps.Count == 0 && nodes[^1] is var previous &&
                previous.Children.Count == 0 && previous.State == state && previous.Detail == detail && previous.Branch == branch &&
                state != "running")
            {
                nodes[^1] = previous with { Label = $"第 {lastGroupStart + 1}–{end} 次" };
                spans[^1] = (lastGroupStart, end);
            }
            else
            {
                string label = end == r + 1 ? $"第 {r + 1} 次" : $"第 {r + 1}–{end} 次";
                nodes.Add(new(id, label, state, detail, visibleSteps, branch));
                spans.Add((r, end));
                lastGroupStart = r;
            }
        }
        if (nodes.Count <= 48) return nodes;
        var pages = new List<ProgressTreeNode>();
        for (int first = 0; first < nodes.Count; first += 32)
        {
            var length = Math.Min(32, nodes.Count - first);
            var children = nodes.GetRange(first, length);
            var start = spans[first].Start;
            var end = spans[first + length - 1].End;
            var state = children.Any(child => child.State == "running") ? "running" :
                children.Select(child => child.State).Distinct().Take(2).Count() == 1 ? children[0].State : "partial";
            pages.Add(new($"job/{i}/rounds/{start}", $"第 {start + 1}–{end} 次", state, "", children));
        }
        return pages;
    }

    private static IReadOnlyList<ProgressTreeNode> CloseSteps(IReadOnlyList<ProgressTreeNode> steps)
    {
        // A round can end without a particular nested node ever delivering its finish receipt.
        ProgressTreeNode[]? closed = null;
        for (int i = 0; i < steps.Count; i++)
        {
            var step = steps[i];
            var children = CloseSteps(step.Children);
            if (step.State != "running" && ReferenceEquals(children, step.Children)) continue;
            closed ??= steps.ToArray();
            closed[i] = step with { State = step.State == "running" ? "unconfirmed" : step.State, Children = children };
        }
        return closed ?? steps;
    }

    private static ProgressTreeNode? DeepestActive(IReadOnlyList<ProgressTreeNode> nodes)
    {
        foreach (var node in nodes.Reverse())
            if ((DeepestActive(node.Children) ?? (node.State == "running" ? node : null)) is { } active) return active;
        return null;
    }

    private string PendingState() => terminal.Length == 0 ? "waiting" : "not_started";
    private string ActiveState() => terminal switch { "" => "running", "failed" => "failed", "skipped" => "skipped", _ => "stopped" };
    private static string RunId(int i, int r) => $"job/{i}/run/{r}";
    private static bool IsTerminal(string state) => state is "completed" or "partial" or "stopped" or "cancelled" or "failed" or "skipped";
    private static IEnumerable<JsonObject> Rows(JsonNode? node) => (node as JsonArray)?.OfType<JsonObject>() ?? [];
    private static string[] ReadTypes(JsonNode? node) => (node as JsonArray)?.Select(Text).ToArray() ?? [];
    private static string Join(string left, string right) =>
        left.Length == 0 ? right : right.Length == 0 ? left : $"{left} · {right}";
    private static string ActionLabel(string action) => action switch
    {
        "ordinary_enter" => "进入关卡", "ordinary_sweep" => "尝试扫荡", "ordinary_challenge" => "执行关卡挑战",
        "structural_enter" => "进入构析探索", "structural_running" => "执行原生自动探索", _ => ""
    };
    private static string Reason(string reason) => Outcome(reason).Item2;
    private static (string, string) Outcome(string outcome) => outcome switch
    {
        "swept" => ("completed", "扫荡完成"), "victory" => ("completed", "战斗胜利"), "completed" => ("completed", "探索完成"),
        "defeat" => ("failed", "战斗失败"), "insufficient_stamina" => ("stopped", "体力不足"),
        "stage_attempts_exhausted" => ("not_started", "挑战次数已用完"), "cancelled" => ("stopped", "已取消"),
        _ => ("", "")
    };
}
