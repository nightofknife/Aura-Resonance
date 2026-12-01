using System.Globalization;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private readonly Dictionary<string, CheckBox> prisonGoals = new()
    {
        ["collect_products"] = Check("收取生产车间成品"), ["read_orders"] = Check("查看普通订单"),
        ["inventory"] = Check("读取当前可见库存")
    };
    private readonly TextBox prisonLimit = Field("0");
    private readonly ListBox prisonStock = new() { Height = 238, HorizontalContentAlignment = HorizontalAlignment.Stretch };
    private readonly Dictionary<string, (CheckBox Allow, TextBox Reserve)> prisonRules = new();
    private readonly ComboBox prisonMode = Combo(("management", "日常经营目标"), ("custom", "自定义环节"));
    private readonly StackPanel prisonDailyControls = new();
    private readonly PrisonStageEditor prisonStages = new("inventory");
    private readonly TextBlock prisonDraftNotice = Label("");
    private string savedPrisonMode = "management";
    private JsonArray savedPrisonStages = new();
    private JsonObject savedPrison = new();
    private bool loadingPrisonDrafts;
    private string PrisonMode => prisonMode.SelectedValue as string ?? "management";

    private UIElement BuildPrisonManagement()
    {
        var panel = EditorPanel("从列车主界面进入整顿中心，结束后返回主界面。");
        Row(panel, "经营方式", prisonMode);
        panel.Children.Add(prisonDailyControls);
        panel.Children.Add(prisonStages);
        panel.Children.Add(prisonDraftNotice);
        void Edited()
        {
            Visible(prisonDailyControls, PrisonMode == "management");
            Visible(prisonStages, PrisonMode == "custom");
            prisonDraftNotice.Text = "";
            if (loadedConfig && !loadingPrisonDrafts) SyncControls();
        }
        prisonMode.SelectionChanged += (_, _) => Edited();
        prisonStages.Changed += Edited;
        foreach (var toggle in prisonGoals.Values)
        {
            prisonDailyControls.Children.Add(toggle);
            toggle.Click += (_, _) => SyncControls();
        }
        Row(prisonDailyControls, "普通订单交付上限（0 表示不交付）", prisonLimit);
        prisonDailyControls.Children.Add(Label("勾选允许交付的商品，右侧填写交付后要保留的数量。"));
        prisonDailyControls.Children.Add(prisonStock);
        prisonLimit.TextChanged += (_, _) => { if (loadedConfig && !loadingPrisonDrafts) SyncControls(); };
        Edited();
        return Scroll(panel);
    }

    private void ApplyPrisonWorkflow(JsonObject config)
    {
        loadingPrisonDrafts = true;
        try
        {
            ApplyPrisonManagement(Object(config["prison_management"]));
            savedPrisonMode = Text(config["prison_mode"]) == "custom" ? "custom" : "management";
            savedPrisonStages = config["prison_stages"]?.DeepClone() as JsonArray ??
                new JsonArray(new JsonObject { ["operation"] = "inventory" });
            prisonStages.SetDraft(savedPrisonStages);
            prisonMode.SelectedValue = savedPrisonMode;
        }
        finally { loadingPrisonDrafts = false; }
    }

    private void ApplyPrisonManagement(JsonObject policy)
    {
        savedPrison = (JsonObject)policy.DeepClone();
        foreach (var (key, toggle) in prisonGoals) toggle.IsChecked = Flag(policy[key], true);
        prisonLimit.Text = Int(policy["max_deliveries"]).ToString(CultureInfo.InvariantCulture);
        var allowed = Keys(policy["allowed_products"]).ToHashSet();
        var reserves = Object(policy["reserve_quantities"]);
        prisonRules.Clear();
        prisonStock.Items.Clear();
        foreach (var (name, _) in Object(Catalog(session, "reforming_order_visual_pc.json")["normal_requirements"]))
        {
            var check = Check(name);
            check.IsChecked = allowed.Contains(name);
            var field = Field(Int(reserves[name]).ToString(CultureInfo.InvariantCulture));
            field.Width = 82;
            AutomationProperties.SetName(field, $"{name}保留量");
            var row = new DockPanel { LastChildFill = true };
            DockPanel.SetDock(field, Dock.Right);
            row.Children.Add(field);
            row.Children.Add(check);
            prisonStock.Items.Add(row);
            prisonRules[name] = (check, field);
            check.Click += (_, _) => SyncControls();
            field.TextChanged += (_, _) => { if (loadedConfig && !loadingPrisonDrafts) SyncControls(); };
        }
    }

    private JsonObject CollectPrisonManagement()
    {
        var policy = new JsonObject();
        foreach (var (key, toggle) in prisonGoals) policy[key] = toggle.IsChecked == true;
        if (!int.TryParse(prisonLimit.Text, out var limit) || limit is < 0 or > 100)
            throw new InvalidOperationException("普通订单交付上限必须是 0～100 的整数。");
        var allowed = new JsonArray();
        var reserves = new JsonObject();
        foreach (var (name, fields) in prisonRules)
        {
            if (fields.Allow.IsChecked == true) allowed.Add(name);
            if (!long.TryParse(fields.Reserve.Text, out var count) || count < 0)
                throw new InvalidOperationException($"{name}的保留量必须为非负整数。");
            if (count > 0) reserves[name] = count;
        }
        if (limit > 0 && allowed.Count == 0)
            throw new InvalidOperationException("交付普通订单前，请选择至少一种允许交付的商品。");
        if (limit == 0 && !prisonGoals.Values.Any(toggle => toggle.IsChecked == true))
            throw new InvalidOperationException("整顿中心至少需要启用一项目标。");
        policy["max_deliveries"] = limit;
        policy["allowed_products"] = allowed;
        policy["reserve_quantities"] = reserves;
        return policy;
    }

    private bool PrisonDirty()
    {
        try
        {
            var draft = CollectPrisonDrafts();
            return PrisonMode != savedPrisonMode ||
                (draft.ContainsKey("prison_management") && !JsonNode.DeepEquals(savedPrison, draft["prison_management"])) ||
                (draft.ContainsKey("prison_stages") && !JsonNode.DeepEquals(savedPrisonStages, draft["prison_stages"]));
        }
        catch (InvalidOperationException) { return true; }
    }

    private string PrisonValidationError()
    {
        try
        {
            if (PrisonMode == "custom") _ = prisonStages.ReadStages();
            else _ = CollectPrisonManagement();
            return "";
        }
        catch (InvalidOperationException error) { return error.Message; }
    }

    private JsonObject CollectPrisonDrafts()
    {
        var patch = new JsonObject { ["prison_mode"] = PrisonMode };
        try { patch["prison_management"] = CollectPrisonManagement(); }
        catch (InvalidOperationException) when (PrisonMode == "custom") { }
        try { patch["prison_stages"] = prisonStages.ReadStages(); }
        catch (InvalidOperationException) when (PrisonMode == "management") { }
        return patch;
    }

    private static JsonObject PrisonWorkflowInputs(JsonObject draft)
    {
        var custom = Text(draft["prison_mode"]) == "custom";
        var key = custom ? "stages" : "management";
        return new JsonObject { ["start_page"] = "main", [key] = draft[custom ? "prison_stages" : "prison_management"]!.DeepClone() };
    }

    private string PrisonSummary()
    {
        if (PrisonMode == "custom")
        {
            try
            {
                return string.Join(" → ", prisonStages.ReadStages().Select(stage =>
                    PrisonStageEditor.LabelFor(Text(stage!["operation"]))));
            }
            catch (InvalidOperationException) { return "自定义环节待修正"; }
        }
        var goals = prisonGoals.Values.Where(toggle => toggle.IsChecked == true)
            .Select(AutomationProperties.GetName).ToList();
        if (int.TryParse(prisonLimit.Text, out var limit) && limit > 0) goals.Add($"普通订单最多 {limit} 单");
        return goals.Count > 0 ? string.Join(" · ", goals) : "未选择目标";
    }

    private async Task SavePrisonWorkflow(JsonObject drafts)
    {
        var custom = Text(drafts["prison_mode"]) == "custom";
        var inactive = custom ? "prison_management" : "prison_stages";
        var savedInactive = custom ? (JsonNode)savedPrison : savedPrisonStages;
        if (JsonNode.DeepEquals(savedInactive, drafts[inactive])) drafts.Remove(inactive);
        try
        {
            await PersistWorkflowPatch(drafts);
            prisonDraftNotice.Text = "";
        }
        catch (DesktopCommandException ex) when (drafts.ContainsKey(inactive))
        {
            drafts.Remove(inactive);
            await PersistWorkflowPatch(drafts);
            prisonDraftNotice.Text = $"当前模式已保存。备用草稿未通过校验：{ex.Message}";
        }
        savedPrisonMode = Text(drafts["prison_mode"]);
        if (drafts["prison_management"] is JsonObject policy) savedPrison = (JsonObject)policy.DeepClone();
        if (drafts["prison_stages"] is JsonArray stages) savedPrisonStages = (JsonArray)stages.DeepClone();
    }
}
