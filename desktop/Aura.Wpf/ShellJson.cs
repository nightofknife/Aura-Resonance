using System.Globalization;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Aura.Wpf;

internal static class ShellJson
{
    internal static readonly JsonSerializerOptions DisplayOptions = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };

    internal static string Text(JsonNode? node) => node switch
    {
        null => "",
        JsonValue value when value.TryGetValue<string>(out var text) => text ?? "",
        _ => node.ToJsonString()
    };

    internal static string Text(JsonObject? value, string key) => Text(value?[key]);

    internal static string First(params string[] values) =>
        values.FirstOrDefault(value => !string.IsNullOrWhiteSpace(value)) ?? "";

    internal static bool Flag(JsonObject? value, string key, bool fallback = false)
    {
        var text = Text(value, key).Trim().ToLowerInvariant();
        return text switch
        {
            "true" or "yes" or "on" or "1" => true,
            "false" or "no" or "off" or "0" => false,
            _ => fallback
        };
    }

    internal static int Integer(JsonObject? value, string key, int fallback) =>
        int.TryParse(Text(value, key), NumberStyles.Integer, CultureInfo.InvariantCulture, out var number)
            ? number : fallback;
}
