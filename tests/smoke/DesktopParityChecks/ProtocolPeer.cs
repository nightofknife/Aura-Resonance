using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

internal static class ProtocolPeer
{
    private const string Storage = "AURA_DESKTOP_PARITY_ARTIFACTS";
    internal static string Journal => Path.Combine(Environment.GetEnvironmentVariable(Storage)!, "requests.jsonl");

    internal static void SetDirectory(string path) => Environment.SetEnvironmentVariable(Storage, path);

    // Run as DesktopSession's child over its real pipes. Only this process answers action requests.
    internal static void Run()
    {
        Console.InputEncoding = Console.OutputEncoding = new UTF8Encoding(false);
        var trade = new JsonObject { ["trade_mode"] = "free", ["available_city_ids"] = new JsonArray("1", "8"),
            ["start_city_id"] = "1", ["arrival_timeout_seconds"] = 1200 };
        var sections = new JsonObject {
            ["workflow"] = new JsonObject { ["task_order"] = new JsonArray("rewards", "trade", "battle", "startup", "close"),
                ["enabled"] = new JsonArray("rewards", "trade"), ["reward_components"] = new JsonArray("commission_dispatch") },
            ["game"] = new JsonObject { ["launch_if_not_running"] = false },
            ["trade"] = trade, ["trade_preview"] = trade.DeepClone(), ["tools"] = new JsonObject(),
            ["market_proxy"] = new JsonObject(), ["battle"] = new JsonObject(),
            ["settings"] = new JsonObject { ["close_on_failure"] = false, ["target_executable_path"] = @"C:\Parity\Client.exe" }
        };
        var active = new JsonObject();
        bool cancelRequested = false;
        bool rejectNextSave = false;
        int runNumber = 0;
        JsonObject State()
        {
            var state = (JsonObject)active.DeepClone();
            state["busy"] = active.Count > 0;
            state["workflow_active"] = active.ContainsKey("workflow_id");
            state["stopping"] = cancelRequested;
            state["tasks"] = new JsonArray();
            state["parity_peer"] = true;
            return state;
        }

        static void Send(object packet) { Console.WriteLine(JsonSerializer.Serialize(packet)); Console.Out.Flush(); }
        static void Event(string name, object data) => Send(new { @event = name, data });
        while (Console.ReadLine() is { } line)
        {
            var request = JsonNode.Parse(line)!.AsObject();
            File.AppendAllText(Journal, line + Environment.NewLine);
            Event("test_request", request);
            var id = request["id"]!.GetValue<int>();
            var command = request["command"]!.GetValue<string>();
            var args = request["args"]!.AsObject();
            string? section = args["section"]?.GetValue<string>();
            object result;
            switch (command)
            {
                case "get_state" when args["desktop_startup"]?.GetValue<bool>() == true:
                    var initial = State();
                    initial["runtime_preparing"] = true;
                    initial["tasks"] = new JsonArray(new JsonObject { ["task_ref"] = "offline" });
                    initial["initial_config"] = sections.DeepClone();
                    Send(new { id, ok = true, result = initial });
                    // Reply immediately, without waiting for any UI continuation.
                    Event("state", new { busy = false, workflow_active = false, runtime_preparing = false });
                    continue;
                case "get_state": result = State(); break;
                case "startup_timings": result = new { }; break;
                case "get_config": result = new { value = sections[section!] ?? new JsonObject() }; break;
                case "save_config":
                    if (rejectNextSave)
                    {
                        rejectNextSave = false;
                        Send(new { id, ok = false, error = "模拟设置写入失败" });
                        continue;
                    }
                    var saved = (sections[section!] as JsonObject)?.DeepClone().AsObject() ?? new();
                    foreach (var pair in args["value"]!.AsObject()) saved[pair.Key] = pair.Value?.DeepClone();
                    sections[section!] = saved;
                    result = new { value = saved };
                    break;
                case "bridge_status": result = new { installed = false }; break;
                case "run_tool":
                case "run_workflow":
                    if (active.Count != 0) throw new InvalidOperationException("The UI launched a second action while busy.");
                    string cid = $"offline-{++runNumber}";
                    if (command == "run_workflow")
                        active = new() { ["cid"] = cid, ["workflow_id"] = cid, ["step"] = "rewards" };
                    else
                        active = new() { ["cid"] = cid, ["task_ref"] = args["task_ref"]?.DeepClone(),
                            ["mode"] = args["mode"]?.DeepClone(), ["kind"] = args["mode"]?.ToString() == "preview" ? "trade_preview" : "tool" };
                    result = new { accepted = true, cid, workflow_id = active["workflow_id"]?.ToString(), task_ref = active["task_ref"]?.ToString() };
                    break;
                case "cancel":
                    cancelRequested = true;
                    result = new { accepted = true, cancel_requested = true };
                    break;
                case "test_fail_next_save":
                    rejectNextSave = true;
                    result = new { };
                    break;
                case "test_next_step":
                    var workflowId = active["workflow_id"]!.ToString();
                    Event("workflow_step", new { id = "rewards", step = "rewards", state = "success", workflow_id = workflowId,
                        cid = active["cid"]!.ToString(), detail = "奖励已领取" });
                    active["cid"] = "freight-" + runNumber;
                    active["step"] = "trade";
                    Event("workflow_step", new { id = "trade", step = "trade", state = "running", workflow_id = workflowId,
                        cid = active["cid"]!.ToString(), detail = "货运模拟运行中" });
                    Event("state", State());
                    result = new { };
                    break;
                case "test_foreign_result":
                    var foreign = active.DeepClone().AsObject();
                    foreign["cid"] = "unrelated-run";
                    foreign["status"] = "success";
                    Event("result", foreign);
                    result = new { };
                    break;
                case "test_witches_progress":
                case "test_dive_progress":
                    var progress = active.DeepClone().AsObject();
                    progress["phase"] = "event";
                    var witches = command == "test_witches_progress";
                    progress["name"] = witches ? "task.resonance_pc_witches_progress" : "task.resonance_pc_deep_dive_loop_progress";
                    progress["task_id"] = witches ? "witches" : "consciousness_deep_dive";
                    progress["payload"] = args["sample"]!.DeepClone();
                    Event("progress", progress);
                    result = new { };
                    break;
                case "test_release":
                    if (active.Count == 0) throw new InvalidOperationException("No simulated task to finish.");
                    var terminal = cancelRequested ? "cancelled" : "success";
                    if (active["workflow_id"] != null)
                        Event("workflow_step", new { id = "workflow", step = "workflow", state = terminal, workflow_id = active["workflow_id"]!.ToString() });
                    else
                    {
                        var receipt = active.DeepClone().AsObject();
                        receipt["status"] = terminal;
                        receipt["business"] = args["business"]?.DeepClone() ?? new JsonObject { ["success"] = !cancelRequested };
                        Event("result", receipt);
                    }
                    active.Clear();
                    cancelRequested = false;
                    result = new { };
                    break;
                case "shutdown": Send(new { id, ok = true, result = new { accepted = true } }); return;
                default: throw new InvalidOperationException("Unexpected desktop command " + command);
            }
            Send(new { id, ok = true, result });
            if (command is "run_workflow" or "run_tool" or "cancel" or "test_release") Event("state", State());
        }
    }
}
