using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using Aura.Wpf;

internal static partial class Program
{
    private sealed record RevealFrame(Point Scroll, double[] Cards, double[] Edges, Matrix[] EdgeTransforms,
        Point[] EdgeOrigins, Point[] Centers, Rect[] Layout);

    private static void CheckFreightReveal()
    {
        var animated = CheckFreightReveal(true);
        var reduced = CheckFreightReveal(false);
        Require((animated - reduced).Length < 1.5, "visual entrance shifted the camera destination on a new station");
    }

    private static Point CheckFreightReveal(bool animate)
    {
        const string station = "freight/visit/6/收货站";
        string Child(int index) => station + "/step/" + index;
        bool motionEnabled = animate;
        var tree = new ProgressTreeView("Freight", "货运节点展开", keepAncestorsVisible: true, revealEnabled: () => motionEnabled);
        var diagram = tree.Diagram;
        var window = new Window { Content = tree, Width = 1030, Height = 560, Left = -20000, Top = -20000,
            WindowStyle = WindowStyle.None, ShowActivated = false, ShowInTaskbar = false };
        void Update(int count, int current, string detail = "", bool onlyStation = false)
        {
            var steps = Enumerable.Range(0, count).Select(i => new ProgressTreeNode(Child(i), $"步骤 {i + 1}",
                i < current ? "completed" : i == current ? "running" : "waiting", i == current ? detail : "", [])).ToArray();
            var roots = Enumerable.Range(0, 12).Select(i => i == 6
                ? new ProgressTreeNode(station, "收货站", "running", "", steps)
                : new ProgressTreeNode("freight/visit/" + i, $"车站 {i}", i < 6 ? "completed" : "waiting", "", [])).ToArray();
            tree.SetNodes(onlyStation ? [roots[6]] : roots, count == 0 ? station : Child(current));
        }
        Point Scroll() => new(diagram.HorizontalOffset, diagram.VerticalOffset);
        FrameworkElement Scene() => (FrameworkElement)((Border)diagram.Content).Child;
        Grid Link(int i)
        {
            var from = i == 0 ? station : Child(i - 1);
            var id = $"FreightProgressEdge-{from}->{Child(i)}";
            return Elements(diagram).OfType<Grid>().Single(edge => AutomationProperties.GetAutomationId(edge) == id);
        }

        // Use the rendered template surface for motion and the outer card for its layout/camera target.
        // Sample the live visuals as the dispatcher paints each stage of the entrance.
        List<RevealFrame> Capture(Action change, int count, int milliseconds)
        {
            change();
            window.UpdateLayout();
            var cards = Enumerable.Range(0, count).Select(i => RequiredCard(tree, Child(i))).ToArray();
            var surfaces = cards.Select(card => card.Template.FindName("FreightRevealSurface", card) as FrameworkElement
                ?? throw new InvalidOperationException("freight reveal surface missing from card template")).ToArray();
            var edges = Enumerable.Range(0, count).Select(Link).ToArray();
            var scene = Scene();
            var frames = new List<RevealFrame>();
            var timer = Stopwatch.StartNew();
            do
            {
                var layout = cards.Select(card => Bounds(card, scene)).ToArray();
                var centers = surfaces.Select(surface => surface.TranslatePoint(
                    new Point(surface.ActualWidth / 2, surface.ActualHeight / 2), scene)).ToArray();
                frames.Add(new(Scroll(), surfaces.Select(s => s.Opacity).ToArray(), edges.Select(e => e.Opacity).ToArray(),
                    edges.Select(e => e.RenderTransform.Value).ToArray(), edges.Select(e => e.RenderTransformOrigin).ToArray(),
                    centers, layout));
                Pump();
                Thread.Sleep(6);
            } while (timer.ElapsedMilliseconds < milliseconds);
            return frames;
        }

        void ClickStation()
        {
            var button = (Button)RequiredCard(tree, station);
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, button));
        }

        void CheckFrames(List<RevealFrame> frames, Point initialScroll, bool expectEntrance)
        {
            var end = frames[^1];
            Require(end.Cards.Concat(end.Edges).All(x => x >= .995) && end.EdgeTransforms.All(m => m.IsIdentity),
                "a freight card or connector never finished appearing");
            Require(frames.All(frame => (frame.Scroll - initialScroll).Length < 1.5),
                "the camera followed a visual entrance transform inside a stationary viewport");
            for (var i = 0; i < end.Layout.Length; i++)
            {
                var bounds = end.Layout[i];
                var center = new Point(bounds.Left + bounds.Width / 2, bounds.Top + bounds.Height / 2);
                Require((end.Centers[i] - center).Length < 2, $"card {i} did not return to its measured slot");
                Require(frames.All(f => (f.Layout[i].TopLeft - bounds.TopLeft).Length < 1.5 &&
                    (f.Layout[i].BottomRight - bounds.BottomRight).Length < 1.5),
                    $"card {i} moved its measured layout during entrance");
            }
            if (!expectEntrance)
            {
                Require(frames.All(f => f.Cards.Concat(f.Edges).All(x => x >= .995) &&
                    f.EdgeTransforms.All(m => m.IsIdentity) &&
                    f.Centers.Zip(end.Centers).All(pair => (pair.First - pair.Second).Length < 1.5)),
                    "existing or reduced-motion cards replayed an entrance");
                return;
            }

            var stem = Bounds(Link(0), Scene());
            Require(frames.Any(f => f.Cards[0] < .85 && Math.Abs(f.Centers[0].X - stem.Left - stem.Width / 2) < 3 &&
                f.Centers[0].Y >= stem.Top - 3 && f.Centers[0].Y <= stem.Bottom + 3),
                "first child did not enter from the vertical parent connection");
            Require(frames.Any(f => f.EdgeTransforms[0].M22 is > .02 and < .98 &&
                f.EdgeTransforms[0].M11 == 1 && f.EdgeOrigins[0].Y == 0), "parent connector did not grow downward");
            for (int i = 1; i < end.Cards.Length; i++)
            {
                var gap = Bounds(Link(i), Scene());
                Require(frames.Any(f => f.Cards[i - 1] > f.Cards[i] + .12 &&
                    f.Centers[i].X >= gap.Left - 3 && f.Centers[i].X <= gap.Right + 3 &&
                    Math.Abs(f.Centers[i].Y - end.Centers[i].Y) < 3),
                    $"sibling {i} did not follow the preceding card from the left");
                Require(frames.Any(f => f.Edges[i - 1] > f.Edges[i] + .10),
                    $"connector {i} did not follow the preceding connector");
                Require(frames.Any(f => f.EdgeTransforms[i].M11 is > .02 and < .98 &&
                    f.EdgeTransforms[i].M22 == 1 && f.EdgeOrigins[i].X == 0), $"connector {i} did not grow from its left edge");
            }
        }

        try
        {
            // The status page can build a complete snapshot before its tab is first displayed.
            Update(3, 0, onlyStation: true);
            var firstDisplay = Capture(window.Show, 3, 1200);
            CheckFrames(firstDisplay, new Point(), animate);
            window.Content = null;
            window.Hide();
            Pump();
            Require(!tree.IsLoaded, "hidden status page never unloaded");
            var returned = Capture(() => { window.Content = tree; window.Show(); }, 3, 420);
            CheckFrames(returned, new Point(), false);

            Update(0, 0);
            SettleLayout(window);
            var initial = Scroll();
            Require(initial.X > 50, "entrance camera fixture did not start on a scrolled station");
            var entered = Capture(() => Update(3, 0), 3, 1200);
            CheckFrames(entered, initial, animate);
            var updated = Capture(() => Update(3, 1, "核实货物"), 3, 430);
            CheckFrames(updated, initial, false);
            Require(AutomationProperties.GetItemStatus(RequiredCard(tree, Child(1))) == "进行中",
                "changing the active step failed to update the visible status");

            ClickStation();
            Pump();
            Require(!tree.IsFollowing && FreightCard(tree, Child(0)) == null, "manually folded cards stayed visible");
            var manualScroll = Scroll();
            var reopened = Capture(ClickStation, 3, 1200);
            CheckFrames(reopened, manualScroll, animate);
            Require(!tree.IsFollowing, "manual reveal changed the tracking mode");

            // Adding a sibling rebuilds the lane. Existing steps must survive that rebuild
            // without blinking while the new step is entering and more receipts arrive.
            var growing = Capture(() => Update(4, 2, "正在核实"), 4, 100);
            Require(growing.All(f => f.Cards.Take(3).Concat(f.Edges.Take(3)).All(x => x >= .995)),
                "adding a sibling replayed existing cards or connectors");
            if (animate)
                Require(growing.Any(f => f.Cards[3] < .95), "the newly inserted sibling did not enter");
            Update(4, 3, "回执已到");
            var continued = Capture(() => Update(5, 3, "已复核"), 5, 55);
            Require(continued.All(f => f.Cards[3] + .03 >= growing[^1].Cards[3]),
                "a structural receipt rewound a surviving sibling's entrance");
            motionEnabled = false;
            var stopped = Capture(() => { }, 5, 110)[^1];
            Require(stopped.Cards.Concat(stopped.Edges).All(x => x >= .995) && stopped.EdgeTransforms.All(m => m.IsIdentity) &&
                Enumerable.Range(0, 5).All(i => RequiredCard(tree, Child(i)).IsHitTestVisible),
                "turning off motion left an invisible or unclickable freight step");
            Update(2, 1, "最终状态");
            SettleLayout(window);
            Require(FreightCard(tree, Child(2)) == null && FreightCard(tree, Child(3)) == null,
                "rapid updates left removed cards in the tree");
            var final = Capture(() => Update(2, 1, "最终回执"), 2, 100);
            CheckFrames(final, Scroll(), false);
            Require(AutomationProperties.GetItemStatus(RequiredCard(tree, Child(1))) == "进行中" &&
                AutomationProperties.GetHelpText(RequiredCard(tree, Child(1))).Contains("最终回执", StringComparison.Ordinal),
                "a stale animation overwrote the latest receipt");

            motionEnabled = animate;
            tree.ResumeFollow();
            SettleLayout(window);
            var oldStation = Scroll();
            const string next = "freight/visit/10";
            var destination = new ProgressTreeNode(next, "下一站", "running", "",
                [new(next + "/arrival", "到站", "completed", "", []), new(next + "/load", "装货", "running", "", [])]);
            tree.SetNodes(Enumerable.Range(0, 14).Select(i => i == 10 ? destination :
                new ProgressTreeNode("freight/visit/" + i, $"车站 {i}", i < 10 ? "completed" : "waiting", "", [])).ToArray(),
                next + "/load");
            SettleLayout(window);
            CheckFocused(tree, next + "/load");
            Require((Scroll() - oldStation).Length > 100, "fixture did not move the camera while revealing a new station");
            return Scroll();
        }
        finally { window.Close(); }
    }
}
