using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using Aura.Wpf;

internal static partial class ProgressIntegrity
{
    internal static void Check(string path)
    {
        var events = File.ReadLines(path).Select(line => JsonNode.Parse(line)!.AsObject())
            .Where(message => Str(message, "event") == "progress")
            .Select(message => message["data"]!.AsObject())
            .Where(envelope => Str(envelope["payload"], "schema") == "resonance_pc.trade_progress.v1")
            .ToList();
        // The plan's default is freight only. Missing historical settings do not imply passenger work.
        var taskStart = events.First(e => Is(e, "task", "started"));
        foreach (bool attached in new[] { false, true })
        {
            var initial = new FreightProgress(attached ? new JsonObject { ["auto_passenger"] = true } : new());
            Require(initial.Apply(taskStart.DeepClone().AsObject(), false), "task start rejected");
            var prep = Node(initial, "freight/preparation");
            Require(prep.Children.Any(n => n.Id.EndsWith("/passenger_startup", StringComparison.Ordinal)) == attached,
                "forecasted a passenger check for the wrong configuration");
        }
        CheckStartupPreparation(taskStart);
        var plans = events.Where(e => Is(e, "planning", "completed")).ToArray();
        var arrivals = events.Where(e => Is(e, "arrival", "completed")).ToArray();
        Require(plans.Length >= 2 && arrivals.Length == 2, "expected two planned revisions and a round trip");
        var start = Str(Payload(arrivals[0]), "from_city");
        var middle = Str(Payload(arrivals[0]), "to_city");
        Require(start != middle && Str(Payload(arrivals[1]), "to_city") == start, "trace must revisit its origin");

        CheckEventOwnership(events, start);
        CheckReplanning(events, plans[1], start, middle);
        CheckDeferredPassengerStartup(events, plans[1], middle);
        CheckTrailer(events, start, middle);
        CheckTrade(events, start);
        CheckFocusReceipts(events);
    }

    private static void CheckEventOwnership(List<JsonObject> events, string start)
    {
        var next = events.First(e => Is(e, "sparkling_water", "progress"));
        var model = Before(events, next);
        var before = JsonSerializer.Serialize(model.TreeSnapshot("running"));
        void Reject(JsonObject packet, string reason)
        {
            Require(!model.Apply(packet, false), $"accepted {reason}");
            Require(JsonSerializer.Serialize(model.TreeSnapshot("running")) == before, $"tree changed after {reason}");
        }
        var previous = events[events.IndexOf(next) - 1];
        Reject(Copy(previous), "duplicate sequence");
        Reject(Copy(events[0]), "out-of-order sequence");
        var wrongCid = Copy(next);
        wrongCid["cid"] = "other-freight-execution";
        Payload(wrongCid)["cid"] = "other-freight-execution";
        Reject(wrongCid, "unrelated execution CID");
        var stale = Copy(next);
        Data(stale)["route_revision"] = model.Revision - 1;
        Reject(stale, "previous route revision with a fresh sequence");
        var badCity = Copy(next);
        Payload(badCity)["current_city"] = start;
        Reject(badCity, "station name inconsistent with the visit index");
        var unknownVisit = Copy(next);
        Payload(unknownVisit)["city_index"] = model.Cities.Count + 1;
        Payload(unknownVisit)["state"] = "failed";
        Data(unknownVisit).Remove("operation");
        Reject(unknownVisit, "failure at a nonexistent visit");
        var badArrival = Copy(events.First(e => Is(e, "arrival", "completed")));
        SetSequence(badArrival, Sequence(next));
        Data(badArrival)["route_revision"] = model.Revision;
        Payload(badArrival)["city_index"] = 2;
        Reject(badArrival, "arrival assigned to the wrong visit");
        var priorLeg = Copy(events.First(e => Is(e, "travel", "started")));
        SetSequence(priorLeg, Sequence(next));
        Data(priorLeg)["route_revision"] = model.Revision;
        Reject(priorLeg, "delayed departure from a station already left");
        Require(model.Apply(next, false), "rejected packets consumed the correct packet's sequence");
        var active = model.TreeSnapshot("running").ActiveNodeId;
        Require(active.EndsWith("/sparkling_water/consume", StringComparison.Ordinal), "focus missed the accepted cup event");
    }

    private static void CheckDeferredPassengerStartup(List<JsonObject> events, JsonObject nextPlan, string city)
    {
        var model = Before(events, nextPlan);
        var observed = Copy(nextPlan);
        var payload = Payload(observed);
        payload["stage"] = "passenger_startup";
        payload["state"] = "completed";
        payload["city_index"] = 1;
        payload["current_city"] = city;
        payload["data"] = new JsonObject { ["route_revision"] = model.Revision,
            ["passenger"] = new JsonObject { ["status"] = "active", ["activation_visit_index"] = 1 } };
        var revision = model.Revision;
        var startupId = $"freight/visit/1/{city}/passenger_startup";
        Require(model.Apply(observed, false) && Node(model, startupId).State == "completed",
            "deferred passenger startup did not attach to its arrival visit");
        Require(model.Revision == revision, "passenger startup advanced the route revision");
        var children = Node(model, $"freight/visit/1/{city}").Children.Select(node => node.Id).ToList();
        var arrivalOffset = children.FindIndex(id => id.EndsWith("/arrival", StringComparison.Ordinal));
        var saleOffset = children.FindIndex(id => id.EndsWith("/sell", StringComparison.Ordinal));
        Require(arrivalOffset >= 0 && arrivalOffset < children.IndexOf(startupId) && children.IndexOf(startupId) < saleOffset,
            "passenger startup must be between arrival and sale in the station tree");

        var replan = Copy(nextPlan);
        SetSequence(replan, Sequence(observed) + 1);
        Require(model.Apply(replan, false) && Node(model, startupId).State == "completed",
            "new route revision lost the confirmed passenger startup step");
    }

    private static void CheckReplanning(List<JsonObject> events, JsonObject secondPlan, string start, string middle)
    {
        var left = $"freight/visit/0/{start}";
        var current = $"freight/visit/1/{middle}";
        var returning = $"freight/visit/2/{start}";
        var recruit = left + "/passenger_recruit/receipt";
        var settled = current + "/passenger_settlement/receipt";
        var leg = $"freight/leg/0/{start}/{middle}";
        var model = Before(events, secondPlan);
        var signature = new[] { recruit, settled, leg + "/travel.wait_arrival" }.Select(id =>
        {
            var node = Node(model, id);
            Require(node.State == "completed", "missing executed prefix " + id);
            return (node.Id, node.State, node.Detail, node.Branch);
        }).ToArray();

        var departure = Node(model, leg).Branch;
        // Some backends return the full replacement itinerary without the committed-segment metadata.
        var changed = Copy(secondPlan);
        var data = Data(changed);
        const string replacement = "新终点";
        data["route"]![1]!["to_city"] = replacement;
        data["city_visits"]![2]!["city_name"] = replacement;
        foreach (var name in new[] { "committed_segment", "visit_offset", "provisional_route", "completed_route" })
        {
            data.Remove(name);
            data["summary"]!.AsObject().Remove(name);
        }
        Require(model.Apply(changed, false), "full-route replan rejected");
        Require(model.RuntimeVisit == 1 && model.ConfirmedVisits.SetEquals([0, 1]), "replan moved or reset the train");
        Require(Node(model, leg).State == "completed" && Node(model, leg).Branch == departure, "replan lost the actual departure");
        foreach (var observed in signature)
        {
            var node = Node(model, observed.Id);
            Require((node.Id, node.State, node.Detail, node.Branch) == observed, "replan lost an observed receipt or leg " + node.Id);
        }
        Require(Find(model, returning) == null && Node(model, $"freight/visit/2/{replacement}").State is "waiting" or "preview",
            "replan retained the discarded destination or marked its replacement as visited");

        // Consume the unchanged real round trip independently, including its committed-segment replan.
        var roundTrip = Before(events);
        Require(roundTrip.ConfirmedVisits.SetEquals([0, 1, 2]), "return trip collapsed two separate visits to the origin");
        Require(Node(roundTrip, recruit).State == "completed" && Node(roundTrip, settled).State == "completed" &&
            Node(roundTrip, returning + "/arrival").State == "completed", "round trip lost station receipts");
        Require(Find(roundTrip, returning + "/passenger_recruit/receipt") == null, "repeated station inherited its first visit's recruitment");
        var sale = returning + "/final_sale";
        Require(Node(roundTrip, sale + "/sell.confirming").State == "completed", "confirmed final sale was lost");
        var finalSale = events.Single(e => Is(e, "final_sale", "completed"));
        var empty = Copy(finalSale);
        Data(empty)["final_sale"]!["sell"] = new JsonObject
        {
            ["success"] = true, ["sold_confirmed"] = false, ["sell_result"] = "empty_cargo",
            ["selection"] = new JsonObject { ["status"] = "empty_cargo" }
        };
        var emptyTrip = Before(events, finalSale);
        Require(emptyTrip.Apply(empty, false), "empty cargo receipt rejected");
        foreach (var later in events.Skip(events.IndexOf(finalSale) + 1)) emptyTrip.Apply(later, false);
        Require(Node(emptyTrip, sale).State == "skipped" && Node(emptyTrip, sale + "/sell.confirming").State == "skipped",
            "end-of-route empty cargo appeared as a confirmed sale");
    }

    private static void CheckTrailer(List<JsonObject> events, string start, string middle)
    {
        var gate = events.First(e => Str(Data(e)["operation"]?["detail"], "gate_state") == "confirm_clicked");
        var model = Before(events, gate);
        var leg = $"freight/leg/0/{start}/{middle}";
        Require(Node(model, leg).Branch == "", "planned departure method already selected");
        var sequence = Sequence(gate);
        JsonObject Trailer(string state, JsonObject detail)
        {
            var packet = Copy(gate);
            SetSequence(packet, sequence++);
            Data(packet)["operation"] = Operation("travel.trailer", state, detail);
            return packet;
        }
        Require(model.Apply(Trailer("started", new()), false), "trailer request rejected");
        Require(Node(model, leg).Branch?.Contains("拖车") == true && model.RuntimeSegment?.DepartureConfirmed != true,
            "request must be shown at the leg without confirming departure");
        Require(model.Apply(Trailer("skipped", new() { ["reason"] = "quota_exhausted" }), false), "trailer fallback rejected");
        var fallback = Node(model, leg).Branch;
        Require(fallback?.Contains("拖车") == true && fallback.Contains("普通") &&
            Node(model, leg + "/travel.trailer").State == "skipped", "fallback missing on the owning leg");
        var until = events.First(e => Is(e, "arrival", "completed"));
        foreach (var real in events.Skip(events.IndexOf(gate)).TakeWhile(e => Sequence(e) <= Sequence(until)))
        {
            var packet = Copy(real);
            SetSequence(packet, sequence++);
            model.Apply(packet, false);
        }
        var arrived = Node(model, leg);
        Require(arrived.State == "completed" && arrived.Branch == fallback, "ordinary departure overwrote its trailer fallback history");
    }

    private static void CheckTrade(List<JsonObject> events, string start)
    {
        var firstLeg = events.First(e => Is(e, "leg", "started"));
        var model = Before(events, firstLeg);
        var sequence = Sequence(firstLeg);
        var buy = $"freight/visit/0/{start}/buy";
        const string product = "红茶";
        void Send(string state, JsonObject detail)
        {
            var packet = Copy(firstLeg);
            var payload = Payload(packet);
            payload["stage"] = "buy";
            payload["state"] = state;
            SetSequence(packet, sequence++);
            detail["route_revision"] = model.Revision;
            payload["data"] = detail;
            Require(model.Apply(packet, false), "buy observation rejected");
        }
        void Observe(string key, JsonObject detail) =>
            Send("progress", new() { ["operation"] = Operation(key, "completed", detail) });

        Observe("buy.selection", new() { ["selected_products"] = new JsonArray(product) });
        var selection = Node(model, buy + "/buy.selection");
        Require(selection.State == "completed" && selection.Detail.Contains(product), "selected product missing from the selection");
        Require(Node(model, buy).State != "completed" && Find(model, buy + "/buy.confirming") == null,
            "selection alone created a completed purchase");
        Observe("buy.confirming", new() { ["bought_confirmed"] = false });
        Require(Node(model, buy + "/buy.confirming").State == "unconfirmed", "unconfirmed operation appeared purchased");
        Send("completed", new() { ["bought"] = false });
        Require(Node(model, buy).State == "unconfirmed", "an empty purchase appeared complete");

        model = Before(events, firstLeg);
        Observe("buy.confirming", new() { ["bought_confirmed"] = true });
        Send("completed", new() { ["bought"] = true });
        Require(Node(model, buy).State == "completed" && Node(model, buy + "/buy.confirming").State == "completed",
            "explicit purchase confirmation did not settle the purchase");
    }

    private static FreightProgress Before(List<JsonObject> events, JsonObject? end = null)
    {
        var model = new FreightProgress(new JsonObject());
        foreach (var envelope in events.TakeWhile(e => !ReferenceEquals(e, end))) model.Apply(envelope, false);
        return model;
    }

    private static JsonObject Operation(string key, string state, JsonObject detail) =>
        new() { ["key"] = key, ["label"] = key, ["state"] = state, ["detail"] = detail };
    private static JsonObject Copy(JsonObject envelope) => envelope.DeepClone().AsObject();
    private static JsonObject Payload(JsonObject envelope) => envelope["payload"]!.AsObject();
    private static JsonObject Data(JsonObject envelope) => Payload(envelope)["data"]!.AsObject();
    private static string Str(JsonNode? node, string key) => (string?)node?[key] ?? "";
    private static long Sequence(JsonObject envelope) => (long)Payload(envelope)["sequence"]!;
    private static void SetSequence(JsonObject envelope, long value) => Payload(envelope)["sequence"] = value;
    private static bool Is(JsonObject envelope, string stage, string state) =>
        Str(Payload(envelope), "stage") == stage && Str(Payload(envelope), "state") == state;

    private static IEnumerable<ProgressTreeNode> Descendants(IEnumerable<ProgressTreeNode> nodes)
    {
        foreach (var node in nodes)
        {
            yield return node;
            foreach (var child in Descendants(node.Children)) yield return child;
        }
    }
    private static ProgressTreeNode? Find(FreightProgress model, string id) =>
        Descendants(model.TreeSnapshot("running").Nodes).SingleOrDefault(node => node.Id == id);
    private static ProgressTreeNode Node(FreightProgress model, string id) =>
        Find(model, id) ?? throw new InvalidOperationException("missing progress node " + id);
    private static void Require(bool condition, string error)
    {
        if (!condition) throw new InvalidOperationException(error);
    }
}
