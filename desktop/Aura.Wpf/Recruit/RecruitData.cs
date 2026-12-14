using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Aura.Wpf;

internal sealed record RecruitAvatar(string Id, string Name, string Path);

// Unix seconds. Same-second draws remain in the order returned by the game.
internal sealed record RecruitRow(string Tag, string RoleId, string Name, int Quality,
    string CardId, string Pool, long Time);

internal sealed record RecruitData(string AccountId, RecruitAvatar Avatar, IReadOnlyList<RecruitRow> Rows)
{
    private const string Schema = "resonance_pc.recruit_archive.v1";
    private static readonly UTF8Encoding Utf8 = new(false, true);

    internal static bool ValidAccount(string id) =>
        Regex.IsMatch(id, @"\A(?:[0-9]{1,32}|offline-[0-9a-f]{8})\z");

    internal static RecruitData Read(string path)
    {
        if (!string.Equals(Path.GetExtension(path), ".json", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("请选择抽卡记录 JSON 文件。");
        using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        if (file.Length > 64L * 1024 * 1024)
            throw new InvalidDataException("抽卡数据文件超过 64 MB，请选择较小的 JSON 文件。");
        using var reader = new StreamReader(file, Utf8, detectEncodingFromByteOrderMarks: true);
        return Parse(reader.ReadToEnd());
    }

    private static string Field(JsonElement source, string key)
    {
        if (source.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null) return "";
        if (source.ValueKind != JsonValueKind.Object)
            throw new InvalidDataException("招募记录的对象格式不正确。");
        if (!source.TryGetProperty(key, out var value)) return "";
        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString()!.Trim(),
            JsonValueKind.Number => value.GetRawText(),
            JsonValueKind.Null => "",
            _ => throw new InvalidDataException($"招募记录字段 {key} 格式不正确。")
        };
    }

    internal static RecruitData Parse(string json)
    {
        using var doc = JsonDocument.Parse(json, new JsonDocumentOptions { AllowDuplicateProperties = false });
        var root = doc.RootElement;
        if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty("groups", out var groups)
            || groups.ValueKind != JsonValueKind.Object)
            throw new InvalidDataException("未找到抽卡记录分组 groups。");
        var schema = Field(root, "schema");
        if (schema.Length != 0 && schema != Schema)
            throw new InvalidDataException("不支持此抽卡记录版本，请使用兼容的 JSON 文件。");
        var account = Field(root, "account_id");
        if (account.Length != 0 && !ValidAccount(account))
            throw new InvalidDataException("抽卡记录的账号标识无效。");
        root.TryGetProperty("avatar", out var photo);
        var avatar = new RecruitAvatar(Field(photo, "id"), Field(photo, "name"), Field(photo, "path"));
        if ((avatar.Id.Length > 0 && !NumericId(avatar.Id)) || avatar.Name.Length > 128 ||
            avatar.Name.Any(char.IsControl) || avatar.Path.Any(char.IsControl) ||
            avatar.Path.Length > 512 || avatar.Path.Contains("..", StringComparison.Ordinal) ||
            avatar.Path.Contains(':') || Path.IsPathRooted(avatar.Path))
            throw new InvalidDataException("头像字段无效。");

        var rows = new List<RecruitRow>();
        foreach (var group in groups.EnumerateObject())
        {
            if (!NumericId(group.Name) || group.Value.ValueKind != JsonValueKind.Array)
                throw new InvalidDataException("招募记录应按查询分组编号提供数组。");
            foreach (var item in group.Value.EnumerateArray())
            {
                if (!int.TryParse(Field(item, "quality"), out var quality)
                    || !long.TryParse(Field(item, "time"), out var time))
                    throw new InvalidDataException($"分组 {group.Name} 的稀有度或时间缺失。");
                rows.Add(CheckedRow(new(group.Name, Field(item, "role_id"), Field(item, "name"),
                    quality, Field(item, "card_id"), Field(item, "pool"), time)));
            }
        }
        return new(account, avatar, rows.OrderByDescending(r => r.Time).ToArray());
    }

    private static bool NumericId(string value) => value.Length is > 0 and <= 32 && value.All(char.IsAsciiDigit);

    private static RecruitRow CheckedRow(RecruitRow row)
    {
        if (!NumericId(row.Tag) || !NumericId(row.RoleId) || (row.CardId.Length != 0 && !NumericId(row.CardId))
            || row.Quality is < 1 or > 4 || row.Time is < 1 or > 253402271999
            || row.Name.Length is 0 or > 128 || row.Pool.Length > 256
            || row.Name.Any(char.IsControl) || row.Pool.Any(char.IsControl))
            throw new InvalidDataException("招募记录中的编号、角色名、稀有度或时间无效。时间应为 Unix 秒。");
        return row;
    }

    internal void Export(string path)
    {
        if (!string.Equals(Path.GetExtension(path), ".json", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("仅支持导出 JSON 文件。");
        var groups = Rows.GroupBy(row => row.Tag).ToDictionary(g => g.Key, g => g.Select(row => new
        {
            role_id = row.RoleId, name = row.Name, quality = row.Quality,
            card_id = row.CardId, pool = row.Pool, time = row.Time
        }));
        var payload = new
        {
            schema = Schema, account_id = AccountId,
            avatar = new { id = Avatar.Id, name = Avatar.Name, path = Avatar.Path },
            groups
        };
        var staging = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(path))!, $".recruit-{Guid.NewGuid():N}.tmp");
        bool ownsStaging = false;
        try
        {
            using (var output = new FileStream(staging, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                ownsStaging = true;
                JsonSerializer.Serialize(output, payload, ShellJson.DisplayOptions);
                if (output.Length > 64L * 1024 * 1024)
                    throw new InvalidDataException("合并后档案超过 64 MB，已保留原有数据。");
                output.Flush(flushToDisk: true);
            }
            File.Move(staging, path, overwrite: true);
            ownsStaging = false;
        }
        finally
        {
            if (ownsStaging) File.Delete(staging);
        }
    }
}
