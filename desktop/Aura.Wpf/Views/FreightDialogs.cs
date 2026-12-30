using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class FreightEditor
{
    private Button PopupButton(string caption, Func<Task> edit)
    {
        var button = Button(caption, async () =>
        {
            if (!ready || !editingEnabled || !IsEnabled) return;
            try { await edit(); }
            catch (Exception ex) { Error(this, "货运参数未保存", ex); }
        });
        button.HorizontalAlignment = HorizontalAlignment.Left;
        return button;
    }

    private Task EditEndCities()
    {
        var allowed = PlanningCities();
        var prior = Keys(draft["required_end_city_ids"]).ToHashSet();
        var automatic = Check("由程序自动选择终点");
        automatic.IsChecked = draft["required_end_city_ids"] == null;
        var selected = ChooseList("设置终点", Jiaozi ? "只允许在最后一段有净利润的城市结束。指定终点后，若无盈利路线到达该城，将不安排空车前往。" :
            "指定一个或多个允许结束货运的城市。", Cities, prior,
            automatic: automatic, eligible: allowed);
        if (selected != null)
        {
            draft["required_end_city_ids"] = automatic.IsChecked == true ? null : Array(selected);
            Edited();
        }
        return Task.CompletedTask;
    }

    private async Task EditCarriagePool()
    {
        var types = Keys(freightCatalog["carriage_types"]).ToArray();
        if (types.Length == 0) throw new InvalidOperationException("无法读取可调度车型。");
        var current = Object(draft["carriage_pool"]);
        var panel = new StackPanel();
        var trigger = PassengerAvailable ? "开启附加客运或勾选" : "勾选";
        panel.Children.Add(Label($"{trigger}开局识别的「列车和车库」后，正式运行会盘点并使用以下限制。可按车型设置相对开局的可卸、可装上限。填 0 禁止该方向。"));
        var allowAll = Check("允许调度全部可调度车厢");
        allowAll.IsChecked = current.Count == 0;
        panel.Children.Add(allowAll);
        var limits = new StackPanel { IsEnabled = allowAll.IsChecked != true };
        allowAll.Checked += (_, _) => limits.IsEnabled = false;
        allowAll.Unchecked += (_, _) => limits.IsEnabled = true;
        panel.Children.Add(limits);
        var fields = new List<(string Name, TextBox Unload, TextBox Install)>();
        foreach (var name in types)
        {
            var stored = current[name];
            var split = stored as JsonObject;
            var unload = Field((split == null ? Int(stored) : Int(split["mounted"])).ToString(Invariant));
            var install = Field((split == null ? Int(stored) : Int(split["reserve"])).ToString(Invariant));
            AutomationProperties.SetName(unload, $"{name}可卸上限");
            AutomationProperties.SetName(install, $"{name}可装上限");
            var inputs = new StackPanel { Orientation = Orientation.Horizontal };
            unload.Width = install.Width = 70;
            inputs.Children.Add(Label("可卸"));
            inputs.Children.Add(unload);
            inputs.Children.Add(Label("可装"));
            inputs.Children.Add(install);
            Row(limits, name, inputs);
            fields.Add((name, unload, install));
        }

        JsonObject? updated = null;
        if (!ShowDialog("车厢调度限制", panel, () =>
        {
            var pool = new JsonObject();
            if (allowAll.IsChecked != true)
            {
                foreach (var (name, unload, install) in fields)
                {
                    int unloadLimit = (int)ParseNumber(unload.Text.Trim(), $"{name}可卸上限", 0, int.MaxValue, 0);
                    int installLimit = (int)ParseNumber(install.Text.Trim(), $"{name}可装上限", 0, int.MaxValue, 0);
                    pool[name] = new JsonObject { ["mounted"] = unloadLimit, ["reserve"] = installLimit };
                }
            }
            updated = pool;
        })) return;
        await CommitPatch(new JsonObject { ["carriage_pool"] = updated });
    }

    private async Task EditArrivals()
    {
        var count = Object(draft["required_arrivals"]);
        var selected = PlanningCities();
        var options = Cities.Concat(count.Select(x => x.Key).Where(key => Cities.All(city => city.Key != key))
            .Select(key => new Choice(key, $"城市 {key}（已移除）")));
        var panel = new StackPanel();
        var fields = new List<(Choice City, CheckBox Include, TextBox Count)>();
        foreach (var city in options)
        {
            var entry = new DockPanel { Margin = new Thickness(0, 2, 0, 2) };
            var number = Field(Text(count[city.Key], "0"));
            number.Width = 80;
            AutomationProperties.SetName(number, $"{city.Label}最低到达次数");
            var clear = Button("清零", () => number.Text = "0");
            AutomationProperties.SetName(clear, $"清零{city.Label}最低到达次数");
            DockPanel.SetDock(clear, Dock.Right);
            DockPanel.SetDock(number, Dock.Right);
            entry.Children.Add(clear);
            entry.Children.Add(number);
            var check = Check(city.Label);
            check.IsChecked = selected.Contains(city.Key);
            if (city.Key == "21")
            {
                check.IsEnabled = !Jiaozi;
                check.ToolTip = Jiaozi ? "交子模式自动加入武林源" : WulinHint;
            }
            else check.IsEnabled = Cities.Any(x => x.Key == city.Key);
            entry.Children.Add(check);
            panel.Children.Add(entry);
            fields.Add((city, check, number));
        }
        var layout = new DockPanel();
        var summary = new StackPanel { Margin = new Thickness(0, 0, 0, 8) };
        summary.Children.Add(Label(Jiaozi ? "武林源已固定加入。请勾选供货城，最低到达次数填 0 表示不限，起点不计。" :
            "勾选参与规划的城市。到达次数填 0 表示不限，起点不计。"));
        var actions = new WrapPanel();
        actions.Children.Add(Button("全选城市", () => fields.ForEach(x => { if (x.Include.IsEnabled) x.Include.IsChecked = true; })));
        actions.Children.Add(Button("清空城市", () => fields.ForEach(x => { if (x.Include.IsEnabled) x.Include.IsChecked = false; })));
        summary.Children.Add(actions);
        var fallback = Check("无法满足时，忽略最低到达次数");
        fallback.IsChecked = Checked("ignore_unmet_arrivals");
        summary.Children.Add(fallback);
        DockPanel.SetDock(summary, Dock.Top);
        layout.Children.Add(summary);
        layout.Children.Add(Scroll(panel));
        JsonObject? counts = null;
        if (ShowDialog("参与城市与最低到达次数", layout, () =>
        {
            var result = new JsonObject();
            foreach (var (city, include, field) in fields)
            {
                int n = (int)ParseNumber(field.Text.Trim(), $"{city.Label}最低到达次数", 0, int.MaxValue, 0);
                if (n == 0) continue;
                if (include.IsChecked != true && fallback.IsChecked != true)
                    throw new InvalidOperationException($"{city.Label}未参与规划，请加入规划、清除次数或启用回退。");
                result[city.Key] = n;
            }
            counts = result;
        }, "应用", scroll: false))
        {
            // The locked checkbox in 交子模式 must not change the ordinary route's opt-in.
            var keepWulin = !Jiaozi || Keys(draft["available_city_ids"]).Contains("21");
            await CommitPatch(new JsonObject
            {
                ["required_arrivals"] = counts,
                ["available_city_ids"] = Array(fields.Where(x => x.Include.IsChecked == true &&
                    (keepWulin || x.City.Key != "21")).Select(x => x.City.Key)),
                ["ignore_unmet_arrivals"] = fallback.IsChecked == true
            });
            switches["ignore_unmet_arrivals"].IsChecked = fallback.IsChecked;
            UpdateStartCities();
            Edited();
        }
    }

    private async Task EditPrestige()
    {
        var current = Object(draft["city_prestige"]);
        var oldOverrides = Object(current["overrides"]);
        var oldTaxes = Object(draft["city_tax_rates_bps"]);
        var tabs = new TabControl();
        tabs.Resources.MergedDictionaries.Add(new ResourceDictionary
        {
            Source = new Uri("/Aura.Wpf;component/Views/WorkflowControls.xaml", UriKind.Relative)
        });
        tabs.SetResourceReference(StyleProperty, "WorkflowTabsStyle");
        AutomationProperties.SetName(tabs, "城市声望与税率分类");
        var prestigePanel = Tab(tabs, "城市声望");
        var taxPanel = Tab(tabs, "实际税率");
        prestigePanel.Children.Add(Label("留空使用默认声望。"));
        taxPanel.Children.Add(Label("覆盖值为游戏中的实际税率，不再叠加声望减税。"));
        var baseline = Field(Text(current["default"], "20"));
        Row(prestigePanel, "默认声望", baseline);
        var fields = new Dictionary<string, (TextBox Prestige, CheckBox Override, TextBox Tax)>();
        foreach (var city in Cities)
        {
            var prestige = Field(Text(oldOverrides[city.Key]));
            prestige.ToolTip = "城市声望，留空使用默认";
            Row(prestigePanel, city.Label, prestige);
            var tax = Field((Int(oldTaxes[city.Key]) / 100m).ToString("0.##", Invariant));
            var useTax = Check("覆盖税率");
            useTax.IsChecked = oldTaxes.ContainsKey(city.Key);
            tax.IsEnabled = useTax.IsChecked == true;
            tax.ToolTip = "实际税率（%），0% 也是有效覆盖值";
            System.Windows.Automation.AutomationProperties.SetName(tax, $"{city.Label}实际税率（%）");
            useTax.Click += (_, _) => tax.IsEnabled = useTax.IsChecked == true;
            var container = new DockPanel();
            DockPanel.SetDock(useTax, Dock.Left);
            useTax.Margin = new Thickness(0, 2, 9, 2);
            container.Children.Add(useTax);
            container.Children.Add(tax);
            Row(taxPanel, city.Label, container);
            fields.Add(city.Key, (prestige, useTax, tax));
        }
        var panel = new DockPanel();
        var restore = Button("全部使用默认", () =>
        {
            baseline.Text = "20";
            foreach (var (prestige, useTax, tax) in fields.Values)
            {
                prestige.Text = "";
                useTax.IsChecked = false;
                tax.IsEnabled = false;
                tax.Text = "0";
            }
        });
        DockPanel.SetDock(restore, Dock.Bottom);
        restore.HorizontalAlignment = HorizontalAlignment.Left;
        panel.Children.Add(restore);
        panel.Children.Add(tabs);
        var patch = new JsonObject();
        if (!ShowDialog("城市声望与税率", panel, () =>
        {
            var overrides = Clone(oldOverrides);
            var taxes = Clone(oldTaxes);
            foreach (var (id, (prestige, useTax, tax)) in fields)
            {
                if (prestige.Text.Trim().Length == 0) overrides.Remove(id);
                else overrides[id] = (int)ParseNumber(prestige.Text.Trim(), "城市声望", 1, 20, 0);
                if (useTax.IsChecked != true) taxes.Remove(id);
                else taxes[id] = (int)(100 * ParseNumber(tax.Text.Trim(), "实际税率", 0, 100, 2));
            }
            patch["city_prestige"] = new JsonObject
            {
                ["default"] = (int)ParseNumber(baseline.Text.Trim(), "默认声望", 1, 20, 0),
                ["overrides"] = overrides
            };
            patch["city_tax_rates_bps"] = taxes;
        }, scroll: false)) return;
        await CommitPatch(patch);
    }

    private async Task EditProductUnlocks()
    {
        var products = Catalog(session, "products.json");
        var byCity = Object(Catalog(session, "product_unlocks.json")["city_product_unlocks"]);
        var groups = Cities.Where(city => byCity.ContainsKey(city.Key)).Select(city =>
            (Title: city.Label, Items: Keys(byCity[city.Key])
                .Select(key => new Choice(key, Text(products[key], key))).ToArray())).ToArray();
        var all = groups.SelectMany(group => group.Items.Select(x => x.Key)).ToHashSet();
        var old = Object(draft["product_unlocks"]);
        var prior = Text(old["mode"]) == "only" ? Keys(old["product_ids"]) : all;
        var result = ChooseGroups("设置商品解锁", Jiaozi && !EmptyReturn ? "返程采购请按实际声望和任务进度选择已解锁商品。普通商品始终可用。" :
            "普通商品始终可用。可按城市选择声望商品。",
            groups, prior, "全部解锁", "全部取消");
        if (result == null) return;
        await CommitPatch(new JsonObject
        {
            ["product_unlocks"] = new JsonObject
            {
                ["mode"] = result.Count == all.Count ? "all" : "only",
                ["product_ids"] = Array(result.Count == all.Count ? Enumerable.Empty<string>() :
                    result.OrderBy(key => int.TryParse(key, out var number) ? number : int.MaxValue).ThenBy(key => key))
            }
        });
    }

    private async Task EditRecruitment()
    {
        var cities = Object(Catalog(session, "passenger_commerce_model.json")["cities"]);
        var options = cities.Where(x => x.Value is JsonObject city && Flag(city["leaflet_enabled"]) &&
            (city["spots"] as JsonArray)?.Count > 0).Select(x => new Choice(x.Key, Text(x.Value?["name"], x.Key))).ToArray();
        var old = passenger["recruitment_city_ids"];
        var prior = old == null ? options.Select(x => x.Key) : Keys(old);
        var selected = ChooseList("选择揽客站点", "仅在所选站点揽客。清空后，本次货运跳过揽客。", options, prior);
        if (selected == null) return;
        var updated = CollectPassengerOptions();
        updated["recruitment_city_ids"] = selected.Count == options.Length ? null : Array(selected);
        await CommitPatch(new JsonObject { ["passenger_options"] = updated });
        passenger = Object(draft["passenger_options"]);
        Edited();
    }

    private async Task CommitPatch(JsonObject patch)
    {
        if (!editingEnabled || !IsEnabled) return;
        pendingDraftWrites++;
        Edited();
        await saveGate.WaitAsync();
        try
        {
            await Save(session, Section, patch);
            Merge(draft, patch);
            Merge(savedDraft, patch);
            if (patch.ContainsKey("passenger_options")) passenger = Object(draft["passenger_options"]);
            if (patch.ContainsKey("available_city_ids")) UpdateStartCities();
        }
        finally
        {
            saveGate.Release();
            pendingDraftWrites--;
            Edited();
        }
    }

    private List<string>? ChooseList(string title, string help, IEnumerable<Choice> choices, IEnumerable<string> prior,
        bool search = false, CheckBox? automatic = null, HashSet<string>? eligible = null)
    {
        var panel = new StackPanel();
        panel.Children.Add(Label(help));
        if (automatic != null) panel.Children.Add(automatic);
        var summary = Label();
        panel.Children.Add(summary);
        var filters = Field();
        if (search) Row(panel, "搜索商品名称或 ID", filters);
        var selected = prior.ToHashSet();
        var items = choices.Select(choice => (Choice: choice, Check: Check(choice.Label))).ToArray();
        var list = new WrapPanel { ItemWidth = 175 };
        foreach (var (choice, check) in items)
        {
            check.ToolTip = choice.Key;
            check.IsChecked = selected.Contains(choice.Key);
            check.Click += (_, _) => Refresh();
            list.Children.Add(check);
        }
        var buttons = new WrapPanel();
        buttons.Children.Add(Button("全选", () => SetAll(true)));
        buttons.Children.Add(Button("清空", () => SetAll(false)));
        if (automatic == null) panel.Children.Add(buttons);
        var layout = new DockPanel();
        DockPanel.SetDock(panel, Dock.Top);
        layout.Children.Add(panel);
        layout.Children.Add(Scroll(list));
        if (automatic != null) automatic.Click += (_, _) => Refresh();
        filters.TextChanged += (_, _) =>
        {
            foreach (var (choice, check) in items)
                Visible(check, $"{choice.Label} {choice.Key}".Contains(filters.Text.Trim(), StringComparison.OrdinalIgnoreCase));
        };
        Refresh();
        return ShowDialog(title, layout, () => { }, automatic != null ? "应用" : "保存", scroll: false)
            ? items.Where(x => x.Check.IsChecked == true).Select(x => x.Choice.Key).ToList() : null;

        void SetAll(bool state)
        {
            foreach (var (_, check) in items) check.IsChecked = state;
            Refresh();
        }

        void Refresh()
        {
            var count = items.Count(x => x.Check.IsChecked == true);
            summary.Text = automatic?.IsChecked == true ? "终点由程序自动选择" :
                automatic != null ? $"已选 {count} 个终点，可多选" : $"已选 {count} / {items.Length}";
            foreach (var (choice, check) in items)
            {
                var permitted = eligible?.Contains(choice.Key) != false;
                check.IsEnabled = automatic?.IsChecked != true && (permitted || check.IsChecked == true);
                check.ToolTip = permitted ? choice.Key : check.IsChecked == true
                    ? "该终点已不在参与规划城市内，请取消或重新选择城市。"
                    : "该城市未加入参与规划。";
            }
        }
    }

    private HashSet<string>? ChooseGroups(string title, string help, (string Title, Choice[] Items)[] groups,
        IEnumerable<string> prior, string all, string clear, bool search = false)
    {
        var selected = prior.ToHashSet();
        var panel = new StackPanel();
        panel.Children.Add(Label(help));
        var filter = Field();
        if (search) Row(panel, "搜索商品名称或 ID", filter);
        var checks = new List<(Choice Item, CheckBox Check)>();
        var buttons = new WrapPanel();
        buttons.Children.Add(Button(all, () => SetAll(true)));
        buttons.Children.Add(Button(clear, () => SetAll(false)));
        panel.Children.Add(buttons);
        foreach (var (group, items) in groups)
        {
            var content = new StackPanel { Margin = new Thickness(16, 0, 0, 5) };
            var header = Check(group);
            header.IsThreeState = true;
            var members = new List<Choice>();
            var groupChecks = new List<CheckBox>();
            foreach (var item in items)
            {
                members.Add(item);
                var check = Check(item.Label);
                check.ToolTip = item.Key;
                check.IsChecked = selected.Contains(item.Key);
                check.Click += (_, _) =>
                {
                    if (check.IsChecked == true) selected.Add(item.Key);
                    else selected.Remove(item.Key);
                    Update();
                };
                checks.Add((item, check));
                groupChecks.Add(check);
                content.Children.Add(check);
            }
            var expander = new Expander { Header = header, Content = content, IsExpanded = search, Margin = new Thickness(0, 3, 0, 3) };
            header.Click += (_, _) =>
            {
                var next = !members.All(x => selected.Contains(x.Key));
                foreach (var member in members)
                {
                    if (next) selected.Add(member.Key);
                    else selected.Remove(member.Key);
                }
                Update();
            };
            panel.Children.Add(expander);
            filter.TextChanged += (_, _) =>
            {
                for (int i = 0; i < members.Count; i++)
                    Visible(groupChecks[i], $"{members[i].Label} {members[i].Key}".Contains(filter.Text.Trim(), StringComparison.OrdinalIgnoreCase));
                Visible(expander, groupChecks.Any(x => x.Visibility == Visibility.Visible));
            };
        }
        Update();
        return ShowDialog(title, panel, () => { }) ? selected : null;

        void SetAll(bool state)
        {
            selected.Clear();
            if (state) selected.UnionWith(checks.Select(x => x.Item.Key));
            Update();
        }
        void Update()
        {
            var expanders = panel.Children.OfType<Expander>().ToArray();
            foreach (var (item, check) in checks) check.IsChecked = selected.Contains(item.Key);
            for (int i = 0; i < groups.Length; i++)
            {
                var (name, items) = groups[i];
                var count = items.Count(x => selected.Contains(x.Key));
                var header = (CheckBox)expanders[i].Header;
                header.IsChecked = count == 0 ? false : count == items.Length ? true : null;
                header.Content = $"{name} · {count}/{items.Length}";
            }
        }
    }

    private bool ShowDialog(string title, UIElement contents, Action validate, string save = "保存", bool scroll = true)
    {
        var window = EditorWindow(this, title, 580, 544);
        var body = new DockPanel { Margin = new Thickness(16) };
        var footer = new StackPanel { Margin = new Thickness(0, 10, 0, 0) };
        var notice = Label();
        notice.SetResourceReference(TextBlock.ForegroundProperty, "ErrorBrush");
        AutomationProperties.SetLiveSetting(notice, AutomationLiveSetting.Assertive);
        Visible(notice, false);
        footer.Children.Add(notice);
        var actions = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right };
        var accept = Button(save, () =>
        {
            try
            {
                validate();
                window.DialogResult = true;
            }
            catch (Exception ex)
            {
                notice.Text = ex.Message;
                Visible(notice, true);
                (System.Windows.Automation.Peers.UIElementAutomationPeer.CreatePeerForElement(notice))
                    ?.RaiseAutomationEvent(System.Windows.Automation.Peers.AutomationEvents.LiveRegionChanged);
            }
        });
        accept.IsDefault = true;
        accept.SetResourceReference(StyleProperty, "PrimaryButtonStyle");
        var cancel = Button("取消", () => window.DialogResult = false);
        cancel.IsCancel = true;
        actions.Children.Add(cancel);
        actions.Children.Add(accept);
        footer.Children.Add(actions);
        DockPanel.SetDock(footer, Dock.Bottom);
        body.Children.Add(footer);
        body.Children.Add(scroll ? Scroll(contents) : contents);
        window.Content = body;
        return window.ShowDialog() == true && editingEnabled && IsEnabled;
    }
}
