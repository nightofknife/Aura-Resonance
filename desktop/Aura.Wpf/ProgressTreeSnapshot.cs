namespace Aura.Wpf;

internal sealed record ProgressTreeNode(string Id, string Label, string State, string Detail,
    IReadOnlyList<ProgressTreeNode> Children, string? Branch = null)
{
    internal string BranchPoint { get; init; } = "";
}
internal sealed record ProgressTreeSnapshot(IReadOnlyList<ProgressTreeNode> Nodes, string ActiveNodeId)
{
    internal FreightFocusSummary? FreightSummary { get; init; }
}
