using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private static readonly string[] DiveDepths = ["Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ"];
    private static readonly Dictionary<string, string> OpeningStrategies = new()
    {
        ["source"] = "源流之策", ["waxing_waning"] = "盈缺之策",
        ["revival"] = "回生之策", ["defense"] = "捍卫之策"
    };
    private static readonly Dictionary<string, string> LoopStages = new()
    {
        ["ready"] = "检查活动首页", ["entry"] = "进入活动", ["single"] = "单局运行",
        ["cleanup"] = "结算收尾", ["activity_home"] = "已回到活动首页"
    };
    private static readonly Dictionary<string, string> DivePhases = new()
    {
        ["initializing"] = "准备运行", ["check"] = "检查关卡状态",
        ["observe"] = "观察棋盘", ["scan"] = "扫描魔方布局", ["scan_turn"] = "扫描当前回合布局",
        ["accept_scan"] = "核对扫描结果", ["reset_wide"] = "重置到宽视图", ["wide_reference"] = "确认三面与玩家位置",
        ["read_registration_anchors"] = "补读定位图案", ["supplement_cells"] = "补读行动所需格",
        ["planning"] = "计算移动方案", ["plan"] = "计算移动方案", ["operation"] = "执行玩家行动",
        ["operation_outcome"] = "确认行动结果", ["verify_move"] = "核验玩家位置",
        ["event_dispatch"] = "处理节点事件", ["enemy_wait"] = "等待奇点行动",
        ["plane_transition"] = "等待位面转换", ["rest_area"] = "处理位面间隙",
        ["next_plane_wait"] = "等待下一位面棋盘", ["shortage_settlement"] = "缺员结算",
        ["formation_shortage_settlement"] = "编队缺员结算", ["node_event_restart"] = "处理本局重开",
        ["stopped"] = "已停止运行", ["execute"] = "执行玩家行动", ["move"] = "移动玩家",
        ["rotate"] = "旋转魔方层", ["event"] = "处理节点事件", ["battle"] = "处理战斗",
        ["wait_enemy"] = "等待奇点行动", ["enemy"] = "等待奇点行动", ["next_plane"] = "进入下一位面",
        ["transition"] = "等待位面转换", ["settlement"] = "结算", ["terminal"] = "结算", ["blocked"] = "等待人工处理"
    };

    private readonly JsonSerializerOptions _prettyJson = new(JsonSerializerOptions.Default)
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };

    private Dictionary<int, string>? _diveMemberNames;
    private StackPanel _diveDeveloperResults = null!;
    private Button _scanReportButton = null!;
    private Button _planReportButton = null!;
    private string _scanReport = "";
    private string _planReport = "";

    private ToolPage BuildDive(JsonNode? config)
    {
        var content = Stack();
        content.Children.Add(Caption("运行前请在「设置 → 游戏与启动」开启「使用桥接输入器」。"));

        var loopOptions = Stack();
        loopOptions.Children.Add(Caption("从活动首页开始，每局结算后返回首页。"));
        var depths = DiveDepths.Select((caption, index) => new Option<int>(index + 1, caption));
        var depth = Choice(depths, 1);
        var opening = Choice(OpeningStrategies.Select(pair => new Option<string>(pair.Key, pair.Value)), "source");
        var count = new IntegerBox("循环次数", 0, int.MaxValue, 1);
        var countFailed = Check("失败局是否记录", Bool(Get(config, "count_failed_runs")) == true);
        countFailed.ToolTip = "勾选后，失败且完成结算的局也计入循环次数。";
        Row(loopOptions, "下潜深度", depth);
        Row(loopOptions, "开局策略", opening);
        Row(loopOptions, "循环次数（0 持续循环）", count);
        loopOptions.Children.Add(countFailed);
        content.Children.Add(loopOptions);

        var plannedOptions = Stack();
        plannedOptions.Children.Add(Caption("从当前棋盘或位面间隙开始。每回合重新读盘，优先提高限期内遇到奇点的概率，同概率时优先获取灵感。无法补齐五人时停在结算画面。"));
        var safety = new IntegerBox("自动运行回合安全上限", 1, 100, 100)
        {
            ToolTip = "跨位面累计棋盘回合。达到上限后停在关卡内。完整循环的每局默认上限为 100 回合。"
        };
        Row(plannedOptions, "自动运行回合安全上限", safety);
        content.Children.Add(plannedOptions);

        var retry = new IntegerBox("每场最多重打次数", 0, int.MaxValue, Int(Get(config, "battle_retry_limit")) ?? 0)
        {
            ToolTip = "每场分别计数。完整循环在结算后继续下一局。"
        };
        Row(content, "每场最多重打次数（0 直接结算）", retry);
        IndependentDivePolicies? policies = null;
        JsonObject Persisted()
        {
            var inputs = policies!.Collect();
            inputs["battle_retry_limit"] = retry.Value;
            inputs["count_failed_runs"] = countFailed.IsChecked == true;
            return inputs;
        }
        void Persist() => QueueConfig("deep_dive", Persisted);
        var policyOptions = Stack();
        policies = new IndependentDivePolicies(policyOptions, _session.RootPath, this, config, Persist);
        content.Children.Add(new Expander
        {
            Header = "行动策略",
            Content = policyOptions,
            Margin = new Thickness(0, 8, 0, 0)
        });
        retry.Changed += Persist;
        countFailed.Checked += (_, _) => Persist();
        countFailed.Unchecked += (_, _) => Persist();

        JsonObject LoopInputs()
        {
            var inputs = Persisted();
            inputs["loop_count"] = count.Value;
            inputs["dive_depth"] = Pick<int>(depth);
            inputs["opening_strategy"] = Pick<string>(opening);
            return inputs;
        }

        JsonObject PlannedInputs()
        {
            var inputs = Persisted();
            inputs.Remove("count_failed_runs");
            inputs["safety_round_limit"] = safety.Value;
            return inputs;
        }

        var loop = new ToolAction("开始深潜循环", DiveLoopRef, "loop", LoopInputs, "正在检查活动首页……");
        var planned = new ToolAction("运行当前关卡", DivePlannedRef, "planned_run", PlannedInputs, "正在检查当前关卡……");
        return new ToolPage("识海深潜", Scroll(content), loop, planned)
        {
            Modes = [new(0, "完整循环"), new(1, "关卡内自动运行")],
            ModeChanged = index =>
            {
                loopOptions.Visibility = index == 0 ? Visibility.Visible : Visibility.Collapsed;
                plannedOptions.Visibility = index == 1 ? Visibility.Visible : Visibility.Collapsed;
            }
        };
    }

    private ToolPage BuildDiveDeveloper()
    {
        var content = Stack();
        var scanOptions = Stack();
        scanOptions.Children.Add(Caption("请开启桥接输入器并打开当前棋盘。可导出六面节点与对象位置的报告。"));
        content.Children.Add(scanOptions);
        var scanResult = Stack();
        var planResult = Stack();
        _scanReportButton = Button("打开扫描报告", () => OpenLocalFile(_scanReport, "扫描报告"));
        _planReportButton = Button("打开方案", () => OpenLocalFile(_planReport, "移动方案"));
        _scanReportButton.IsEnabled = _planReportButton.IsEnabled = false;
        var scanActions = Buttons();
        scanActions.Children.Add(_scanReportButton);
        scanResult.Children.Add(scanActions);
        var planActions = Buttons();
        planActions.Children.Add(_planReportButton);
        planResult.Children.Add(planActions);

        var plan = Stack();
        plan.Children.Add(Text("移动规划默认使用最近一次完整扫描或已确认目标的扫描，也可选择已有布局 JSON。请确认游戏布局仍与扫描一致。"));
        var strategy = Choice(new Option<string>[] { new("chase", "只追奇点"), new("inspiration", "灵感收益优先") }, "chase");
        var turnCount = new IntegerBox("规划回合数", 1, 30, 6);
        Row(plan, "规划策略", strategy);
        Row(plan, "规划回合数", turnCount);
        var layoutPath = "";
        var layoutCaption = Text("自动使用最近可规划扫描");
        plan.Children.Add(layoutCaption);
        var layoutActions = Buttons();
        layoutActions.Children.Add(Button("选择布局", () =>
        {
            var dialog = new OpenFileDialog { Title = "选择魔方扫描布局", Filter = "布局 JSON (*.json)|*.json", CheckFileExists = true };
            if (layoutPath.Length > 0)
                dialog.FileName = layoutPath;
            if (dialog.ShowDialog(Window.GetWindow(this)) == true)
            {
                layoutPath = dialog.FileName;
                layoutCaption.Text = layoutPath;
            }
        }));
        layoutActions.Children.Add(Button("使用最近扫描", () =>
        {
            layoutPath = "";
            layoutCaption.Text = "自动使用最近可规划扫描";
        }));
        plan.Children.Add(layoutActions);
        content.Children.Add(plan);
        _diveDeveloperResults = Stack();
        planResult.Children.Add(_diveDeveloperResults);

        var scan = new ToolAction("扫描魔方布局", DiveScanRef, "scan", () => new JsonObject(), "正在扫描魔方布局……");
        var solve = new ToolAction("生成移动方案", DivePlanRef, "plan", () => new JsonObject
        {
            ["strategy"] = Pick<string>(strategy), ["turn_budget"] = turnCount.Value,
            ["layout_path"] = layoutPath, ["time_budget_sec"] = 30
        }, "正在离线计算移动方案……");
        return new ToolPage("识海开发工具", Scroll(content), scan, solve)
        {
            Modes = [new(0, "布局扫描"), new(1, "离线移动规划")],
            ModeChanged = index =>
            {
                scanOptions.Visibility = index == 0 ? Visibility.Visible : Visibility.Collapsed;
                plan.Visibility = index == 1 ? Visibility.Visible : Visibility.Collapsed;
            },
            SetEditable = enabled => plan.IsEnabled = enabled,
            ResultContent = index => index == 0 ? scanResult : planResult
        };
    }

    private Report DiveRunReport(ToolRun run, JsonObject payload, string outcome, string reason = "")
    {
        var loop = run.Action.Mode == "loop";
        var facts = new List<(string, string)>();
        var groups = new List<DetailGroup>();
        var stage = Field(payload, "stage");
        JsonNode? sample = payload;
        (string Label, double Done, double Total, string Unit)? meter = null;
        if (loop)
        {
            var index = Int(payload["run_index"]);
            var completed = Int(payload["completed_runs"]);
            var target = Int(payload["loop_count"] ?? run.Inputs["loop_count"]);
            var depth = Int(payload["dive_depth"] ?? run.Inputs["dive_depth"]);
            var opening = First(Field(payload, "opening_strategy"), Field(run.Inputs, "opening_strategy"));
            var cycle = new List<(string, string)>();
            if (index is > 0)
                cycle.Add(("当前局次", $"第 {index} 局"));
            if (target is > 0 && completed.HasValue)
                meter = ("已计入循环", completed.Value, target.Value, "局");
            else if (target == 0)
                cycle.Add(("已计入循环", $"{completed ?? 0} 局 · 持续循环"));
            if (depth is >= 1 and <= 7)
                cycle.Add(("下潜深度", DiveDepths[depth.Value - 1]));
            if (opening.Length > 0)
                cycle.Add(("开局策略", Translate(opening, OpeningStrategies)));
            groups.Add(new DetailGroup("本次循环", cycle));

            sample = null;
            if (stage == "single" && payload["planned_run"] is JsonObject child)
            {
                var cycleCid = Field(payload, "cycle_cid");
                if (cycleCid.Length > 0 && Field(child, "parent_cid") == cycleCid)
                    sample = child;
            }
            if (stage is "cleanup" or "activity_home" || outcome != "running")
            {
                if (payload["last_result"] is JsonObject last &&
                    (sample is null || last.ContainsKey("plane_index") || last.ContainsKey("turns_completed") || last.ContainsKey("outcome")))
                    sample = last;
            }
        }

        var phase = Field(sample, "phase");
        if (sample is JsonObject { Count: > 0 })
        {
            facts.AddRange(Fields(sample, ("plane_index", "最近确认位面"), ("rounds_remaining", "最近读取的剩余回合"),
                ("turns_completed", "本局累计已完成"), ("report_path", "运行报告"), ("json_path", "运行 JSON"),
                ("final_frame", "停止截图"), ("output_dir", "输出目录")));
            if (Get(sample, "observed_party") is JsonObject party && party["members"] is JsonArray members)
            {
                var names = DiveMemberNames();
                facts.Add(("最近出战编队", members.Count > 0
                    ? string.Join("、", Entries(members).Select(Int).OfType<int>()
                        .Select(id => names.GetValueOrDefault(id, $"角色 #{id}")))
                    : "上次读取时未选成员"));
            }
            else if (outcome == "running")
                facts.Add(("最近出战编队", "尚未取得编队或位面间隙的名单"));
            if (Int(Get(Get(sample, "observed_formation"), "level_id")) is > 0 and var level)
                facts.Add(("最近战斗关卡", $"{(Bool(Get(Get(sample, "observed_formation"), "boss")) == true ? "奇点战 · " : "")}关卡 #{level}"));
            if (phase.Length > 0)
                facts.Add(("关卡阶段", Translate(phase, DivePhases)));
            if (phase == "scan_turn" && Int(Get(Get(sample, "scan_progress"), "view_index")) is >= 1 and <= 4 and var angle)
                facts.Add(("正在采集视角", $"{angle} / 4"));
            if (Bool(Get(sample, "encounter_confirmed")) == true)
                facts.Add(("本位面奇点", "已确认接触 · 已识别奇点战编队"));
            else if (outcome == "running" && Field(sample, "status") == "running")
            {
                facts.Add(("本位面奇点", "尚未确认接触"));
                if (Get(sample, "current_plan") is JsonObject currentPlan)
                    groups.Add(new DetailGroup("本回合行动规划", DivePrediction(currentPlan)));
            }
            if (Bool(Get(sample, "terminal_reached")) == true || stage is "cleanup" or "activity_home" || outcome != "running")
            {
                var result = Field(sample, "outcome") switch
                {
                    "victory" => "胜利", "failure" => "失败", "unknown" => "胜负未确认", var raw => raw
                };
                if (result.Length > 0)
                    facts.Add((loop ? "最近一局结果" : "本局结算", result));
            }
        }
        if (loop && payload["last_frame"] is { } frame)
            facts.Add(("最后截图", Str(frame)));

        var headline = outcome switch
        {
            "success" => loop ? "循环完成，已回到活动首页" : "已到达关卡结算",
            "cancelled" => loop ? "完整循环已取消" : "关卡内运行已取消",
            "failed" or "blocked" => loop ? "完整循环已中止" : "关卡内运行已中止",
            _ => loop ? First(Translate(stage, LoopStages), "检查活动首页") : First(Translate(phase, DivePhases), "准备关卡内运行")
        };
        return new Report(outcome, headline, First(reason, Field(payload, "reason"), Field(sample, "reason")), facts, groups, meter);
    }

    private static List<(string, string)> DivePrediction(JsonObject plan)
    {
        var fields = new List<(string, string)>();
        var route = plan["encounter_route"];
        if (Int(Get(route, "moves")) is > 0 and var moves && Int(Get(route, "cells")) is { } cells)
        {
            var rotations = Int(Get(route, "rotations")) is > 0 and var count ? $"，另需层转 {count} 次" : "";
            fields.Add(("预计接触奇点", $"本回合再移动 {moves} 步（共 {cells} 格{rotations}）可接触"));
        }
        var remaining = Int(plan["remaining"]);
        var horizon = Int(Get(plan["solver"], "completed_horizon")) ?? remaining;
        var metrics = plan["metrics"];
        if (Number(Get(metrics, "deadline_encounter_probability")) is >= 0 and <= 1 and var chance && horizon is >= 0)
        {
            var percent = chance.ToString("P1", CultureInfo.InvariantCulture);
            if (chance is > 0 and < 1)
                percent = chance > .9995 ? ">99.9%" : chance < .0005 ? "<0.1%" : percent;
            fields.Add(($"{horizon} 回合内相遇概率", percent));
            if (remaining is not null && horizon < remaining)
                fields.Add(("已求解范围", $"{horizon} / {remaining} 个剩余回合"));
        }
        if (Number(Get(metrics, "expected_encounter_turns_given_deadline")) is >= 0 and var average)
            fields.Add(("限时内相遇时的平均回合", $"{average:F2} 回合"));
        if (Number(plan["solve_seconds"]) is >= 0 and var seconds)
            fields.Add(("本次求解耗时", $"{seconds:F2} 秒"));
        return fields;
    }

    private Dictionary<int, string> DiveMemberNames()
    {
        if (_diveMemberNames is not null)
            return _diveMemberNames;
        var names = new Dictionary<int, string>();
        try
        {
            foreach (var role in Objects(ReadCatalog(_session.RootPath, "data/meta/love_bento.json")["roles"]))
                if (Int(role["id"]) is { } id && Field(role, "name") is { Length: > 0 } name)
                    names[id] = name;
        }
        catch (Exception error) when (error is IOException or InvalidDataException or JsonException or UnauthorizedAccessException) { }
        _diveMemberNames = names;
        return names;
    }

    private Report DiveDeveloperResult(ToolRun run, JsonObject payload, string framework, string reason)
    {
        var status = Field(payload, "status");
        var scan = run.Action.Mode == "scan";
        if (scan)
        {
            _scanReport = Field(payload, "report_path");
            _scanReportButton.IsEnabled = _scanReport.Length > 0;
            var complete = framework == "success" && Bool(payload["success"]) == true && status == "completed" && Bool(payload["layout_complete"]) == true;
            var targets = framework == "success" && Bool(payload["success"]) == true && status == "targets_ready"
                && Bool(payload["targets_ready"]) == true && Field(payload, "recognition_goal") == "targets";
            var outcome = complete || targets ? "success" : framework == "cancelled" || status == "cancelled" ? "cancelled" : "failed";
            var headline = complete ? "布局扫描完成，请人工对照输出" : targets ? "目标识别完成，请人工对照输出"
                : outcome == "cancelled" ? "扫描已取消" : status == "partial" ? "扫描结束，布局仍有未知或冲突" : "扫描未能完成";
            var facts = new List<(string, string)>();
            if (payload["known_cells"] is { } known)
            {
                var size = Int(payload["size"]) is >= 1 and <= 9 and var n ? n : 3;
                facts.Add(("已识别", $"{Str(known)} / {6 * size * size} 格"));
            }
            var faces = payload["faces_observed"] switch
            {
                JsonObject obj => obj.Count.ToString(), JsonArray items => items.Count.ToString(), var value => Str(value)
            };
            if (faces.Length > 0)
                facts.Add(("已观察", faces + " / 6 面"));
            if (targets)
                facts.Add(("", "目标位置已确认，完整布局仍需另行核验。"));
            facts.AddRange(Fields(payload, ("report_path", "报告"), ("json_path", "布局 JSON"),
                ("output_dir", "输出目录"), ("last_frame", "最后截图"), ("report_error", "报告导出异常")));
            return new Report(outcome, headline, First(reason, Field(payload, "reason")), facts);
        }

        _planReport = Field(payload, "report_path");
        _planReportButton.IsEnabled = _planReport.Length > 0;
        _diveDeveloperResults.Children.Clear();
        var solved = framework == "success" && status == "solved" && Bool(payload["success"]) == true;
        var metrics = payload["metrics"];
        var summary = new List<(string, string)>();
        var labels = new (string Key, string Label)[]
        {
            ("deadline_encounter_probability", "限时到达率"), ("expected_new_inspirations", "平均获取灵感"),
            ("expected_successful_new_inspirations", "按期到达灵感收益"), ("expected_boss_consumed_inspirations", "平均被奇点摧毁灵感"),
            ("expected_encounter_turns_given_deadline", "按期到达平均回合"), ("optimal_expected_turns", "最短平均回合"),
            ("reward_lookahead_expected_new_inspirations", "未来两回合预计拾取灵感")
        };
        foreach (var (key, label) in labels)
        {
            if (key == "reward_lookahead_expected_new_inspirations" && Get(metrics, "expected_new_inspirations") is not null)
                continue;
            if (Number(Get(metrics, key)) is { } number)
                summary.Add((label, key == "deadline_encounter_probability"
                    ? number is > .9999995 and < 1 ? ">99.9999%" : $"{number * 100:F4}%"
                    : $"{number:F3}"));
        }
        summary.AddRange(Fields(payload, ("report_path", "方案"), ("json_path", "方案 JSON"), ("output_dir", "输出目录")));
        var details = new JsonObject();
        foreach (var (key, label) in new[]
        {
            ("next_action", "下一步"), ("player_turn_actions", "玩家回合动作"),
            ("metrics", "评估结果"), ("solver", "求解方式")
        })
            if (payload[key] is { } detail)
                details[label] = detail.DeepClone();
        if (details.Count > 0)
            _diveDeveloperResults.Children.Add(new TextBox
            {
                Text = details.ToJsonString(_prettyJson), IsReadOnly = true, AcceptsReturn = true,
                TextWrapping = TextWrapping.Wrap, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, MaxHeight = 240,
                Margin = new Thickness(0, 5, 0, 0)
            });

        var stopped = framework == "cancelled" || status == "cancelled";
        var title = solved ? "移动方案已生成" : stopped ? "移动规划已取消"
            : status == "search_budget_exhausted" ? "计算预算已耗尽，当前结果尚未完成求解" : "未能生成移动方案";
        return new Report(solved ? "success" : stopped ? "cancelled" : "failed", title,
            First(reason, Field(payload, "reason")), summary);
    }

    private void OpenLocalFile(string path, string label)
    {
        if (path.Length == 0)
            return;
        try
        {
            var file = Path.GetFullPath(path, _session.RootPath);
            if (!File.Exists(file))
                throw new FileNotFoundException(label + "文件不存在。");
            Process.Start(new ProcessStartInfo { FileName = file, UseShellExecute = true })?.Dispose();
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or Win32Exception or ArgumentException or InvalidOperationException)
        {
            MessageBox.Show(Window.GetWindow(this), error.Message, label, MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }
}
