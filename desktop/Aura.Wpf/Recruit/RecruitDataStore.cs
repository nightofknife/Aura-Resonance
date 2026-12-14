using System.Globalization;
using System.IO;

namespace Aura.Wpf;

internal sealed class RecruitStore(string root)
{
    private readonly string _directory = Path.Combine(root, "user-data", "recruit");

    internal string[] Accounts()
    {
        if (!Directory.Exists(_directory)) return [];
        return new DirectoryInfo(_directory).EnumerateFiles("*.json")
            .OrderByDescending(file => file.LastWriteTimeUtc)
            .Select(file => Path.GetFileNameWithoutExtension(file.Name))
            .Where(RecruitData.ValidAccount)
            .ToArray();
    }

    private string StoragePath(string accountId)
    {
        if (!RecruitData.ValidAccount(accountId)) throw new InvalidDataException("请选择有效的账号或离线存档。");
        return Path.Combine(_directory, accountId + ".json");
    }

    internal RecruitData? Load(string accountId)
    {
        var path = StoragePath(accountId);
        if (!File.Exists(path)) return null;
        var data = RecruitData.Read(path);
        if (data.AccountId != accountId)
            throw new InvalidDataException("抽卡存档与账号不匹配，已停止读取。");
        return data;
    }

    internal RecruitData Merge(RecruitData incoming, string accountId, bool fromGame = false)
    {
        var path = StoragePath(accountId);
        if ((fromGame || incoming.AccountId.Length > 0) && incoming.AccountId != accountId)
            throw new InvalidDataException("抽卡记录属于其他账号，无法合并。");
        if (!fromGame && incoming.Rows.Count == 0)
            throw new InvalidDataException("此文件没有可导入的抽卡记录。");

        Directory.CreateDirectory(_directory);
        // Hold the account lock across the whole read/merge/replace operation.
        using var gate = new FileStream(path + ".lock", FileMode.OpenOrCreate, FileAccess.Write,
            FileShare.None, 1, FileOptions.DeleteOnClose);
        var current = Load(accountId);
        var merged = incoming with { AccountId = accountId };
        if (current is not null)
        {
            var avatar = fromGame || current.Avatar.Id.Length == 0 ? incoming.Avatar : current.Avatar;
            merged = new(accountId, avatar, MergeRows(current.Rows, incoming.Rows));
        }
        merged.Export(path);
        return merged;
    }

    private static RecruitRow[] MergeRows(IReadOnlyList<RecruitRow> current, IReadOnlyList<RecruitRow> incoming)
    {
        // The protocol has no pull UUID. Within a shared tag, keep an entire
        // second as one ordered batch. Identical units in a ten-pull are real.
        var batches = current.GroupBy(row => (row.Tag, row.Time)).ToDictionary(group => group.Key);
        var merged = current.ToList();
        foreach (var batch in incoming.GroupBy(row => (row.Tag, row.Time)))
        {
            if (!batches.TryGetValue(batch.Key, out var prior))
            {
                merged.AddRange(batch);
                continue;
            }
            if (!prior.Select(Identity).SequenceEqual(batch.Select(Identity)))
            {
                var date = DateTimeOffset.FromUnixTimeSeconds(batch.Key.Time).ToOffset(TimeSpan.FromHours(8))
                    .ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture);
                throw new InvalidDataException($"分组 {batch.Key.Tag} 在北京时间 {date} 的记录有冲突，已保留原存档。");
            }
        }
        return merged.OrderByDescending(row => row.Time).ToArray();

        static (string, string, int) Identity(RecruitRow row) => (row.CardId, row.RoleId, row.Quality);
    }
}
