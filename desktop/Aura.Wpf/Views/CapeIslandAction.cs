using System.Text.Json.Nodes;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal sealed record CapeIslandAction(string Key, string Label, string Stage)
{
    internal static readonly CapeIslandAction[] Ordered =
    [
        new("collect_garbage", "收取海岛垃圾", "cape_island_garbage"),
        new("collect_income", "领取收益", "cape_island_income"),
        new("invest", "投资", "investment")
    ];

    internal static CapeIslandAction[] Read(JsonNode? actions, JsonNode? legacy)
    {
        if (actions is JsonArray selected)
        {
            var keys = Keys(selected).ToHashSet(StringComparer.Ordinal);
            return Ordered.Where(action => keys.Contains(action.Key)).ToArray();
        }
        var key = Text(legacy) == "collect_income" ? "collect_income" : "invest";
        return [Ordered.First(action => action.Key == key)];
    }
}
