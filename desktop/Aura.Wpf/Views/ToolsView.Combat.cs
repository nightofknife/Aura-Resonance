using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private static readonly Dictionary<string, string> RecordingOutcomes = new()
    {
        ["target_reached"] = "已达目标", ["already_at_target"] = "已达标，跳过",
        ["stage_locked"] = "关卡锁定", ["defeat"] = "战败", ["no_progress"] = "进度未提升",
        ["insufficient_tapes"] = "录像带不足", ["game_timeout"] = "战斗超时"
    };

    private static readonly Dictionary<string, string> ScuffleStages = new()
    {
        ["preflight"] = "检查起始页面", ["coin"] = "投币", ["choose_role"] = "选择角色",
        ["choose_equipment"] = "选择装备", ["captain"] = "确认默认队长", ["stage"] = "开始关卡",
        ["battle"] = "等待战斗", ["loot"] = "选择战利品", ["assign"] = "分配装备",
        ["abandon"] = "放弃本局", ["settlement"] = "领取奖励", ["return_home"] = "返回活动首页"
    };

    private static readonly Dictionary<string, string> AffixStages = new()
    {
        ["preflight"] = "检查窗口和配置", ["observe"] = "读取当前词缀", ["read"] = "读取当前界面",
        ["inspect"] = "检查当前候选", ["evaluate"] = "判断词缀", ["refresh"] = "刷新词缀",
        ["refresh_confirm"] = "确认刷新", ["wait_refresh"] = "等待读取刷新结果", ["match"] = "判断词缀"
    };

    private StackPanel _recordingResults = null!;
    private ToolPage BuildCalculation(JsonNode? config)
    {
        var content = Stack();
        var options = new[] { 20, 40, 60, 80, 100 };
        var selected = Int(Get(config, "target_progress")) ?? 100;
        var target = Choice(options.Select(value => new Option<int>(value, $"{value}%")), options.Contains(selected) ? selected : 100);
        Row(content, "目标进度", target);
        JsonObject Collect() => new() { ["target_progress"] = Pick<int>(target) };
        target.SelectionChanged += (_, _) => QueueConfig(Calculation, Collect);
        _recordingResults = Stack();

        var action = new ToolAction("开始挑战", CalculationRef, "run", Collect, "正在扫描关卡列表……");
        return new ToolPage("虚演刻录", Scroll(content), action)
        {
            ResultContent = _ => _recordingResults
        };
    }

    private Report RecordingReport(JsonObject state, string outcome, string reason = "")
    {
        var stopReason = Field(state, "stop_reason");
        var headline = outcome == "running" ? (state["number"] is null ? "正在扫描关卡列表……" : "正在处理关卡……")
            : outcome == "cancelled" ? "本轮已停止。"
            : stopReason switch
            {
                "scanned_all" when outcome == "success" => "本轮扫描完成。",
                "defeat" => "战败，已停止本轮。",
                "insufficient_tapes" => "录像带不足，已停止本轮。",
                "no_progress" => "关卡进度未提升，已停止本轮。",
                "game_timeout" => "战斗超时，已停止本轮。",
                _ => outcome == "success" ? "本轮结束。" : "本轮未完成。"
            };

        var facts = new List<(string, string)>();
        if (Int(state["number"]) is { } stage && state["progress"] is not null)
            facts.Add(("当前关卡", $"{stage:00} · 进度 {Str(state["progress"])}%"));
        if (state["target_progress"] is { } target)
            facts.Add(("目标进度", Str(target) + "%"));
        if (state["attempts"] is { } attempts)
            facts.Add(("挑战", Str(attempts) + " 场"));

        if (outcome != "running" && state["stages"] is JsonArray stages)
        {
            _recordingResults.Children.Clear();
            var rows = Objects(stages).Where(row => Int(row["number"]) is not null)
                .Select(row => new[]
                {
                    $"{Int(row["number"]):00}", row["progress_before"] is { } before ? Str(before) + "%" : "—",
                    row["progress_after"] is { } after ? Str(after) + "%" : "—",
                    First(Translate(Field(row, "outcome"), RecordingOutcomes), "—")
                });
            _recordingResults.Children.Add(Table(["关卡", "挑战前", "当前进度", "结果"], rows));
        }
        var progress = Int(state["progress"]);
        if (outcome != "running" && state["stages"] is JsonArray recorded)
            progress = Int(Objects(recorded).LastOrDefault()?["progress_after"]) ?? progress;
        return new Report(outcome, headline, First(reason, Field(state, "message"), Field(state, "reason")), facts,
            Meter: progress is >= 0 and <= 100 ? ("当前关卡进度", progress.Value, 100, "%") : null);
    }

    private static readonly Option<int>[] TowerDifficulties =
    [
        new(1, "蒙昧"), new(2, "迷醉"), new(3, "噩梦"), new(4, "痴愚"), new(0, "最高已解锁")
    ];

    private static readonly Option<string>[] TowerStrategies =
    [
        new("fast", "快速通关"), new("balanced", "均衡探索"), new("rewards", "收益优先")
    ];

    private ToolPage BuildBsTower(JsonNode? config)
    {
        var content = Stack();
        var saved = Int(Get(config, "run_count"));
        var count = new IntegerBox("运行轮数", 0, int.MaxValue, saved is >= 0 ? saved.Value : 1);
        Row(content, "运行轮数", count);
        var error = Caption("运行轮数、保留澄明度和观测者之魂目标都必须是 0～2147483647 的整数。");
        error.SetResourceReference(TextBlock.ForegroundProperty, "ErrorBrush");
        error.Visibility = Visibility.Collapsed;
        content.Children.Add(error);
        content.Children.Add(Text("填 0 持续运行。已有对局会从当前进度继续，计作第一轮。运行中可选择完成本轮后停止或立即停止。"));
        content.Children.Add(Caption("开新局只使用现有澄明度，不足时停止。游戏可在前后台切换，运行中请勿手动操作对局。"));

        var options = Stack();
        var difficulty = Choice(TowerDifficulties, Int(Get(config, "difficulty")) ?? 1);
        var savedStrategy = Field(config, "strategy");
        var strategy = Choice(TowerStrategies, TowerStrategies.Any(s => s.Value == savedStrategy) ? savedStrategy : "balanced");
        var reserve = new IntegerBox("保留澄明度", 0, int.MaxValue, Int(Get(config, "clarity_reserve")) ?? 0);
        var souls = new IntegerBox("观测者之魂目标", 0, int.MaxValue, Int(Get(config, "soul_target")) ?? 0);
        Row(options, "新局难度", difficulty);
        options.Children.Add(Caption("只影响新开的对局，接续时沿用原难度。"));
        Row(options, "探索策略", strategy);
        options.Children.Add(Caption("快速通关减少绕路，均衡探索兼顾补给和推进，收益优先会在生命充足时多探索支路。"));
        Row(options, "保留澄明度", reserve);
        options.Children.Add(Caption("如果开局后剩余澄明度会低于此值，则停止开新局。填 0 不预留。"));
        Row(options, "观测者之魂目标", souls);
        options.Children.Add(Caption("按本次任务累计转出的观测者之魂计算，达到目标后停止。填 0 不限。"));
        content.Children.Add(new Expander
        {
            Header = "高级设置", Content = options, IsExpanded = false, Margin = new Thickness(0, 8, 0, 0)
        });

        JsonObject Collect() => new()
        {
            ["run_count"] = count.Value, ["difficulty"] = Pick<int>(difficulty),
            ["strategy"] = Pick<string>(strategy), ["clarity_reserve"] = reserve.Value, ["soul_target"] = souls.Value
        };
        void Save()
        {
            QueueConfig(BsTower, Collect);
            error.Visibility = _invalidConfigDrafts.Contains(BsTower) ? Visibility.Visible : Visibility.Collapsed;
            RefreshActions();
        }
        count.Changed += Save;
        reserve.Changed += Save;
        souls.Changed += Save;
        difficulty.SelectionChanged += (_, _) => Save();
        strategy.SelectionChanged += (_, _) => Save();
        return new ToolPage("冬之塔", Scroll(content),
            new ToolAction("开始爬塔", BsTowerRef, "run", Collect, "正在读取冬之塔对局……",
                Valid: () => !_invalidConfigDrafts.Contains(BsTower)));
    }

    private static Report BsTowerReport(ToolRun run, JsonObject sample, string state, string reason = "")
    {
        var headline = state switch
        {
            "running" => First(Field(sample, "message"), run.Action.InitialHeadline),
            "success" when Field(sample, "reason") == "insufficient_clarity" => "澄明度不足，已停止开新局",
            "success" when Field(sample, "reason") == "clarity_reserve" => "已按设置保留澄明度，停止开新局",
            "success" when Field(sample, "reason") == "soul_target_reached" => "已达到本次观测者之魂目标",
            "success" when Field(sample, "reason") == "stop_after_round" => First(Field(sample, "message"), "已按要求停止，不再开新局"),
            "success" => First(Field(sample, "message"), "冬之塔已结束"),
            "cancelled" => "冬之塔已停止",
            "blocked" => "冬之塔无法继续",
            _ => "冬之塔未完成"
        };
        var target = Int(run.Inputs["run_count"]) ?? 1;
        var completed = Int(sample["completed_runs"]);
        var facts = new List<(string, string)>();
        var scene = Field(sample, "scene") switch
        {
            "home" => "活动首页", "menu" => "塔内菜单", "map" => "地图", "battle" => "战斗",
            "story" => "剧情", "reward" => "奖励", "death" => "死亡", "ending" => "结局", _ => ""
        };
        if (state == "running" && scene.Length == 0 && completed == 0)
            completed = null;
        if (target == 0)
            facts.Add(completed.HasValue ? ("持续运行", $"已完成 {completed} 轮") : ("运行方式", "持续运行"));
        var actual = Int(sample["actual_difficulty"]);
        var difficulty = actual is >= 1 and <= 4 ? actual : Int(run.Inputs["difficulty"]);
        if (TowerDifficulties.FirstOrDefault(option => option.Value == difficulty) is { } level)
            facts.Add((actual is >= 1 and <= 4 ? "本局难度" : "新局难度", level.Label));
        if (TowerStrategies.FirstOrDefault(option => option.Value == Field(run.Inputs, "strategy")) is { } strategy)
            facts.Add(("探索策略", strategy.Label));
        if (scene.Length > 0)
            facts.Add(("当前页面", scene));
        if (Int(sample["depth"]) is > 0)
            facts.Add(("当前深度", NumericText(sample["depth"])));
        if (Number(sample["hp"]) is >= 0)
        {
            var hp = NumericText(sample["hp"]);
            facts.Add(("生命值", Number(sample["max_hp"]) is > 0 ? $"{hp} / {NumericText(sample["max_hp"])}" : hp));
        }
        if (Int(sample["steps"]) is >= 0)
            facts.Add(("本局步数", NumericText(sample["steps"])));
        if (Int(sample["kills"]) is >= 0)
            facts.Add(("本局击杀", NumericText(sample["kills"])));
        if (Number(sample["observer_balance"]) is >= 0)
            facts.Add(("观测者之魂（待转出）", NumericText(sample["observer_balance"])));
        var targetSouls = Int(run.Inputs["soul_target"]) ?? 0;
        if (Number(sample["total_observer_gain"]) is >= 0)
        {
            var gain = NumericText(sample["total_observer_gain"]);
            facts.Add(("观测者之魂（累计转出）", targetSouls > 0 ? $"{gain} / {targetSouls:N0}" : gain));
        }
        else if (targetSouls > 0)
            facts.Add(("观测者之魂目标", targetSouls.ToString("N0")));
        if (Int(sample["clarity"]) is >= 0)
            facts.Add(("剩余澄明度", NumericText(sample["clarity"])));
        if (Int(run.Inputs["clarity_reserve"]) is > 0)
            facts.Add(("保留澄明度", NumericText(run.Inputs["clarity_reserve"])));
        if (Int(sample["start_clarity_cost"]) is >= 0)
            facts.Add(("开局所需澄明度", NumericText(sample["start_clarity_cost"])));
        return new Report(state, headline, reason, facts,
            Meter: target > 0 && completed is >= 0 && completed <= target ? ("已完成", completed.Value, target, "轮") : null);
    }

    private ToolPage BuildWitches(JsonNode? config)
    {
        var content = Stack();
        var options = Stack();
        var countRow = Stack();
        var count = new IntegerBox("巡游局数", 1, 9999, Int(Get(config, "run_count")) ?? 1);
        Row(countRow, "巡游局数", count);
        var countError = Caption("巡游局数必须是 1～9999 的整数。");
        countError.SetResourceReference(TextBlock.ForegroundProperty, "ErrorBrush");
        countError.Visibility = Visibility.Collapsed;
        countRow.Children.Add(countError);
        options.Children.Add(countRow);
        var instructions = Text();
        options.Children.Add(instructions);
        content.Children.Add(Group("", options));
        var strategy = config?.DeepClone() as JsonObject;
        strategy?.Remove("run_count");
        var editor = new WitchesStrategyEditor(_session.RootPath, strategy);
        JsonObject Snapshot(int runCount)
        {
            var values = editor.Collect();
            values["run_count"] = runCount;
            return values;
        }
        var lastValidCount = count.Value;
        count.Changed += () =>
        {
            QueueConfig(Witches, () =>
            {
                lastValidCount = count.Value;
                return Snapshot(lastValidCount);
            });
            countError.Visibility = _invalidConfigDrafts.Contains(Witches) ? Visibility.Visible : Visibility.Collapsed;
            RefreshActions();
        };
        editor.Changed += () => QueueConfig(Witches, () => Snapshot(lastValidCount), clearsInvalidDraft: false);
        content.Children.Add(editor);
        WitchesSceneView? scene = null;
        var inspect = new ToolAction("读取当前状态", WitchesRef, "inspect", () => new JsonObject(), "正在读取书林迷津……");
        var run = new ToolAction("开始或接续巡游", WitchesRef, "run", () => Snapshot(count.Value), "正在核对许可与对局状态……",
            Valid: () => !_invalidConfigDrafts.Contains(Witches));
        return new ToolPage("书林迷津", Scroll(content), inspect, run)
        {
            Modes = [new(0, "只读查看"), new(1, "奇妙巡游")],
            ResultContent = index => index == 1 ? scene ??= new WitchesSceneView(_session.RootPath) : null,
            ModeChanged = index =>
            {
                countRow.Visibility = index == 0 ? Visibility.Collapsed : Visibility.Visible;
                instructions.Text = index == 0
                    ? "查看剩余许可和当前进度，不点击、不消耗许可。以下策略仅在「奇妙巡游」中生效。"
                    : "优先接续已有对局，计入总局数。通关并返回首页后继续，许可不足或未通关时停止。\n" +
                      "每新开一局使用一张许可，先用赠送许可，再用已购许可。不购票、不花桦石，只选免费的 100 点行动点。\n" +
                      "请提前开启游戏内自动战斗。沿用当前编队，战斗消耗精力。可使用局内道具与书页，精力紧张时可用已有的不可读典籍跳过适用关卡。";
            }
        };
    }

    private static Report WitchesReport(ToolRun run, JsonObject sample, string state, string reason = "")
    {
        var inspect = run.Action.Mode == "inspect";
        var headline = state switch
        {
            "running" => First(Field(sample, "message"), run.Action.InitialHeadline),
            "success" => First(Field(sample, "message"), inspect ? "已读取书林迷津状态" : "巡游已结算"),
            "cancelled" => "书林迷津已停止",
            _ => inspect ? "未能读取书林迷津状态" : "巡游未完成"
        };
        if (!inspect && sample["parade"] is JsonObject)
        {
            var target = Int(sample["run_count"] ?? run.Inputs["run_count"]);
            var completed = Int(sample["completed_runs"]);
            return new Report(state, headline, reason, Parade: sample,
                Meter: target is > 1 && completed.HasValue ? ("已完成巡游", completed.Value, target.Value, "局") : null);
        }
        var facts = new List<(string, string)> { ("本次操作", inspect ? "只读查看" : "奇妙巡游") };
        if (Int(sample["tickets"]) is int tickets && tickets >= 0)
            facts.Add(("剩余许可", $"{tickets} 张"));
        if (Int(sample["stamina"]) is int stamina && stamina >= 0)
            facts.Add(("行动点", $"{stamina} 点"));
        if (Int(sample["energy"]) is int energy && energy >= 0)
            facts.Add(("战斗精力", $"{energy} 点"));
        if (Int(sample["chain_energy_left"]) is int chain)
            facts.Add(("连战所需精力", $"{chain} 点（含当前关）"));
        if (Int(sample["equipped"]) is int equipped && Int(sample["books"]) is int books)
            facts.Add(("已装配 / 藏书", $"{equipped} / {books}"));
        if (Int(sample["flames"]) is int flames && Int(sample["coin"]) is int coin)
            facts.Add(("本局资源", $"火焰 {flames} / 4 · 书页 {coin}"));
        if (Int(sample["boss_times"]) is int times && (times < 3 || Int(sample["floor"]) == 20))
            facts.Add(("首领剩余挑战", $"{times} 次"));
        if (Number(sample["damage"]) is > 0)
            facts.Add(("首领最高伤害", NumericText(sample["damage"])));
        if (Field(sample, "reward_text") is { Length: > 0 } reward)
            facts.Add(("巡游结算奖励", reward));
        var floor = Int(sample["floor"]);
        return new Report(state, headline, reason, facts,
            Meter: floor is >= 0 and <= 20 ? ("迷宫层数", floor.Value, 20, "层") : null);
    }

    private ToolPage BuildScuffle(JsonNode? config)
    {
        var content = Stack();
        var coins = new IntegerBox("每局投币数量", 1, 5, Int(Get(config, "coins_per_run")) ?? 1);
        var count = new IntegerBox("执行局数", 1, 9999, Int(Get(config, "run_count")) ?? 1);
        var priorities = new ScufflePriorityEditor(_session.RootPath, config);
        Row(content, "每局投币数量", coins);
        Row(content, "执行局数", count);
        content.Children.Add(priorities);
        var lastValidCoins = coins.Value;
        var lastValidCount = count.Value;
        JsonObject Snapshot(int coinsPerRun, int runCount) => new()
        {
            ["coins_per_run"] = coinsPerRun,
            ["run_count"] = runCount,
            ["character_priority"] = priorities.CollectCharacterPriority(),
            ["equipment_priority"] = priorities.CollectEquipmentPriority()
        };
        JsonObject Collect() => Snapshot(coins.Value, count.Value);
        void NumbersChanged() => QueueConfig(Scuffle, () =>
        {
            var values = (Coins: coins.Value, Count: count.Value);
            (lastValidCoins, lastValidCount) = values;
            return Snapshot(values.Coins, values.Count);
        });
        coins.Changed += NumbersChanged;
        count.Changed += NumbersChanged;
        priorities.Changed += () => QueueConfig(Scuffle,
            () => Snapshot(lastValidCoins, lastValidCount), clearsInvalidDraft: false);
        return new ToolPage("无垠乱斗", Scroll(content),
            new ToolAction("开始乱斗", ScuffleRef, "run", Collect, "正在检查乱斗活动首页……"));
    }

    private static Report ScuffleReport(ToolRun run, JsonObject data, string outcome, string reason = "")
    {
        var index = Int(data["run_index"]);
        var target = Int(data["run_count"] ?? run.Inputs["run_count"]);
        var completed = Int(data["completed_runs"]);
        var round = Get(data, "round_progress");
        var facts = Fields(round, ("cleared_stages", "本局已通过关卡")).ToList();
        var stage = Translate(run.LastStage, ScuffleStages);
        if (stage.Length > 0 && outcome != "success")
            facts.Add((outcome == "running" ? "当前阶段" : "中断阶段", stage));
        facts.AddRange(Fields(data, ("cleared_runs", "通关局数"), ("abandoned_runs", "放弃后结算局数")));

        var gear = new List<(string, string)>();
        foreach (var member in Objects(Get(round, "team")))
        {
            var list = Objects(member["initial_equipment"]).Select(item =>
            {
                var slot = Field(item, "slot") switch { "attack" => "攻击", "defense" => "防御", "support" => "辅助", var raw => raw };
                return string.Join(" · ", new[] { slot, Field(item, "name") }.Where(part => part.Length > 0));
            });
            gear.Add((First(Field(member, "name"), "已选队员"), First(string.Join("、", list), "未记录")));
        }
        if (Get(round, "pending_role") is { } pending)
            gear.Add((Str(pending), "待选择初装"));

        var groups = new List<DetailGroup> { new("队员初始装备", gear) };
        if (Get(round, "last_assignment") is JsonObject assignment && assignment["position"] is not null)
            groups.Add(new DetailGroup("最近一次战利品分配",
                [("装备", Display(assignment["name"])), ("位置", $"分配页第 {Str(assignment["position"])} 位")]));
        if (data["rounds"] is JsonArray rounds)
        {
            var rows = Objects(rounds).TakeLast(3).Select(roundData =>
            {
                var label = Field(roundData, "outcome") switch { "cleared" => "通关", "abandoned" => "放弃后结算", var raw => raw };
                var parts = new List<string> { label };
                if (roundData["cleared_stages"] is { } stages)
                    parts.Add($"通过 {Str(stages)} 关");
                if (Int(roundData["elapsed_ms"]) is int elapsed && elapsed >= 0)
                {
                    var seconds = elapsed / 1000;
                    parts.Add($"{seconds / 60:00}:{seconds % 60:00}");
                }
                return ($"第 {Str(roundData["run_index"])} 局", string.Join(" · ", parts));
            }).ToArray();
            groups.Add(new DetailGroup(rounds.Count > 3 ? "最近三局" : "逐局结果", rows));
        }
        var headline = outcome switch
        {
            "success" => "全部结算，已返回活动首页", "cancelled" => "无垠乱斗已取消",
            "failed" => "无垠乱斗执行失败", _ => index is > 0 ? $"第 {index} 局 · 无垠乱斗" : "准备无垠乱斗"
        };
        return new Report(outcome, headline, First(reason, Field(data, "error"), Field(data, "reason")),
            facts, groups, target is > 0 && completed.HasValue ? ("整批已结算", completed.Value, target.Value, "局") : null);
    }

    private ToolPage BuildRewards()
    {
        var content = Stack();
        var context = Text();
        content.Children.Add(Group("", context));
        var daily = new ToolAction("领取每日任务奖励", DailyRef, "daily_mission", () => new JsonObject(), "正在收集每日任务奖励……");
        var pass = new ToolAction("领取通行证奖励", BattlePassRef, "battle_pass", () => new JsonObject(), "正在收集通行证奖励……");
        return new ToolPage("日常奖励收集", Scroll(content), daily, pass)
        {
            Modes = [new(0, "每日任务奖励"), new(1, "通行证奖励")],
            ModeChanged = index => context.Text = index == 0
                ? "检查每日任务页，领取可用的任务和活跃度奖励。"
                : "检查通行证红点，领取对应的任务和手册奖励。"
        };
    }

    private static Report RewardsResult(ToolRun run, JsonObject payload, string framework, string reason, bool interrupted)
    {
        if (framework == "cancelled" || interrupted)
            return new Report("cancelled", "奖励收集已停止", reason);
        var mode = run.Action.Mode;
        var label = mode == "battle_pass" ? "通行证" : "每日任务";
        var status = Field(payload, "status");
        var success = framework == "success" && Bool(payload["success"]) == true
            && Field(payload, "component") == mode && Bool(payload["returned_to_main"]) == true
            && status is "collected" or "nothing_to_claim" or "skipped_no_reminder";
        if (!success)
            return new Report(status == "cancelled" ? "cancelled" : "failed", $"{label}奖励收集未完成",
                First(reason, Field(payload, "message"), Field(payload, "reason"), $"未确认{label}奖励收集完成并返回主界面。"));
        var headline = status switch
        {
            "collected" => $"{label}奖励收集完成，已返回主界面。",
            "nothing_to_claim" => $"没有可领取的{label}奖励，已返回主界面。",
            _ => $"{label}没有红点，已跳过，保持在主界面。"
        };
        var facts = new List<(string, string)>();
        if (mode == "battle_pass" && Int(payload["passes_processed"]) is int passes && passes >= 0)
            facts.Add(("已处理通行证", passes.ToString()));
        if (Int(payload["claim_clicks"]) is int clicks && clicks >= 0)
            facts.Add(("领取操作次数", clicks.ToString()));
        return new Report("success", headline, Facts: facts);
    }

    private ToolPage BuildAffix(JsonNode? config)
    {
        var content = Stack();
        var form = Stack();
        content.Children.Add(form);
        var readNote = Caption("读取当前候选词缀，保留游戏界面供你核对。");
        content.Children.Add(readNote);
        var catalog = new Dictionary<int, JsonObject>();
        var catalogError = "";
        try
        {
            var root = First(Environment.GetEnvironmentVariable("AURA_BASE_PATH") ?? "", _session.RootPath);
            foreach (var row in Objects(ReadCatalog(root, "data/meta/affix_refresh.json")["affixes"]))
                if (Int(row["id"]) is int id && id > 0)
                    catalog.TryAdd(id, row);
            if (catalog.Count == 0)
                catalogError = "词缀目录为空，请更新资源。";
        }
        catch (Exception error) when (error is IOException or InvalidDataException or JsonException or UnauthorizedAccessException)
        {
            catalogError = "无法读取词缀目录：" + error.Message;
        }

        var options = new List<Option<int>> { new(0, "请选择目标词缀") };
        options.AddRange(catalog.Select(pair => new Option<int>(pair.Key,
            First(Field(pair.Value, "description"), Field(pair.Value, "text"), pair.Key.ToString())
                .Replace("%s", "数值", StringComparison.Ordinal).Replace("%%", "%", StringComparison.Ordinal))));
        var target = Choice(options, Int(Get(config, "target_affix_id")) ?? 0);
        var search = new TextBox { MinWidth = 120, Margin = new Thickness(0, 2, 0, 2) };
        Row(form, "搜索词缀", search);
        Row(form, "目标词缀", target);
        var comparison = Choice(new Option<string>[] { new("any", "任意数值"), new("gte", "至少达到指定值"),
            new("eq", "等于指定值"), new("max", "满值") }, First(Field(config, "comparison"), "gte"));
        Row(form, "数值要求", comparison);
        var threshold = new TextBox
        {
            Text = Get(config, "threshold") is { } saved ? Str(saved) : "1",
            Margin = new Thickness(0, 2, 0, 2), ToolTip = "十进制数值，例如 0.5"
        };
        Row(form, "要求数值", threshold);
        var range = Text();
        Row(form, "目录数值范围", range);
        var film = new IntegerBox("最多刷新轮数", 0, 9999, Int(Get(config, "max_film_cost")) ?? 20)
        {
            ToolTip = "每提交一轮计数一次，0 表示仅检查已有候选。"
        };
        Row(form, "最多刷新轮数", film);
        form.Children.Add(Text("请选择该装备可获得的词缀。轮数上限为 0 时仅检查已有候选。"));
        var summary = Caption();
        AutomationProperties.SetLiveSetting(summary, AutomationLiveSetting.Polite);
        form.Children.Add(summary);

        InitializeAffixLogs();

        JsonObject Collect(bool forRun)
        {
            var id = Pick<int>(target);
            var row = catalog.GetValueOrDefault(id);
            if (forRun && row is null)
                throw new InvalidOperationException(First(catalogError, "请从词缀目录中选择目标。"));
            var op = Pick<string>(comparison);
            var value = threshold.Text.Trim();
            if (op is "gte" or "eq")
            {
                var number = AffixDecimal(value);
                if (forRun && row is not null)
                {
                    var minimum = AffixDecimal(Field(row, "min_value"));
                    var maximum = AffixDecimal(Field(row, "max_value"));
                    var step = AffixDecimal(Field(row, "step"));
                    if (number < minimum || number > maximum)
                        throw new InvalidOperationException("要求数值超出目录中的词缀范围。");
                    if (op == "eq" && step > 0 && (number - minimum) % step != 0)
                        throw new InvalidOperationException("要求数值不在词缀的数值档位中。");
                }
            }
            else
                value = "";

            return new JsonObject
            {
                ["target_affix_id"] = id > 0 ? JsonValue.Create(id) : null,
                ["comparison"] = op, ["threshold"] = value,
                ["max_film_cost"] = film.Value, ["auto_replace"] = false
            };
        }
        var changingSearch = false;
        bool Sync(bool save)
        {
            var id = target.SelectedItem is Option<int> selected ? selected.Value : 0;
            var row = catalog.GetValueOrDefault(id);
            range.Text = row is null ? "选择词缀后显示目录数值范围和档位"
                : $"{Field(row, "min_value")} ～ {Field(row, "max_value")} {Field(row, "unit")} · 档位间隔 {Field(row, "step")}";
            threshold.IsEnabled = Pick<string>(comparison) is "gte" or "eq";
            if (save)
                QueueConfig(Affix, () => Collect(false));
            var valid = true;
            try
            {
                var values = Collect(true);
                var suffix = threshold.IsEnabled ? $" {Field(values, "threshold")}{Field(row, "unit")}" : "";
                summary.SetResourceReference(TextBlock.ForegroundProperty, "CaptionBrush");
                LiveText(summary, $"{target.SelectedItem} · {comparison.SelectedItem}{suffix} · 最多刷新 {Field(values, "max_film_cost")} 轮");
            }
            catch (InvalidOperationException error)
            {
                valid = false;
                summary.SetResourceReference(TextBlock.ForegroundProperty, "WarningBrush");
                LiveText(summary, error.Message);
            }
            return valid;
        }

        var validRun = Sync(false);
        void Changed()
        {
            if (changingSearch)
                return;
            validRun = Sync(true);
            if (_selected == Affix && _initialized)
                RefreshActions();
        }

        search.TextChanged += (_, _) =>
        {
            var old = target.SelectedItem as Option<int>;
            var selected = (old?.Value > 0 ? old : null);
            var query = search.Text.Trim();
            var matches = options.Where(option => option.Value == 0 || option.Label.Contains(query, StringComparison.OrdinalIgnoreCase)
                || option.Value.ToString(CultureInfo.InvariantCulture).Contains(query, StringComparison.Ordinal)).ToList();
            var previous = selected is null ? null : matches.FirstOrDefault(option => option.Value == selected.Value);
            if (selected is not null && previous is null)
                matches.Insert(1, selected);
            changingSearch = true;
            target.ItemsSource = matches;
            target.SelectedItem = previous ?? selected ?? matches[0];
            changingSearch = false;
        };
        target.SelectionChanged += (_, _) => Changed();
        comparison.SelectionChanged += (_, _) => Changed();
        threshold.TextChanged += (_, _) => Changed();
        film.Changed += Changed;
        var run = new ToolAction("开始刷新词缀", AffixRunRef, "run", () => new JsonObject { ["config"] = Collect(true) },
            "正在检查并读取当前候选……", Valid: () => validRun);
        var read = new ToolAction("读取当前词缀", AffixReadRef, "read", () => new JsonObject { ["config"] = new JsonObject() },
            "正在读取当前词缀替换界面……");
        return new ToolPage("刷新词缀", Scroll(content), run, read)
        {
            Modes = [new(0, "自动刷新"), new(1, "只读当前界面")],
            ModeChanged = index =>
            {
                form.Visibility = index == 0 ? Visibility.Visible : Visibility.Collapsed;
                readNote.Visibility = index == 1 ? Visibility.Visible : Visibility.Collapsed;
            },
            SetEditable = enabled => form.IsEnabled = enabled,
            ResultContent = index => _affixLogs[index == 0 ? "run" : "read"].Panel
        };
    }

    private static decimal AffixDecimal(string value)
    {
        if (!Regex.IsMatch(value, @"^[0-9]+(?:\.[0-9]+)?$") ||
            !decimal.TryParse(value, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var number))
            throw new InvalidOperationException("数值要求必须填写非负十进制数字。");
        return number;
    }

    private Report AffixReport(ToolRun run, JsonObject data, string outcome, string reason = "")
    {
        var reading = run.Action.Mode == "read";
        var stage = Translate(run.LastStage, AffixStages);
        var code = Field(data, "reason");
        var readyForManual = outcome == "success" && Bool(data["matched"]) == true
            && Field(data, "status") == "completed" && code == "target_found";
        var headline = outcome switch
        {
            "running" => reading ? "正在读取界面" : "正在刷新",
            "cancelled" => "刷新词缀已停止",
            "success" when reading => "读取完成",
            "success" when readyForManual => "已命中目标，请手动替换",
            _ when code is "budget_exhausted" or "budget_reached" or "film_limit_reached" or "refresh_limit_reached"
                => "达到刷新轮数上限，未命中目标",
            _ => "刷新词缀已停止"
        };
        if (stage.Length > 0)
            headline += " · " + stage;

        var facts = new List<(string, string)>();
        var limit = data["refresh_limit"] ?? data["film_limit"] ?? Get(run.Inputs["config"], "max_film_cost");
        var count = Int(data["refresh_count"] ?? data["film_spent"]);
        if (!reading && count is not null)
            facts.Add(("本次已提交", $"{count} / {Display(limit)} 轮"));
        var candidate = data["current_candidate"];
        var snapshotRead = reading && outcome == "success" && Bool(Get(data["snapshot"], "valid")) == true;
        if (snapshotRead)
            candidate = Get(data["snapshot"], "candidate");
        if (candidate is not null || snapshotRead)
            facts.Add(("当前候选", First(Field(candidate, "text"), "暂无候选")));

        UpdateAffixLog(run, data, outcome == "running");
        var total = Int(limit);
        var detail = readyForManual ? reason : outcome == "running" ? First(Field(data, "message"), Field(data, "error"))
            : First(reason, Field(data, "message"), Field(data, "error"), code);
        if (Bool(data["result_uncertain"]) == true)
            detail = ("警告：操作结果尚未确认，请查看保留的游戏画面。" + Environment.NewLine + detail).TrimEnd();
        return new Report(outcome, headline, detail, facts,
            Meter: !reading && total is > 0 && count.HasValue ? ("已提交刷新", count.Value, total.Value, "轮") : null,
            AwaitingGameConfirmation: readyForManual);
    }
}
