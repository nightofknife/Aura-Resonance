using System.Reflection;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class Program
{
    private static JsonObject DiveCell(int slot, int size = 3) => new()
    {
        ["face"] = "URFDLB"[slot / (size*size)].ToString(), ["row"] = slot / size % size, ["col"] = slot % size
    };

    private static JsonObject BoardPacket(int size, string cid, string owner)
    {
        var cells = new JsonArray();
        for (var i = 0; i < 6 * size * size; i++)
        {
            var cell = DiveCell(i,size);
            cell["node_kind"] = i == 1 ? "vortex" : i == 4 ? "item" : "empty";
            cells.Add(cell);
        }
        return new()
        {
            ["cid"] = cid, ["parent_cid"] = owner, ["phase"] = "operation", ["plane_index"] = 1,
            ["rounds_remaining"] = 5, ["sequence"] = 1,
            ["board"] = new JsonObject { ["size"] = size, ["source_key"] = "scan-2", ["cells"] = cells,
                ["player"] = DiveCell(0), ["singularity"] = DiveCell(12,size), ["inspirations"] = new JsonArray(DiveCell(7,size)) },
            ["action"] = new JsonObject { ["id"]="step", ["source_key"]="scan-2", ["kind"]="move",
                ["state"]="planned", ["from"]=DiveCell(0), ["to"]=DiveCell(1) },
            ["current_plan"] = new JsonObject { ["remaining"]=5, ["metrics"]=new JsonObject {
                ["deadline_encounter_probability"]=.76, ["expected_encounter_turns_given_deadline"]=2.3 } },
            ["hud"] = new JsonObject { ["moves_total"]=2, ["moves_used"]=1, ["rotations_total"]=1,
                ["rotations_used"]=0, ["collected_count"]=1, ["inspiration_total"]=4 },
            ["observed_party"] = new JsonObject { ["members"]=new JsonArray(10001271,10000072) }
        };
    }

    private static async Task CheckDiveScenes(Window window, DesktopSession session, WorkflowView workflow, ToolsView tools)
    {
        string cid = (await session.CallAsync("get_state"))["cid"]!.GetValue<string>();
        var model = new RunStatusModel(session,workflow,tools);
        var runtime = new RuntimeStatusView(model, session);
        var sample = BoardPacket(3,"child","cycle4");
        var outer = new JsonObject { ["cid"]=cid, ["cycle_cid"]="cycle4", ["stage"]="single", ["status"]="running",
            ["strategy"]="score", ["completed_runs"]=3, ["run_index"]=4, ["attempt_index"]=4, ["wins"]=2, ["sequence"]=3, ["planned_run"]=sample };
        async Task<DiveScene> Send()
        {
            await session.CallAsync("test_dive_progress", new { sample=outer });
            window.UpdateLayout();
            return tools.CaptureRuntimeStatus()?.Dive ?? throw new InvalidOperationException("Missing routed dive scene");
        }
        var scene = await Send();
        Require(scene is { Round:4, Wins:2, Moves:1, Rotations:1, Board.Size:3, Action.State:"planned" } &&
            scene.Board.Nodes.Count==54 && scene.Prediction.Contains("2.3") && scene.Probability.Contains("76") &&
            scene.Party.Count==2 && scene.Party.All(p=>!p.Name.StartsWith("角色 #")), "Unconfirmed or incomplete board readings");
        Require(scene.Strategy == "score" && Controls<DiveSceneView>(tools).Any(view => view.IsVisible &&
            view.RunStrategy.Text.Contains("刷分")), "Independent tool report did not show the cube and the active strategy");

        window.Content=runtime;
        await Until(()=>Controls<DiveSceneView>(runtime).Any(view=>view.IsVisible),"Runtime status did not show the same dive");
        sample["sequence"]=2;
        sample["phase"]="event_dispatch";
        sample["action"]!["landing_confirmed"]=true;
        sample["event"]=new JsonObject { ["id"]=89800022, ["owner_id"]="node", ["kind"]="vortex", ["state"]="confirmed",
            ["options"]=new JsonArray(new JsonObject { ["id"]=86100197, ["state"]="selected" },new JsonObject { ["id"]=86100196, ["state"]="disabled" }),
            ["confirmed_ids"]=new JsonArray(86100197) };
        scene=await Send();
        Require(scene is { Action.State:"confirmed", Panel.Title:"昴昴朋友" } && scene.Panel.Receipt.Contains("请求帮助") &&
            scene.Panel.Choices.Last().State=="disabled", "Event or landing receipt missing");
        sample["sequence"]=3;
        sample["reward"]=new JsonObject { ["owner_id"]="node", ["kind"]="cards", ["state"]="submitted",
            ["options"]=new JsonArray(new JsonObject {["id"]=89600037},new JsonObject {["id"]=89600080},new JsonObject {["id"]=89600076}),
            ["required_count"]=1, ["selected_ids"]=new JsonArray(89600080) };
        scene=await Send();
        Require(scene.Panel is { Kind:"reward", Choices.Count:3, Receipt:"" } && scene.Panel.Choices[1] is
            { Name:"步步为营",State:"selected",Category:"dice" }, "Dispatched reward was prematurely credited or lost");
        sample["sequence"]=4;
        var receipt=sample["reward"]!.DeepClone();
        receipt["state"]="claimed"; receipt["claimed_ids"]=new JsonArray(89600080);
        sample["last_reward"]=receipt; sample["reward"]=null; sample["event"]=null;
        scene=await Send();
        Require(scene.Panel is null && scene.LastReceipt!.Receipt.Contains("已领取　步步为营"), "Returned to board without recording the real reward");
        sample["parent_cid"]="other-cycle";sample["sequence"]=99;sample["plane_index"]=3;
        Require((await Send()).Plane==1,"Foreign child changed the active board");
        sample["parent_cid"]="cycle4";sample["sequence"]=1;
        Require((await Send()).Plane==1,"Delayed child regressed the board");
        outer["cycle_cid"]="cycle5";outer["sequence"]=4;outer["stage"]="entry";outer["attempt_index"]=5;outer.Remove("planned_run");
        scene=await Send();
        Require(scene is { Round:5, Wins:2, Board:null, Panel:null, LastReceipt:null }, "Next round retained old geometry or rewards");
        outer["opening_sequence"]=1;
        outer["opening_reward"]=new JsonObject
        {
            ["owner_id"]="cycle5", ["kind"]="opening_boon", ["state"]="offered", ["required_count"]=1,
            ["options"]=new JsonArray(new JsonObject {["id"]=89500080,["state"]="normal"},new JsonObject {["id"]=89500128,["state"]="normal"})
        };
        Require((await Send()).Panel is { Title:"开局赠礼", Choices.Count:2, Receipt:"" }, "Opening reward did not show before entry finished");
        outer["opening_sequence"]=2;
        outer["opening_reward"]!["state"]="submitted";
        outer["opening_reward"]!["selected_ids"]=new JsonArray(89500128);
        Require((await Send()).Panel!.Choices.Last().State=="selected", "Opening selection was not bound to its item");
        outer["opening_sequence"]=1;outer["opening_reward"]!["selected_ids"]=new JsonArray(89500080);
        Require((await Send()).Panel!.Choices.Last().State=="selected", "Delayed opening sample replaced the real selection");
        window.Content=tools;
        await Until(()=>tools.RunButton.IsLoaded && tools.StopButton.IsEnabled,"Deep Dive detail navigation lost the running task");
        CheckRestoredDive(session.RootPath);
        CheckReceiptScope(session.RootPath);
    }

    private static void CheckRestoredDive(string root)
    {
        // An already-running single task can be restored before its editor is loaded.
        var session=new DesktopSession(root,Dispatcher.CurrentDispatcher);
        var model=new RunStatusModel(session,new WorkflowView(session),new ToolsView(session));
        const string cid="restored-single";
        var route=new JsonObject { ["cid"]=cid, ["active_kind"]="tool", ["task_id"]="consciousness_deep_dive",
            ["mode"]="planned_run", ["task_ref"]="tasks:consciousness_deep_dive_planned_run_pc.yaml:consciousness_deep_dive_planned_run_pc" };
        var progress=route.DeepClone().AsObject();
        progress["name"]="task.resonance_pc_deep_dive_planned_run_progress";progress["phase"]="event";
        progress["payload"]=BoardPacket(5,cid,"");
        progress["payload"]!["strategy"]="speedrun";
        var state=route.DeepClone().AsObject();state["busy"]=true;state["workflow_active"]=false;state["latest_progress"]=progress.DeepClone();
        var publish=typeof(DesktopSession).GetMethod("Publish",BindingFlags.NonPublic|BindingFlags.Instance)!;
        void Send(string name,JsonObject data) => publish.Invoke(session,[new JsonObject { ["event"]=name,["data"]=data }]);
        Send("state",state);
        Require(model.Current.Dive is { Board.Size:5, Round:1, Wins:0, Strategy:"speedrun" },
            "Restoring a standalone task lost its observed five-layer board or running strategy");
        progress["cid"]="retired-single";progress["payload"]!["plane_index"]=8;Send("progress",progress);
        Require(model.Current.Dive?.Plane==1,"Foreign standalone task changed the restored view");
    }

    private static void CheckReceiptScope(string root)
    {
        var reader = new DiveSceneReader(new DiveDisplayCatalog(root));
        var packet = BoardPacket(3, "single", "cycle");
        packet["last_reward"] = new JsonObject { ["owner_id"]="old-node", ["kind"]="item_feedback",
            ["state"]="claimed", ["claimed_ids"]=new JsonArray(11400607), ["receipt_sequence"]=7 };
        var scene = reader.Read(packet,false,"single");
        Require(scene.LastReceipt!.Receipt.Contains("尘埃"),"Ordinary inventory reward lost its name");
        packet["last_event"] = new JsonObject { ["owner_id"]="new-node", ["id"]=89800022,
            ["state"]="confirmed", ["confirmed_ids"]=new JsonArray(86100197), ["receipt_sequence"]=9 };
        scene = reader.Read(packet,false,"single");
        Require(scene.LastReceipt!.Receipt.Contains("请求帮助"),"An older reward hid a later event decision");
        packet["reward"]=new JsonObject { ["kind"]="cards", ["owner_id"]="new-node", ["state"]="confirmed",
            ["options"]=new JsonArray(new JsonObject {["id"]=89600080,["index"]=1,["state"]="normal"},
                new JsonObject {["id"]=89600080,["index"]=2,["state"]="normal"}),
            ["confirmed_ids"]=new JsonArray(89600080), ["confirmed_indices"]=new JsonArray(2) };
        scene = reader.Read(packet,false,"single");
        Require(scene.Panel!.Choices.Select(c=>c.State).SequenceEqual(["available","confirmed"]),
            "One confirmation credited both equal item IDs");
        packet["action"]!["source_key"]="previous-scan";
        Require(reader.Read(packet,false,"single").Action is null, "An old rotation or move survived the new scan");
    }
}
