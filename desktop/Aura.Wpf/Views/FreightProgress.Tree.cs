using System.Text.Json;
using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed partial class FreightProgress
{
    private const string PreparationId = "freight/preparation", PendingRouteId = "freight/route",
        RepositionId = "freight/reposition", FinishId = "freight/finish";
    private const string TargetId = PreparationId + "/target", CityReadId = PreparationId + "/city";
    private static readonly string[] RunPreparation = ["startup_profile", "passenger_startup", "carriages", "target", "city", "market", "planning"];
    private static readonly string[] PreviewPreparation = ["market", "planning"];
    private sealed record TreeFact(string Id, string Parent, string Label, string State, string Detail, string? Branch, long FirstSequence)
    {
        internal FreightFocusSummary? Focus { get; init; }
        internal (long? Current, long? Confirmed)? Cups { get; init; }
    }
    private readonly Dictionary<string, TreeFact> treeFacts = new();
    private string treeFocus = PreparationId;
    private string terminalTreeDetail = "";
    private ProgressTreeSnapshot? cachedTree;
    private string cachedRuntimeState = "";

    internal ProgressTreeSnapshot TreeSnapshot(string runtimeState)
    {
        if (cachedTree != null && runtimeState == cachedRuntimeState) return cachedTree;
        var factsByParent = treeFacts.Values.ToLookup(f => f.Parent);
        string runtime = First(FrozenState, taskSucceeded ? "completed" : "", runtimeState, State);
        bool done = taskSucceeded && FrozenState.Length == 0;
        bool frozen = Failure(runtime) || Stop(runtime) || runtime == "disconnected";
        string focus = done ? FinishId : treeFocus;
        var nodes = new List<ProgressTreeNode>();

        string Normalize(string id, string state)
        {
            bool onPath = Below(focus, id);
            if (frozen && onPath && state is not ("completed" or "skipped")) state = runtime;
            // The runner starts both target and city before either read has returned.
            bool parallelRead = id is TargetId or CityReadId && focus is TargetId or CityReadId;
            if (state == "running" && !onPath && (done || frozen || treeFacts.ContainsKey(id) && !parallelRead)) return "unconfirmed";
            if (state == "waiting" && (done || frozen)) return "not_started";
            return state;
        }

        ProgressTreeNode Node(string id, string label, string state, string note, IReadOnlyList<ProgressTreeNode> children, string? branch = null) =>
            new(id, label, Normalize(id, state), ReadableTreeDetail(note), children, branch)
            { BranchPoint = branch == null ? "" : id };
        ProgressTreeNode FromFact(TreeFact fact) => Node(fact.Id, fact.Label, fact.State, fact.Detail,
            factsByParent[fact.Id].Select(FromFact).ToArray(), fact.Branch);

        var passengerItinerary = PlannedPassengerPhases();
        IReadOnlyList<ProgressTreeNode> StationSteps(string id, Phase phase, string phaseState, TreeFact? observation)
        {
            var receipts = factsByParent[id].Select(FromFact).ToList();
            // The backend includes a conditional passenger check at each eligible stop. Only a trip
            // in the itinerary, an onboard destination or a live action makes its steps foreseeable.
            if (phase.Key is not ("passenger_recruit" or "passenger_settlement") || phaseState == "skipped" ||
                !(phase.PassengerScheduled || passengerItinerary.Contains(id) || observation != null)) return receipts;
            bool receiptOnly = receipts.Any(n => n.Id == id + "/receipt");
            var steps = new List<ProgressTreeNode>();
            void AddStep(string key, string label, string note)
            {
                string stepId = id + "/" + key;
                int index = receipts.FindIndex(n => n.Id == stepId);
                if (index >= 0) { steps.Add(receipts[index]); receipts.RemoveAt(index); return; }
                bool missing = phaseState is "completed" or "unconfirmed" || key == "submit" && receiptOnly;
                steps.Add(Node(stepId, label, missing ? "unconfirmed" : phaseState == "preview" ? "preview" : "waiting",
                    missing ? "未收到本步回执" : note, []));
            }
            if (phase.Key == "passenger_recruit")
            {
                AddStep("submit", "提交揽客", "本站安排揽客，等待提交");
                AddStep("receipt", "核实传单扣除", "提交后核对传单余额");
            }
            else AddStep("receipt", "确认客运结算", "到达乘客目的地后核对结算结果");
            steps.AddRange(receipts);
            return steps;
        }

        bool previewOnly = Text(Summary["request_kind"]) == "preview" || Yes(Summary["preview"]);
        var preparation = new List<ProgressTreeNode>();
        var preparationFacts = factsByParent[PreparationId].ToDictionary(f => f.Id);
        var selected = Keys(inputs["startup_refresh"]).ToHashSet(StringComparer.Ordinal);
        bool attached = Text(Summary["trade_mode"] ?? inputs["trade_mode"]) != "fixed" &&
            Flag(inputs["auto_passenger"] ?? Summary["auto_passenger"]);
        bool passengerCheck = selected.Contains("passenger") || attached;
        // The desktop refreshes profile data in its preceding workflow step. The
        // public task always passes the preflight carriage inventory into the flow.
        bool Expected(string key) => preparationFacts.ContainsKey(PreparationId + "/" + key) || (key switch
        {
            "startup_profile" => !desktopPreflight && inputs["startup_refresh"] != null &&
                inputs["recovery_snapshot"] == null && FreightEditor.HasStartupProfileRefresh(inputs),
            "passenger_startup" => passengerCheck,
            "carriages" => desktopPreflight || selected.Contains("carriages") ||
                inputs["preflight_carriage_snapshot"] is JsonObject || (!passengerCheck && inputs["carriage_pool"] is JsonObject { Count: > 0 }),
            _ => true
        });
        var expected = previewOnly ? PreviewPreparation : RunPreparation.Where(Expected).ToArray();
        int latest = System.Array.FindLastIndex(expected, key => preparationFacts.ContainsKey(PreparationId + "/" + key));
        for (int i = 0; i < expected.Length; i++)
        {
            string key = expected[i], id = PreparationId + "/" + key;
            if (preparationFacts.Remove(id, out var fact)) { preparation.Add(FromFact(fact)); continue; }
            bool past = i < latest || HasPlan || done;
            string detail = past ? "未收到本步回执" : key switch
            {
                "startup_profile" => "等待刷新已选个人数据",
                "passenger_startup" => "等待核对客运信息",
                "carriages" => "等待列车和车库盘点回执",
                "target" => "等待准备游戏窗口",
                "city" => "等待读取当前城市",
                "market" => "等待刷新商品行情",
                _ => "等待根据行情计算路线"
            };
            preparation.Add(Node(id, StageLabel(key), past ? "unconfirmed" : "waiting", detail, [],
                key == "passenger_startup" ? "" : null));
        }
        // Retain extra steps from historical or newer runners in their observed order.
        preparation.AddRange(preparationFacts.Values.OrderBy(f => f.FirstSequence).Select(FromFact));
        string reason = Text(Summary["planning_status"] ?? Summary["status"]);
        bool noRoute = reason is "no_plan" or "no_positive_profit_route" or "no_profitable_route" or
            "arrival_requirements_unmet" or "rubbish_recycling_unreachable";
        bool missingPlan = Cities.Count == 0 && !noRoute && treeFacts.GetValueOrDefault(PreparationId + "/planning")?.State != "completed";
        string preparationState = done && missingPlan && Preparation.State == "completed" ? "unconfirmed" : Preparation.State;
        nodes.Add(Node(PreparationId, "准备与路线规划", preparationState,
            preparationState == "unconfirmed" ? "未收到路线规划结果" : Preparation.Detail, preparation));
        if (Cities.Count == 0)
        {
            nodes.Add(Node(PendingRouteId, noRoute ? "没有可执行路线" : done ? "货运路线" : "等待路线确定",
                noRoute ? "skipped" : done ? "unconfirmed" : "waiting",
                noRoute ? RuntimeText(reason) : done ? "未收到具体路线" : "等待规划确定站点和区间", []));
        }
        var transfer = Objects(Reposition["route"]).ToArray();
        if (transfer.Length > 0 || Yes(Reposition["required"]) || factsByParent[RepositionId].Any())
        {
            var parts = new List<ProgressTreeNode>();
            for (int i = 0; i < transfer.Length; i++)
            {
                var id = RepositionId + "/" + i;
                parts.Add(treeFacts.TryGetValue(id, out var observed) ? FromFact(observed) : Node(id,
                    $"{Text(transfer[i]["from_city"])} → {Text(transfer[i]["to_city"])}",
                    ConfirmedRepositionVisits.Contains(i + 1) ? "completed" : "waiting", "", []));
            }
            if (transfer.Length == 0) parts.AddRange(factsByParent[RepositionId].Select(FromFact));
            var state = transfer.Length > 0 && ConfirmedRepositionVisits.Contains(transfer.Length) ? "completed" :
                parts.Any(p => p.State != "waiting") ? "running" : "waiting";
            nodes.Add(Node(RepositionId, "前往线路起点", state, "", parts));
        }

        for (int i = 0; i < Cities.Count; i++)
        {
            var city = Cities[i];
            var id = VisitId(city);
            bool arrived = ConfirmedVisits.Contains(city.Index);
            bool previous = arrived && (RuntimeVisit != city.Index || RuntimeSegment?.FromVisit == city.Index);
            bool preview = !arrived && (Text(Summary["request_kind"]) == "preview" || i > 0 && LegScope(Summary, i - 1) == "后续预览");
            string stationState = previous || done && arrived ? "completed" : arrived ? "running" : preview ? "preview" : "waiting";
            var children = new List<ProgressTreeNode>();
            var added = new HashSet<string>();
            foreach (var phase in city.Phases.Where(p => p.Key != "travel"))
            {
                var phaseId = id + "/" + phase.Key;
                added.Add(phaseId);
                treeFacts.TryGetValue(phaseId, out var fact);
                var phaseState = fact?.State ?? phase.State;
                if (!arrived && fact == null && phaseState is not ("waiting" or "skipped")) phaseState = "waiting";
                if (phase.Key == "arrival" && arrived) phaseState = "completed";
                if (phaseState == "waiting" && preview) phaseState = "preview";
                var branch = fact?.Branch ?? (ConditionalPhase(phase.Key) ? phaseState == "skipped" ? "跳过" : "" : null);
                children.Add(Node(phaseId, phase.Label, phaseState, First(fact?.Detail ?? "", phase.Detail, phase.EventReason, phase.PlanDetail),
                    StationSteps(phaseId, phase, phaseState, fact), branch));
            }
            foreach (var extra in factsByParent[id].Where(fact => !added.Contains(fact.Id)))
            {
                var before = children.FindIndex(n => treeFacts.TryGetValue(n.Id, out var f) && f.FirstSequence > extra.FirstSequence);
                if (before < 0 && extra.Id.EndsWith("/carriage", StringComparison.Ordinal)) before = children.FindIndex(n => n.Id.EndsWith("/buy", StringComparison.Ordinal));
                children.Insert(before < 0 ? children.Count : before, FromFact(extra));
            }
            nodes.Add(Node(id, $"第 {i + 1} 站 · {city.Name}", stationState,
                city.Role switch { "initial" => "起点", "terminal" => "终点", _ => "中途站" }, GroupSkipped(children)));
            if (i + 1 == Cities.Count) continue;
            var next = Cities[i + 1];
            var legId = LegId(i, city.Name, next.Name);
            var scope = LegScope(Summary, i);
            var travel = city.Phases.FirstOrDefault(p => p.Key == "travel");
            string legState = ConfirmedVisits.Contains(next.Index) ? "completed" : travel?.State ?? "waiting";
            if (legState == "completed" && !ConfirmedVisits.Contains(next.Index)) legState = "unconfirmed";
            if (legState == "waiting" && scope == "后续预览") legState = "preview";
            nodes.Add(Node(legId, $"{city.Name} → {next.Name}", legState, scope,
                factsByParent[legId].Select(FromFact).ToArray(), treeFacts.GetValueOrDefault(legId)?.Branch ?? ""));
        }
        bool executed = done && PlanAdopted && !Yes(Summary["preview"]) && Text(Summary["request_kind"]) != "preview";
        nodes.Add(Node(FinishId, "货运收尾", executed ? "completed" : done ? "skipped" : focus == FinishId && frozen ? runtime : "waiting",
            executed ? "任务已结束" : done ? "本次没有执行货运路线" : terminalTreeDetail, []));
        cachedRuntimeState = runtimeState;
        var snapshot = new ProgressTreeSnapshot(nodes, focus);
        return cachedTree = snapshot with { FreightSummary = DescribeFocus(snapshot, runtime) };
    }

    // DesktopHost verifies the profile in a separate workflow request and passes its snapshot to trade.
    // Both forms of the receipt belong to the same preparation step in the status view.
    internal bool ObserveWorkflowProfile(string rawState, string detail)
    {
        if (sequence >= 0 || taskSucceeded) return false;
        var state = ViewState(rawState);
        cachedTree = null;
        WriteFact(PreparationId, "startup_profile", StageLabel("startup_profile"), state, detail);
        if (state == "waiting") return true;
        Stage = "startup_profile";
        treeFocus = PreparationId + "/startup_profile";
        State = Preparation.State = "running";
        Preparation.Detail = detail;
        if (Failure(state) || Stop(state)) StopActive(state, detail);
        return true;
    }

    private static string ReadableTreeDetail(string text) => string.Join(" · ", text.Split(" · ").Select(part => First(RuntimeText(part), part)));

    private HashSet<string> PlannedPassengerPhases()
    {
        var phases = new HashSet<string>();
        var passenger = Object(Summary["passenger"]);
        foreach (var trip in Objects(Object(passenger["plan"])["trips"] ?? passenger["planned_trips"]))
        {
            Add(trip["from_index"], trip["from_city"], "passenger_recruit");
            Add(trip["to_index"], trip["to_city"], "passenger_settlement");
        }
        var loaded = Object(passenger["loaded_destination"]);
        if (Text(loaded["state"]) == "onboard") Add(loaded["city_index"], loaded["city_name"], "passenger_settlement");
        return phases;

        void Add(JsonNode? index, JsonNode? name, string phase)
        {
            if (Integer(index) is { } visit && Cities.Find(c => c.Index == visit && MatchesCity(name, c.Name)) is { } city)
                phases.Add(VisitId(city) + "/" + phase);
        }
    }

    private static List<ProgressTreeNode> GroupSkipped(List<ProgressTreeNode> phases)
    {
        var nodes = new List<ProgressTreeNode>();
        for (int i = 0; i < phases.Count;)
        {
            int end = i;
            while (end < phases.Count && phases[end].State == "skipped" && phases[end].Children.Count == 0) end++;
            if (end - i > 1)
            {
                nodes.Add(new(phases[i].Id + "/skipped-group", $"跳过的环节（{end - i}）", "skipped", "", phases.GetRange(i, end - i)));
                i = end;
            }
            else nodes.Add(phases[i++]);
        }
        return nodes;
    }

    private static string VisitId(City city) => $"freight/visit/{city.Index}/{city.Name}";
    private static string LegId(int index, string from, string to) => $"freight/leg/{index}/{from}/{to}";
    private static bool Yes(JsonNode? value) => value?.GetValueKind() == JsonValueKind.True;
    private static bool Below(string id, string parent) => id == parent || id.StartsWith(parent + "/", StringComparison.Ordinal);

    private void AlignTreeRoute(List<City> previous, long through)
    {
        if (previous.Count == 0) return;
        // Only the executed prefix survives a committed segment replan. Unvisited stops can even reuse a city name.
        var retained = new HashSet<string>();
        if (through >= 0)
        {
            for (int i = 0; i <= through && i < previous.Count && i < Cities.Count; i++)
            {
                if (previous[i].Index != Cities[i].Index || previous[i].Name != Cities[i].Name) break;
                retained.Add(VisitId(Cities[i]));
                if (i > 0) retained.Add(LegId(i - 1, Cities[i - 1].Name, Cities[i].Name));
                if (i == through && Cities[i].Phases.Any(p => p.Key == "sell") &&
                    previous[i].Phases.Any(p => p.Key == "final_sale" && p.State == "completed"))
                    TransferBoundarySale(VisitId(Cities[i]));
            }
        }
        foreach (var id in treeFacts.Keys.Where(id => !Below(id, PreparationId) &&
            !retained.Any(owner => Below(id, owner))).ToArray()) treeFacts.Remove(id);
        if (!retained.Any(owner => Below(treeFocus, owner))) treeFocus = PreparationId;
    }

    private void TransferBoundarySale(string station)
    {
        var terminal = station + "/final_sale";
        var sale = station + "/sell";
        foreach (var id in treeFacts.Keys.Where(id => Below(id, terminal)).ToArray())
        {
            var fact = treeFacts[id];
            treeFacts.Remove(id);
            var next = sale + id[terminal.Length..];
            var parent = Below(fact.Parent, terminal) ? sale + fact.Parent[terminal.Length..] : fact.Parent;
            treeFacts.TryAdd(next, fact with { Id = next, Parent = parent,
                Label = id == terminal ? StageLabel("sell") : fact.Label,
                State = id == terminal ? "completed" : fact.State });
        }
        if (Below(treeFocus, terminal)) treeFocus = sale + treeFocus[terminal.Length..];
    }

    private void WriteFact(string parent, string key, string label, string state, string detail = "", string? branch = null)
    {
        var id = parent + "/" + key;
        if (treeFacts.TryGetValue(id, out var old) && detail.Length == 0 && state != "running") detail = old.Detail;
        treeFacts[id] = new(id, parent, label, state, detail, branch ?? old?.Branch, old?.FirstSequence ?? sequence);
    }

    private static bool ConditionalPhase(string phase) => phase is "sparkling_water" or "bento" or "fatigue_medicine" or
        "passenger_recruit" or "passenger_settlement" or "books" or "investment" or "trade_goods_investment" or
        "cape_island_income" or "cape_island_garbage" or "cape_island_visit" or
        "black_moon_local_purchase" or "rubbish_recycling" or "carriage";

    private static string? PhaseBranch(string phase, string state, string key, JsonObject data)
    {
        if (!ConditionalPhase(phase)) return null;
        if (state == "skipped") return "跳过";
        return phase switch
        {
            "sparkling_water" when key == "sparkling_water.consume" || Integer(Object(data["selection"])["drink_count"]) > 0 ||
                Integer(Object(data["result"])["completed_count"]) > 0 => "饮用气泡水",
            "passenger_recruit" => "传单揽客",
            "passenger_settlement" => "办理结算",
            "bento" when key == "bento.consume" || Integer(Object(data["result"])["consumed_count"]) > 0 => "食用便当",
            "fatigue_medicine" when key == "fatigue_medicine.consume" || Objects(Object(data["result"])["items"]).Any(item => Yes(item["confirmed"])) => "使用疲劳药",
            "carriage" => "调整编组",
            "books" when key == "books.use" || Integer(data["requested"]) > 0 => "使用采买书",
            "investment" or "trade_goods_investment" when Text(Object(data["investment"])["status"] ?? data["status"]) == "invested" => "已投资",
            "rubbish_recycling" when Text(Object(data["rubbish_recycling"])["status"]) == "sold" => "售出回收品",
            "rubbish_recycling" when Text(Object(data["rubbish_recycling"])["status"]) == "empty" => "没有可回收货物",
            "black_moon_local_purchase" when Text(Object(data["result"])["status"]) == "completed" => "完成本地采购检查",
            _ => ""
        };
    }

    private void ObserveTree(JsonObject payload, Segment? transferBefore)
    {
        string stage = Text(payload["stage"]), raw = Text(payload["state"]);
        var data = Object(payload["data"]);
        var op = Object(data["operation"]);
        var key = Text(op["key"]);
        var detail = Object(op["detail"]);
        string state = ViewState(First(Text(op["state"]), raw));
        if (stage == "task" || stage == "route")
        {
            if (taskSucceeded) treeFocus = FinishId;
            return;
        }
        if (stage is "target" or "city" or "market" or "planning" or "passenger_planning" or "passenger_startup"
            or "startup_profile" or "carriages")
        {
            if (stage == "passenger_startup" && Integer(payload["city_index"]) is long visitIndex && visitIndex > 0 &&
                Cities.FirstOrDefault(c => c.Index == visitIndex) is { } visit)
            {
                var station = VisitId(visit);
                var reason = PassengerReason(Text(Object(data["passenger"])["stop_reason"]));
                WriteFact(station, stage, StageLabel(stage), state, First(reason, TreeDescription(data, detail)));
                if (state == "running" || Failure(state)) treeFocus = station + "/" + stage;
                return;
            }
            if (HasPlan && (stage == "passenger_planning" || stage == "planning" && Revision > 1) &&
                Cities.FirstOrDefault(c => c.Index == RuntimeVisit) is { } current)
            {
                var station = VisitId(current);
                WriteFact(station, stage, stage == "planning" ? "重算剩余货运路线" : "更新本站客运安排", state,
                    stage == "planning" ? $"第 {Revision} 版计划" : TreeDescription(data, detail));
                if (state == "running" || Failure(state) || treeFocus == PreparationId) treeFocus = station + "/" + stage;
                return;
            }
            string note = TreeDescription(data, detail);
            if (stage == "city" && state == "completed") note = First(Text(payload["current_city"]), note);
            var passenger = Object(data["passenger"]);
            bool skipPassenger = Text(passenger["status"]) == "skipped" || state == "skipped";
            if (stage == "passenger_startup" && skipPassenger)
                note = First(PassengerReason(Text(passenger["stop_reason"])), note);
            string? branch = stage == "passenger_startup" ? state switch
            {
                "skipped" => "跳过",
                "completed" when skipPassenger => "跳过附加客运",
                "completed" when Yes(passenger["enabled"]) => "附加客运",
                "completed" => "读取客运信息",
                "running" => "检查客运信息",
                _ => ""
            } : null;
            WriteFact(PreparationId, stage, StageLabel(stage), state, note, branch);
            if (state != "skipped" && !(stage == "target" && state == "completed" &&
                treeFacts.GetValueOrDefault(CityReadId)?.State == "running")) treeFocus = PreparationId + "/" + stage;
            return;
        }
        if (HasPlan && plannedRevision != Revision) return;
        bool reposition = stage == "reposition";
        var leg = GetRouteSegment(payload);
        if (stage == "leg" || stage == "arrival")
        {
            if (leg == null) return;
            if (state == "completed" && leg.ToVisit == RuntimeVisit && TravelArrived(Object(data["travel"])))
            {
                // The completed leg wrapper may arrive after the destination's passenger settlement.
                if (stage == "arrival" || treeFocus.StartsWith("freight/leg/", StringComparison.Ordinal))
                    treeFocus = VisitId(Cities.First(c => c.Index == RuntimeVisit)) + "/arrival";
            }
            else if (Failure(state)) RecordTreeFailure(LegId(leg.Index, leg.From, leg.To), data, detail);
            return;
        }

        string group;
        if (reposition)
        {
            var part = Object(data["reposition"]);
            var recovery = Object(data["recovery"]);
            var index = Integer(part["leg_index"]) ?? transferBefore?.Index ?? repositionLeg?.Index ?? RuntimeRepositionVisit ?? 0;
            group = RepositionId + "/" + index;
            var routeLeg = Objects(Reposition["route"]).ElementAtOrDefault((int)Math.Clamp(index, 0, int.MaxValue));
            string from = First(Text(payload["from_city"]), Text(routeLeg?["from_city"]));
            string to = First(Text(payload["to_city"]), Text(routeLeg?["to_city"]));
            if (!MatchesCity(payload["from_city"], Text(routeLeg?["from_city"], from)) ||
                !MatchesCity(payload["to_city"], Text(routeLeg?["to_city"], to))) return;
            bool arrived = OperationArrived(op) || TravelArrived(Object(part["travel"]));
            WriteFact(RepositionId, index.ToString(), from.Length > 0 && to.Length > 0 ? $"{from} → {to}" : "前往线路起点",
                arrived ? "completed" : Failure(state) ? state : "running");
            if (recovery.Count > 0) { data = recovery; stage = Text(recovery["stage"]); raw = Text(recovery["state"]); state = ViewState(raw); }
            else stage = key.Length > 0 && !key.StartsWith("travel.", StringComparison.Ordinal) ? key.Split('.')[0] : "travel";
            if (stage != "travel")
            {
                WriteFact(group, stage, StageLabel(stage), state, TreeDescription(data, detail));
                group += "/" + stage;
            }
        }
        else if (stage == "travel")
        {
            if (leg == null) return;
            group = LegId(leg.Index, leg.From, leg.To);
        }
        else
        {
            var index = ResolveCity(payload, stage, state);
            var city = Cities.FirstOrDefault(c => c.Index == index);
            if (city == null || city.Index != RuntimeVisit || !MatchesCity(payload["current_city"], city.Name)) return;
            var phase = ResolvePhase(payload, stage, state, city);
            if (phase.Length == 0) return;
            var station = VisitId(city);
            group = station + "/" + phase;
            string phaseState = phase != stage || key.Length > 0 ? "running" : state;
            if (Failure(state) || Stop(state)) phaseState = state;
            if (stage == "bento" && Text(Object(data["result"])["status"]) == "skipped") phaseState = "skipped";
            if (key == "city_trade.return" && state == "completed" && Yes(detail["main_confirmed"])) phaseState = "completed";
            if (phaseState == "skipped" && treeFacts.TryGetValue(group, out var earlier) && earlier.State == "completed") return;
            string? branch = PhaseBranch(phase, phaseState, key, data);
            if (branch == "" && treeFacts.TryGetValue(group, out var prior)) branch = prior.Branch;
            if (raw == "started" && key.Length == 0 && branch == "" && stage is "bento" or "fatigue_medicine" or "sparkling_water")
            {
                WriteFact(station, phase, StageLabel(phase), "waiting", TreeDescription(data, detail), branch);
                return;
            }
            WriteFact(station, phase, StageLabel(phase), phaseState, TreeDescription(data, detail), branch);
            if (phaseState == "skipped")
            {
                // A quote can fail its guard after recruitment started but before submission.
                if (stage == "passenger_recruit" && treeFacts.TryGetValue(group + "/submit", out var submit) &&
                    submit.State == "running") treeFacts[submit.Id] = submit with { State = "skipped", Detail = TreeDescription(data, detail), Focus = null };
                return;
            }
        }

        if (ObserveTreeReceipt(group, stage, raw, state, key, data, detail)) return;
        if (key.Length > 0 || stage == "negotiation")
        {
            string action = First(key, stage + "." + Text(payload["operation"]));
            string label = First(Text(op["label"]), Text(payload["operation"]) == "raise" ? "卖出抬价" : "买入砍价");
            var description = TreeDescription(data, detail);
            string? branch = null;
            if (key is "travel.trailer" or "travel.departure_confirming" or "travel.wait_arrival")
            {
                var gate = Text(detail["gate_state"]);
                if (key == "travel.trailer" && state == "running") branch = "申请拖车";
                if (gate == "trailer_departed") branch = "拖车出发";
                if (gate is "assume_traveling" or "confirm_clicked") { branch = "普通发车"; description = "等待到站确认"; }
                if (key == "travel.trailer" && state == "skipped") { branch = "拖车额度耗尽 → 普通发车"; description = "拖车额度已用完，转普通出发"; }
                if (branch != null)
                {
                    var parent = treeFacts.GetValueOrDefault(group);
                    string chosen = branch == "普通发车" && parent?.Branch == "拖车额度耗尽 → 普通发车" ? parent.Branch : branch;
                    treeFacts[group] = parent != null ? parent with { Branch = chosen } : new(group, "", "出发方式", "running", "", chosen, sequence);
                }
            }
            if (key == "travel.wait_arrival" && state == "completed")
            {
                if (!OperationArrived(op)) { state = "unconfirmed"; description = "未确认到站"; }
                else description = "已确认到站" + (Text(detail["arrival_mode"]) switch
                {
                    "city_main_detected" => " · 已识别城市主界面",
                    "station_button_clicked" => " · 进站按钮已确认",
                    "passenger_settlement_detected" => " · 已识别客运结算界面",
                    _ => ""
                });
            }
            if (key == "buy.confirming" && state == "completed" && !Yes(detail["bought_confirmed"]) ||
                key == "sell.confirming" && state == "completed" && !Yes(detail["sold_confirmed"]) ||
                key == "travel.road_visible" && state == "completed" && !Yes(detail["horn_observed"])) state = "unconfirmed";
            WriteFact(group, action, label, state, description, branch);
            treeFocus = group + "/" + action;
            if (DescribeTravel(action, state, detail) is { } travelFocus)
                treeFacts[treeFocus] = treeFacts[treeFocus] with { Focus = travelFocus };
        }
        else if (Failure(state) || Stop(state)) RecordTreeFailure(group, data, detail);
        else if (state != "completed" || !Below(treeFocus, group)) treeFocus = group;
    }

    private void RecordTreeFailure(string group, JsonObject data, JsonObject detail)
    {
        var owner = Below(treeFocus, group) && treeFacts.TryGetValue(treeFocus, out var current) &&
                    current.State is "running" or "failed" or "blocked" ? treeFocus : group;
        if (treeFacts.TryGetValue(owner, out var fact))
        {
            treeFacts[owner] = fact with { State = First(FrozenState, "failed"), Detail = First(TreeDescription(data, detail), fact.Detail) };
            treeFocus = owner;
        }
        else
        {
            WriteFact(group, "failure", "区间执行失败", First(FrozenState, "failed"), TreeDescription(data, detail));
            treeFocus = group + "/failure";
        }
    }

    private static string TreeDescription(JsonObject data, JsonObject detail)
    {
        var result = Object(data["result"]);
        string reason = First(Text(detail["message"]), Text(detail["reason"]), Text(Object(detail["error"])["message"]),
            Text(data["reason"]), Text(result["reason"]), Text(data["message"]), Text(Object(data["error"])["message"]));
        if (reason.Length > 0) return First(RuntimeText(reason), reason);
        if ((detail["selected_products"] ?? data["selected_products"]) is JsonArray selected)
        {
            var selectedText = selected.Count > 0 ? "已选：" + string.Join("、", selected.Select(x => Text(x))) : "没有选中商品";
            if ((detail["missing_products"] ?? data["missing_products"]) is JsonArray { Count: > 0 } missing)
                selectedText += " · 缺货：" + string.Join("、", missing.Select(x => Text(x)));
            return selectedText;
        }
        if ((detail["requested_products"] ?? data["products"]) is JsonArray requested) return "待核对：" + string.Join("、", requested.Select(x => Text(x)));
        if (Integer(detail["click_count"]) is { } clicks) return $"已发送 {clicks} 次拾取点击";
        if (Integer(detail["used"]) is { } used) return $"已使用 {used} 本采买书";
        return "";
    }
}
