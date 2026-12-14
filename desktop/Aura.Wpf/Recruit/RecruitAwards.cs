using System.IO;
using System.Text.Json;

namespace Aura.Wpf;

internal sealed record RecruitAward(
    string Id, string Category, string Title, string Rank, string Rule, string Quote,
    bool Foil, bool Unlocked, string Note);

internal sealed record RecruitSummary(
    int Total, int Five, double? Average, double Rate, int Doubles, int Triples,
    int? Best, int? Worst, RecruitAward? Recommended, IReadOnlyList<RecruitAward> Awards);

internal static class RecruitAwards
{
    // Entertainment grades, independent of any pool's published drop rates or pity rules.
    private static readonly int[] GradeLimits = [16, 20, 25, 28, 32, 37, 42, 47, 52, 57, 63, 70];
    private static readonly int[] Milestones = [100, 500, 1000, 3000, 5000, 10000];
    private static readonly TimeSpan ChinaTime = TimeSpan.FromHours(8);
    private static readonly RecruitAward[] Catalog = LoadCatalog();

    private sealed record TitleInfo(string Id, string Category, string Title, string Rank, string Rule, string Quote);

    private static T ReadResource<T>(string name)
    {
        using var stream = typeof(RecruitAwards).Assembly.GetManifestResourceStream($"Aura.Recruit.{name}.json")
            ?? throw new InvalidDataException($"未找到称号资源 {name}。");
        return JsonSerializer.Deserialize<T>(stream, JsonSerializerOptions.Web)
            ?? throw new InvalidDataException($"称号资源 {name} 为空。");
    }

    private static RecruitAward[] LoadCatalog()
    {
        var foil = ReadResource<HashSet<string>>("foil");
        return ReadResource<TitleInfo[]>("titles")
            .Select(t => new RecruitAward(t.Id, t.Category, t.Title, t.Rank, t.Rule, t.Quote,
                                         foil.Contains(t.Id), false, ""))
            .ToArray();
    }

    internal static RecruitSummary Evaluate(IReadOnlyList<RecruitRow> rows)
    {
        var total = rows.Count;
        var stars = rows.Where(r => r.Quality >= 4).ToArray();
        int five = stars.Length;
        double? average = five == 0 ? null : (double)total / five;
        double rate = total == 0 ? 0 : (double)five / total;
        var results = new Dictionary<string, (bool Earned, string Note)>();
        string? grade = null;
        if (average is double mean)
        {
            int band = GradeLimits.Count(limit => mean > limit);
            grade = $"rank{band + 1:00}";
        }
        for (int i = 0; i <= GradeLimits.Length; i++)
        {
            string id = $"rank{i + 1:00}";
            string range = i == 0 ? $"均抽 ≤ {GradeLimits[0]}"
                : i == GradeLimits.Length ? $"均抽 > {GradeLimits[^1]}"
                : $"{GradeLimits[i - 1]} < 均抽 ≤ {GradeLimits[i]}";
            string current = average.HasValue ? $"当前 {average.Value:F2} 抽" : "获得五星后评级";
            results[id] = (id == grade, $"娱乐评级 · {range} · {current}");
        }

        void Count(string id, int value, int target, string unit, string qualifier = "") =>
            results[id] = (value >= target, $"{qualifier}{value:N0} / {target:N0} {unit}");

        string averageNote = average is double avg ? $"当前平均 {avg:F2} 抽" : "获得五星后评级";
        results["extra01"] = (average is <= 20, averageNote);
        results["extra02"] = (average is > 20 and <= 30, averageNote);
        results["extra03"] = (average is > 30 and <= 40, averageNote);
        results["extra04"] = (average is > 50 and <= 60, averageNote);
        results["extra05"] = (average is > 60 and <= 70, averageNote);
        for (int i = 0; i < Milestones.Length; i++)
            Count($"rail{i + 1:00}", total, Milestones[i], "抽");
        Count("extra07", total, Milestones[^1], "抽");
        Count("rail07", five, 100, "个五星");
        int mostCopies = stars.Where(r => !string.IsNullOrWhiteSpace(r.RoleId))
            .GroupBy(r => r.RoleId).Select(g => g.Count()).DefaultIfEmpty().Max();
        Count("rail09", mostCopies, 10, "次", "同一五星最多 ");
        Count("rail10", mostCopies, 20, "次", "同一五星最多 ");

        // There is no ten-pull ID. Only an intact timestamp with exactly ten entries
        // in one pool can be counted. Never chunk partial, merged or cross-pool groups.
        var batches = rows.GroupBy(r => (r.Tag, r.Time))
            .Where(g => g.Count() == 10 && !string.IsNullOrWhiteSpace(g.Key.Tag) && g.Key.Time > 0
                     && !string.IsNullOrWhiteSpace(g.First().CardId) && g.All(r => r.CardId == g.First().CardId))
            .Select(g => g.Count(r => r.Quality >= 4)).ToArray();
        int doubles = batches.Count(n => n == 2);
        int triples = batches.Count(n => n >= 3);
        void Batch(string id, int value, int target = 1) => Count(id, value, target, "次", "同秒十连推算 ");
        Batch("ten01", doubles);
        Batch("ten02", doubles, 10);
        Batch("ten03", batches.Count(n => n == 3));
        Batch("ten04", batches.Count(n => n == 4));
        Batch("ten05", batches.Count(n => n == 5));
        Batch("ten06", batches.Count(n => n >= 6));
        Batch("ten07", triples);
        Batch("ten08", triples, 3);
        Batch("rail12", triples);

        // RecruitData keeps server order for a timestamp. Walking newest to oldest
        // preserves gap lengths and avoids inventing progress before the first star.
        int? best = null, worst = null;
        int pairs = 0, quick = 0, longestOnes = 0, longestTen = 0, longestThirty = 0, equalGaps = 0;
        int sameRole = 0, distinctRoles = 0;
        foreach (var group in rows.Where(r => !string.IsNullOrWhiteSpace(r.Tag)).GroupBy(r => r.Tag))
        {
            int position = 0, previous = 0, lastGap = 0, ones = 0, tens = 0, thirties = 0, equal = 0;
            var recent = new Queue<string>();
            int repeated = 0;
            string? lastRole = null;
            foreach (var row in group)
            {
                position++;
                if (row.Quality < 4) continue;
                if (previous != 0)
                {
                    int gap = position - previous;
                    best = Math.Min(best ?? gap, gap);
                    worst = Math.Max(worst ?? gap, gap);
                    if (gap == 1) pairs++;
                    if (gap <= 5) quick++;
                    ones = gap == 1 ? ones + 1 : 0;
                    tens = gap <= 10 ? tens + 1 : 0;
                    thirties = gap <= 30 ? thirties + 1 : 0;
                    equal = gap == lastGap ? equal + 1 : 1;
                    longestOnes = Math.Max(longestOnes, ones);
                    longestTen = Math.Max(longestTen, tens);
                    longestThirty = Math.Max(longestThirty, thirties);
                    equalGaps = Math.Max(equalGaps, equal);
                    lastGap = gap;
                }
                previous = position;
                if (string.IsNullOrWhiteSpace(row.RoleId))
                {
                    recent.Clear();
                    lastRole = null;
                    continue;
                }
                repeated = lastRole == row.RoleId ? repeated + 1 : 1;
                lastRole = row.RoleId;
                sameRole = Math.Max(sameRole, repeated);
                while (recent.Contains(row.RoleId)) recent.Dequeue();
                recent.Enqueue(row.RoleId);
                if (recent.Count > 10) recent.Dequeue();
                distinctRoles = Math.Max(distinctRoles, recent.Count);
            }
        }
        const string order = "按组内记录顺序 ";
        Count("streak01", pairs, 1, "次", order);
        Count("streak02", pairs, 1, "次", order);
        Count("streak03", longestOnes, 2, "个一抽间隔", order);
        Count("streak04", longestThirty, 5, "个连续间隔", order);
        Count("streak05", longestTen, 3, "个连续间隔", order);
        Count("streak06", quick, 10, "次", order);
        Count("streak07", pairs, 5, "次", order);
        Count("rail15", quick, 1, "次", order);
        Count("secret05", equalGaps, 3, "个连续间隔", order);
        Count("secret09", distinctRoles, 10, "个不同五星", order);
        Count("secret10", sameRole, 3, "个相同五星", order);

        var times = stars.Where(r => r.Time > 0)
            .Select(r => DateTimeOffset.FromUnixTimeSeconds(r.Time).ToOffset(ChinaTime).TimeOfDay).ToArray();
        Count("secret01", times.Count(t => t == TimeSpan.Zero), 1, "次", "北京时间 ");
        Count("secret02", times.Count(t => t.Hours is >= 3 and < 5), 1, "次", "北京时间 ");
        Count("secret03", times.Count(t => t.Hours == 6), 1, "次", "北京时间 ");
        results["secret12"] = (total < 30 && five >= 2, $"当前统计范围 {total:N0} 抽，{five:N0} 个五星");

        var awards = Catalog.Select(card =>
        {
            if (results.TryGetValue(card.Id, out var result))
                return card with { Unlocked = result.Earned, Note = result.Note };
            // A banner's display name alone does not identify featured units,
            // pity counters, lifetime coverage or the player's guarantee state.
            string reason = card.Id switch
            {
                "rail08" => "缺少完整五星角色名单",
                "rail11" or "pity11" => "缺少确切的十连批次",
                "secret04" => "数字组合规则未定义",
                "secret11" or "pity12" => "缺少历史评级",
                "streak08" or "pity10" => "缺少各卡池的理论概率",
                "rail13" or "rail16" => "缺少当期 UP 名单和保底状态",
                _ when card.Category == "up" => "缺少当期 UP 名单和保底状态",
                _ => "缺少各卡池的保底规则"
            };
            return card with { Note = $"暂无法判定 · {reason}" };
        }).ToArray();
        return new RecruitSummary(total, five, average, rate, doubles, triples, best, worst,
                                  awards.FirstOrDefault(a => a.Id == grade), awards);
    }
}
