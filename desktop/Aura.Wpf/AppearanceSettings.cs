using System.IO;
using System.Security;
using System.Text.Json;

namespace Aura.Wpf;

internal sealed record AppearanceSettings(string Theme, int BodySize)
{
    internal static AppearanceSettings Default { get; } = new("system", 14);

    internal static AppearanceSettings FromChoices(string? theme, int bodySize) => new(
        theme?.Trim().ToLowerInvariant() switch
        {
            "light" => "light",
            "dark" => "dark",
            _ => Default.Theme
        },
        bodySize is 12 or 14 or 16 or 18 ? bodySize : Default.BodySize);

    private static string FilePath(string rootPath) => Path.Combine(rootPath, "user-data", "wpf-appearance.json");

    internal static AppearanceSettings Load(string rootPath)
    {
        try
        {
            using var stream = new FileStream(FilePath(rootPath), FileMode.Open, FileAccess.Read,
                FileShare.Read | FileShare.Delete);
            using var document = JsonDocument.Parse(stream);
            var data = document.RootElement;
            if (data.ValueKind != JsonValueKind.Object)
                return Default;

            var theme = data.TryGetProperty("theme", out var mode) && mode.ValueKind == JsonValueKind.String
                ? mode.GetString() : null;
            var bodySize = data.TryGetProperty("bodySize", out var size) && size.ValueKind == JsonValueKind.Number &&
                size.TryGetInt32(out var value) ? value : Default.BodySize;
            return FromChoices(theme, bodySize);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException or
            JsonException or InvalidOperationException)
        {
            return Default;
        }
    }

    internal void Save(string rootPath)
    {
        var path = FilePath(rootPath);
        var directory = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(directory);
        var stagingPath = Path.Combine(directory, $".wpf-appearance-{Guid.NewGuid():N}.tmp");
        bool ownsStaging = false;
        try
        {
            using (var stream = new FileStream(stagingPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                ownsStaging = true;
                JsonSerializer.Serialize(stream, new { theme = Theme, bodySize = BodySize });
                stream.Flush(flushToDisk: true);
            }
            File.Move(stagingPath, path, overwrite: true);
            ownsStaging = false;
        }
        finally
        {
            if (ownsStaging)
            {
                try { File.Delete(stagingPath); }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException) { }
            }
        }
    }
}
