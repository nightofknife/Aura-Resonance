using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.WorkflowUi;
using static Aura.Wpf.FreightProgress;

namespace Aura.Wpf;

public partial class WorkflowView
{
    private bool freightTreeDirty;

    private void RunTreeVisibilityChanged(object sender, DependencyPropertyChangedEventArgs e)
    {
        if (e.NewValue is true && freightTreeDirty) RenderFreightTree();
    }

    private void FreightStepExpanded(object sender, RoutedEventArgs e)
    {
        if (freightTreeDirty && ReferenceEquals(sender, e.OriginalSource)) RenderFreightTree();
    }

    private void RenderFreightTree()
    {
        if (!stepRows.TryGetValue("trade", out var row)) return;
        var parent = row.Tree;
        // The model always consumes the event. Only materialize the detail tree
        // when it can be seen. A collapsed step needs its first child to expand.
        freightTreeDirty = !RunTree.IsVisible || !parent.IsExpanded && parent.HasItems;
        if (freightTreeDirty) return;

        var index = stepRows.GetValueOrDefault("refresh_recovery")?.Parent == "trade" ? 1 : 0;
        for (var i = 0; i < freightProgress.History.Count; i++)
        {
            var archived = freightProgress.History[i];
            var key = $"history/{archived.Revision}/{i}";
            var title = archived.Revision > 0 ? $"历史路线 · 版本 {archived.Revision}" : "历史路线 · 初始规划";
            if (archived.CompletedSegment) title = $"已执行 · {archived.Cities[0].Name} → {archived.Cities[^1].Name}";
            var node = Child(parent, index++, key, title, archived.CompletedSegment ? "completed" : "updated");
            RenderCities(node, 0, archived.Cities, null, archived.Revision);
        }
        RenderPhase(parent, index++, freightProgress.Preparation, "prep");
        if (Flag(freightProgress.Reposition["required"]) || freightProgress.Position.State != "waiting")
            RenderPhase(parent, index++, freightProgress.Position, "position");
        RenderCities(parent, index, freightProgress.Cities, freightProgress.ActiveCity, freightProgress.Revision);
    }

    private static void RenderCities(TreeViewItem parent, int index, IReadOnlyList<City> cities, int? active, long revision)
    {
        foreach (var city in cities)
        {
            var key = $"{revision}/city/{city.Index}";
            var role = city.Role switch { "initial" => "起点", "terminal" => "终点", _ => "途经" };
            var state = city.State;
            var node = Child(parent, index++, key, $"第 {city.Index + 1} 站 · {city.Name}（{role}）", state);
            var activeFlag = city.Index == active || state == "failed";
            var wasActive = AutomationProperties.GetHelpText(node) == "当前城市";
            if (activeFlag != wasActive)
            {
                if (activeFlag) node.IsExpanded = true;
                AutomationProperties.SetHelpText(node, activeFlag ? "当前城市" : "");
            }
            var phaseIndex = 0;
            foreach (var phase in city.Phases) RenderPhase(node, phaseIndex++, phase, phase.Key);
            TrimChildren(node, phaseIndex);
        }
        TrimChildren(parent, index);
    }

    private static void RenderPhase(TreeViewItem parent, int index, Phase phase, string key)
    {
        var node = Child(parent, index, key, First(phase.Detail, phase.Label), phase.State);
        var operationIndex = 0;
        foreach (var (name, operation) in phase.Operations)
        {
            var detail = operation["detail"] is JsonValue ? Text(operation["detail"]) : Message(Object(operation["detail"]));
            Child(node, operationIndex++, name, Text(operation["label"], name), Text(operation["state"]), detail);
        }
        TrimChildren(node, operationIndex);
    }

    private static TreeViewItem Child(TreeViewItem parent, int index, string key, string title, string state, string detail = "")
    {
        // In the common case the order did not change. Only search the tail
        // when a route update has inserted, removed or moved a node.
        var items = parent.Items;
        TreeViewItem? item = null;
        for (var i = index; i < items.Count; i++)
        {
            if (items[i] is not TreeViewItem candidate || !Equals(candidate.Tag, key)) continue;
            item = candidate;
            if (i != index)
            {
                items.RemoveAt(i);
                items.Insert(index, item);
            }
            break;
        }
        if (item is null)
        {
            item = new TreeViewItem { Tag = key };
            items.Insert(index, item);
        }
        SetTreeHeader(item, title, state, detail);
        return item;
    }

    private static void TrimChildren(TreeViewItem parent, int count)
    {
        while (parent.Items.Count > count) parent.Items.RemoveAt(parent.Items.Count - 1);
    }

    private static void SetTreeHeader(TreeViewItem tree, string title, string state, string detail = "")
    {
        if (tree.Header is not TextBlock header)
        {
            header = Label();
            header.Margin = new Thickness(0, 2, 0, 2);
            tree.Header = header;
        }
        var values = (title, state, detail);
        if (header.Tag is ValueTuple<string, string, string> previous && previous == values) return;
        header.Tag = values;
        header.Text = $"{title}  ·  {StateLabel(state)}";
        header.FontWeight = state is "running" or "progress" or "started" ? FontWeights.SemiBold : FontWeights.Normal;
        header.SetResourceReference(TextBlock.ForegroundProperty, StatusBrush(state));
        AutomationProperties.SetName(tree, header.Text);
        tree.ToolTip = detail.Length > 0 ? detail : null;
    }
}
