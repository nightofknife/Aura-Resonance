using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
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
    internal static readonly IReadOnlyDictionary<string, string> DiveRunStrategies = new Dictionary<string, string>
    {
        ["encounter_then_inspiration"] = "刷灵感",
        ["score"] = "刷分",
        ["speedrun"] = "速通"
    };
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

    private DiveDisplayCatalog? _diveCatalog;
    private DiveSceneView? _diveSceneView;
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
        plannedOptions.Children.Add(Caption("从当前棋盘或位面间隙开始，每回合按所选打法重新规划。无法补齐五人时停在结算画面。"));
        content.Children.Add(plannedOptions);

        var runStrategy = Choice(DiveRunStrategies.Select(pair => new Option<string>(pair.Key, pair.Value)),
            First(Field(config, "strategy"), "encounter_then_inspiration"));
        runStrategy.ToolTip = "优先确保能在剩余回合内遇到奇点。刷灵感优先收集灵感，刷分尽量多走回合，速通尽早相遇。";
        Row(content, "运行打法", runStrategy);
        var retry = new IntegerBox("每场最多重打次数", 0, int.MaxValue, Int(Get(config, "battle_retry_limit")) ?? 0)
        {
            ToolTip = "每场分别计数。完整循环在结算后继续下一局。"
        };
        Row(content, "每场最多重打次数（0 直接结算）", retry);

        var advancedOptions = Stack();
        var battleTimeout = new IntegerBox("战斗超时", 1, 600, Int(Get(config, "battle_timeout_sec")) ?? 180)
        {
            ToolTip = "每场从首次开战到识别胜负结算的最长等待时间。"
        };
        var boardTimeout = new IntegerBox("棋盘读取超时", 1, 600, Int(Get(config, "board_read_timeout_sec")) ?? 120)
        {
            ToolTip = "每回合等待桥接器返回可用棋盘的时间上限。"
        };
        var safety = new IntegerBox("单局回合上限", 1, 100, Int(Get(config, "safety_round_limit")) ?? 100)
        {
            ToolTip = "同一局内跨位面累计棋盘回合。达到上限后停止自动运行。"
        };
        Row(advancedOptions, "战斗超时（秒）", battleTimeout);
        Row(advancedOptions, "棋盘读取超时（秒）", boardTimeout);
        Row(advancedOptions, "单局回合上限", safety);
        content.Children.Add(new Expander
        {
            Header = "高级运行参数",
            Content = advancedOptions,
            IsExpanded = false,
            Margin = new Thickness(0, 8, 0, 0)
        });

        IndependentDivePolicies? policies = null;
        JsonObject Persisted()
        {
            var inputs = policies!.Collect();
            inputs["strategy"] = Pick<string>(runStrategy);
            inputs["battle_retry_limit"] = retry.Value;
            inputs["battle_timeout_sec"] = battleTimeout.Value;
            inputs["board_read_timeout_sec"] = boardTimeout.Value;
            inputs["safety_round_limit"] = safety.Value;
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
        battleTimeout.Changed += Persist;
        boardTimeout.Changed += Persist;
        safety.Changed += Persist;
        runStrategy.SelectionChanged += async (_, _) =>
        {
            Persist();
            await SavePendingConfigAsync();
        };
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
            return inputs;
        }

        var loop = new ToolAction("开始深潜循环", DiveLoopRef, "loop", LoopInputs, "正在检查活动首页……");
        var planned = new ToolAction("运行当前关卡", DivePlannedRef, "planned_run", PlannedInputs, "正在检查当前关卡……");
        return new ToolPage("识海深潜", Scroll(content), loop, planned)
        {
            Modes = [new(0, "完整循环"), new(1, "关卡内自动运行")],
            ResultContent = _ => _diveSceneView ??= new DiveSceneView(),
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
                layoutCaption.Text = "已选择布局文件";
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

    internal static string DivePhaseLabel(string phase, string stage) =>
        phase.Length > 0 ? DivePhases.GetValueOrDefault(phase, "识海深潜运行中") :
        LoopStages.GetValueOrDefault(stage, "准备识海深潜");

    internal DiveSceneReader CreateDiveReader() => new(_diveCatalog ??= new DiveDisplayCatalog(_session.RootPath));

    internal static string DiveReason(string text) =>
        text == "diagnostic_path_omitted" || System.Text.RegularExpressions.Regex.IsMatch(text, @"[A-Za-z]:[\\/]|\\\\|(?:^|\s)/(?:[^/\s]+/)+")
            ? "详细原因已记录到运行日志。" : text;

    internal static bool IsDiveRoute(string taskId, string taskRef, string mode) => taskId == Dive &&
        (taskRef == DiveLoopRef && mode == "loop" || taskRef == DivePlannedRef && mode == "planned_run");

    private Report DiveRunReport(ToolRun run, JsonObject payload, string outcome, string reason = "")
    {
        var loop = run.Action.Mode == "loop";
        var scene = (run.DiveReader ??= CreateDiveReader()).Read(payload, loop, run.Cid, outcome, Field(run.Inputs, "strategy"));
        var completed = Int(payload["completed_runs"]);
        var goal = Int(payload["loop_count"] ?? run.Inputs["loop_count"]);
        return new Report(outcome, scene.Phase, DiveReason(First(reason, Field(payload, "reason"))),
            Meter: loop && completed >= 0 && goal > 0 ? ("已计入循环", completed.Value, goal.Value, "局") : null,
            Dive: scene);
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
            MessageBox.Show(Window.GetWindow(this), "无法打开文件，请检查文件是否存在。", label, MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }
}
