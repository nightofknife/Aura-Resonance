using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private void BeginTool(ToolRun run)
    {
        switch (run.PageId)
        {
            case Player:
                if (run.Action.Mode == "cache")
                    _snapshotNote.Text = "正在读取本地缓存……";
                _pages[Player].SetReport(run.Action, PlayerReport(run, new JsonObject(), "running"));
                break;
            case Trade:
                BeginTrade();
                break;
            case Team:
                _teamTree.Items.Clear();
                _teamResults.Visibility = Visibility.Collapsed;
                break;
            case Calculation:
                _recordingResults.Children.Clear();
                _pages[Calculation].SetReport(run.Action, RecordingReport(run.Inputs, "running"));
                break;
            case BsTower:
                _pages[BsTower].SetReport(run.Action, BsTowerReport(run, run.Progress, "running"));
                break;
            case Scuffle:
                _pages[Scuffle].SetReport(run.Action, ScuffleReport(run, run.Progress, "running"));
                break;
            case Affix:
                _affixLogTimer.Stop();
                ResetAffixLog(_affixLogs[run.Action.Mode]);
                run.LastStage = run.Action.Mode == "read" ? "read" : "preflight";
                _pages[Affix].SetReport(run.Action, AffixReport(run, run.Progress, "running"));
                break;
            case Dive:
                _pages[Dive].SetReport(run.Action, DiveRunReport(run, run.Progress, "running"));
                break;
            case Developer:
                if (run.Action.Mode == "scan")
                {
                    _scanReport = "";
                    _scanReportButton.IsEnabled = false;
                }
                else
                {
                    _diveDeveloperResults.Children.Clear();
                    _planReport = "";
                    _planReportButton.IsEnabled = false;
                }
                break;
        }
    }

    private void ApplyToolProgress(ToolRun run, JsonObject data)
    {
        var page = _pages[run.PageId];
        var phase = Field(data, "phase");
        if (phase == "poll_error")
        {
            if (page.ReportFor(run.Action) is { } existing)
                page.SetReport(run.Action, existing with { Reason = "读取进度失败：" + First(FailureReason(data), "等待执行端更新。") });
            return;
        }
        if (phase is "started" or "dispatched" or "cancel_requested")
            return;

        var sample = data["payload"] as JsonObject ?? data;
        if (phase == "snapshot")
        {
            if (run.Action.TaskRef != DivePlannedRef || FinalData(data)["deep_dive_planned_run"] is not JsonObject planned)
                return;
            sample = planned;
        }

        var kind = Field(data, "name");
        var current = page.ReportFor(run.Action);
        switch (run.PageId)
        {
            case Trade:
                current = TradeProgress(run, sample) ?? current;
                break;
            case Calculation when MatchesProgress(kind, "task.resonance_pc_calculation_recording_progress"):
                run.Observe(sample, replace: false);
                current = RecordingReport(Combined(run.Inputs, run.Progress), "running");
                break;
            case BsTower when kind == "task.resonance_pc_bstower_progress":
                if (Int(sample["sequence"]) is not int towerSequence || towerSequence <= (Int(run.Progress["sequence"]) ?? 0))
                    break;
                if (Bool(sample["stop_after_round"]) == true)
                    run.AcceptRoundStop();
                run.Observe(sample, replace: true);
                current = BsTowerReport(run, run.Progress, "running");
                break;
            case Witches when kind == "task.resonance_pc_witches_progress":
                if (Int(sample["sequence"]) is { } step && Int(run.Progress["sequence"]) is { } last && step < last)
                    break;
                run.Observe(sample, replace: true);
                current = WitchesReport(run, run.Progress, "running");
                break;
            case Scuffle when MatchesProgress(kind, "task.resonance_pc_eternal_scuffle_progress"):
                run.Observe(sample, replace: false);
                current = ScuffleReport(run, run.Progress, "running");
                break;
            case Affix when MatchesProgress(kind, "task.resonance_pc_affix_refresh_progress"):
                PreserveAffixObservation(run, sample);
                current = AffixReport(run, run.Progress, "running");
                break;
            case Dive when (phase == "snapshot" || MatchesProgress(kind, run.Action.Mode == "loop"
                ? "task.resonance_pc_deep_dive_loop_progress" : "task.resonance_pc_deep_dive_planned_run_progress")):
                if (Int(sample["sequence"]) is { } sequence && Int(run.Progress["sequence"]) is { } previous && sequence < previous)
                    break;
                run.Observe(sample, replace: true);
                current = DiveRunReport(run, run.Progress, "running");
                break;
        }
        if (current is not null)
            page.SetReport(run.Action, current);
    }

    private static bool MatchesProgress(string received, string expected) => received.Length == 0 || received == expected;

    private static JsonObject Combined(JsonObject previous, JsonObject update)
    {
        var result = (JsonObject)previous.DeepClone();
        Merge(result, update);
        return result;
    }

    private static void PreserveAffixObservation(ToolRun run, JsonObject observation)
    {
        var previous = Int(run.Progress["refresh_count"] ?? run.Progress["film_spent"]);
        var count = Int(observation["refresh_count"] ?? observation["film_spent"]);
        var uncertain = Bool(run.Progress["result_uncertain"]) == true;
        run.Observe(observation, replace: false);
        if (count is not null || previous is not null)
            run.Progress["refresh_count"] = Math.Max(previous ?? 0, count ?? 0);
        if (observation["refresh_limit"] is null && observation["film_limit"] is { } limit)
            run.Progress["refresh_limit"] = limit.DeepClone();
        if (uncertain && Field(observation, "status") is "cancelled" or "failed")
            run.Progress["result_uncertain"] = true;
    }

    private Report CompleteTool(ToolRun run, JsonObject data, bool failureEvent)
    {
        var status = RunnerStatus(data);
        var timeout = Bool(data["gui_timeout_cancelled"]) == true;
        var softStop = Bool(data["gui_soft_stop_requested"]) == true;
        var framework = timeout ? "timeout" : status == "cancelled" || softStop ? "cancelled"
            : failureEvent ? "failed" : status;
        if (framework.Length == 0)
            framework = "failed";
        var failure = timeout ? First(FailureReason(data), "执行超时。") : FailureReason(data);
        var result = FinalData(data);

        JsonObject ResultObject(string key)
        {
            if (result[key] is JsonObject nested)
                return nested;
            if (Get(data["task_result"], key) is JsonObject taskNested)
                return taskNested;
            if (key is not "player_data" && data["task_result"] is JsonObject direct)
                return direct;
            return new JsonObject();
        }

        string Incomplete(JsonObject payload, string defaultText) =>
            First(failure, Field(payload, "message"), Field(payload, "error"), Field(payload, "reason"), defaultText);

        switch (run.PageId)
        {
            case Recruit:
            {
                var snapshot = ResultObject("recruit_history");
                if (framework != "success" || Bool(result["success"]) == false || failure.Length > 0 ||
                    snapshot["groups"] is not JsonObject || _recruitPanel is null)
                    return new Report(framework == "cancelled" ? "cancelled" : "failed",
                        framework == "cancelled" ? "已取消同步" : "同步未完成",
                        Incomplete(snapshot, "未收到完整的招募记录，请确认已开启桥接并停在游戏主界面。"));
                var message = _recruitPanel.Sync(snapshot);
                _pages[Recruit].OpenReports.Remove(run.Action.Mode);
                return new Report("success", message);
            }
            case Player:
            {
                var snapshot = ResultObject("player_data");
                var cache = run.Action.Mode == "cache";
                if (snapshot.Count > 0 && (!cache || framework == "success"))
                {
                    ApplyPlayerSnapshot(snapshot, merge: !cache);
                    if (!cache && framework == "success" && Bool(result["success"]) != false)
                        InvalidateTradePreview("账号数据已更新");
                }
                var success = framework == "success" && snapshot.Count > 0 && Bool(result["success"]) != false && failure.Length == 0;
                var state = framework == "cancelled" ? "cancelled" : success ? "success" : "failed";
                var reason = success ? "" : Incomplete(result, "任务未返回用户数据。");
                if (cache && !success)
                {
                    if (reason.Contains("No cached Resonance PC player data is available", StringComparison.Ordinal))
                        reason = "尚无用户数据缓存，请先刷新用户数据。";
                    _snapshotNote.Text = _snapshotMessage;
                }
                return PlayerReport(run, snapshot, state, reason);
            }
            case Trade:
                return TradeResult(run, result, framework, failure);
            case Prison:
                return PrisonReport(data["task_result"] as JsonObject ?? result, framework, failure);
            case Island:
                return IslandReport(run.Action.Mode, data["task_result"] as JsonObject ?? result, framework, failure);
            case Carriages:
            {
                var receipt = data["task_result"] as JsonObject ?? result;
                if (framework == "cancelled") return new Report("cancelled", "列车盘点已取消", failure);
                if (framework != "success" || failure.Length > 0 || Bool(receipt["success"]) != true ||
                    Field(receipt, "page_state") != "city_main" || receipt["carriage_counts"] is not JsonObject counts ||
                    receipt["garage_counts"] is not JsonObject garage)
                    return new Report("failed", "列车盘点未完成", Incomplete(receipt, "未收到完整盘点结果。"));
                var details = counts.Select(pair => (pair.Key, $"{Str(pair.Value)} 节")).ToList();
                var reserves = garage.Select(pair => (pair.Key, $"{Str(pair.Value)} 节")).ToList();
                return new Report("success", $"车上 {Str(receipt["total_carriages"])} 节，车库 {Str(receipt["garage_used"])} 节",
                    Facts: Fields(receipt, ("train_capacity", "编组上限"), ("garage_capacity", "车库容量")).ToList(),
                    Groups: [new DetailGroup("车上", details), new DetailGroup("车库", reserves)]);
            }
            case Team:
            {
                var team = ResultObject("team_recommendations");
                if (framework != "cancelled" && (Field(team, "status") == "blocked" ||
                    framework == "success" && failure.Length == 0))
                    return TeamResult(team);

                return new Report(framework == "cancelled" ? "cancelled" : "failed",
                    framework == "cancelled" ? "配队匹配已取消" : "匹配失败",
                    Incomplete(team, "任务未返回配队匹配结果。"));
            }
            case Calculation:
            {
                var recording = ResultObject("calculation_recording");
                var state = framework == "cancelled" || Field(recording, "status") == "cancelled" ? "cancelled"
                    : framework == "success" && Field(recording, "status") == "completed" ? "success" : "failed";
                var merged = Combined(Combined(run.Inputs, run.Progress), recording);
                return RecordingReport(merged, state,
                    state == "success" ? "" : Incomplete(recording, "任务未确认完成虚演刻录。"));
            }
            case BsTower:
            {
                var tower = ResultObject(BsTower);
                var target = Int(run.Inputs["run_count"]);
                var completed = Int(tower["completed_runs"]);
                var outcome = Field(tower, "status");
                var reachedLimit = Field(tower, "reason") is "stop_after_round" or "soul_target_reached" or "clarity_reserve";
                var state = framework == "cancelled" || outcome == "cancelled" ? "cancelled"
                    : framework == "success" && outcome == "blocked" ? "blocked"
                    : framework == "success" && failure.Length == 0 && outcome == "completed"
                      && Bool(tower["success"]) != false && completed is >= 0
                      && (target == 0 || completed == target || reachedLimit && completed < target)
                      ? "success" : "failed";
                var sample = tower.ContainsKey("scene") ? tower : Combined(run.Progress, tower);
                return BsTowerReport(run, sample, state,
                    state is "blocked" or "failed" ? Incomplete(tower, "冬之塔未确认完成指定轮数。") : "");
            }
            case Witches:
            {
                var resultData = ResultObject(Witches);
                var state = framework == "cancelled" || Field(resultData, "status") == "cancelled" ? "cancelled"
                    : framework == "success" && failure.Length == 0 && Field(resultData, "status") == "completed"
                      && Bool(resultData["success"]) != false ? "success" : "failed";
                var sample = resultData["run_index"] is not null ? resultData : Combined(run.Progress, resultData);
                return WitchesReport(run, sample, state,
                    state == "failed" ? Incomplete(resultData, "书林迷津未返回完整结果。") : "");
            }
            case Scuffle:
            {
                var scuffle = ResultObject("eternal_scuffle");
                run.Observe(scuffle, replace: false);
                var target = Int(run.Progress["run_count"] ?? run.Inputs["run_count"]);
                var completed = Int(run.Progress["completed_runs"]);
                var success = framework == "success" && Bool(scuffle["success"]) == true && Field(scuffle, "status") == "completed"
                    && target is > 0 && completed == target;
                var state = framework == "cancelled" || Field(scuffle, "status") == "cancelled"
                    ? "cancelled" : success ? "success" : "failed";
                return ScuffleReport(run, run.Progress, state,
                    success ? "" : Incomplete(scuffle, "任务未完整完成。"));
            }
            case Affix:
            {
                var affix = ResultObject("affix_refresh");
                var read = run.Action.Mode == "read";
                var success = framework == "success" && Bool(affix["success"]) == true
                    && (!read || Bool(Get(affix["snapshot"], "valid")) == true);
                var state = framework == "cancelled" || Field(affix, "status") == "cancelled" ? "cancelled"
                    : success && Field(affix, "status") == "stopped" ? "stopped" : success ? "success" : "failed";
                PreserveAffixObservation(run, affix);
                return AffixReport(run, run.Progress, state, success ? "" : Incomplete(affix, "任务未确认词缀结果。"));
            }
            case Rewards:
            {
                var rewards = data["task_result"] is JsonObject taskResult && taskResult.ContainsKey("component") ? taskResult : result;
                return RewardsResult(run, rewards, framework, failure, softStop);
            }
            case Dive:
            {
                var loop = run.Action.Mode == "loop";
                var dive = ResultObject(loop ? "deep_dive_loop" : "deep_dive_planned_run");
                var success = framework == "success" && Bool(dive["success"]) == true
                    && (loop || Bool(dive["terminal_reached"]) == true && Field(dive, "status") == "completed");
                var state = framework == "cancelled" || Field(dive, "status") == "cancelled" ? "cancelled"
                    : success ? "success" : Field(dive, "status") == "blocked" ? "blocked" : "failed";
                return DiveRunReport(run, Combined(run.Progress, dive), state,
                    success ? "" : Incomplete(dive, "任务没有确认完成识海深潜。"));
            }
            case Developer:
            {
                var developer = ResultObject(run.Action.Mode == "scan" ? "deep_dive_scan" : "deep_dive_plan");
                return DiveDeveloperResult(run, developer, framework,
                    First(failure, Field(developer, "reason"), developer.Count == 0 ? "任务未返回结果。" : ""));
            }
            default:
                return new Report("failed", "任务未完成", failure);
        }
    }

    private static Report PlayerReport(ToolRun run, JsonObject payload, string state, string reason = "")
    {
        var metadata = payload["metadata"];
        if (run.Action.Mode == "cache")
        {
            var title = state switch
            {
                "running" => "正在读取本地缓存……", "success" => "已读取最新缓存",
                "cancelled" => "缓存读取已停止", _ => "缓存读取失败"
            };
            var updated = Get(metadata, "updated_at") ?? Get(metadata, "refreshed_at");
            return new Report(state, title, reason,
                updated is not null ? [("快照更新于", Timestamp(updated))] : null);
        }

        var stageLabels = PlayerStages.ToDictionary(stage => stage.Key, stage => stage.Label, StringComparer.Ordinal);
        var stages = Entries(Get(metadata, "executed_stages") ?? run.Inputs["stages"]).Select(Str).ToArray();
        var facts = new List<(string, string)>
        {
            ("本次读取范围", string.Join("、", stages.Select(key => stageLabels.GetValueOrDefault(key, key))))
        };
        var times = Get(metadata, "section_updated_at") as JsonObject;
        var saved = Bool(Get(metadata, "persisted")) == true;
        if (saved && times is not null)
        {
            var confirmed = stages.Where(times.ContainsKey).Select(key => stageLabels.GetValueOrDefault(key, key));
            facts.Add(("确认写入", string.Join("、", confirmed)));
            var pending = stages.Where(key => !times.ContainsKey(key)).Select(key => stageLabels.GetValueOrDefault(key, key));
            facts.Add(("未确认完整更新", string.Join("、", pending)));
        }
        if (Field(payload["location"], "current_city") is { Length: > 0 } city)
            facts.Add(("当前位置", city));
        foreach (var (key, label) in ProfileSections.Take(3))
        {
            var value = Get(payload["status"], key);
            if (Get(value, "current") is { } current && Get(value, "max") is { } max)
                facts.Add((label, $"{Str(current)} / {Str(max)}"));
        }
        if (Bool(Get(payload["prison_products"], "visible_complete")) == false)
            facts.Add(("监狱成品", "可见成品识别不完整"));
        var headline = state switch
        {
            "running" => "正在读取所选数据", "success" when saved => "本次快照已保存",
            "success" => "本次结果已读取", "cancelled" => "本次刷新已停止", _ => "数据刷新失败"
        };
        return new Report(state, headline, reason, facts);
    }
}
