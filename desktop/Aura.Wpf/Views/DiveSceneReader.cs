using System.Globalization;
using System.Text.Json.Nodes;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class DiveSceneReader(DiveDisplayCatalog catalog)
{
    private readonly string _instance = Guid.NewGuid().ToString("N");
    private string _cycle = "", _childCid = "";
    private int _outerSequence = -1, _childSequence = -1, _openingSequence = -1;
    private DiveBoard? _cachedBoard;
    internal DiveScene? Current { get; private set; }

    internal DiveScene Read(JsonObject outer, bool loop, string routeCid, string outcome = "running", string requestedStrategy = "")
    {
        bool terminal = outcome is "success" or "completed" or "failed" or "blocked" or "stopped" or "cancelled";
        if (!loop && outer["desktop_progress"] is JsonObject persisted &&
            (Field(persisted, "cid").Length == 0 || Field(persisted, "cid") == routeCid))
            outer = persisted;
        // Polling can deliver the older business summary between two richer progress packets.
        if (!loop && !terminal && Current is not null && _cachedBoard is not null && !outer.ContainsKey("board"))
            return Current;
        var outerSeq = Int(outer["sequence"]);
        if (Current is not null && !terminal && outerSeq < _outerSequence) return Current;
        if (outerSeq.HasValue) _outerSequence = Math.Max(_outerSequence, outerSeq.Value);

        var cycle = loop ? Field(outer, "cycle_cid") : "";
        if (cycle != _cycle)
        {
            _cycle = cycle;
            _childCid = "";
            _childSequence = _openingSequence = -1;
            _cachedBoard = null;
        }
        var runKey = _instance + "/" + First(routeCid, Field(outer, "cid")) + "/" + cycle;
        var stage = Field(outer, "stage");
        if (loop && stage == "entry" && Current?.RunKey == runKey && !terminal &&
            (Int(outer["opening_sequence"]) ?? -1) < _openingSequence)
            return Current;
        if (stage == "entry" && Int(outer["opening_sequence"]) is { } openingSeq)
            _openingSequence = openingSeq;
        JsonObject? sample = outer;
        if (loop)
        {
            sample = null;
            if ((stage is "single" or "cleanup" or "activity_home" || terminal) && outer["planned_run"] is JsonObject child)
            {
                var childCid = Field(child, "cid");
                var seq = Int(child["sequence"]);
                if (cycle.Length > 0 && Field(child, "parent_cid") == cycle && childCid.Length > 0 &&
                    (_childCid.Length == 0 || _childCid == childCid) && (seq ?? -1) >= _childSequence)
                {
                    sample = child;
                    _childCid = childCid;
                    _childSequence = seq ?? -1;
                }
                else if (stage == "single" && Current?.RunKey == runKey && !terminal) return Current;
            }
            if (stage == "single" && sample is null && Current?.RunKey == runKey && _childCid.Length > 0 && !terminal)
                return Current;
            if (sample is null && (stage is "cleanup" or "activity_home" || terminal))
                sample = outer["last_result"] as JsonObject;
        }
        var hud = Get(sample, "hud") as JsonObject;
        var plane = Nonnegative(sample, "plane_index") ?? Nonnegative(hud, "plane_index");
        var result = Field(sample, "outcome");
        var round = loop ? Nonnegative(outer, "attempt_index") ?? Nonnegative(outer, "run_index") : 1;
        var wins = loop ? Nonnegative(outer, "wins") : result == "victory" && Bool(Get(sample, "terminal_reached")) == true ? 1 : 0;
        var observed = Get(sample, "board") as JsonObject;
        var rawBoard = observed ?? Get(sample, "display_board") as JsonObject;
        var board = ReadBoard(rawBoard, runKey, plane);
        bool stale = board != null && observed is null;
        var action = ReadAction(sample, rawBoard, board);
        var panel = ReadPanel(sample, last: false);
        var lastPanel = ReadPanel(sample, last: true);
        if (loop && outer["opening_reward"] is JsonObject boon && cycle.Length > 0 && Field(boon, "owner_id") == cycle)
        {
            var opening = MakePanel(boon, true, null);
            if (string.IsNullOrEmpty(lastPanel?.Receipt) && opening.Receipt.Length > 0) lastPanel = opening;
            if (sample is null && (stage is "entry" or "single") && !terminal) panel = opening;
        }
        if (terminal && panel is { Receipt.Length: 0 })
            panel = panel with { Status = panel.Kind == "reward" ? "任务已结束，领取结果未确认" : "任务已结束，选择结果未确认" };
        var phase = Field(sample, "phase");
        string headline = terminal ? outcome switch
        {
            "cancelled" or "stopped" => "识海深潜已停止",
            "failed" or "blocked" => "识海深潜已中止",
            _ => loop ? "循环完成" : "本局已结算"
        } : ToolsView.DivePhaseLabel(stage is "cleanup" or "activity_home" ? "" : phase, stage);
        var detail = result switch { "victory" => "本局胜利", "failure" => "本局失败", "unknown" => "本局胜负未确认", _ => "" };
        if (detail.Length == 0 && !terminal)
        {
            detail = action is null ? "" : action.Kind switch
            {
                "move" => action.State == "confirmed" ? "已确认移动落点" : action.State == "submitted" ? "已提交移动，等待确认" : "准备移动到目标格",
                "rotate" => action.State == "confirmed" ? "已确认层转" : action.State == "submitted" ? "已提交层转，等待确认" : "准备转动魔方层",
                _ => ""
            };
            if (stale && detail.Length == 0) detail = "上次确认的棋盘";
        }
        var (prediction, probability) = Prediction(sample, terminal || stage is "cleanup" or "activity_home");
        var partyIds = Entries(Get(Get(sample, "observed_party"), "members")).Select(Int).OfType<int>().Where(n => n > 0);
        var members = partyIds.Select(n => new DiveMember(n, catalog.MemberName(n))).ToArray();
        return Current = new(runKey, wins, round is > 0 ? round : null, plane,
            Nonnegative(sample, "rounds_remaining") ?? Nonnegative(hud, "rounds_remaining"),
            Remaining(hud, "moves"), Remaining(hud, "rotations"), Nonnegative(hud, "collected_count"),
            Nonnegative(hud, "inspiration_total"), prediction, probability, headline, detail, board,
            terminal && action?.State != "confirmed" ? null : action, panel, members,
            lastPanel?.Receipt.Length > 0 ? lastPanel : null,
            First(Field(sample, "strategy"), Field(outer, "strategy"), requestedStrategy,
                Current?.RunKey == runKey ? Current.Strategy : ""));
    }

    private static int? Nonnegative(JsonNode? data, string field) => Int(Get(data, field)) is >= 0 and var n ? n : null;
    private static int? Remaining(JsonNode? hud, string kind) =>
        Nonnegative(hud, kind + "_total") is { } total && Nonnegative(hud, kind + "_used") is { } used && used <= total ? total - used : null;

    private DiveBoard? ReadBoard(JsonObject? raw, string run, int? plane)
    {
        if (raw is null || Int(raw["size"]) is not (>= 3 and <= 5 and var size) ||
            raw["cells"] is not JsonArray cells || cells.Count != 6 * size * size ||
            plane is not null && Int(raw["plane_index"]) is { } owner && owner != plane) return null;
        var sourceKey = Field(raw, "source_key");
        if (sourceKey.Length == 0) return null;
        var key = run + "/" + sourceKey;
        if (_cachedBoard?.Key == key) return _cachedBoard;
        var nodes = new string[cells.Count];
        foreach (var cell in cells)
        {
            var slot = Slot(cell, size);
            if (slot is null || nodes[slot.Value] is not null) return null;
            nodes[slot.Value] = Field(cell, "node_status") is "" or "known" or "confirmed" ?
                First(Field(cell, "node_kind"), "unknown") : "unknown";
        }
        return _cachedBoard = new(key, size, nodes, Slot(raw["player"], size), Slot(raw["singularity"], size),
            Entries(raw["inspirations"]).Select(n => Slot(n, size)).OfType<int>().Distinct().ToArray());
    }

    private static int? Slot(JsonNode? cell, int size)
    {
        var face = Field(cell, "face");
        int faceIndex = face.Length == 1 ? "URFDLB".IndexOf(face[0]) : -1;
        if (faceIndex < 0 || Int(Get(cell, "row")) is not { } row || Int(Get(cell, "col")) is not { } col ||
            row < 0 || row >= size || col < 0 || col >= size) return null;
        return faceIndex * size * size + row * size + col;
    }

    private static DiveAction? ReadAction(JsonObject? sample, JsonObject? rawBoard, DiveBoard? board)
    {
        if (board is null || rawBoard is null) return null;
        var action = (Get(sample, "action") ?? Get(sample, "last_action")) as JsonObject;
        if (action is null || Field(action, "source_key") != Field(rawBoard, "source_key")) return null;
        var id = Field(action, "id"); var kind = Field(action, "kind");
        var state = Bool(action["landing_confirmed"]) == true ? "confirmed" : Field(action, "state");
        if (id.Length == 0 || state is not ("planned" or "submitted" or "confirmed") || kind is not ("move" or "rotate")) return null;
        var from = Slot(action["from"], board.Size); var to = Slot(action["to"], board.Size);
        if (from is null || to is null || from != board.Player) return null;
        int? axis = Field(action, "axis") switch { "X" => 0, "Y" => 1, "Z" => 2, _ => null };
        var layer = Int(action["layer"]); var sign = Int(action["sign"]);
        if (kind == "rotate" && (axis is null || layer is null || sign is not (1 or -1))) return null;
        return new(id, kind, state, from, to, axis, layer, sign);
    }

    private static (string, string) Prediction(JsonObject? sample, bool terminal)
    {
        if (Bool(Get(sample, "encounter_confirmed")) == true) return ("已与奇点相遇", "");
        var plan = (Get(sample, "current_plan") ?? Get(sample, "last_plan")) as JsonObject;
        if (plan is null) return (terminal ? "—" : "等待规划", "");
        bool stale = terminal || Get(sample, "current_plan") is null || Bool(plan["stale"]) == true;
        var horizon = Nonnegative(plan["solver"], "completed_horizon") ?? Nonnegative(plan, "remaining");
        var chance = Number(Get(plan["metrics"], "deadline_encounter_probability"));
        var average = Number(Get(plan["metrics"], "expected_encounter_turns_given_deadline"));
        var rate = chance is >= 0 and <= 1 && horizon is not null ? $"{horizon} 回合内相遇率 " +
            (chance is > 0 and < .0005 ? "<0.1%" : chance is > .9995 and < 1 ? ">99.9%" : chance.Value.ToString("0.#%", CultureInfo.CurrentCulture)) : "";
        var estimate = !stale && Nonnegative(plan["encounter_route"], "moves") > 0 ? "本回合可相遇" :
            average >= 0 ? $"约 {average:0.#} 回合后" : chance == 0 ? "规划期内无法相遇" : "暂无回合预测";
        return (estimate, stale ? string.Join(" · ", new[] { "上次规划", rate }.Where(s => s.Length > 0)) : rate);
    }
}
