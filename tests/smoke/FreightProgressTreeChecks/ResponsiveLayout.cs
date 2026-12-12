using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Aura.Wpf;

internal static partial class Program
{
    // No session messages are published while these checks resize the existing replay window.
    private static void Resize(Window window, double width, double height)
    {
        window.Width = width;
        window.Height = height;
        SettleLayout(window);
    }

    private static void SettleLayout(Window window)
    {
        window.UpdateLayout();
        var timer = Stopwatch.StartNew();
        while (timer.ElapsedMilliseconds < 850) { Pump(); Thread.Sleep(16); }
        window.UpdateLayout();
    }

    private static ContentControl? FreightCard(ProgressTreeView tree, string id) =>
        Elements(tree.Diagram).OfType<ContentControl>()
            .SingleOrDefault(e => AutomationProperties.GetAutomationId(e) == "FreightProgressNode-" + id);

    private static Rect Bounds(FrameworkElement item, FrameworkElement ancestor) =>
        item.TransformToAncestor(ancestor).TransformBounds(new Rect(item.RenderSize));

    private static void RequireInViewport(FrameworkElement element, ScrollViewer scroll)
    {
        var rectangle = Bounds(element, scroll);
        Require(element.IsVisible && rectangle.Width > 0 && rectangle.Height > 0 &&
            rectangle.Left >= -2 && rectangle.Right <= scroll.ViewportWidth + 2 &&
            rectangle.Top >= -2 && rectangle.Bottom <= scroll.ViewportHeight + 2,
            $"{AutomationProperties.GetAutomationId(element)} at {rectangle} escaped viewport {scroll.ViewportWidth:F1} × {scroll.ViewportHeight:F1}");
    }

    private static ContentControl CheckFocused(ProgressTreeView tree, string active)
    {
        var leaf = FreightCard(tree, active) ?? throw new InvalidOperationException("missing active card " + active);
        Require(tree.IsFollowing, "resizing paused automatic tracking");
        RequireInViewport(leaf, tree.Diagram);
        // The camera follows the card's final slot, but the title is drawn on
        // the moving entrance surface. Wait for that specific surface to settle.
        var transform = ProgressTreeView.GetEntryTransform(leaf).Value;
        if (!transform.IsIdentity)
        {
            var timer = Stopwatch.StartNew();
            while (!ProgressTreeView.GetEntryTransform(leaf).Value.IsIdentity && timer.ElapsedMilliseconds < 2000)
            {
                Pump();
                Thread.Sleep(12);
            }
            Require(ProgressTreeView.GetEntryTransform(leaf).Value.IsIdentity &&
                ProgressTreeView.GetEntryOpacity(leaf) >= .995, "active freight card never finished appearing: " + active);
            Console.WriteLine($"Active card entrance settled after {timer.ElapsedMilliseconds} ms, initial transform {transform}.");
        }
        var title = Elements(leaf).OfType<TextBlock>().First(text => text.IsVisible && text.Text.Length > 0);
        var line = Bounds(title, leaf);
        Require(new Rect(leaf.RenderSize).Contains(line) && line.Height >= title.FontSize,
            $"active title '{title.Text}' at {line} was clipped inside its {leaf.RenderSize} card");
        return leaf;
    }

    private static void CheckRecruitmentLayout(Window window, RuntimeStatusView page, ProgressTreeView tree, string active)
    {
        var original = window.RenderSize;
        Resize(window, 1480, original.Height);
        var baseline = tree.Diagram.ViewportWidth;
        var baselineWidth = window.ActualWidth;
        CheckFocused(tree, active);
        Resize(window, 1840, original.Height);
        var growth = window.ActualWidth - baselineWidth;
        Require(growth > 0 && page.RuntimeLayout.ActualWidth > 1320 && tree.Diagram.ViewportWidth - baseline > growth * .6,
            $"wider window did not widen the graph: viewport {baseline:F1} → {tree.Diagram.ViewportWidth:F1}, window gained {growth:F1}");
        var card = CheckFocused(tree, active);
        // The established node design is 174 DIP. Measure its displayed width so either a
        // diagram transform or scaled node metrics are covered, independently of monitor DPI.
        var scale = Bounds(card, tree.Diagram).Width / 174;
        Require(scale is >= .86 and <= .94, $"displayed node width gives scale {scale:F3}, expected about 90%");
        Console.WriteLine($"Freight viewport width {baseline:F0} → {tree.Diagram.ViewportWidth:F0} DIP; node scale {scale:P0}.");
        var heading = page.CurrentTitle;
        var headingScale = Bounds(heading, page).Width / heading.ActualWidth;
        Require(Math.Abs(headingScale - 1) < .02 &&
            Math.Abs(heading.FontSize - (double)heading.FindResource("Aura.FontSize.20")) < .1,
            "graph scaling affected the page heading");

        var commands = new[] { page.StopButton, page.DetailsButton, page.HistoryButton }.Where(button => button.IsVisible).ToArray();
        Require(commands.Contains(page.HistoryButton), "runtime history unavailable before resizing");
        Resize(window, 750, original.Height);
        CheckFocused(tree, active);
        Require(Grid.GetRow(page.CurrentCard) != Grid.GetRow(page.WorkflowCard), "workflow and current task did not stack at narrow width");
        var outer = Elements(page).OfType<ScrollViewer>()
            .Single(e => AutomationProperties.GetAutomationId(e) == "RuntimeStatusScroll");
        foreach (var entry in new FrameworkElement[] { page.CurrentTitle, page.StepCount }.Concat(commands))
        {
            entry.BringIntoView();
            Pump();
            RequireInViewport(entry, outer);
            Require(entry.IsEnabled, "unavailable parent command or workflow counter: " + entry.Name);
        }
        outer.ScrollToTop();
        Resize(window, original.Width, original.Height);
    }

    private static void CheckWaterLayout(Window window, RuntimeStatusView page, ProgressTreeView tree, string active)
    {
        var original = window.RenderSize;
        Resize(window, original.Width, 640);
        var shortHeight = tree.Diagram.ViewportHeight;
        var shortWindow = window.ActualHeight;
        CheckFocused(tree, active);
        Resize(window, original.Width, 990);
        var tallHeight = tree.Diagram.ViewportHeight;
        var growth = window.ActualHeight - shortWindow;
        Require(tallHeight > 430 && tallHeight - shortHeight > growth * .85,
            $"taller window did not increase diagram height: {shortHeight:F1} → {tallHeight:F1}, window gained {growth:F1}");
        Console.WriteLine($"Freight viewport height {shortHeight:F0} → {tallHeight:F0} DIP.");
        CheckFocused(tree, active);
        CheckSharedHeight(window, page, tree, tallHeight);

        var group = active[..active.LastIndexOf('/')];
        var collapse = FreightCard(tree, group) as Button ?? throw new InvalidOperationException("current operation is not expandable");
        collapse.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, collapse));
        Pump();
        Require(!tree.IsFollowing && FreightCard(tree, active) == null, "manual folding of the current action failed");
        Resize(window, original.Width, 570);
        Resize(window, 770, 570);
        Require(!tree.IsFollowing && tree.ResumeTrackingButton.IsVisible && tree.ResumeTrackingButton.IsEnabled &&
            FreightCard(tree, active) == null, "a resize overrode manual browsing");
        tree.ResumeTrackingButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, tree.ResumeTrackingButton));
        SettleLayout(window);
        CheckFocused(tree, active);
        Require(!tree.ResumeTrackingButton.IsVisible, "resume button remained after returning to the current action");
        Resize(window, original.Width, original.Height);
    }

    private static void CheckSharedHeight(Window window, RuntimeStatusView page, ProgressTreeView freight, double singleHeight)
    {
        var section = page.BattleSection;
        var battle = (ProgressTreeView)section.Content;
        var previousVisibility = section.Visibility;
        var wasExpanded = section.IsExpanded;
        try
        {
            // Supply a retained battle from an earlier workflow step alongside the live freight
            // replay. The page's two actual expanders, their layout and their scrollbars are used.
            var child = new ProgressTreeNode("battle/run/settle", "结算", "completed", "", []);
            battle.SetNodes([new("battle/run", "挑战", "completed", "", [child])], child.Id);
            section.Visibility = Visibility.Visible;
            section.IsExpanded = true;
            SettleLayout(window);
            var first = freight.Diagram.ViewportHeight;
            var second = battle.Diagram.ViewportHeight;
            Require(first > 0 && second > 0 && first < singleHeight - Math.Min(second * .4, singleHeight * .18) &&
                first + second <= singleHeight * 1.10,
                $"two expanded diagrams did not share their height: {first:F1} + {second:F1}, single {singleHeight:F1}");
            Console.WriteLine($"Shared viewports: freight {first:F0}, battle {second:F0} DIP.");
            var battleCard = Elements(battle.Diagram).OfType<ContentControl>()
                .Single(e => AutomationProperties.GetAutomationId(e) == "BattleProgressNode-" + child.Id);
            RequireInViewport(battleCard, battle.Diagram);
            section.IsExpanded = false;
            SettleLayout(window);
            Require(Math.Abs(freight.Diagram.ViewportHeight - singleHeight) < singleHeight * .12,
                "closing the retained tree did not return space to the active tree");
        }
        finally
        {
            section.IsExpanded = wasExpanded;
            section.Visibility = previousVisibility;
            battle.SetNodes([]);
            SettleLayout(window);
        }
    }
}
