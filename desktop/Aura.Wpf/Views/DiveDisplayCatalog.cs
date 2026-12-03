using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

// Loaded once per console. Receiver-provided text takes priority over local metadata.
internal sealed class DiveDisplayCatalog(string root)
{
    private JsonObject? _display;
    private Dictionary<int, JsonObject>? _inventory;
    private Dictionary<int, string>? _members;

    internal JsonObject? Entry(string group, int? id)
    {
        if (id is null) return null;
        _display ??= Load("deep_dive_display");
        var entry = Get(Get(_display, group), id.Value.ToString(System.Globalization.CultureInfo.InvariantCulture)) as JsonObject;
        if (entry != null || group != "rewards") return entry;
        // ItemGet can also report a normal inventory item, such as 尘埃, alongside a dive-specific reward.
        _inventory ??= LoadInventory();
        return _inventory.GetValueOrDefault(id.Value);
    }

    internal string MemberName(int id)
    {
        if (_members is null)
        {
            _members = [];
            foreach (var row in Objects(Load("love_bento")["roles"]).Concat(Objects(Load("eternal_scuffle")["characters"])))
                if (Int(row["id"]) is > 0 and var key && Field(row, "name") is { Length: > 0 } name)
                    _members[key] = name;
        }
        return _members.GetValueOrDefault(id, $"角色 #{id}");
    }

    private JsonObject Load(string name)
    {
        try { return ReadCatalog(root, $"data/meta/{name}.json"); }
        catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or JsonException) { return new(); }
    }

    private Dictionary<int, JsonObject> LoadInventory()
    {
        var items = new Dictionary<int, JsonObject>();
        foreach (var group in new[] { "items", "materials", "equipment" })
            foreach (var row in Objects(Load("inventory_" + group)[group]))
                if (Field(row, "name") is { Length: > 0 } name)
                    foreach (var id in Entries(row["source_record_ids"]).Select(Int).OfType<int>())
                        items.TryAdd(id, new JsonObject { ["name"] = name });
        return items;
    }
}
