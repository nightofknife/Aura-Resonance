using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class FreightEditor
{
    private sealed record PurchaseItem(string Id, string Name, string Category, string Quality);
    private static readonly Dictionary<string, string> PurchaseCategories = new()
    {
        ["equipment"] = "装备", ["equipment_box"] = "装备箱", ["item"] = "道具", ["material"] = "材料"
    };
    private static readonly Dictionary<string, string> PurchaseQualities = new()
    {
        ["Golden"] = "金色", ["Purple"] = "紫色", ["Blue"] = "蓝色", ["White"] = "白色", ["Orange"] = "橙色"
    };

    private async Task EditBlackMoon()
    {
        var products = Objects(Catalog(session, "black_moon_local_shop_catalog.json")["products"])
            .Select(p => new PurchaseItem(Text(p["item_id"]), Text(p["name"]), Text(p["category"]), Text(p["quality"]))).ToArray();
        if (products.Length == 0 || products.Any(p => p.Id.Length == 0 || p.Name.Length == 0 ||
                                                  !PurchaseCategories.ContainsKey(p.Category)) ||
            products.Select(p => p.Id).Distinct().Count() != products.Length)
            throw new InvalidDataException("黑月商品目录不可用。");
        var icons = ReadPurchaseIcons();
        var selected = Object(draft["black_moon_purchase_table"]).Where(x => Flag(x.Value)).Select(x => x.Key).ToHashSet();
        var panel = new StackPanel { Margin = new Thickness(0, 0, 0, 6) };
        panel.Children.Add(Label("同一商品的折扣和不同包装共用采购设置。"));
        var search = Field();
        Row(panel, "搜索名称或 ID", search);
        var category = Combo(PurchaseCategories.Select(x => new Choice(x.Key, x.Value)).Prepend(new("", "全部分类")).ToArray());
        var quality = Combo(PurchaseQualities.Select(x => new Choice(x.Key, x.Value)).Prepend(new("", "全部品质")).ToArray());
        var filters = new System.Windows.Controls.Primitives.UniformGrid { Columns = 2, Margin = new Thickness(0, 4, 0, 2) };
        AddFilter("分类", category);
        AddFilter("品质", quality);
        panel.Children.Add(filters);
        var selectedOnly = Check("仅显示已选商品");
        panel.Children.Add(selectedOnly);
        var buttons = new WrapPanel();
        var selectAll = new Button { Content = "全选筛选结果", MinHeight = 32, Margin = new Thickness(0, 2, 6, 2) };
        var clearAll = new Button { Content = "清空筛选结果", MinHeight = 32, Margin = new Thickness(0, 2, 6, 2) };
        buttons.Children.Add(selectAll);
        buttons.Children.Add(clearAll);
        panel.Children.Add(buttons);
        var summary = Label();
        summary.SetResourceReference(StyleProperty, "CaptionStyle");
        panel.Children.Add(summary);
        var grid = new WrapPanel();
        var tiles = new List<(PurchaseItem Product, CheckBox Tile)>();
        foreach (var product in products)
        {
            var tile = Check("");
            tile.Width = 230;
            tile.MinHeight = 45;
            tile.Margin = new Thickness(0, 3, 7, 3);
            tile.ToolTip = $"{product.Name} · {PurchaseCategories[product.Category]} · {PurchaseQualities.GetValueOrDefault(product.Quality, product.Quality)}";
            AutomationProperties.SetName(tile, product.Name);
            AutomationProperties.SetHelpText(tile, (string)tile.ToolTip);
            var content = new DockPanel();
            if (icons.TryGetValue(product.Id, out var icon))
            {
                var image = new Image { Source = icon, Width = 33, Height = 33, Margin = new Thickness(2, 0, 6, 0) };
                DockPanel.SetDock(image, Dock.Left);
                content.Children.Add(image);
            }
            var captions = new StackPanel();
            var name = Label(product.Name);
            name.MaxWidth = 166;
            captions.Children.Add(name);
            var grade = Label(PurchaseQualities.GetValueOrDefault(product.Quality, product.Quality));
            grade.SetResourceReference(TextBlock.ForegroundProperty, "CaptionBrush");
            captions.Children.Add(grade);
            content.Children.Add(captions);
            tile.Content = content;
            tile.Click += (_, _) =>
            {
                if (tile.IsChecked == true) selected.Add(product.Id);
                else selected.Remove(product.Id);
                Refresh();
            };
            grid.Children.Add(tile);
            tiles.Add((product, tile));
        }
        var layout = new DockPanel();
        DockPanel.SetDock(panel, Dock.Top);
        layout.Children.Add(panel);
        layout.Children.Add(Scroll(grid));
        selectAll.Click += (_, _) => SetAll(true);
        clearAll.Click += (_, _) => SetAll(false);
        search.TextChanged += (_, _) => Refresh();
        category.SelectionChanged += (_, _) => Refresh();
        quality.SelectionChanged += (_, _) => Refresh();
        selectedOnly.Click += (_, _) => Refresh();
        Refresh();
        if (!ShowDialog("黑月本地采购", layout, () => { }, scroll: false)) return;
        var table = new JsonObject();
        foreach (var product in products) table[product.Id] = selected.Contains(product.Id);
        await CommitPatch(new JsonObject { ["black_moon_purchase_table"] = table });

        void AddFilter(string label, ComboBox field)
        {
            var stack = new StackPanel { Margin = new Thickness(0, 0, 8, 0) };
            var caption = Label(label);
            AutomationProperties.SetLabeledBy(field, caption);
            stack.Children.Add(caption);
            stack.Children.Add(field);
            filters.Children.Add(stack);
        }

        bool Matches(PurchaseItem row)
        {
            var categoryKey = category.SelectedValue as string ?? "";
            var qualityKey = quality.SelectedValue as string ?? "";
            return (categoryKey.Length == 0 || categoryKey == row.Category) &&
                   (qualityKey.Length == 0 || qualityKey == row.Quality) &&
                   (selectedOnly.IsChecked != true || selected.Contains(row.Id)) &&
                   $"{row.Name} {row.Id}".Contains(search.Text.Trim(), StringComparison.OrdinalIgnoreCase);
        }

        void Refresh()
        {
            int visible = 0;
            foreach (var (product, tile) in tiles)
            {
                tile.IsChecked = selected.Contains(product.Id);
                var matches = Matches(product);
                Visible(tile, matches);
                if (matches) visible++;
            }
            selectAll.IsEnabled = clearAll.IsEnabled = visible > 0;
            summary.Text = visible == 0 ? $"没有符合筛选条件的商品 · 已选 {selected.Count} 种" :
                $"已选 {selected.Count} / {products.Length} 种 · 当前显示 {visible} 种";
        }

        void SetAll(bool value)
        {
            foreach (var item in products.Where(Matches).ToArray())
            {
                if (value) selected.Add(item.Id);
                else selected.Remove(item.Id);
            }
            Refresh();
        }
    }

    private Dictionary<string, ImageSource> ReadPurchaseIcons()
    {
        var directory = Path.Combine(session.RootPath, "plans", "resonance_pc", "templates", "commerce", "shop",
            "black_moon", "calibrated");
        var icons = new Dictionary<string, ImageSource>();
        try
        {
            var root = Object(JsonNode.Parse(File.ReadAllText(Path.Combine(directory, "manifest.json"))));
            foreach (var item in Objects(root["items"]))
            {
                var path = Path.GetFullPath(Path.Combine(directory, Text(item["file"])));
                if (!path.StartsWith(directory + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) || !File.Exists(path))
                    continue;
                try
                {
                    var image = new BitmapImage();
                    image.BeginInit();
                    image.UriSource = new Uri(path, UriKind.Absolute);
                    image.CacheOption = BitmapCacheOption.OnLoad;
                    image.DecodePixelWidth = 40;
                    image.EndInit();
                    image.Freeze();
                    icons[Text(item["item_id"])] = image;
                }
                catch (Exception ex) when (ex is IOException or NotSupportedException or FormatException) { }
            }
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException or ArgumentException) { }
        return icons;
    }
}
