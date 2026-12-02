using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using Arrow = System.Windows.Shapes.Path;

namespace Aura.Wpf;

internal partial class ProgressTreeView
{
    // In the freight tree, a row is an ordered sequence. Descend from the
    // parent once at the first child; advancing the camera must never move that junction.
    private const double SequenceGap = 24;
    private const double SequenceDrop = 26;
    private readonly List<(Canvas Strip, TextBlock Caption)> _sequenceContexts = [];
    private sealed record Slot(ProgressTreeNode Node, int Column, int Level, string? Previous);

    private Grid BuildSequence(IReadOnlyList<ProgressTreeNode> roots)
    {
        List<Slot> Pack(IReadOnlyList<ProgressTreeNode> lane)
        {
            var placed = new List<Slot>();
            var lastColumn = new Dictionary<int, int>();
            string? previous = null;
            foreach (var node in lane)
            {
                var branch = new List<Slot> { new(node, 0, 0, previous) };
                if (IsExpanded(node))
                    branch.AddRange(Pack(node.Children).Select(s => s with { Level = s.Level + 1 }));

                // Inspect occupied rows, not the bounding rectangle of a subtree.
                // A long child lane can extend below its parent's collapsed siblings.
                int shift = 0;
                foreach (var s in branch)
                    if (lastColumn.TryGetValue(s.Level, out var right))
                        shift = Math.Max(shift, right + 1 - s.Column);
                foreach (var s in branch)
                {
                    var slot = s with { Column = s.Column + shift };
                    placed.Add(slot);
                    lastColumn[slot.Level] = Math.Max(lastColumn.GetValueOrDefault(slot.Level), slot.Column);
                }
                previous = node.Id;
            }
            return placed;
        }

        var slots = Pack(roots);
        var byId = slots.ToDictionary(s => s.Node.Id, StringComparer.Ordinal);
        var grid = new Grid { HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top };
        int cols = slots.Max(s => s.Column) + 1, rows = slots.Max(s => s.Level) + 1;
        for (int i = 0; i < cols; i++)
        {
            if (i > 0) grid.ColumnDefinitions.Add(new() { Width = new(SequenceGap) });
            grid.ColumnDefinitions.Add(new() { Width = new(NodeWidth) });
        }
        for (int i = 0; i < rows; i++)
        {
            if (i > 0) grid.RowDefinitions.Add(new() { Height = new(SequenceDrop) });
            grid.RowDefinitions.Add(new() { Height = GridLength.Auto });
        }

        foreach (var (node, col, depth, previous) in slots)
        {
            if (previous != null)
            {
                int start = 2 * byId[previous].Column + 1;
                var edge = SequenceEdge(previous, node.Id, down: false);
                Grid.SetRow(edge, 2 * depth);
                Grid.SetColumn(edge, start);
                Grid.SetColumnSpan(edge, 2 * col - start);
                grid.Children.Add(edge);
            }
            if (IsExpanded(node))
            {
                var stem = SequenceEdge(node.Id, node.Children[0].Id, down: true, childDepth: depth + 1);
                Grid.SetRow(stem, 2 * depth + 1);
                Grid.SetColumn(stem, 2 * col);
                grid.Children.Add(stem);

                // The parent can be many columns to the left of its later children.
                // Identify that lane locally when its entry junction scrolls offscreen.
                var strip = new Canvas { IsHitTestVisible = false, ClipToBounds = true };
                var caption = new TextBlock { Text = $"↳  {node.Label} · 子步骤",
                    FontWeight = FontWeights.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis,
                    Visibility = Visibility.Collapsed };
                caption.SetResourceReference(TextBlock.FontSizeProperty, "Aura.FontSize.11");
                caption.SetResourceReference(TextBlock.ForegroundProperty, "CaptionBrush");
                AutomationProperties.SetAutomationId(caption, "FreightLaneContext-" + node.Id);
                Canvas.SetBottom(caption, 2);
                strip.Children.Add(caption);
                Grid.SetRow(strip, 2 * depth + 1);
                Grid.SetColumn(strip, 2 * col);
                Grid.SetColumnSpan(strip, (byId[node.Children[^1].Id].Column - col) * 2 + 1);
                grid.Children.Add(strip);
                _sequenceContexts.Add((strip, caption));
            }
            var card = CreateCard(node);
            Grid.SetRow(card, 2 * depth);
            Grid.SetColumn(card, 2 * col);
            grid.Children.Add(card);
        }
        return grid;
    }

    private void UpdateSequenceContexts()
    {
        foreach (var (strip, caption) in _sequenceContexts)
        {
            if (!strip.IsArrangeValid || !strip.IsDescendantOf(Diagram)) continue;
            var start = Diagram.TranslatePoint(new Point(8, 0), strip).X;
            double room = strip.ActualWidth - start;
            bool offscreen = start >= NodeWidth && room > 50;
            if (offscreen)
            {
                Canvas.SetLeft(caption, start);
                caption.MaxWidth = Math.Min(260, room);
            }
            caption.Visibility = offscreen ? Visibility.Visible : Visibility.Collapsed;
        }
    }

    private Grid SequenceEdge(string from, string to, bool down, int? childDepth = null)
    {
        var link = new Grid { IsHitTestVisible = false };
        AutomationProperties.SetAutomationId(link, $"FreightProgressEdge-{from}->{to}");
        var shaft = Connector();
        if (down)
        {
            shaft.HorizontalAlignment = HorizontalAlignment.Center;
            shaft.Margin = new Thickness(0, 0, 0, 5);
        }
        else
        {
            shaft.VerticalAlignment = VerticalAlignment.Center;
            shaft.Margin = new Thickness(0, 0, 5, 0);
        }
        var arrow = new Arrow
        {
            Data = down ? DownHead : RightHead,
            HorizontalAlignment = down ? HorizontalAlignment.Center : HorizontalAlignment.Right,
            VerticalAlignment = down ? VerticalAlignment.Bottom : VerticalAlignment.Center,
            Margin = down ? new Thickness(0, 0, 0, 1) : new Thickness(0, 0, 1, 0)
        };
        AutomationProperties.SetAutomationId(arrow, down ? "SequenceArrowDown" : "SequenceArrowRight");
        link.Children.Add(shaft);
        link.Children.Add(arrow);
        _edges.Add(new(shaft, from, to, down, arrow, childDepth));
        return link;
    }

    private static Geometry FrozenGeometry(string path)
    {
        var geometry = Geometry.Parse(path);
        geometry.Freeze();
        return geometry;
    }
    private static readonly Geometry RightHead = FrozenGeometry("M0,0 L7,4 L0,8 Z");
    private static readonly Geometry DownHead = FrozenGeometry("M0,0 L8,0 L4,7 Z");

    // If the current row ends here, the next step is in the enclosing sequence.
    private ProgressTreeNode? NextInSequence()
    {
        static bool Halted(string? state) => state is "failed" or "cancelled" or "stopping" or "stopped" or
            "blocked" or "disconnected" or "unconfirmed" or "waiting_confirmation" or "awaiting_confirmation";
        if (Halted(_freightSummary?.State) || _targetPath.Any(n => Halted(n.State))) return null;
        if (_targetPath.LastOrDefault() is { State: "running" or "starting" } group &&
            group.Children.FirstOrDefault(n => n.State == "waiting") is { } child)
            return child;
        for (int i = _targetPath.Count - 1; i >= 0; i--)
        {
            var lane = i == 0 ? _nodes : _targetPath[i - 1].Children;
            bool after = false;
            foreach (var node in lane)
            {
                if (after && node.State is "waiting" or "preview" or "starting" or "running")
                    return node;
                if (node.Id == _targetPath[i].Id) after = true;
            }
        }
        return null;
    }
}
