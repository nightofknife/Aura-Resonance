using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace Aura.Wpf;

internal static class ShellVersion
{
    internal static string Read(string root)
    {
        try
        {
            var buildInfo = Path.Combine(root, "BUILD-INFO.json");
            if (File.Exists(buildInfo))
            {
                var package = JsonNode.Parse(File.ReadAllText(buildInfo)) as JsonObject;
                var version = Canonical(ShellJson.Text(package, "release_label"));
                if (version.Length > 0)
                    return version;
            }
        }
        catch (Exception error) when (error is IOException or JsonException or UnauthorizedAccessException)
        {
            // Source remains authoritative when packaged metadata is unavailable.
        }
        try
        {
            var source = File.ReadAllText(Path.Combine(root, "packages", "resonance_desktop", "__init__.py"));
            var assignment = Regex.Match(source, """(?m)^__version__\s*=\s*["']([^"']+)["']""");
            return assignment.Success ? Canonical(assignment.Groups[1].Value) : "";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            return "";
        }
    }

    private static string Canonical(string version)
    {
        var match = Regex.Match(version.Trim(), @"^v?(\d+\.\d+\.\d+(?:-E(?:\.\d+)?)?)$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        return match.Success ? "v" + match.Groups[1].Value.ToUpperInvariant() : "";
    }
}
