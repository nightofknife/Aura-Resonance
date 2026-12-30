using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed partial class FreightProgress(JsonObject inputs, bool desktopPreflight = false)
{
    internal sealed class Phase(string key, string state = "waiting", string detail = "")
    {
        internal string Key { get; } = key;
        internal string State { get; set; } = state;
        internal string Detail { get; set; } = detail;
        internal string PlanDetail { get; } = detail;
        internal bool Observed { get; set; }
        internal bool PassengerScheduled { get; set; }
        internal bool CompletedCheckpoint { get; set; }
        internal string EventReason { get; set; } = "";
        internal string Checkpoint { get; set; } = "";
        internal Dictionary<string, JsonObject> Operations { get; } = new();
        internal string Label => StageLabel(Key);
    }

    internal sealed record City(int Index, string Name, string Role, List<Phase> Phases)
    {
        internal string State => new[] { "failed", "stopping", "blocked", "waiting_confirmation",
            "awaiting_confirmation", "cancelled", "stopped", "running" }.FirstOrDefault(s => Phases.Any(p => p.State == s))
            ?? (Phases.Count > 0 && Phases.All(p => p.State is "completed" or "skipped") ? "completed" : "waiting");
    }

    internal sealed record PreviousRoute(long Revision, IReadOnlyList<City> Cities, bool CompletedSegment = false);
    internal sealed record Segment(int Index, int? FromVisit, int? ToVisit, string From, string To,
        bool Reposition, bool DepartureConfirmed);
    internal sealed record Activity(int? Visit, string Phase, string Key, string Label, string Detail, string State);
    internal string Cid { get; private set; } = "";
    internal long Revision { get; private set; }
    internal JsonObject Summary { get; } = new();
    internal JsonObject Resources { get; } = new();
    internal JsonObject Reposition { get; private set; } = new();
    internal JsonObject CurrentOperation { get; private set; } = new();
    internal List<City> Cities { get; private set; } = new();
    internal List<PreviousRoute> History { get; } = new();
    internal JsonArray Route { get; private set; } = new();
    internal Phase Preparation { get; } = new("preparation", detail: "等待读取目标与规划路线");
    internal Phase Position { get; } = new("reposition");
    internal int? ActiveCity { get; private set; }
    internal string ActivePhase { get; private set; } = "";
    internal string CurrentLabel { get; private set; } = "";
    internal string Stage { get; private set; } = "";
    internal string State { get; private set; } = "waiting";
    internal string Timestamp { get; private set; } = "";
    internal string OperationIdentity { get; private set; } = "";
    internal string OperationStarted { get; private set; } = "";
    internal bool HasPlan { get; private set; }
    internal bool PlanAdopted { get; private set; }
    internal bool PlanChanged { get; private set; }
    // The workflow tree follows event ownership. Route placement follows confirmed visits and segments.
    internal int? RuntimeVisit { get; private set; }
    internal int? RuntimeRepositionVisit { get; private set; }
    internal string RuntimeCityName { get; private set; } = "";
    internal Segment? RuntimeSegment { get; private set; }
    internal Activity? RuntimeActivity { get; private set; }
    internal IReadOnlySet<int> ConfirmedVisits => confirmedVisits;
    internal IReadOnlySet<int> ConfirmedRepositionVisits => confirmedRepositionVisits;
    internal string FrozenState { get; private set; } = "";
    internal long RuntimePlanRevision => plannedRevision;
    private readonly HashSet<int> confirmedVisits = new();
    private readonly HashSet<int> confirmedRepositionVisits = new();
    private Segment? repositionLeg;
    private bool taskSucceeded;
    private long sequence = -1;
    private long plannedRevision = -1;
    private JsonNode? plannedVisits;
    private bool explicitPlan;
    private (long Done, long Total)? backendUnits;

    internal (long Done, long Total)? MeasuredUnits => backendUnits;

    private static readonly Dictionary<string, string> Stages = new()
    {
        ["preparation"] = "准备与路线规划", ["target"] = "准备目标", ["city"] = "读取城市", ["market"] = "刷新市场",
        ["planning"] = "规划路线", ["reposition"] = "前往线路起点", ["passenger_startup"] = "识别客运信息",
        ["startup_profile"] = "刷新开局个人数据", ["carriages"] = "盘点已挂车厢",
        ["passenger_planning"] = "安排附加客运", ["passenger_recruit"] = "传单揽客", ["passenger_settlement"] = "客运结算",
        ["city_trade"] = "城市交易", ["books"] = "使用进货书", ["leg"] = "执行路线", ["sell"] = "售出货物",
        ["buy"] = "购买货物", ["negotiation"] = "协商", ["travel"] = "前往下一城市", ["arrival"] = "到达城市",
        ["black_moon_local_purchase"] = "黑月本地采购", ["carriage"] = "车厢编组",
        ["investment"] = "蜃息岛投资", ["cape_island_income"] = "蜃息岛领取收益",
        ["cape_island_garbage"] = "收取海岛垃圾", ["cape_island_visit"] = "蜃息岛到站操作",
        ["trade_goods_investment"] = "交易品投资", ["rubbish_recycling"] = "倒垃圾",
        ["sparkling_water"] = "喝气泡水", ["bento"] = "吃便当", ["fatigue_medicine"] = "使用疲劳药",
        ["final_sale"] = "终点清仓", ["route"] = "执行路线", ["task"] = "任务"
    };
    private static readonly Dictionary<string, string> PassengerReasons = new()
    {
        ["cabin_occupied"] = "客舱已有乘客，本趟跳过附加客运",
        ["live_data_required"] = "正式运行时读取客舱和传单库存，再安排附加客运",
        ["max_flyers_zero"] = "本趟传单上限为 0 张，已跳过附加客运",
        ["no_recruitment_cities"] = "未选择揽客站点，已跳过附加客运",
        ["passenger_entry_unavailable"] = "客运待识别，本站入口不可用",
        ["passenger_entry_unconfirmed"] = "客运待识别，本站入口未确认",
        ["passenger_startup_unreadable"] = "客运待识别，本站数据未读齐",
        ["passenger_startup_not_read"] = "货运已结束，本趟未读取客运信息",
        ["max_flyers_reached"] = "本趟传单额度已用完",
        ["passenger_max_flyers_exceeded"] = "本批预计净扣券量超出剩余额度，已跳过",
        ["passenger_actual_flyers_exceeded"] = "实际扣券超过本趟上限，停止新的揽客",
        ["passenger_max_flyers_unreadable"] = "无法确认本批最大派发量，已跳过",
        ["passenger_revenue_below_minimum"] = "本批预计收益未达到单次下限，已跳过",
        ["target_met"] = "传单目标已完成", ["target_completed"] = "传单目标已完成",
        ["route_exhausted"] = "货运行程已结束", ["flyers_exhausted"] = "传单不足一次派发",
        ["inventory_exhausted"] = "传单不足一次派发", ["no_candidate"] = "剩余路线无可用客运区间",
        ["no_eligible_interval"] = "剩余路线无可用客运区间", ["no_eligible_trips"] = "剩余路线无可用客运区间",
        ["cleanliness_too_low"] = "清洁度过低，无法揽客"
    };
    internal static string StageLabel(string stage) => Stages.GetValueOrDefault(stage, stage);
    internal static string PassengerReason(string reason) => PassengerReasons.GetValueOrDefault(reason, reason);
    internal static string First(params string[] options) => options.FirstOrDefault(x => !string.IsNullOrWhiteSpace(x)) ?? "";
    internal static string Message(JsonObject obj) => First(Text(obj["message"]), Text(obj["reason"]));
    private static bool Failure(string state) => state is "failed" or "blocked";
    private static bool Stop(string state) => state is "cancelled" or "stopped" or "stopping" or "awaiting_confirmation" or "waiting_confirmation";

    internal void BindCid(string cid)
    {
        if (cid.Length > 0 && Cid.Length == 0) Cid = cid;
    }

    internal bool Apply(JsonObject envelope, bool stopping)
    {
        var payload = envelope["payload"] as JsonObject ?? envelope;
        var previousSequence = sequence;
        var transferBefore = repositionLeg;
        var wasActive = FrozenState.Length == 0 && !taskSucceeded && !stopping;
        if (!ApplyEvent(envelope, stopping)) return false;
        cachedTree = null;
        if (wasActive && sequence != previousSequence) ObserveTree(payload, transferBefore);
        return true;
    }

    private bool ApplyEvent(JsonObject envelope, bool stopping)
    {
        var payload = Object(envelope["payload"]);
        if (payload.Count == 0) payload = envelope;
        if (Text(payload["schema"]) != "resonance_pc.trade_progress.v1") return false;
        var cid = First(Text(payload["cid"]), Text(envelope["cid"]));
        var nextSequence = Integer(payload["sequence"]);
        if (cid.Length == 0 || (Cid.Length > 0 && cid != Cid) || nextSequence == null || nextSequence <= sequence) return false;
        var data = Object(payload["data"]);
        var revision = data.ContainsKey("route_revision") ? Integer(data["route_revision"]) : Revision;
        if (revision == null || revision < Revision) return false;
        BindCid(cid);
        var stage = Text(payload["stage"], "task");
        var operation = Object(data["operation"]);
        var state = ViewState(Text(payload["state"], "running"));
        var childState = Text(operation["state"]);
        if (operation.Count > 0)
        {
            var child = ViewState(childState);
            if (Failure(child) || Stop(child)) state = child;
            else if (state is "completed" or "skipped") state = "running";
        }
        var passenger = data["passenger"] as JsonObject;
        if (stopping && FrozenState.Length == 0) StopActive("stopping", "等待执行端停止确认");
        if (FrozenState.Length > 0 || taskSucceeded)
        {
            sequence = nextSequence.Value;
            var acceptState = !taskSucceeded && (Stop(state) || Failure(state)) &&
                (stage is "task" or "route" || state is "cancelled" or "stopped");
            if (acceptState) StopActive(state, RuntimeText(Message(data)));
            if (passenger != null)
            {
                Summary["passenger"] = passenger.DeepClone();
                PlanChanged = true;
            }
            return acceptState || passenger != null;
        }

        if (stage == "travel" && HasPlan && revision == plannedRevision)
        {
            if (GetRouteSegment(payload) is not { } leg || leg.FromVisit != (RuntimeVisit ?? Cities.FirstOrDefault()?.Index) ||
                !MatchesVisit(payload["city_index"], leg.FromVisit) ||
                !MatchesCity(payload["current_city"], leg.From)) return false;
        }
        if (HasPlan && revision == plannedRevision && stage is "leg" or "arrival")
        {
            if (GetRouteSegment(payload) is not { } leg) return false;
            bool atDestination = state == "completed" && TravelArrived(Object(data["travel"]));
            if (RuntimeVisit is { } at && at != leg.FromVisit && !(atDestination && at == leg.ToVisit)) return false;
            bool destinationPacket = stage == "arrival" && atDestination;
            if (!MatchesVisit(payload["city_index"], destinationPacket ? leg.ToVisit : leg.FromVisit) ||
                !MatchesCity(payload["current_city"], destinationPacket ? leg.To : leg.From)) return false;
        }
        var cityIndex = ResolveCity(payload, stage, state);
        var city = cityIndex == null ? null : Cities.FirstOrDefault(c => c.Index == cityIndex);
        if (HasPlan && revision == plannedRevision && (InCityPhase(stage) || stage == "negotiation") &&
            payload["city_index"] != null && (city == null || !MatchesVisit(payload["city_index"], city.Index))) return false;
        var phaseKey = ResolvePhase(payload, stage, state, city);
        if (HasPlan && revision == plannedRevision && InCityPhase(phaseKey) && city != null &&
            (!MatchesCity(payload["current_city"], city.Name) ||
             RuntimeSegment != null && RuntimeSegment.FromVisit == city.Index ||
             RuntimeVisit != city.Index && (!IsExpectedVisit(city) || Text(payload["current_city"]) != city.Name))) return false;
        var phase = city?.Phases.Find(item => item.Key == phaseKey);
        var checkpoint = (stage is "sparkling_water" or "bento" or "fatigue_medicine") &&
            data["scope"] != null && data["phase"] != null ? $"{Text(data["scope"])}:{Text(data["phase"])}" : "";
        if (phase != null && (phase.State is "completed" or "skipped") && state == "running" &&
            (checkpoint.Length == 0 || checkpoint == phase.Checkpoint) &&
            !(phase.State == "skipped" && (!phase.Observed || phaseKey is "passenger_recruit" or "passenger_settlement"))) return false;

        Cid = cid;
        sequence = nextSequence.Value;
        Stage = stage;
        var timestamp = Text(payload["timestamp"]);
        var ident = $"{revision}/{cityIndex}/{Text(payload["leg_index"])}/{Text(payload["trip_index"])}/{stage}/{checkpoint}/{Text(operation["key"])}";
        if (ident != OperationIdentity)
        {
            OperationStarted = timestamp;
            OperationIdentity = ident;
        }
        Timestamp = timestamp;
        CurrentOperation = operation;
        CurrentLabel = First(Message(Object(operation["detail"])), operation["detail"] is JsonValue ? Text(operation["detail"]) : "",
            Text(operation["label"]), Message(data), StageLabel(stage));
        PlanChanged = false;

        var nextRoute = data["route"] as JsonArray ?? new JsonArray();
        var visits = data["city_visits"] ?? Object(data["summary"])["city_visits"];
        var segment = data["committed_segment"] ?? Object(data["summary"])["committed_segment"];
        var offset = data["visit_offset"] ?? Object(data["summary"])["visit_offset"];
        if (segment is JsonObject && visits is JsonArray scheduled && scheduled.Count != nextRoute.Count + 1)
            visits = null;
        var replace = stage == "planning" && state == "completed" &&
            (!HasPlan || revision != plannedRevision || !JsonNode.DeepEquals(nextRoute, Route) ||
             !JsonNode.DeepEquals(visits, plannedVisits) || !JsonNode.DeepEquals(segment, Summary["committed_segment"]) ||
             !JsonNode.DeepEquals(offset, Summary["visit_offset"]));
        var previousCities = Cities;
        if (replace && previousCities.Count > 0)
        {
            if (segment is JsonObject && Integer(offset) is { } through)
            {
                var start = Int(Summary["visit_offset"]);
                var completed = previousCities.Where(c => c.Index >= start && c.Index <= through).ToArray();
                if (completed.Length > 1) History.Add(new(plannedRevision, completed, true));
            }
            else History.Add(new(plannedRevision, previousCities));
        }
        Revision = revision.Value;
        if (payload["trade_mode"] != null) Summary["trade_mode"] = payload["trade_mode"]!.DeepClone();
        if (payload["request_kind"] != null) Summary["request_kind"] = payload["request_kind"]!.DeepClone();
        if (data["resources"] is JsonObject resources) Merge(Resources, resources);
        if (passenger != null)
        {
            Summary["passenger"] = passenger.DeepClone();
            PlanChanged = true;
        }
        SetMarket(data, stage, state);
        if (data["sparkling_water_plan"] is JsonObject waterPlan && waterPlan["route_plan"] is JsonObject)
        {
            Summary["sparkling_water_plan"] = waterPlan.DeepClone();
            PlanChanged = true;
        }
        if (data["sparkling_water"] is JsonObject water && water.ContainsKey("completed_count"))
        {
            Summary["sparkling_water"] = water.DeepClone();
            PlanChanged = true;
        }
        if (stage == "rubbish_recycling" && operation.Count == 0)
        {
            var outcome = Text(Object(data["rubbish_recycling"])["status"]);
            if (outcome is "sold" or "empty") Summary["rubbish_recycling_status"] = outcome;
            else if (Failure(state) || state == "cancelled") Summary["rubbish_recycling_status"] = "not_triggered";
            PlanChanged = true;
        }

        if (replace) backendUnits = null;
        var progress = Object(data["progress"]);
        if (Integer(progress["completed_units"]) is { } done && Integer(progress["total_units"]) is { } total &&
            total > 0 && done >= 0 && done <= total) backendUnits = (done, total);
        if (Failure(state) || Stop(state))
        {
            State = state;
            RememberRuntimeActivity(payload, stage, state, city, phaseKey, checkpoint);
            if (stage == "task" || stage == "route" || Stop(state) || stage == "passenger_planning")
            {
                StopActive(state, CurrentLabel);
                return true;
            }
            FrozenState = state;
        }
        else State = "running";

        switch (stage)
        {
            case "passenger_planning":
                if (state == "completed")
                {
                    var options = Object(Summary["passenger"]);
                    ApplyPassengerPlan(Object(options["plan"] ?? data["plan"])["trips"] ?? options["planned_trips"]);
                }
                return true;
            case "reposition":
                if (HasPlan && revision != plannedRevision) return true;
                Merge(Reposition, Object(data["reposition"]));
                if (FrozenState.Length == 0) ObserveReposition(payload, data, operation, state);
                if (RuntimeVisit == null && !Failure(state) && !Stop(state))
                    RememberRuntimeActivity(payload, stage, state, null, stage, checkpoint);
                Position.State = state;
                Position.Detail = CurrentLabel;
                Remember(Position);
                ActiveCity = null;
                ActivePhase = stage;
                return true;
            case "target":
            case "city":
            case "startup_profile":
            case "carriages":
            case "passenger_startup" when city is null || city.Index == 0:
            case "market":
            case "planning":
                ActiveCity = null;
                ActivePhase = "";
                if (stage == "city" && state == "completed")
                    RuntimeCityName = First(Text(payload["current_city"]), RuntimeCityName);
                if (!Failure(state) && (stage != "planning" || !HasPlan || replace ||
                    Text(payload["state"]) == "started" || RuntimeActivity?.Phase == "planning"))
                    RememberRuntimeActivity(payload, stage, state, null, stage, checkpoint);
                Preparation.State = stage == "planning" && state == "completed" ? "completed" : Failure(state) ? state : "running";
                if (stage == "passenger_startup" && state == "skipped")
                    CurrentLabel = First(PassengerReason(Text(Object(Summary["passenger"])["stop_reason"])), CurrentLabel);
                Preparation.Detail = CurrentLabel;
                Remember(Preparation);
                if (stage == "planning" && state == "completed")
                {
                    HasPlan = true;
                    PlanChanged = true;
                    if (data["summary"] is JsonObject summary) Merge(Summary, summary);
                    foreach (var key in new[] { "committed_segment", "provisional_route", "visit_offset" })
                    {
                        if (data.ContainsKey(key)) Summary[key] = data[key]?.DeepClone();
                        else if (replace && !Object(data["summary"]).ContainsKey(key)) Summary.Remove(key);
                    }
                    if (replace)
                    {
                        plannedRevision = revision.Value;
                        plannedVisits = visits?.DeepClone();
                        Route = (JsonArray)nextRoute.DeepClone();
                        explicitPlan = visits is JsonArray { Count: > 0 };
                        Cities = explicitPlan ? ReadCities(visits) : InferCities(Route);
                        Reposition = Clone(Object(data["reposition"] ?? Object(data["summary"])["reposition"]));
                        var completedLegs = segment is JsonObject ? Int(offset) : SharedVisitedPrefix(previousCities);
                        AlignTreeRoute(previousCities, completedLegs);
                        AdoptRuntimePlan(previousCities, completedLegs);
                    }
                    PlanAdopted = Route.Count > 0 && Text(Summary["status"]) is not
                        ("failed" or "error" or "blocked" or "no_plan" or "no_positive_profit_route");
                    if ((data["reposition"] ?? Summary["reposition"]) is JsonObject reposition)
                        Reposition = Clone(reposition);
                }
                return true;
            case "task":
                if (state == "completed") Complete();
                else if (!HasPlan && state == "running" && Preparation.State == "waiting")
                {
                    Preparation.State = "running";
                    Preparation.Detail = "等待准备步骤回执";
                }
                return true;
        }

        if (HasPlan && revision != plannedRevision) return true;
        if (FrozenState.Length == 0 && revision == plannedRevision)
            ObserveRuntimeCity(payload, data, operation, stage, state, city, phaseKey, checkpoint);
        if (city == null || phaseKey.Length == 0) return true;
        if (stage == "travel" && OperationArrived(operation) && RuntimeVisit != city.Index && phase is { State: "completed" } finishedTravel)
        {
            Remember(finishedTravel);
            return true;
        }
        if (stage == "arrival" && state == "completed" && !ConfirmedVisits.Contains(city.Index)) return true;
        if (phase == null && (phaseKey is "passenger_startup" or "passenger_recruit" or "passenger_settlement" ||
            state != "skipped" && phaseKey is ("books" or "sparkling_water" or "bento" or "fatigue_medicine" or "black_moon_local_purchase")))
            phase = InsertPhase(city, phaseKey);
        if (phase == null) return true;
        phase.Observed = true;
        phase.EventReason = First(Text(data["reason"]), Text(Object(data["result"])["reason"]));
        if (checkpoint.Length > 0) phase.Checkpoint = checkpoint;
        if (stage == "negotiation" && phaseKey != "negotiation")
        {
            phase.Detail = phaseKey == "sell" ? "售出 · 抬价中" : "购买 · 砍价中";
            if (Failure(state) || Stop(state)) phase.State = state;
            else if (phase.State is not ("completed" or "skipped")) phase.State = "running";
        }
        else
        {
            var result = Object(data["result"]);
            if (stage == "bento" && state == "completed" && Text(result["status"]) == "skipped") state = "skipped";
            if (checkpoint.Length > 0 && state == "completed") phase.CompletedCheckpoint = true;
            phase.State = state;
            phase.Detail = stage switch
            {
                "bento" when Text(data["phase"]) == "fatigue_refresh" => "吃便当 · 读取疲劳",
                "bento" when Object(data["plan"])["meals"] is JsonArray meals => $"吃便当 · 计划 {meals.Count} 份",
                "bento" when Integer(result["consumed_count"]) is { } consumed => $"吃便当 · 已确认 {consumed} 份",
                "bento" when state == "skipped" => "吃便当 · 无需使用",
                "passenger_startup" when state == "skipped" => PassengerReason(Text(Object(Summary["passenger"])["stop_reason"])),
                "passenger_recruit" or "passenger_settlement" => First(Text(data["message"]),
                    PassengerReason(Text(data["reason"])), DestinationText(passenger)),
                "trade_goods_investment" => InvestmentDetail(data, state),
                _ => state is "failed" or "skipped" or "blocked" ? First(Message(data), phase.EventReason) : ""
            };
        }
        Remember(phase);
        ActiveCity = city.Index;
        ActivePhase = phase.Key;
        if (operation.Count == 0) CurrentLabel = $"{city.Name} · {First(phase.Detail, phase.Label)}";
        return true;

        void Remember(Phase parent)
        {
            var key = Text(operation["key"]);
            if (key.Length > 0) parent.Operations[key] = Clone(operation);
        }
    }

    private void AdoptRuntimePlan(List<City> previousCities, long completedLegs)
    {
        if (completedLegs >= 0 && completedLegs < Cities.Count && completedLegs < previousCities.Count &&
            (completedLegs > 0 || ConfirmedVisits.Contains(previousCities[0].Index)) &&
            previousCities.Take((int)completedLegs + 1).Select(c => (c.Index, c.Name))
                .SequenceEqual(Cities.Take((int)completedLegs + 1).Select(c => (c.Index, c.Name))))
        {
            for (var i = 0; i < completedLegs; i++) Cities[i] = previousCities[i];
            var current = Cities[(int)completedLegs];
            foreach (var old in previousCities[(int)completedLegs].Phases.Where(p =>
                         p.State == "completed" || p.Key == "passenger_startup" && p.State == "skipped"))
            {
                var index = current.Phases.FindIndex(p => p.Key == old.Key);
                if (index < 0 && old.Key == "passenger_startup")
                    index = current.Phases.IndexOf(InsertPhase(current, old.Key));
                if (index < 0 && old.Key == "final_sale" && current.Phases.Find(p => p.Key == "sell") is { } sell)
                {
                    sell.State = old.State;
                    sell.Detail = old.Detail;
                    sell.Observed = old.Observed;
                    sell.EventReason = old.EventReason;
                    foreach (var (key, receipt) in old.Operations) sell.Operations[key] = receipt;
                }
                if (index >= 0) current.Phases[index] = old;
            }
            confirmedVisits.RemoveWhere(index => index > completedLegs);
            foreach (var city in Cities.Take((int)completedLegs + 1)) confirmedVisits.Add(city.Index);
            RuntimeVisit = current.Index;
            RuntimeCityName = current.Name;
            RuntimeRepositionVisit = null;
            RuntimeSegment = repositionLeg = null;
            return;
        }
        if (RuntimeSegment != null) RuntimeCityName = "";
        RuntimeVisit = RuntimeRepositionVisit = null;
        RuntimeSegment = repositionLeg = null;
        confirmedVisits.Clear();
        confirmedRepositionVisits.Clear();
        if (Cities.FirstOrDefault() is { } first && !Objects(Reposition["route"]).Any() &&
            !Flag(Reposition["required"]) && RuntimeCityName == first.Name)
        {
            RuntimeVisit = first.Index;
            confirmedVisits.Add(first.Index);
            RuntimeActivity = new(first.Index, "city", "city", "识别货运起点", "", "completed");
        }
    }

    private int SharedVisitedPrefix(List<City> previous)
    {
        int last = -1;
        while (last + 1 < previous.Count && last + 1 < Cities.Count)
        {
            var old = previous[last + 1];
            var next = Cities[last + 1];
            if (old.Index != next.Index || old.Name != next.Name || !ConfirmedVisits.Contains(old.Index)) break;
            last++;
        }
        return last;
    }

    private void ObserveRuntimeCity(JsonObject payload, JsonObject data, JsonObject operation, string stage,
        string state, City? city, string phase, string checkpoint)
    {
        var leg = stage is "travel" or "arrival" or "leg" ? GetRouteSegment(payload) : null;
        if (leg != null && (RuntimeVisit == null || RuntimeVisit == leg.FromVisit))
        {
            if (stage == "travel") ObserveDeparture(leg, operation);
            if (leg.ToVisit is { } next && Cities.Find(c => c.Index == next) is { } destination &&
                (stage == "travel" && OperationArrived(operation) ||
                 stage == "arrival" && state == "completed" && city?.Index == next && TravelArrived(Object(data["travel"])) ||
                 stage == "leg" && state == "completed" && TravelArrived(Object(data["travel"]))))
            {
                ConfirmVisit(destination, leg);
                return;
            }
        }
        if (stage == "arrival") return;

        if (city == null) return;
        if (stage != "travel" && InCityPhase(phase) && state is ("running" or "completed") &&
            Integer(payload["city_index"]) == city.Index &&
            Text(payload["current_city"]) == city.Name && RuntimeVisit != city.Index &&
            (RuntimeSegment is { Reposition: false } segment && segment.ToVisit == city.Index ||
             RuntimeSegment == null && IsExpectedVisit(city)))
        {
            var position = Cities.IndexOf(city);
            var incoming = position > 0 ? RouteSegmentAt(position - 1) : null;
            ConfirmVisit(city, incoming);
        }
        if ((RuntimeVisit == city.Index || stage == "travel" && RuntimeSegment?.FromVisit == city.Index) &&
            (InCityPhase(phase) || stage == "travel") &&
            (RuntimeSegment == null || stage == "travel"))
            RememberRuntimeActivity(payload, stage, state, city, phase, checkpoint);
    }

    private bool IsExpectedVisit(City city)
    {
        if (RuntimeVisit == null)
            return city.Role == "initial" && !Flag(Reposition["required"]) && !Objects(Reposition["route"]).Any();
        var previous = Cities.FindIndex(c => c.Index == RuntimeVisit);
        return previous >= 0 && previous + 1 < Cities.Count && Cities[previous + 1].Index == city.Index;
    }

    private Segment? GetRouteSegment(JsonObject payload)
    {
        if (Integer(payload["leg_index"]) is not { } index || index < 0 || index >= Cities.Count - 1)
            return null;
        var leg = RouteSegmentAt((int)index);
        var detail = Object(Object(Object(payload["data"])["operation"])["detail"]);
        return MatchesCity(payload["from_city"], leg.From) && MatchesCity(payload["to_city"], leg.To) &&
            MatchesCity(detail["from_city_name"], leg.From) && MatchesCity(detail["to_city_name"], leg.To) ? leg : null;
    }

    private static bool MatchesCity(JsonNode? city, string expected) =>
        Text(city) is not { Length: > 0 } name || name == expected;

    private static bool MatchesVisit(JsonNode? reported, int? expected) =>
        reported == null || Integer(reported) is { } index && index == expected;

    private Segment RouteSegmentAt(int index) => new(index, Cities[index].Index, Cities[index + 1].Index,
        Cities[index].Name, Cities[index + 1].Name, false, false);

    private void ObserveReposition(JsonObject payload, JsonObject data, JsonObject operation, string state)
    {
        if (RuntimeVisit != null) return;
        var part = Object(data["reposition"]);
        var index = Integer(part["leg_index"]);
        if (operation.Count == 0 && state == "running" && index is >= 0 and < int.MaxValue)
        {
            var route = Objects(Reposition["route"]).ToArray();
            var planned = index.Value < route.Length ? route[(int)index.Value] : Object(part["leg"]);
            var from = First(Text(payload["from_city"]), Text(planned["from_city"]));
            var to = First(Text(payload["to_city"]), Text(planned["to_city"]));
            if (from.Length > 0 && to.Length > 0 && index >= (RuntimeRepositionVisit ?? 0))
            {
                repositionLeg = new((int)index.Value, null, null, from, to, true, false);
                if (RuntimeCityName == from && index == (RuntimeRepositionVisit ?? 0))
                    confirmedRepositionVisits.Add((int)index.Value);
            }
        }
        if (repositionLeg is not { } leg) return;
        var current = Text(payload["current_city"]);
        if (operation.Count > 0 && current.Length > 0 && current != leg.From) return;
        ObserveDeparture(leg, operation);
        if (!OperationArrived(operation) &&
            !(state == "completed" && index == leg.Index && TravelArrived(Object(part["travel"])))) return;
        RuntimeCityName = leg.To;
        RuntimeRepositionVisit = leg.Index + 1;
        confirmedRepositionVisits.Add(leg.Index + 1);
        RuntimeSegment = repositionLeg = null;
        if (RuntimeRepositionVisit == Objects(Reposition["route"]).Count() &&
            Cities.FirstOrDefault() is { } origin && origin.Name == leg.To)
            ConfirmVisit(origin, null);
    }

    private void ObserveDeparture(Segment leg, JsonObject operation)
    {
        var detail = Object(operation["detail"]);
        var confirmed = Text(operation["key"]) switch
        {
            "travel.wait_arrival" => detail["departure_confirmed"]?.GetValueKind() == JsonValueKind.True,
            "travel.departure_confirming" => detail["confirmed"]?.GetValueKind() == JsonValueKind.True,
            "travel.road_visible" => detail["horn_observed"]?.GetValueKind() == JsonValueKind.True,
            _ => false
        };
        if (!confirmed) return;
        RuntimeSegment = leg with { DepartureConfirmed = true };
    }

    private static bool OperationArrived(JsonObject operation)
    {
        var detail = Object(operation["detail"]);
        return Text(operation["key"]) == "travel.wait_arrival" && ViewState(Text(operation["state"])) == "completed" &&
            Flag(detail["arrival_confirmed"]) && Text(detail["arrival_status"], "arrived") == "arrived";
    }

    private static bool TravelArrived(JsonObject travel)
    {
        if (travel["success"]?.GetValueKind() != JsonValueKind.True ||
            Text(travel["status"]) is "blocked" or "failed" or "cancelled") return false;
        var arrival = Text(travel["arrival_status"]);
        if (arrival.Length > 0) return arrival == "arrived";
        // Older completed travel receipts return the confirmed city page directly.
        return Object(travel["arrival"])["success"]?.GetValueKind() == JsonValueKind.True ||
               Text(travel["page_state"]) == "city_main" && Text(travel["status"]) is "ok" or "completed" or "arrived";
    }

    private void ConfirmVisit(City city, Segment? incoming)
    {
        RuntimeVisit = city.Index;
        RuntimeCityName = city.Name;
        RuntimeSegment = null;
        confirmedVisits.Add(city.Index);
        if (incoming?.FromVisit is { } previous)
            ConfirmPhase(Cities.Find(c => c.Index == previous), "travel");
        ConfirmPhase(city, "arrival");
        RuntimeActivity = new(city.Index, "arrival", "arrival", city.Role == "initial" ? "到达线路起点" : "到站已确认", "", "completed");

        static void ConfirmPhase(City? owner, string key)
        {
            if (owner?.Phases.Find(p => p.Key == key) is not { } phase) return;
            phase.State = "completed";
            phase.Observed = true;
        }
    }

    private static bool InCityPhase(string phase) => phase is "city_trade" or "carriage" or "sell" or "books" or "buy" or "final_sale" or
        "passenger_recruit" or "passenger_settlement" or "investment" or "cape_island_income" or
        "cape_island_garbage" or "cape_island_visit" or "trade_goods_investment" or
        "rubbish_recycling" or "sparkling_water" or "bento" or "fatigue_medicine" or "black_moon_local_purchase";

    private void RememberRuntimeActivity(JsonObject payload, string stage, string state, City? city,
        string phase, string checkpoint)
    {
        if (stage is "task" or "route" or "leg" || stage == "arrival" && !Failure(state) ||
            city != null && RuntimeVisit != city.Index && !(stage == "travel" && RuntimeSegment?.FromVisit == city.Index)) return;
        if (stage == "reposition" && RuntimeVisit != null) return;
        var data = Object(payload["data"]);
        var recovery = Object(data["recovery"]);
        var operation = Object(data["operation"]);
        var details = Object(operation["detail"]);
        var result = Object(data["result"]);
        var travel = Object(data["travel"]);
        var reportedReason = First(Text(data["reason"]), Text(result["reason"]), Text(travel["reason"]));
        if (state == "skipped" && UnavailablePhase(reportedReason)) return;
        var key = Text(operation["key"]);
        var recoveryStage = Text(recovery["stage"]);
        var at = First(Text(data["phase"]), Text(recovery["phase"]));
        var checkpointLabel = at switch
        {
            "pre_departure" => "离城前恢复检查",
            "arrival" or "post_arrival" => "到站后恢复检查",
            "pre_trade" => "交易前恢复检查",
            "fatigue_refresh" => "读取当前疲劳",
            "blocked_departure" => "出发受阻后恢复检查",
            _ => ""
        };
        var operationLabel = First(Text(operation["label"]), stage == "negotiation" ? Text(payload["operation"]) switch
        {
            "raise" => "抬价", "bargain" => "砍价", _ => ""
        } : "");
        var group = First(phase, stage);
        var label = First(operationLabel, stage == "arrival" && state == "blocked" ? "出发受阻" : "",
            recoveryStage.Length > 0 ? StageLabel(recoveryStage) : "",
            checkpointLabel, StageLabel(group));
        var detail = First(RuntimeText(Text(details["message"])), RuntimeText(Text(details["reason"])),
            RuntimeText(Text(Object(details["error"])["message"])), RuntimeText(Text(data["message"])), RuntimeText(reportedReason),
            operation["detail"] is JsonValue scalar ? RuntimeText(Text(scalar)) : "",
            operationLabel.Length > 0 && label != checkpointLabel ? checkpointLabel : "");
        var operationState = ViewState(First(Text(operation["state"]), Text(recovery["state"]), state));
        if (stage == "bento" && operation.Count == 0 && state == "completed" && Text(result["status"]) == "skipped")
            operationState = "skipped";
        if (operation.Count == 0 && operationState == "completed" && RuntimeActivity is { } active &&
            active.Visit == city?.Index && active.Phase == group && active.Key != group)
        {
            RuntimeActivity = active with { Detail = First(detail, active.Detail), State = operationState };
            return;
        }
        detail = First(detail, key switch
        {
            "buy.selection" => "核对计划采购的商品",
            "buy.confirming" => "确认已购买的商品与结算结果",
            "sell.selection" => "核对需要售出的货物",
            "sell.confirming" => "核实交易是否已经结算",
            _ => ""
        });
        RuntimeActivity = new(city?.Index, group, First(key, checkpoint, recoveryStage, group), label,
            detail == label ? "" : detail, operationState);
    }

    internal static bool UnavailablePhase(string reason) =>
        reason is "disabled" or "not_applicable" or "empty_selection" or "not_selected" or "not_destination" or
        "fatigue_medicine_not_allowed";

    internal static string RuntimeText(string text)
    {
        var translated = text switch
        {
            "book_budget_exhausted" or "total_book_budget" => "本趟进货书额度已用完",
            "already_full_without_books" => "已有足够货物装满货舱",
            "global_book_allocation" => "本趟进货书已分配给其他站点",
            "no_goods_planned" or "no_profitable_goods" => "本站没有计划采购的货物",
            "no_profitable_products_transition" => "本站没有符合收益条件的商品",
            "navigation_only" => "本路段只安排前往下一站",
            "below_start_threshold" or "estimate_at_or_below_start_threshold" => "当前疲劳未达到恢复条件",
            "no_rest_in_city" => "本站没有可用的休息点",
            "no_available_meals" => "没有可用便当",
            "water_failed" or "sparkling_water_not_completed" => "饮用气泡水未取得完成回执",
            "sparkling_water_capture_failed" => "未能读取气泡水界面",
            "sparkling_water_fatigue_not_decreased" => "饮用后未确认疲劳下降",
            "not_planned_stop" => "本次没有安排在本站恢复",
            "not_destination" => "本站不是这批乘客的目的地",
            "not_selected" => "本站未入选",
            "fatigue_medicine_limit_reached" => "已用完本趟疲劳药额度",
            "batch_onboard" => "客舱已有乘客",
            "no_cargo" or "empty_cargo" => "没有可出售的货物",
            "empty_selection" => "未选择要采购的商品",
            "disabled" => "未启用",
            "not_applicable" => "本站不适用",
            "no_plan" or "no_profitable_route" or "no_positive_profit_route" => "没有可执行的盈利路线",
            "jiaozi_no_route" => "没有可完成的交子路线，请检查行情、疲劳和终点。",
            "jiaozi_market_unavailable" => "武林源行情不可用，请检查开放时间并刷新行情。",
            "jiaozi_invalid_order" or "jiaozi_order_incomplete" => "交子货单不符合当前策略，未提交购买。",
            "jiaozi_purchase_unconfirmed" or "jiaozi_sale_unconfirmed" => "交易结果未确认，已停止。请核对货舱和交易记录。",
            "jiaozi_return_sale" => "带货返程赚取铁盟币",
            "jiaozi_delivery" => "运往武林源赚取交子",
            "fixed_start_mismatch" => "当前城市与固定线路起点不符",
            "fixed_route_infeasible" => "固定线路在本次条件下无法执行",
            "arrival_requirements_unmet" => "现有路线无法满足指定的到站要求",
            "rubbish_recycling_unreachable" => "现有路线无法到达所需的回收站点",
            "fatigue_recovery_required" => "需要先恢复疲劳",
            "trailer_submission_requires_review" => "请核实拖车提交结果",
            "trailer_departure_unconfirmed" => "未能确认拖车出发",
            _ => PassengerReason(text)
        };
        return translated == text && text.Contains('_') && text.All(c => char.IsAsciiLetterOrDigit(c) || c == '_')
            ? "" : translated;
    }

    internal void ApplyResult(JsonObject data)
    {
        if (Cid.Length > 0 && Text(data["cid"]) is { Length: > 0 } incoming && incoming != Cid) return;
        if (data["trade_summary"] is not JsonObject summary) return;
        cachedTree = null;
        var recycling = Text(Summary["rubbish_recycling_status"]);
        var recyclingPlan = Summary["rubbish_recycling_plan"]?.DeepClone();
        foreach (var (key, value) in summary)
        {
            if (value == null && key is ("sparkling_water_plan" or "sparkling_water")) continue;
            Summary[key] = value?.DeepClone();
        }
        if (recyclingPlan != null && summary["rubbish_recycling_plan"] == null)
            Summary["rubbish_recycling_plan"] = recyclingPlan;
        if (recycling is "sold" or "empty" && Text(summary["rubbish_recycling_status"]) is not ("sold" or "empty"))
            Summary["rubbish_recycling_status"] = recycling;
        var segmented = summary["committed_segment"] is JsonObject || Integer(summary["visit_offset"]) >= 0;
        if ((segmented || !HasPlan && FrozenState.Length == 0) && summary["route"] is JsonArray route)
        {
            var previousCities = Cities;
            Route = (JsonArray)route.DeepClone();
            explicitPlan = summary["city_visits"] is JsonArray { Count: > 0 } schedule &&
                (!segmented || schedule.Count == route.Count + 1);
            Cities = explicitPlan ? ReadCities(summary["city_visits"]) : InferCities(Route);
            if (segmented)
            {
                var offset = Int(summary["visit_offset"]);
                for (var i = 0; i < Cities.Count && i < previousCities.Count && i <= offset; i++)
                {
                    if (Cities[i].Index != previousCities[i].Index || Cities[i].Name != previousCities[i].Name) break;
                    Cities[i] = previousCities[i];
                }
                if (Flag(summary["success"]) && offset == route.Count && offset > 0 && offset < Cities.Count)
                {
                    foreach (var city in Cities.Take((int)offset + 1)) confirmedVisits.Add(city.Index);
                    RuntimeVisit = Cities[(int)offset].Index;
                    RuntimeCityName = Cities[(int)offset].Name;
                    RuntimeSegment = null;
                }
            }
            HasPlan = true;
            PlanAdopted = Route.Count > 0;
        }
        HasPlan |= Text(summary["planning_status"]) == "rubbish_recycling_unreachable";
        PlanChanged = true;
    }

    internal void Complete()
    {
        if (FrozenState.Length > 0) return;
        cachedTree = null;
        taskSucceeded = true;
        State = "completed";
        Preparation.State = "completed";
        if (!explicitPlan)
            foreach (var phase in Cities.SelectMany(c => c.Phases).Where(p => p.State == "waiting"))
                phase.State = "skipped";
        ActiveCity = Cities.LastOrDefault()?.Index;
        ActivePhase = "";
    }

    internal void StopActive(string state, string detail)
    {
        if (taskSucceeded) return;
        if (FrozenState is "failed" or "cancelled" or "stopped") return;
        if (FrozenState == "stopping" && state is ("blocked" or "waiting_confirmation" or "awaiting_confirmation")) return;
        if (FrozenState.Length == 0 && Failure(state) &&
            (Stage is "task" or "route" || treeFacts.TryGetValue(treeFocus, out var current) && current.State == "completed"))
        {
            treeFocus = FinishId;
            terminalTreeDetail = detail;
        }
        FrozenState = state;
        cachedTree = null;
        State = state;
        var phase = Cities.FirstOrDefault(x => x.Index == ActiveCity)?.Phases.Find(p => p.Key == ActivePhase);
        if (ActivePhase == "reposition") phase = Position;
        if (phase == null && Preparation.State is "waiting" or "running" or "stopping") phase = Preparation;
        if (phase != null && phase.State is not ("completed" or "skipped"))
        {
            phase.State = state;
            phase.Detail = First(detail, phase.Detail);
        }
    }

    internal static string LegScope(JsonObject summary, int index, bool preview = false)
    {
        var offset = Int(summary["visit_offset"]);
        if (index < offset) return "已完成";
        if (summary["committed_segment"] is not JsonObject segment) return "";
        if (index >= offset + Int(segment["leg_count"])) return "后续预览";
        return preview || Flag(summary["preview"]) || Text(summary["request_kind"]) == "preview" ? "首段试算" : "本段";
    }

    internal static string Formation(JsonObject summary)
    {
        if (summary["committed_segment"]?["mounted"] is not JsonObject mounted) return "";
        return string.Join("、", mounted.Where(pair => Int(pair.Value) > 0).Select(pair => $"{pair.Key} × {Int(pair.Value)}"));
    }

    internal static bool IsJiaozi(JsonObject data) =>
        Text(data["trade_mode"]) == "jiaozi" || data["expected_jiaozi_net"] != null;

    internal static bool IsEmptyReturn(JsonObject data) =>
        IsJiaozi(data) && Flag(data["allow_empty_return"], data["expected_jiaozi_net"] != null);

    // The segment ledger also emits zero passenger revenue on freight-only runs.
    internal static bool IncludesPassenger(JsonObject data) =>
        (data["passenger"] is JsonObject { Count: > 0 } passenger && Flag(passenger["enabled"], true)) ||
        (decimal.TryParse(Text(data["expected_passenger_revenue"]), NumberStyles.Float, CultureInfo.InvariantCulture, out var fare) && fare != 0);

    internal static string JiaoziIncome(JsonObject data) =>
        decimal.TryParse(Text(data["expected_jiaozi_net"]), NumberStyles.Float, CultureInfo.InvariantCulture, out var amount)
            ? $"预计税后交子收入 {amount:#,0.##}" : "预计税后交子收入 —";

    internal static string JiaoziLegLabel(JsonObject leg, bool loaded) =>
        Text(leg["from_city_id"]) == "21" ? (loaded ? "带货返程" : "空返") :
            loaded ? "运往武林源" : "调位";

    internal static string EstimateNote(JsonObject summary)
    {
        var unpriced = Int(summary["unpriced_freight_sale_count"]);
        if (unpriced > 0) return $"预计收益为已计价小计，另有 {unpriced} 笔货运销售未计价。";
        return Text(summary["expected_profit_estimate_status"]) == "incomplete" ? "预计收益为已计价小计。" : "";
    }

    internal static string PlannedWater(JsonObject summary)
    {
        if (summary["sparkling_water_plan"]?["route_plan"] is not JsonObject plan || !Flag(plan["enabled"], true)) return "";
        var city = Text(plan["city_name"]);
        var cups = Int(plan["drink_count"]);
        var station = Integer(plan["city_index"]) is >= 0 and var index ? $"第 {index + 1} 站（{city}）" : city;
        var text = Flag(plan["planned"]) && city.Length > 0 && cups > 0 ? $"预计在{station}喝 {cups} 杯" : Text(plan["reason"]) switch
        {
            "no_route" => "没有可执行的货运路线",
            "no_remaining_free_uses" => "免费次数已用尽",
            "no_eligible_rest_stop" => "路线内没有可喝水的休息区",
            "insufficient_fatigue" => "休息站的预计疲劳均不足 51",
            "fatigue_unavailable" => "缺少疲劳读数，暂无法选站",
            "free_uses_unavailable" => "缺少剩余免费次数，暂无法选站",
            "route_fatigue_unavailable" => "缺少路段疲劳数据，暂无法选站",
            _ => "本趟未安排喝水"
        };
        if (summary["sparkling_water"] is JsonObject water && Integer(water["completed_count"]) is >= 0 and var count)
        {
            text += $"，实际已喝 {count} 杯";
            var visited = Objects(water["visits"]).Where(v => Int(v["completed_count"]) > 0)
                .Select(v => Text(v["city_name"])).Where(name => name.Length > 0).Distinct().ToArray();
            if (visited.Length > 0 && !(visited.Length == 1 && visited[0] == city))
                text += $"（{string.Join("、", visited)}）";
        }
        return text;
    }

    internal string MarketWarning()
    {
        var source = Text(Summary["market_source"]);
        var fetched = First(Text(Summary["market_fetched_at"]), "未知");
        if (source == "mirror_fallback") return $"科伦巴行情更新失败，已使用蜜瓜转接。\nVPS 抓取时间：{fetched}";
        if (source == "mirror") return $"已使用蜜瓜转接行情。\nVPS 抓取时间：{fetched}";
        if (source != "fallback_cache") return "";
        var reason = First(Text(Summary["market_stale_reason"]), "未提供").Replace('\n', ' ');
        var headline = Flag(Summary["market_fallback_blocked"])
            ? "行情刷新失败，已停止货运；未使用历史行情继续操作。"
            : "行情刷新失败，本次使用历史行情；价格可能已过期，实际收益可能偏离计划。";
        return $"{headline}\n快照时间：{fetched}；失败原因：{reason[..Math.Min(reason.Length, 180)]}";
    }

    private void SetMarket(JsonObject data, string stage, string state)
    {
        var info = data["summary"] as JsonObject ?? data;
        var source = stage == "market" ? Text(data["source"]) : Text(info["market_source"]);
        if (source.Length == 0) return;
        Summary["market_source"] = source;
        Summary["market_fetched_at"] = stage == "market" ? Text(data["fetched_at"]) : Text(info["market_fetched_at"]);
        Summary["market_stale_reason"] = stage == "market" ? Text(data["stale_reason"]) : Text(info["market_stale_reason"]);
        Summary["market_fallback_blocked"] = stage == "market" ? Failure(state) : Flag(info["market_fallback_blocked"]);
    }

    private int? ResolveCity(JsonObject payload, string stage, string state)
    {
        if (Integer(payload["city_index"]) is { } city && city >= 0 && city <= int.MaxValue) return (int)city;
        if (Cities.Count == 0) return null;
        if (Integer(payload["leg_index"]) is not { } leg)
            return stage is "final_sale" or "bento" ? Cities[^1].Index : null;
        if (leg < 0 || leg >= int.MaxValue) return null;
        bool islandStop = stage is "investment" or "cape_island_income" or "cape_island_garbage" or "cape_island_visit";
        if (islandStop || !Failure(state) && stage is ("arrival" or "trade_goods_investment" or "rubbish_recycling")) leg++;
        return (int)Math.Min(leg, Cities[^1].Index);
    }

    private string ResolvePhase(JsonObject payload, string stage, string state, City? city)
    {
        if (city == null) return "";
        if (stage == "arrival" && Failure(state)) return "travel";
        if (explicitPlan && city.Phases.Exists(p => p.Key == stage)) return stage;
        return stage switch
        {
            "negotiation" when Text(payload["operation"]) == "raise" ||
                Text(Object(Object(payload["data"])["operation"])["key"]) == "negotiation.raise" =>
                city.Role == "terminal" ? "final_sale" : "sell",
            "negotiation" => "buy",
            "sell" when city.Index == Cities[^1].Index => "final_sale",
            _ => stage
        };
    }

    private static List<City> ReadCities(JsonNode? visits) => Objects(visits).Select((visit, index) => new City(
        (int)(Integer(visit["city_index"]) ?? index), First(Text(visit["city_name"]), Text(visit["city_id"]), $"城市 {index + 1}"),
        Text(visit["role"], "intermediate"), Objects(visit["phases"]).Where(x => Text(x["key"]).Length > 0)
            .Select(ReadPhase).ToList()))
        .OrderBy(city => city.Index).ToList();

    private static Phase ReadPhase(JsonObject source)
    {
        var state = Text(source["status"] ?? source["state"], "waiting");
        var reason = First(Text(source["reason"]), UnavailablePhase(state) ? state : "");
        if (UnavailablePhase(state)) state = "skipped";
        if (state is "planned" or "pending" or "queued") state = "waiting";
        return new Phase(Text(source["key"]), ViewState(state), reason);
    }

    private List<City> InferCities(JsonArray route)
    {
        var legs = Objects(route).ToArray();
        var cities = new List<City>();
        if (legs.Length == 0) return cities;
        bool recycle = Flag(inputs["auto_rubbish_recycling"], true) || Flag(inputs["require_rubbish_recycling"]);
        var islandActions = CapeIslandAction.Read(inputs["cape_island_actions"], inputs["cape_island_action"]);
        bool recycled = false;
        for (int index = 0; index <= legs.Length; index++)
        {
            var incoming = index > 0 ? legs[index - 1] : new JsonObject();
            var name = index == 0 ? Text(legs[0]["from_city"], "起点") : Text(incoming["to_city"], $"城市 {index + 1}");
            var role = index == 0 ? "initial" : index == legs.Length ? "terminal" : "intermediate";
            var id = Text(incoming["to_city_id"]);
            var key = Text(incoming["to_city_key"]);
            var phases = new List<Phase>();
            if (index > 0) phases.Add(new("arrival"));
            if (index > 0 && islandActions.Length > 0 && Flag(inputs["auto_cape_island_investment"], true)
                && (id == "11" || key == "cape_city" || name == "海角城"))
                phases.Add(new(islandActions.Length == 1 ? islandActions[0].Stage : "cape_island_visit"));
            if (index > 0 && recycle && !recycled &&
                (id is "7" or "14" || key is "wilderness_station" or "farstar_bridge" || name is "荒原站" or "远星大桥"))
            {
                phases.Add(new("rubbish_recycling"));
                recycled = true;
            }
            if (index > 0 && Flag(inputs["auto_trade_goods_investment"])) phases.Add(new("trade_goods_investment"));
            if (role != "terminal")
            {
                phases.Add(new("sell"));
                var buying = Keys(legs[index]["buy_products"]).Any();
                if (Integer(legs[index]["books_used"]) is { } books)
                    phases.Add(books > 0 ? new("books") : new("books", "skipped",
                        buying ? "global_book_allocation" : "no_goods_planned"));
                phases.Add(buying ? new("buy") : new("buy", "skipped", "本城无需购买"));
                phases.Add(new("travel"));
            }
            else
            {
                phases.Add(new("final_sale"));
                if (Flag(inputs["auto_bento"])) phases.Add(new("bento"));
            }
            cities.Add(new(index, name, role, phases));
        }
        return cities;
    }

    private void ApplyPassengerPlan(JsonNode? trips)
    {
        foreach (var phase in Cities.SelectMany(c => c.Phases)
                     .Where(p => p.Key is "passenger_recruit" or "passenger_settlement" && p.State == "waiting"))
        {
            phase.State = "skipped";
            phase.Detail = "客运安排已更新";
        }
        foreach (var trip in Objects(trips))
        foreach (var (key, indexKey) in new[] { ("passenger_recruit", "from_index"), ("passenger_settlement", "to_index") })
        {
            if (Cities.FirstOrDefault(c => c.Index == Integer(trip[indexKey])) is not { } city) continue;
            var phase = city.Phases.Find(p => p.Key == key) ?? InsertPhase(city, key);
            phase.PassengerScheduled = true;
            if (phase.State is not ("waiting" or "skipped")) continue;
            phase.State = "waiting";
            phase.Detail = $"{First(Text(trip["from_city"]), Text(trip["from_city_id"]), "?")} → {First(Text(trip["to_city"]), Text(trip["to_city_id"]), "?")}";
        }
    }

    private static Phase InsertPhase(City city, string key)
    {
        var phase = new Phase(key);
        var index = key switch
        {
            "passenger_settlement" when city.Phases.FirstOrDefault()?.Key == "arrival" => 1,
            "passenger_startup" => city.Phases.FindIndex(p => p.Key == "arrival") + 1,
            "books" => city.Phases.FindIndex(p => p.Key is "buy" or "travel"),
            "passenger_recruit" => city.Phases.FindIndex(p => p.Key == "travel"),
            "sparkling_water" or "bento" or "fatigue_medicine" => city.Phases.FindIndex(p => p.Key is "passenger_recruit" or "travel"),
            _ => -1
        };
        if (index < 0) index = city.Phases.Count;
        city.Phases.Insert(index, phase);
        return phase;
    }

    internal static string DestinationText(JsonObject? passenger)
    {
        var destination = passenger?["loaded_destination"];
        var name = destination is JsonObject obj ? First(Text(obj["city_name"]), Text(obj["to_city"]), Text(obj["name"]), Text(obj["city_id"])) : Text(destination);
        return name.Length == 0 ? "" : $"整批乘客前往 {name}";
    }

    private static string InvestmentDetail(JsonObject data, string state)
    {
        var detail = Message(data);
        if (detail.Length > 0) return detail;
        var evidence = Object(data["trade_goods_investment"] ?? data["result"]);
        var level = Text(evidence["target_level"] ?? data["target_level"]);
        return level.Length > 0 ? $"交易品投资 · 目标 {level} 级" : $"交易品投资 · {WorkflowView.StateLabel(state)}";
    }

    private static long? Integer(JsonNode? value) => value?.GetValueKind() == JsonValueKind.Number &&
        long.TryParse(value.ToJsonString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var number) ? number : null;

    private static string ViewState(string state) => state switch
    {
        "completed" or "success" => "completed",
        "skipped" or "blocked" or "cancelled" or "stopping" or "stopped" or "waiting_confirmation" or "awaiting_confirmation" or "waiting" => state,
        "failed" or "error" or "timeout" => "failed",
        _ => "running"
    };
}
