using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using Aura.Wpf;

internal static partial class Program
{
    private static void CheckFreightCamera()
    {
        var tree = new ProgressTreeView("Freight", "货运任务进度", keepAncestorsVisible: true);
        var window = new Window { Content = tree, Width = 920, Height = 500, Left = -20000, Top = -20000,
            WindowStyle = WindowStyle.None, ShowInTaskbar = false, ShowActivated = false };
        var diagram = tree.Diagram;
        Point Pose() => new(diagram.HorizontalOffset, diagram.VerticalOffset);
        const string station = "freight/visit/0/始发站";
        string Step(int index) => station + "/action/" + index;
        void ShowActions(int current, int cup = 1, int skip = 0)
        {
            var actions = Enumerable.Range(0, 16).Select(i => new ProgressTreeNode(Step(i), $"站内行动 {i + 1}",
                i < current ? "completed" : i == current ? "running" : i <= current + skip ? "skipped" : "waiting",
                i == current ? $"已确认 {cup} / 3 杯" : "", [])).ToArray();
            tree.SetNodes([new(station, "始发站", "running", "", actions)], Step(current));
        }
        void VisiblePair(int current, int next)
        {
            CheckFocused(tree, Step(current));
            RequireInViewport(RequiredCard(tree, Step(next)), diagram);
        }

        try
        {
            window.Show();
            ShowActions(6);
            SettleLayout(window);
            VisiblePair(6, 7);
            RequireInViewport(RequiredCard(tree, Step(8)), diagram);
            var before = Pose();
            double drift = 0;
            void TrackDrift(object sender, ScrollChangedEventArgs args) => drift = Math.Max(drift, (Pose() - before).Length);
            diagram.ScrollChanged += TrackDrift;

            ShowActions(7);
            SettleLayout(window);
            VisiblePair(7, 8);
            Require(AutomationProperties.GetItemStatus(RequiredCard(tree, Step(7))) == "进行中" &&
                    AutomationProperties.GetItemStatus(RequiredCard(tree, Step(6))) == "已完成",
                "station sequence failed to advance its highlight");
            Require(drift < 1.5, "two visible actions unnecessarily moved the camera");

            ShowActions(7, cup: 2);
            ShowActions(7, cup: 3);
            SettleLayout(window);
            diagram.ScrollChanged -= TrackDrift;
            Require(drift < 1.5, "repeated counts at one station caused camera drift");

            var later = Bounds(RequiredCard(tree, Step(10)), diagram);
            Require(later.Right > diagram.ViewportWidth, "the lookahead fixture needs a step beyond the viewport");
            ShowActions(7, cup: 3, skip: 2);
            SettleLayout(window);
            VisiblePair(7, 10);
            Require((Pose() - before).Length > 15, "an offscreen next step was ignored when the active ID stayed the same");

            diagram.RaiseEvent(new ScrollEventArgs(ScrollEventType.ThumbTrack, 0) { RoutedEvent = ScrollBar.ScrollEvent });
            diagram.ScrollToHorizontalOffset(0);
            SettleLayout(window);
            var browsing = Pose();
            ShowActions(12);
            SettleLayout(window);
            Require(!tree.IsFollowing && (Pose() - browsing).Length < 1.5, "new freight evidence stole manual browsing");
            tree.ResumeFollow();
            SettleLayout(window);
            VisiblePair(12, 13);
            Resize(window, 540, 340);
            VisiblePair(12, 13);

            // Neighboring stops may both be on screen before the train moves to the next stop.
            // The new visit still gets its own frame, even when one stop has the same display name.
            Resize(window, 920, 500);
            tree.SetNodes([]);
            string Stop(int n) => $"freight/visit/{n}/停靠站";
            void ShowStops(int current)
            {
                tree.SetNodes(Enumerable.Range(0, 15).Select(i =>
                    new ProgressTreeNode(Stop(i), "停靠站", i == current ? "running" : i < current ? "completed" : "waiting",
                        "", [new(Stop(i) + "/arrival", "到站", "completed", "", []),
                             new(Stop(i) + "/buy", "买货", i == current ? "running" : "waiting", "", [])])).ToArray(),
                    Stop(current) + "/buy");
            }
            ShowStops(6);
            SettleLayout(window);
            RequireInViewport(RequiredCard(tree, Stop(7)), diagram);
            var oldStation = Pose();
            ShowStops(7);
            SettleLayout(window);
            CheckFocused(tree, Stop(7) + "/buy");
            RequireInViewport(RequiredCard(tree, Stop(8)), diagram);
            Require((Pose() - oldStation).Length > 15, "a new station reused the previous station's camera frame");

            // The battle view shares the camera control and continues centering each new target.
            var battle = new ProgressTreeView("Battle", "战斗进度");
            window.Content = battle;
            void BattleStep(int current) => battle.SetNodes(Enumerable.Range(0, 14)
                .Select(i => new ProgressTreeNode($"battle/{i}", $"挑战 {i + 1}", i == current ? "running" : "waiting", "", []))
                .ToArray(), $"battle/{current}");
            BattleStep(6);
            SettleLayout(window);
            var battleNext = Elements(battle.Diagram).OfType<ContentControl>()
                .Single(c => AutomationProperties.GetAutomationId(c) == "BattleProgressNode-battle/7");
            RequireInViewport(battleNext, battle.Diagram);
            var battleOffset = battle.Diagram.HorizontalOffset;
            BattleStep(7);
            SettleLayout(window);
            var centered = Bounds(battleNext, battle.Diagram);
            Require(battle.Diagram.HorizontalOffset - battleOffset > 15 &&
                Math.Abs(centered.Left + centered.Width / 2 - battle.Diagram.ViewportWidth / 2) < 2,
                "freight tracking changed the battle camera's centered framing");
        }
        finally { window.Close(); }
    }
}
