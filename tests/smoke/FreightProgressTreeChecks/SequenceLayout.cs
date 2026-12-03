using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Aura.Wpf;
using ShapePath = System.Windows.Shapes.Path;

internal static partial class Program
{
    private const string Preparation = "freight/preparation";
    private const string Market = Preparation + "/market";
    private const string Planning = Preparation + "/planning";

    private static void CheckPreparationPreview(ProgressTreeSnapshot snapshot)
    {
        var nodes = Flatten(snapshot.Nodes).ToDictionary(n => n.Id);
        Require(nodes.TryGetValue("freight/route", out var route) && route.State == "waiting",
            "a new execution must reserve a waiting route before its cities are known");
        Require(!nodes.Keys.Any(id => id.StartsWith("freight/visit/", StringComparison.Ordinal)),
            "invented a station before receiving the route");
        foreach (var id in new[] { Preparation + "/target", Preparation + "/city", Market, Planning })
            Require(nodes.TryGetValue(id, out var node) && node.State == "waiting",
                $"missing or prematurely advanced planned preparation step {id}");
    }

    private static void CheckMarketSequence(Window window, RuntimeStatusView page, ProgressTreeView tree,
        ProgressTreeSnapshot snapshot, string? screenshots)
    {
        var parent = snapshot.Nodes.Single(n => n.Id == Preparation);
        var ids = parent.Children.Select(n => n.Id).ToList();
        var market = ids.IndexOf(Market);
        Require(snapshot.ActiveNodeId == Market && market >= 1 && market + 1 < ids.Count &&
            ids[market + 1] == Planning, "the current market step and its future planner must share the preparation sequence");
        Require(parent.Children[market].State == "running" && parent.Children[market + 1].State == "waiting",
            "planning was not left waiting during market refresh");
        Require(snapshot.Nodes.Any(n => n.Id == "freight/route" && n.State == "waiting"),
            "the unknown route advanced during the market read");

        var original = window.RenderSize;
        Resize(window, 1580, 740);
        CheckFocused(tree, Market);
        var planner = RequiredCard(tree, Planning);
        RequireInViewport(planner, tree.Diagram);
        Require(AutomationProperties.GetItemStatus(planner) == "待执行" &&
            AutomationProperties.GetItemStatus(RequiredCard(tree, Market)) == "进行中",
            "the displayed market and planner cards do not match their different execution states");
        Require(tree.PathCaption.Text.Contains("刷新市场", StringComparison.Ordinal), "the path lost the current market action");
        Require(tree.NextCaption.IsVisible && tree.NextCaption.Text.Contains("规划路线", StringComparison.Ordinal),
            "the next-step caption did not show the route planner");
        CheckArrow(tree, Preparation, ids[0], down: true);
        for (int i = 1; i < ids.Count; i++)
            CheckArrow(tree, ids[i - 1], ids[i], down: false);
        Require(!HasEdge(tree, Preparation, Market), "the parent jumped directly to the later active market card");
        var parentX = CenterX(Bounds(RequiredCard(tree, Preparation), tree.Diagram));
        var firstChildX = CenterX(Bounds(RequiredCard(tree, ids[0]), tree.Diagram));
        Require(Math.Abs(parentX - firstChildX) < 2,
            "the preparation parent was pulled sideways above a later child");
        if (screenshots != null)
        {
            SaveRegion(page, screenshots, "freight-market-page.png");
            SaveRegion(page.FreightHost, screenshots, "freight-market.png", tree);
        }
        Resize(window, original.Width, original.Height);
        CheckFocused(tree, Market);
        RequireInViewport(planner, tree.Diagram);
    }

    private static double CenterX(Rect rect) => rect.X + rect.Width / 2;

    private static ContentControl RequiredCard(ProgressTreeView tree, string id) =>
        FreightCard(tree, id) ?? throw new InvalidOperationException("no visible freight card for " + id);

    private static string EdgeId(string from, string to) => $"FreightProgressEdge-{from}->{to}";

    private static bool HasEdge(ProgressTreeView tree, string from, string to) =>
        Elements(tree.Diagram).Any(e => AutomationProperties.GetAutomationId(e) == EdgeId(from, to));

    private static int CheckLaneContext(ProgressTreeView tree, ProgressTreeSnapshot snapshot)
    {
        int checkedLabels = 0;
        var viewport = new Rect(0, 0, tree.Diagram.ViewportWidth, tree.Diagram.ViewportHeight);
        foreach (var parent in Flatten(snapshot.Nodes).Where(n =>
            snapshot.ActiveNodeId.StartsWith(n.Id + "/", StringComparison.Ordinal)))
        {
            var owner = FreightCard(tree, parent.Id);
            if (owner == null || Bounds(owner, tree.Diagram).Right >= 0) continue;
            var hasVisibleChild = parent.Children.Select(n => FreightCard(tree, n.Id)).OfType<ContentControl>()
                .Any(child => viewport.IntersectsWith(Bounds(child, tree.Diagram)));
            if (!hasVisibleChild) continue;
            var label = Elements(tree.Diagram).OfType<TextBlock>().SingleOrDefault(e =>
                AutomationProperties.GetAutomationId(e) == "FreightLaneContext-" + parent.Id);
            Require(label is { IsVisible: true } && label.Text.Contains(parent.Label, StringComparison.Ordinal)
                && label.Text.Contains("子步骤", StringComparison.Ordinal), "visible child lane lost its offscreen parent " + parent.Label);
            RequireInViewport(label!, tree.Diagram);
            checkedLabels++;
        }
        return checkedLabels;
    }

    private static void CheckArrow(ProgressTreeView tree, string from, string to, bool down)
    {
        var edge = Elements(tree.Diagram).SingleOrDefault(e => AutomationProperties.GetAutomationId(e) == EdgeId(from, to));
        Require(edge != null, $"no visible edge {from} → {to}");
        var id = down ? "SequenceArrowDown" : "SequenceArrowRight";
        var head = Elements(edge!).OfType<ShapePath>().SingleOrDefault(e => AutomationProperties.GetAutomationId(e) == id);
        Require(head is { IsVisible: true } && head.Opacity > 0 && (head.Fill != null || head.Stroke != null),
            $"missing rendered {id} on {from} → {to}");
        var geometry = head!.RenderedGeometry.GetFlattenedPathGeometry();
        var points = new List<Point>();
        foreach (var figure in geometry.Figures)
        {
            points.Add(figure.StartPoint);
            foreach (var segment in figure.Segments)
            {
                if (segment is PolyLineSegment poly) points.AddRange(poly.Points);
                if (segment is LineSegment line) points.Add(line.Point);
            }
        }
        var toViewport = head.TransformToAncestor(tree.Diagram);
        var local = geometry.Transform ?? Transform.Identity;
        var rendered = points.Select(p => toViewport.Transform(local.Transform(p))).Distinct().ToList();
        Require(rendered.Count >= 3, $"empty arrowhead on {from} → {to}");
        double Along(Point p) => down ? p.Y : p.X;
        double Across(Point p) => down ? p.X : p.Y;
        var tip = rendered.Max(Along);
        var tail = rendered.Min(Along);
        var tips = rendered.Where(p => tip - Along(p) < .3).ToList();
        var tails = rendered.Where(p => Along(p) - tail < .3).ToList();
        double Spread(List<Point> group) => group.Max(Across) - group.Min(Across);
        Require(tip - tail > 2 && Spread(tails) > 2 && Spread(tips) < Spread(tails) / 2,
            $"arrowhead geometry points away from {to}");
        var a = Bounds(RequiredCard(tree, from), tree.Diagram);
        var b = Bounds(RequiredCard(tree, to), tree.Diagram);
        var minimum = down ? a.Bottom : a.Right;
        var maximum = down ? b.Top : b.Left;
        Require(maximum > minimum && tip >= minimum - 2 && tip <= maximum + 2,
            $"arrowhead {from} → {to} at {tip:F1} outside the gap {minimum:F1}…{maximum:F1}");
        var cross = tips.Average(Across);
        Require(down ? cross >= b.Left && cross <= b.Right : cross >= b.Top && cross <= b.Bottom,
            $"arrowhead {from} → {to} missed the destination card");
    }

    private static void CheckNestedSequence(string? screenshots)
    {
        // A wide first branch and a deeper, simultaneously open second branch share some depths.
        // The intervening leaf has no descendants to reserve space for.
        ProgressTreeNode Waiting(string id, string label) => new(id, label, "waiting", "", []);
        var preparation = new ProgressTreeNode("check/preparation", "准备与路线规划", "completed", "",
            [new("check/preparation/target", "准备目标", "completed", "", []),
             new("check/preparation/city", "读取城市", "completed", "", []),
             new("check/preparation/market", "刷新市场", "completed", "", []),
             new("check/preparation/plan", "规划路线", "completed", "", [])]);
        var transfer = new ProgressTreeNode("check/transfer", "到达起点", "completed", "", []);
        var station = "check/station";
        var trade = station + "/trade";
        var selection = trade + "/selection";
        var active = selection + "/goods";
        var following = selection + "/confirm";
        var roots = new ProgressTreeNode[] {
            preparation, transfer,
            new(station, "第 1 站", "running", "", [
                new(station + "/arrival", "确认到站", "completed", "", []),
                new(trade, "城市交易", "running", "", [
                    new(trade + "/read", "读取货单", "completed", "", []),
                    new(selection, "核对购买内容", "running", "", [
                        new(active, "选择货物", "running", "", []), Waiting(following, "确认数量")]),
                    Waiting(trade + "/receipt", "核实回执")]),
                Waiting(station + "/leave", "离开交易所")]),
            Waiting("check/finish", "货运收尾")
        };
        var tree = new ProgressTreeView("Freight", "货运任务进度", keepAncestorsVisible: true);
        var window = new Window { Content = tree, Width = 1460, Height = 620, Left = -20000, Top = -20000,
            WindowStyle = WindowStyle.None, ShowInTaskbar = false, ShowActivated = false };
        try
        {
            window.Show();
            tree.SetNodes(roots, active);
            SettleLayout(window);
            if (FreightCard(tree, preparation.Children[0].Id) == null)
            {
                var branch = (Button)RequiredCard(tree, preparation.Id);
                branch.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, branch));
                SettleLayout(window);
            }
            var all = Flatten(roots).ToList();
            var cards = all.ToDictionary(n => n.Id, n => Bounds(RequiredCard(tree, n.Id), tree.Diagram));
            for (int i = 0; i < all.Count; i++)
            {
                var parent = all[i];
                if (parent.Children.Count > 0)
                {
                    CheckArrow(tree, parent.Id, parent.Children[0].Id, down: true);
                    for (int j = 1; j < parent.Children.Count; j++)
                        CheckArrow(tree, parent.Children[j-1].Id, parent.Children[j].Id, down: false);
                }
                for (int j = i + 1; j < all.Count; j++)
                {
                    var intersection = Rect.Intersect(cards[parent.Id], cards[all[j].Id]);
                    Require(intersection.IsEmpty || intersection.Width < 1 || intersection.Height < 1,
                        $"overlapping cards {parent.Id} and {all[j].Id}");
                }
            }
            for (int i = 1; i < roots.Length; i++)
                CheckArrow(tree, roots[i - 1].Id, roots[i].Id, down: false);
            Require(cards[transfer.Id].Left - cards[preparation.Id].Right < cards[preparation.Id].Width / 2,
                "an expanded lower lane pushed an unrelated top-level leaf away");
            tree.ResumeFollow();
            Resize(window, 800, 520);
            CheckFocused(tree, active);
            RequireInViewport(RequiredCard(tree, following), tree.Diagram);
            Require((tree.PathCaption.ToolTip as string)?.Contains("第 1 站") == true,
                "the ancestor is missing from the full current path in the narrow view");
            if (screenshots != null)
            {
                Resize(window, 1460, 620);
                SaveRegion(tree, screenshots, "freight-nested-layout.png", tree);
            }
        }
        finally { window.Close(); }
    }

    private static void SaveRegion(FrameworkElement element, string directory, string filename,
        ProgressTreeView? trimAfterLastVisibleCard = null)
    {
        var size = element.RenderSize;
        Require(size.Width > 1 && size.Height > 1, "screenshot element has no layout");
        var area = new Rect(size);
        if (trimAfterLastVisibleCard is { } tree)
        {
            var viewport = Bounds(tree.Diagram, element);
            var bottom = Elements(tree.Diagram).OfType<ContentControl>().Where(card =>
                    AutomationProperties.GetAutomationId(card).StartsWith("FreightProgressNode-", StringComparison.Ordinal))
                .Select(card => Rect.Intersect(Bounds(card, element), viewport))
                .Where(bounds => !bounds.IsEmpty).Max(bounds => bounds.Bottom);
            area.Height = Math.Min(area.Height, Math.Ceiling(bottom + 26));
        }
        var visual = new DrawingVisual();
        using (var drawing = visual.RenderOpen())
        {
            drawing.DrawRectangle((Brush)element.FindResource("AppBackgroundBrush"), null, area);
            var source = new VisualBrush(element) { Viewbox = area, ViewboxUnits = BrushMappingMode.Absolute,
                Stretch = Stretch.Fill };
            drawing.DrawRectangle(source, null, area);
        }
        var bitmap = new RenderTargetBitmap((int)Math.Ceiling(area.Width), (int)Math.Ceiling(area.Height),
            96, 96, PixelFormats.Pbgra32);
        bitmap.Render(visual);
        var png = new PngBitmapEncoder();
        png.Frames.Add(BitmapFrame.Create(bitmap));
        using var output = File.Create(System.IO.Path.Combine(directory, filename));
        png.Save(output);
    }
}
