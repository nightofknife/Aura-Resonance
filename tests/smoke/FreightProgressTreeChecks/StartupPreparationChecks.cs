using System.Reflection;
using System.Text.Json.Nodes;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class ProgressIntegrity
{
    private const string PreparationPrefix = "freight/preparation/";

    private static void CheckStartupPreparation(JsonObject taskStart)
    {
        // Use the DesktopHost envelope from the real replay. These optional stage/state pairs
        // and receipt messages are those published by auto_cycle_trade_flow.
        JsonObject Packet(string stage, string state, int sequence, string? message = null, string kind = "run")
        {
            var packet = Copy(taskStart);
            var payload = Payload(packet);
            payload["stage"] = stage;
            payload["state"] = state;
            payload["request_kind"] = kind;
            SetSequence(packet, sequence);
            if (message != null) Data(packet)["message"] = message;
            return packet;
        }
        void Send(FreightProgress model, string stage, string state, int sequence, string? message = null, string kind = "run") =>
            Require(model.Apply(Packet(stage, state, sequence, message, kind), false), $"rejected {kind} {stage}.{state}");
        static JsonObject Selected() => new() { ["startup_refresh"] = new JsonArray("cargo", "passenger", "carriages") };
        static void Order(FreightProgress model, params string[] expected)
        {
            var actual = Node(model, "freight/preparation").Children.Select(node => node.Id).ToArray();
            Require(actual.SequenceEqual(expected.Select(key => PreparationPrefix + key)),
                "incorrect preparation order: " + string.Join(", ", actual));
        }
        static void Focus(FreightProgress model, string stage, string state, string action, string? receipt = null)
        {
            var tree = model.TreeSnapshot("running");
            var node = Node(model, PreparationPrefix + stage);
            var summary = tree.FreightSummary ?? throw new InvalidOperationException("missing preparation summary");
            Require(tree.ActiveNodeId == node.Id && node.State == state && summary.State == state &&
                summary.Action.Contains(action), $"incorrect {stage} focus or summary: {summary}");
            if (receipt != null)
                Require(node.Detail.Contains(receipt) && (summary.Evidence.Contains(receipt) || summary.Detail.Contains(receipt)),
                    $"missing {stage} receipt in node or summary: {receipt}");
        }

        string[] all = ["startup_profile", "passenger_startup", "carriages", "target", "city", "market", "planning"];
        var direct = new FreightProgress(Selected());
        Send(direct, "task", "started", 1);
        Order(direct, all);
        Require(Node(direct, "freight/preparation").Children.All(n => n.State == "waiting"),
            "optional preparation received credit before any receipt");
        Send(direct, "startup_profile", "started", 2);
        Focus(direct, "startup_profile", "running", "个人数据");
        const string cargo = "货舱容量 420";
        Send(direct, "startup_profile", "completed", 3, cargo);
        Focus(direct, "startup_profile", "completed", "个人数据", cargo);
        Send(direct, "passenger_startup", "completed", 4, "已占座位 0/64");
        const string stock = "已挂 6 节，车库 3/12 节";
        Send(direct, "carriages", "completed", 5, stock);
        Focus(direct, "carriages", "completed", "车厢", stock);
        Send(direct, "target", "started", 6);
        Order(direct, all);
        Require(Node(direct, PreparationPrefix + "startup_profile").Detail.Contains(cargo) &&
            Node(direct, PreparationPrefix + "carriages").Detail.Contains(stock), "moving on discarded the startup receipts");

        string[] basic = ["target", "city", "market", "planning"];
        var disabled = new FreightProgress(new() { ["startup_refresh"] = new JsonArray() });
        Send(disabled, "task", "started", 1);
        Order(disabled, basic);
        // A preflight can deliver the inventory receipt directly, even with no selected startup settings.
        Send(disabled, "carriages", "completed", 2, stock);
        Order(disabled, "carriages", "target", "city", "market", "planning");
        Focus(disabled, "carriages", "completed", "车厢", stock);

        var missing = new FreightProgress(Selected());
        Send(missing, "task", "started", 1);
        Send(missing, "target", "started", 2);
        foreach (var key in new[] { "startup_profile", "passenger_startup", "carriages" })
            Require(Node(missing, PreparationPrefix + key).State == "unconfirmed", $"{key} had no receipt");
        Focus(missing, "target", "running", "窗口");

        // Legacy direct calls omit startup_refresh entirely. An explicitly empty selector still
        // allows enabled recovery features to require current fatigue and water readings.
        var legacy = new FreightProgress(new() { ["auto_sparkling_water"] = true });
        Send(legacy, "task", "started", 1);
        Order(legacy, basic);
        var water = new FreightProgress(new() { ["startup_refresh"] = new JsonArray(), ["auto_sparkling_water"] = true });
        Send(water, "task", "started", 1);
        Order(water, "startup_profile", "target", "city", "market", "planning");

        // The WPF projection consumes the snapshot's presence. Its counts are unconfirmed until the runner emits its receipt.
        var cachedInputs = new JsonObject
        {
            ["startup_refresh"] = new JsonArray("cargo"),
            ["recovery_snapshot"] = new JsonObject
            {
                ["metadata"] = new JsonObject { ["persisted"] = true },
                ["status"] = new JsonObject { ["cargo"] = new JsonObject { ["current"] = 20, ["max"] = 420 } }
            },
            ["preflight_carriage_snapshot"] = JsonNode.Parse("""
                {
                    "success": true, "page_state": "city_main", "total_carriages": 6, "train_capacity": 12,
                    "carriage_counts": {"车长室":1,"护卫队车厢":0,"基础客厢":0,"标准客厢":0,"轻型货厢":0,"标准货厢":5,"重型货厢":0,"武装车厢":0,"采矿车厢":0},
                    "garage_counts": {"车长室":0,"护卫队车厢":0,"基础客厢":0,"标准客厢":0,"轻型货厢":0,"标准货厢":3,"重型货厢":0,"武装车厢":0,"采矿车厢":0},
                    "garage_used": 3, "garage_capacity": 12
                }
                """)
        };
        var preflight = new FreightProgress(cachedInputs);
        Send(preflight, "task", "started", 1);
        Order(preflight, "carriages", "target", "city", "market", "planning");
        Require(Node(preflight, PreparationPrefix + "carriages").State == "waiting", "inputs alone confirmed a carriage count");
        // A pool limits formation choices. It does not itself request a fresh inventory.
        var pool = new FreightProgress(new() { ["carriage_pool"] = new JsonObject { ["标准货厢"] = 2 } });
        Send(pool, "task", "started", 1);
        Order(pool, basic);
        var passengers = new FreightProgress(new()
        {
            ["auto_passenger"] = true, ["carriage_pool"] = new JsonObject { ["标准货厢"] = 2 }
        });
        Send(passengers, "task", "started", 1);
        Order(passengers, "passenger_startup", "carriages", "target", "city", "market", "planning");

        // Desktop profile refresh runs in its own workflow step. Inventory is selected separately.
        var desktop = new FreightProgress(new() { ["startup_refresh"] = new JsonArray("cargo") }, desktopPreflight: true);
        Send(desktop, "task", "started", 1);
        Order(desktop, basic);
        Send(desktop, "startup_profile", "completed", 2, cargo);
        Focus(desktop, "startup_profile", "completed", "个人数据", cargo);
        Order(desktop, "startup_profile", "target", "city", "market", "planning");
        var withInventory = new FreightProgress(new() { ["startup_refresh"] = new JsonArray("cargo", "carriages") },
            desktopPreflight: true);
        Send(withInventory, "task", "started", 1);
        Order(withInventory, "carriages", "target", "city", "market", "planning");

        var preview = new FreightProgress(Selected(), desktopPreflight: true);
        Send(preview, "task", "started", 1, kind: "preview");
        Order(preview, "market", "planning");
        Send(preview, "market", "started", 2, kind: "preview");
        Focus(preview, "market", "running", "市场");
        Send(preview, "market", "completed", 3, kind: "preview");
        Send(preview, "planning", "started", 4, kind: "preview");
        Order(preview, "market", "planning");
        Focus(preview, "planning", "running", "规划");
        CheckWorkflowStartup(taskStart);
    }

    private static void CheckWorkflowStartup(JsonObject taskStart)
    {
        var session = new DesktopSession(Environment.CurrentDirectory, Dispatcher.CurrentDispatcher);
        var workflow = new WorkflowView(session);
        var errors = new List<string>();
        session.ErrorReported += (source, error) => errors.Add(source + " " + error.Message);
        var publish = typeof(DesktopSession).GetMethod("Publish", BindingFlags.Instance | BindingFlags.NonPublic)!;
        void Publish(string name, JsonObject data) =>
            publish.Invoke(session, [new JsonObject { ["event"] = name, ["data"] = data }]);
        var workflowId = Str(taskStart, "workflow_id");
        void Step(string id, string state, string cid = "", string detail = "", string? owner = null)
        {
            bool profile = id == "refresh_recovery";
            Publish("workflow_step", new JsonObject
            {
                ["id"] = id, ["step"] = id, ["state"] = state, ["detail"] = detail,
                ["workflow_id"] = owner ?? workflowId, ["cid"] = cid, ["parent"] = profile ? "trade" : "",
                ["task_ref"] = profile ? "tasks:player_data_pc.yaml:player_data_refresh" :
                    id == "trade" ? Str(taskStart, "task_ref") : ""
            });
        }
        FreightProgress Current() => workflow.CaptureRuntimeStatus()?.Freight ??
            throw new InvalidOperationException("the workflow did not expose its freight preparation");
        const string id = "freight/preparation/startup_profile";
        const string profileCid = "profile-preflight";
        const string receipt = "货运前数据已刷新：货舱容量 420，数据已保存（CID: profile-preflight）";
        Step("workflow", "running");
        Step("trade", "waiting");
        var beforeProfile = workflow.RuntimeFreightRevision;
        Step("refresh_recovery", "running", profileCid, "正在执行货运前数据刷新");
        var snapshot = Current().TreeSnapshot("running");
        var startedRevision = workflow.RuntimeFreightRevision;
        Require(startedRevision > beforeProfile && snapshot.ActiveNodeId == id && snapshot.FreightSummary is { State: "running" } running &&
            running.Action.Contains("个人数据"), "the external profile task did not focus the preparation node");

        Step("refresh_recovery", "success", profileCid, receipt, owner: "another-workflow");
        Step("refresh_recovery", "success", "another-profile-cid", receipt);
        Require(workflow.RuntimeFreightRevision == startedRevision && Node(Current(), id).State == "running",
            "a receipt owned by another workflow or task confirmed or redrew the profile");
        Step("refresh_recovery", "success", profileCid, receipt);
        snapshot = Current().TreeSnapshot("running");
        Require(workflow.RuntimeFreightRevision > startedRevision && snapshot.ActiveNodeId == id &&
            snapshot.FreightSummary is { State: "completed" } complete &&
            complete.Evidence.Contains("货舱容量 420"), "missing confirmed external profile evidence in the summary");

        Step("trade", "running", Str(taskStart, "cid"));
        Publish("progress", Copy(taskStart));
        var children = Node(Current(), "freight/preparation").Children;
        Require(children.First().Id == id && children.Count(n => n.Id == id) == 1 &&
            children.First().State == "completed" && children.First().Detail.Contains("货舱容量 420"),
            "the trade handoff repeated or discarded the external profile receipt");
        Require(children.All(n => n.Id != PreparationPrefix + "carriages"),
            "profile refresh implicitly requested an inventory without passenger service or a selected inventory");
        Require(errors.Count == 0, "desktop rejected the preparation replay: " + string.Join(", ", errors));
    }
}
