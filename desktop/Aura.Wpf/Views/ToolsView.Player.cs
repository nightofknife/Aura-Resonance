using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private static readonly (string Key, string Label, string Help)[] PlayerStages =
    [
        ("location", "当前位置", "当前所在城市"),
        ("profile", "用户信息", "选择要更新的用户信息"),
        ("inventory", "仓库", "开启桥接后在仓库直读道具、材料和装备数量，关闭时逐页识别。"),
        ("characters", "角色", "开启桥接后在主界面直读已拥有角色和星级，关闭时逐页识别。"),
        ("prison_products", "监狱成品", "读取当前可见成品及数量")
    ];

    private static readonly (string Key, string Label)[] ProfileSections =
    [
        ("cargo", "货舱"), ("clarity", "澄明度"), ("fatigue", "疲劳"),
        ("trade_level", "贸易等级"), ("passenger_level", "客运等级"), ("manufacturing_level", "制造等级"),
        ("city_reputation", "城市声望"), ("environmental_reputation", "环保声望"),
        ("sparkling_water", "气泡水次数"), ("bento_count", "便当总数")
    ];

    private static readonly (string Key, string Label)[] InventoryCategories =
        [("items", "道具"), ("materials", "材料"), ("equipment", "装备")];

    private JsonObject _playerSnapshot = new();
    private StackPanel _snapshotFacts = null!;
    private StackPanel _cityReputationResults = null!;
    private StackPanel _inventoryResults = null!;
    private StackPanel _characterResults = null!;
    private ComboBox _inventoryCategory = null!;
    private TextBox _inventorySearch = null!;
    private TextBlock _snapshotNote = null!;
    private string _snapshotMessage = "";
    private Dictionary<string, TextBlock> _stageTimes = new();
    private StackPanel _teamResults = null!;
    private TreeView _teamTree = null!;

    private ToolPage BuildPlayer(JsonNode? config)
    {
        var selection = Stack();
        selection.Children.Add(Caption("刷新前请停留在游戏主界面，勾选本次要读取的数据。"));

        var profiles = new Dictionary<string, CheckBox>();
        var categories = new Dictionary<string, CheckBox>();
        var stages = new Dictionary<string, CheckBox>();
        _stageTimes = new();
        var selectedGoods = Entries(Get(config, "prison_product_goods")).Select(Str).Where(x => x.Length > 0).ToList();
        var defaultProfiles = new[] { "cargo", "clarity", "fatigue" };
        var savedStages = (Get(config, "stages") is JsonArray savedStageArray
            ? Entries(savedStageArray).Select(Str)
            : PlayerStages.Take(4).Select(stage => stage.Key)).ToHashSet(StringComparer.Ordinal);
        var savedProfiles = (Get(config, "profile_sections") is JsonArray savedProfileArray
            ? Entries(savedProfileArray).Select(Str) : defaultProfiles).ToHashSet(StringComparer.Ordinal);
        var savedCategories = (Get(config, "inventory_categories") is JsonArray savedCategoryArray
            ? Entries(savedCategoryArray).Select(Str) : new[] { "items" }).ToHashSet(StringComparer.Ordinal);

        static string[] Selected(Dictionary<string, CheckBox> controls) =>
            controls.Where(pair => pair.Value.IsChecked == true).Select(pair => pair.Key).ToArray();

        var summary = Caption();
        AutomationProperties.SetLiveSetting(summary, AutomationLiveSetting.Polite);
        var profileControls = Buttons();
        var inventoryControls = Buttons();
        var goodsButton = Button(PrisonScopeText(), static () => { });
        goodsButton.Click += (_, _) =>
        {
            var updated = SelectPrisonGoods(selectedGoods);
            if (updated is not null)
            {
                selectedGoods = updated;
                goodsButton.Content = PrisonScopeText();
            }
        };

        string PrisonScopeText() => selectedGoods.Count == 0
            ? "监狱成品：全部可见…" : $"监狱成品：已选 {selectedGoods.Count} 种…";

        foreach (var (key, label) in ProfileSections)
        {
            var check = Check(label, savedProfiles.Contains(key));
            profiles.Add(key, check);
            profileControls.Children.Add(check);
        }
        foreach (var (key, label) in InventoryCategories)
        {
            var check = Check(label, savedCategories.Contains(key));
            categories.Add(key, check);
            inventoryControls.Children.Add(check);
        }

        var shortcuts = Buttons();
        void Shortcut(string label, string[] stageKeys, string[]? profileKeys = null, bool allCategories = false)
        {
            shortcuts.Children.Add(Button(label, () =>
            {
                foreach (var (key, check) in stages)
                    check.IsChecked = stageKeys.Contains(key, StringComparer.Ordinal);
                if (profileKeys is not null)
                    foreach (var (key, check) in profiles)
                        check.IsChecked = profileKeys.Contains(key, StringComparer.Ordinal);
                if (allCategories)
                    foreach (var check in categories.Values)
                        check.IsChecked = true;
                Sync();
            }));
        }
        Shortcut("全部", PlayerStages.Select(stage => stage.Key).ToArray(),
            ProfileSections.Select(section => section.Key).ToArray(), allCategories: true);
        Shortcut("基础信息", ["location", "profile"], defaultProfiles);
        Shortcut("仅仓库", ["inventory"]);
        Shortcut("仅角色", ["characters"]);
        selection.Children.Add(shortcuts);
        selection.Children.Add(summary);

        foreach (var (key, label, help) in PlayerStages)
        {
            var body = Stack();
            var check = Check(label, savedStages.Contains(key));
            check.ToolTip = help;
            var updated = Caption("从未更新");
            _stageTimes.Add(key, updated);
            stages.Add(key, check);
            var header = new DockPanel { LastChildFill = false };
            updated.VerticalAlignment = VerticalAlignment.Center;
            updated.Margin = new Thickness(8, 0, 0, 0);
            DockPanel.SetDock(updated, Dock.Right);
            header.Children.Add(check);
            header.Children.Add(updated);
            body.Children.Add(header);
            body.Children.Add(Caption(help));
            if (key == "profile")
                body.Children.Add(profileControls);
            if (key == "inventory")
            {
                body.Children.Add(inventoryControls);
                body.Children.Add(Caption("期限识别暂时关闭，限时道具按类型合并数量。"));
            }
            if (key == "prison_products")
                body.Children.Add(goodsButton);
            selection.Children.Add(Group("", body));
        }

        string Validation()
        {
            if (Selected(stages).Length == 0)
                return "用户数据更新至少需要选择一个读取阶段。";
            if (stages["profile"].IsChecked == true && Selected(profiles).Length == 0)
                return "用户信息至少需要选择一个子项。";
            if (stages["inventory"].IsChecked == true && Selected(categories).Length == 0)
                return "仓库阶段至少需要选择道具、材料或装备中的一项。";
            return "";
        }

        JsonObject Collect()
        {
            var validation = Validation();
            if (validation.Length > 0)
                throw new InvalidOperationException(validation);
            var inventory = Selected(categories);
            var result = new JsonObject
            {
                ["stages"] = ArrayOf(Selected(stages)),
                ["inventory_categories"] = ArrayOf(inventory.Length > 0 ? inventory : new[] { "items" }),
                ["profile_sections"] = ArrayOf(Selected(profiles))
            };
            if (stages["prison_products"].IsChecked == true || selectedGoods.Count > 0 || Get(config, "prison_product_goods") is not null)
                result["prison_product_goods"] = ArrayOf(selectedGoods);
            return result;
        }

        void Sync()
        {
            profileControls.IsEnabled = stages["profile"].IsChecked == true;
            inventoryControls.IsEnabled = stages["inventory"].IsChecked == true;
            goodsButton.IsEnabled = stages["prison_products"].IsChecked == true;
            var validation = Validation();
            summary.SetResourceReference(TextBlock.ForegroundProperty, validation.Length > 0 ? "WarningBrush" : "CaptionBrush");
            LiveText(summary, validation.Length > 0 ? validation : $"将读取 {Selected(stages).Length} 项并合并保存。");
            if (_selected == Player && _initialized)
                RefreshActions();
        }

        foreach (var check in stages.Values.Concat(categories.Values).Concat(profiles.Values))
        {
            check.Checked += (_, _) => Sync();
            check.Unchecked += (_, _) => Sync();
        }

        var refresh = new ToolAction("刷新所选数据", PlayerRefreshRef, "refresh", Collect, "正在刷新用户数据……",
            BeforeRun: () =>
            {
                QueueConfig("player_data", Collect);
                return System.Threading.Tasks.Task.CompletedTask;
            },
            Valid: () => Validation().Length == 0);
        var cache = new ToolAction("读取最新缓存", PlayerCacheRef, "cache", () => new JsonObject(), "正在读取本地缓存……");
        var snapshot = BuildSnapshot();
        Sync();
        RenderSnapshot();
        return new ToolPage("用户数据", Scroll(selection), refresh, cache)
        {
            Modes = [new(0, "刷新数据"), new(1, "数据快照")],
            ResultContent = index => index == 1 ? snapshot : null,
            SetEditable = enabled => selection.IsEnabled = enabled
        };
    }

    private StackPanel BuildSnapshot()
    {
        var snapshotTab = Stack();
        _snapshotFacts = Stack();
        _snapshotNote = Caption(_snapshotMessage);
        snapshotTab.Children.Add(_snapshotNote);
        snapshotTab.Children.Add(_snapshotFacts);
        var dataTabs = new TabControl();
        snapshotTab.Children.Add(dataTabs);

        _cityReputationResults = Stack();
        _cityReputationResults.Margin = new Thickness(8);
        dataTabs.Items.Add(new TabItem { Header = "城市声望", Content = _cityReputationResults });

        var inventory = Stack();
        inventory.Margin = new Thickness(8);
        var filters = Buttons();
        _inventoryCategory = Choice(InventoryCategories.Select(category => new Option<string>(category.Key, category.Label)), "items");
        _inventorySearch = new TextBox { MinWidth = 150, MinHeight = 34, Margin = new Thickness(3, 1, 0, 1) };
        AutomationProperties.SetName(_inventorySearch, "搜索仓库内容");
        AutomationProperties.SetName(_inventoryCategory, "仓库分类");
        filters.Children.Add(_inventoryCategory);
        inventory.Children.Add(filters);
        Row(inventory, "搜索仓库内容", _inventorySearch);
        _inventoryResults = Stack();
        inventory.Children.Add(_inventoryResults);
        dataTabs.Items.Add(new TabItem { Header = "仓库", Content = inventory });

        _characterResults = Stack();
        _characterResults.Margin = new Thickness(8);
        dataTabs.Items.Add(new TabItem { Header = "角色", Content = _characterResults });
        _inventoryCategory.SelectionChanged += (_, _) => RenderInventory();
        _inventorySearch.TextChanged += (_, _) => RenderInventory();
        return snapshotTab;
    }

    private List<string>? SelectPrisonGoods(List<string> selected)
    {
        try
        {
            var names = ReadCatalog(_session.RootPath, "data/meta/products.json");
            var catalog = ReadCatalog(_session.RootPath, "data/meta/prison_warehouse_goods_templates_pc.json");
            var products = Get(catalog, "products") as JsonObject
                ?? throw new InvalidDataException("监狱成品目录缺少商品。");
            var rows = products.Where(pair => Bool(Get(pair.Value, "supported")) == true && names.ContainsKey(pair.Key))
                .Select(pair => (Id: pair.Key, Name: Field(names, pair.Key))).ToArray();

            var window = Dialog(this, "监狱成品读取范围", 430, 520, 340, 320);
            var layout = new DockPanel { Margin = new Thickness(12) };
            var top = Stack();
            top.Children.Add(Caption("未勾选时读取当前可见的全部成品。"));
            var search = new TextBox { MinHeight = 34, Margin = new Thickness(0, 0, 0, 6) };
            System.Windows.Automation.AutomationProperties.SetName(search, "搜索商品名称或 ID");
            top.Children.Add(search);
            DockPanel.SetDock(top, Dock.Top);
            layout.Children.Add(top);
            var list = Stack();
            var checks = rows.Select(row => (row.Id, row.Name,
                Check: Check(row.Name, selected.Contains(row.Id) || selected.Contains(row.Name)))).ToArray();
            foreach (var row in checks)
            {
                row.Check.ToolTip = "商品 ID：" + row.Id;
                list.Children.Add(row.Check);
            }
            search.TextChanged += (_, _) =>
            {
                foreach (var row in checks)
                    row.Check.Visibility = $"{row.Name} {row.Id}".Contains(search.Text.Trim(), StringComparison.OrdinalIgnoreCase)
                        ? Visibility.Visible : Visibility.Collapsed;
            };

            var actions = Buttons();
            actions.Children.Add(Button("清空选择", () =>
            {
                foreach (var row in checks)
                    row.Check.IsChecked = false;
            }));
            var okay = Button("确定", () => window.DialogResult = true);
            okay.SetResourceReference(StyleProperty, "PrimaryButtonStyle");
            okay.IsDefault = true;
            actions.Children.Add(okay);
            var cancel = Button("取消");
            cancel.IsCancel = true;
            actions.Children.Add(cancel);
            DockPanel.SetDock(actions, Dock.Bottom);
            layout.Children.Add(actions);
            layout.Children.Add(Scroll(list));
            window.Content = layout;
            return window.ShowDialog() == true
                ? checks.Where(row => row.Check.IsChecked == true).Select(row => row.Id).ToList() : null;
        }
        catch (Exception error) when (error is IOException or InvalidDataException or JsonException or UnauthorizedAccessException)
        {
            MessageBox.Show(Window.GetWindow(this), error.Message, "无法读取监狱成品目录", MessageBoxButton.OK, MessageBoxImage.Warning);
            return null;
        }
    }

    private void ApplyPlayerSnapshot(JsonObject snapshot, bool merge)
    {
        if (!merge)
            _playerSnapshot = (JsonObject)snapshot.DeepClone();
        else
        {
            foreach (var key in new[] { "location", "characters", "prison_products" })
                if (snapshot.TryGetPropertyValue(key, out var value))
                    _playerSnapshot[key] = value?.DeepClone();
            foreach (var key in new[] { "currencies", "status", "recovery" })
                if (Get(snapshot, key) is JsonObject current)
                    Merge(EnsureChild(_playerSnapshot, key), current);
            if (snapshot.ContainsKey("inventory"))
            {
                var inventory = InventoryData(_playerSnapshot["inventory"]);
                Merge(inventory, InventoryData(snapshot["inventory"]));
                _playerSnapshot["inventory"] = new JsonObject { ["schema_version"] = 2, ["categories"] = inventory };
            }
            if (snapshot["metadata"] is JsonObject incoming)
            {
                var metadata = EnsureChild(_playerSnapshot, "metadata");
                foreach (var key in new[] { "section_updated_at", "profile_section_updated_at", "inventory_category_updated_at" })
                    if (incoming[key] is JsonObject fresh)
                        Merge(EnsureChild(metadata, key), fresh);
                if (incoming["refreshed_at"] is { } updated)
                    metadata["updated_at"] = updated.DeepClone();
                metadata["persisted"] = Bool(incoming["persisted"]) == true;
            }
        }
        _snapshotMessage = !merge ? "已读取最新缓存"
            : Bool(Get(snapshot["metadata"], "persisted")) == true ? "本次结果已合并保存" : "本次结果仅显示，未写入缓存";
        if (_snapshotNote is not null)
        {
            _snapshotNote.Text = _snapshotMessage;
            RenderSnapshot();
        }
    }

    private static JsonObject EnsureChild(JsonObject owner, string key)
    {
        if (owner[key] is JsonObject obj)
            return obj;
        var child = new JsonObject();
        owner[key] = child;
        return child;
    }

    private static JsonObject InventoryData(JsonNode? inventory)
    {
        if (Get(inventory, "categories") is JsonObject categories)
            return (JsonObject)categories.DeepClone();
        var category = Field(inventory, "category");
        if (!InventoryCategories.Any(row => row.Key == category))
            category = Get(inventory, "items") is JsonArray ? "items" : "";
        return category.Length > 0
            ? new JsonObject { [category] = inventory?.DeepClone() } : new JsonObject();
    }

    private void RenderSnapshot()
    {
        var metadata = _playerSnapshot["metadata"];
        var time = Get(metadata, "updated_at") ?? Get(metadata, "refreshed_at");
        var times = Get(metadata, "section_updated_at");
        var profileTimes = Get(metadata, "profile_section_updated_at");
        foreach (var (key, label) in _stageTimes)
        {
            var partial = key == "profile" && profileTimes is JsonObject { Count: > 0 };
            label.Text = (partial ? "最近局部更新 " : "") + Timestamp(Get(times, key));
        }

        _snapshotFacts.Children.Clear();
        _snapshotFacts.Children.Add(Text(time is null ? "尚未读取缓存" : $"整份数据更新于 {Timestamp(time)}", true));
        _snapshotFacts.Children.Add(Text("当前位置：" + Display(Get(_playerSnapshot["location"], "current_city"))));
        var currencies = _playerSnapshot["currencies"];
        _snapshotFacts.Children.Add(Text($"货币：铁盟币 {NumericText(Get(currencies, "iron_coins"))}   桦石 {NumericText(Get(currencies, "birch_stone"))}"));
        var stock = _playerSnapshot["prison_products"];
        var goods = string.Join("、", Objects(Get(stock, "goods")).Select(row => $"{Display(row["goods"])} × {Display(row["quantity"])}"));
        _snapshotFacts.Children.Add(Text(stock is null ? "监狱成品：尚未读取"
            : $"监狱成品（仅当前可见）：{First(goods, "无已识别商品")}。其余库存未知。"));

        var profile = ProfileSections.Select(section =>
        {
            var val = Get(_playerSnapshot["status"], section.Key) ?? Get(_playerSnapshot["recovery"], section.Key);
            var display = section.Key switch
            {
                "trade_level" or "passenger_level" or "manufacturing_level" when val is JsonValue
                    => $"LV {NumericText(val)}",
                "environmental_reputation" when val is JsonValue => NumericText(val),
                "city_reputation" when val is JsonObject cities => $"{cities.Count} 座城市",
                "sparkling_water" when Get(val, "remaining_free_uses") is { } remaining && Get(val, "daily_free_limit") is { } limit
                    => $"剩余免费次数 {Str(remaining)} / {Str(limit)}",
                "bento_count" when Int(Get(val, "count")) is { } amount => $"{amount} / 12 份",
                _ when Get(val, "current") is { } current && Get(val, "max") is { } maximum => $"{Str(current)} / {Str(maximum)}",
                _ => "未读取"
            };
            return new[] { section.Label, display, Timestamp(Get(profileTimes, section.Key) ?? Get(val, "updated_at")) };
        });
        _snapshotFacts.Children.Add(Table(["用户信息", "读数", "更新时间"], profile, 240));
        _cityReputationResults.Children.Clear();
        if (Get(_playerSnapshot["status"], "city_reputation") is JsonObject reputation && reputation.Count > 0)
            _cityReputationResults.Children.Add(Table(["城市", "声望"],
                reputation.Select(row => new[] { row.Key, NumericText(row.Value) }), 300));
        else
            _cityReputationResults.Children.Add(Caption("尚未读取城市声望。"));
        RenderInventory();
        RenderCharacters();
    }

    private void RenderInventory()
    {
        var category = Pick<string>(_inventoryCategory);
        var categoryData = Get(InventoryData(_playerSnapshot["inventory"]), category);
        var rawRows = Get(categoryData, category);
        var equipment = category == "equipment";
        var presence = Field(categoryData, "recognition_mode") == "presence";
        var expiryDisabled = category == "items" && Bool(Get(categoryData, "expiry_recognition_enabled")) == false;
        var showExpiry = category == "items" && !expiryDisabled;
        var items = Objects(rawRows).Where(row => !equipment || Bool(row["owned"]) == true ||
            (!presence && !row.ContainsKey("owned") && Number(row["count"]) > 0)).ToArray();
        var direct = Field(categoryData, "source") == "warehouse_bridge";
        var showOwned = equipment && (!direct || items.Any(row => Int(row["count"]) is not > 0));
        var search = _inventorySearch.Text.Trim();
        var rows = items.Select(row =>
        {
            var name = First(Field(row, "name"), Field(row, "item_id"), Field(row, "material_id"), Field(row, "equipment_id"), "—");
            var quantity = showOwned ? "已拥有" : Display(row["count"]);
            var expiry = Field(row["expiry"], "value");
            return showExpiry ? new[] { name, quantity, expiry.Length > 0 ? expiry + " 天" : "—" } : [name, quantity];
        }).Where(row => search.Length == 0 || row[0].Contains(search, StringComparison.OrdinalIgnoreCase));

        _inventoryResults.Children.Clear();
        var info = new List<string>
        {
            rawRows is not JsonArray ? "尚无数据" : equipment
                ? $"已识别 {(presence ? Int(Get(categoryData, "matched_equipment_count")) ?? items.Length : items.Length)} 种装备"
                : $"{items.Length} 种记录"
        };
        if (Get(categoryData, "matched_stack_count") is { } stacks)
            info.Add($"{Str(stacks)} 个物品堆");
        if (direct)
            info.Add("桥接直读");
        else if (Get(categoryData, "pages_scanned") is { } pages)
            info.Add($"{Str(pages)} 页");
        if (Get(categoryData, "unmapped_record_ids") is JsonArray { Count: > 0 } unknown)
            info.Add($"{unknown.Count} 个编号未收录");
        if (expiryDisabled)
            info.Add("期限识别已暂停，限时道具按类型合并");
        if (equipment && direct)
            info.Add($"共 {Str(Get(categoryData, "equipment_instance_count"))} 件，仅列出目录内已拥有的种类");
        else if (equipment)
            info.Add("装备数量未知，未列出不代表未拥有");
        if (Get(Get(_playerSnapshot["metadata"], "inventory_category_updated_at"), category) is { } updated)
            info.Add("更新于 " + Timestamp(updated));
        _inventoryResults.Children.Add(Text(string.Join(" · ", info)));
        var caption = InventoryCategories.First(option => option.Key == category).Label;
        _inventoryResults.Children.Add(Table(showExpiry ? [caption, "数量", "期限"]
            : [caption, showOwned ? "拥有状态" : "数量"], rows));
    }

    private void RenderCharacters()
    {
        var category = _playerSnapshot["characters"];
        var characters = Objects(Get(category, "entries")).ToArray();
        _characterResults.Children.Clear();
        var detail = characters.Length > 0 ? $"{characters.Length} 个角色" : "尚无数据";
        if (Field(category, "source") == "character_bridge")
            detail += " · 桥接直读";
        else if (Get(category, "pages_scanned") is { } pages)
            detail += $" · {Str(pages)} 页";
        if (Get(Get(_playerSnapshot["metadata"], "section_updated_at"), "characters") is { } updated)
            detail += " · 更新于 " + Timestamp(updated);
        _characterResults.Children.Add(Text(detail));
        _characterResults.Children.Add(Table(["角色", "星级"], characters.Select(row =>
        {
            var stars = Int(row["stars"]);
            var clamped = Math.Clamp(stars ?? 0, 0, 5);
            var rating = stars is null ? "—" : $"{new string('★', clamped)}{new string('☆', 5 - clamped)}（{clamped}/5）";
            return new[] { First(Field(row, "name"), Field(row, "character_id"), "—"), rating };
        })));
    }

    private ToolPage BuildTeam()
    {
        var content = Stack();
        content.Children.Add(Caption("请先在用户数据里刷新角色与仓库装备。"));
        _teamResults = Stack();
        _teamResults.Visibility = Visibility.Collapsed;
        _teamResults.Children.Add(TeamColumns(["配队 / 成员", "用途", "角色", "武器"], bold: true));
        _teamTree = new TreeView
        {
            MinHeight = 75, MaxHeight = 520, HorizontalContentAlignment = HorizontalAlignment.Stretch,
            ToolTip = "展开配队查看成员的觉醒要求和武器建议"
        };
        AutomationProperties.SetName(_teamTree, "配队及成员建议");
        ScrollViewer.SetHorizontalScrollBarVisibility(_teamTree, ScrollBarVisibility.Disabled);
        _teamResults.Children.Add(_teamTree);
        var action = new ToolAction("匹配配队", TeamRef, "run", () => new JsonObject(), "正在读取用户数据并匹配固定配队……");
        return new ToolPage("配队推荐", Scroll(content), action) { ResultContent = _ => _teamResults };
    }

    private Report TeamResult(JsonObject payload)
    {
        _teamTree.Items.Clear();
        var summary = Field(payload, "message");
        if (Field(payload, "status") == "blocked")
        {
            var sections = Entries(payload["missing_sections"]).Concat(Entries(payload["invalid_sections"]))
                .Select(Str).Distinct(StringComparer.Ordinal).Select(section => section switch
                {
                    "characters" => "角色", "inventory.categories.equipment" => "仓库装备", _ => section
                });
            return new Report("blocked", "需要更新用户数据", First(summary, "角色或仓库装备数据不完整，请先更新用户数据。"),
                [("需要更新", string.Join("、", sections))]);
        }
        if (Field(payload, "status") != "success" || payload["recommendations"] is not JsonArray recommendations)
            return new Report("failed", "匹配失败", First(summary, "任务未返回配队匹配结果。"));

        foreach (var team in Objects(recommendations))
        {
            var name = First(Field(team, "title"), Field(team, "team_id"), "—");
            var tags = string.Join("、", Entries(team["categories"]).Select(Str));
            var character = Field(team, "character_status") switch
            {
                "complete" => "角色完全满足", "basic" => "角色基本满足", var raw => First(raw, "—")
            };
            var weapon = Field(team, "weapon_status") switch
            {
                "full" => "满配武器都有", "low" => "低配–满配武器都有", "unmet" => "武器不满足", var raw => First(raw, "—")
            };
            var source = Field(team, "source_url");
            var branch = new TreeViewItem
            {
                Header = TeamColumns([name, First(tags, "—"), character, weapon], bold: true),
                ToolTip = source.Length > 0 ? source : null,
                IsExpanded = _teamTree.Items.Count == 0,
                HorizontalContentAlignment = HorizontalAlignment.Stretch
            };
            foreach (var member in Objects(team["members"]))
            {
                var current = $"当前 {Display(member["current_awakening"])} / 最低 {Display(member["minimum_awakening"])} / 推荐 {Display(member["recommended_awakening"])}";
                var weapons = $"满配 {First(Field(member, "full_weapon_id"), "未提供")} · 低配 {First(Field(member, "low_weapon_id"), "未提供")} · 当前 {First(Field(member, "assigned_weapon_id"), "未分配")}";
                branch.Items.Add(new TreeViewItem
                {
                    Header = TeamColumns([$"{Display(member["slot"])}. {Display(member["character_id"])}", "", current, weapons]),
                    ToolTip = current + "\n" + weapons,
                    HorizontalContentAlignment = HorizontalAlignment.Stretch
                });
            }
            _teamTree.Items.Add(branch);
        }

        var facts = Fields(payload["counts"], ("character_complete", "角色完全"), ("character_basic", "角色基本"),
            ("weapon_full", "满配武器都有"), ("weapon_low", "低配–满配武器都有"), ("weapon_unmet", "武器不满足")).ToList();
        facts.Add(("", First(Field(payload, "weapon_inventory_note"), "武器按拥有状态匹配，同名武器可满足多个成员。")));
        _teamResults.Visibility = _teamTree.Items.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        return new Report("success", First(summary, "匹配完成。"), Facts: facts);
    }

    private static Grid TeamColumns(string[] values, bool bold = false)
    {
        var row = new Grid { Margin = new Thickness(1, 2, 2, 2), MinWidth = 265 };
        var weights = new[] { 1.25, .85, 1.15, 1.45 };
        for (var column = 0; column < values.Length; column++)
        {
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(weights[column], GridUnitType.Star) });
            var cell = Text(values[column], bold);
            cell.Margin = new Thickness(0, 0, 7, 2);
            if (values[column].Length > 0)
                cell.ToolTip = values[column];
            Grid.SetColumn(cell, column);
            row.Children.Add(cell);
        }
        return row;
    }
}
