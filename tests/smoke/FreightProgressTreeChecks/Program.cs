using System.IO;
using System.Diagnostics;
using System.Reflection;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class Program
{
    private static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    private static void Pump() =>
        Dispatcher.CurrentDispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);

    private static IEnumerable<FrameworkElement> Elements(DependencyObject root)
    {
        if (root is FrameworkElement element) yield return element;
        for (var i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++)
            foreach (var child in Elements(VisualTreeHelper.GetChild(root, i))) yield return child;
    }

    private static IEnumerable<ProgressTreeNode> Flatten(IEnumerable<ProgressTreeNode> nodes)
    {
        foreach (var node in nodes)
        {
            yield return node;
            foreach (var child in Flatten(node.Children)) yield return child;
        }
    }

    private static void CheckBrowsing(ProgressTreeView tree, IReadOnlyList<ProgressTreeNode> nodes, string active)
    {
        var branch = Elements(tree.Diagram).OfType<Button>().First(button => button.Tag is string);
        branch.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, branch));
        tree.SetNodes(nodes, active);
        Require(!tree.IsFollowing && tree.ResumeTrackingButton.IsVisible, "refresh took over a manually browsed tree");
        tree.ResumeTrackingButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent, tree.ResumeTrackingButton));
        Pump();
        Require(tree.IsFollowing && !tree.ResumeTrackingButton.IsVisible, "resume did not return to the current action");
    }

    private static Point CheckCupFraming(ProgressTreeView view, ProgressTreeSnapshot tree)
    {
        var timer = Stopwatch.StartNew();
        while (timer.ElapsedMilliseconds < 800) { Pump(); Thread.Sleep(16); }
        var diagram = view.Diagram;
        var target = "FreightProgressNode-" + tree.ActiveNodeId;
        var path = Elements(diagram).OfType<ContentControl>().Where(card =>
        {
            var id = AutomationProperties.GetAutomationId(card);
            return id.Length > 0 && (target == id || target.StartsWith(id + "/", StringComparison.Ordinal));
        }).ToList();
        Require(path.Count >= 3, "the station or operation is missing from the focused path");
        var breadcrumb = (string)view.PathCaption.ToolTip;
        var framing = Bounds(CheckFocused(view, tree.ActiveNodeId), diagram);
        var nextLabel = view.NextCaption.ToolTip as string;
        var candidates = Flatten(tree.Nodes).Where(node => node.Label == nextLabel &&
            node.State is "waiting" or "preview" or "starting").Select(node => FreightCard(view, node.Id))
            .OfType<ContentControl>().Select(card => Bounds(card, diagram));
        var next = candidates.OrderBy(bounds => Math.Abs(CenterX(bounds) - CenterX(framing))).FirstOrDefault();
        bool Fits(Rect span) => span.Width + 12 <= diagram.ViewportWidth && span.Height + 12 <= diagram.ViewportHeight;
        if (next.Width > 0 && Fits(Rect.Union(framing, next))) framing.Union(next);
        foreach (var card in path.OrderByDescending(c => AutomationProperties.GetAutomationId(c).Length))
        {
            var caption = AutomationProperties.GetName(card).Split('，')[0];
            Require(breadcrumb.Contains(caption, StringComparison.Ordinal), "lost ancestor in current path: " + caption);
            var span = Rect.Union(framing, Bounds(card, diagram));
            if (!Fits(span)) continue;
            RequireInViewport(card, diagram);
            framing = span;
        }
        return new Point(diagram.HorizontalOffset, diagram.VerticalOffset);
    }

    private static void Replay(string file, bool fail, string? screenshots)
    {
        var session = new DesktopSession(Directory.GetCurrentDirectory(), Dispatcher.CurrentDispatcher);
        var errors = new List<string>();
        session.ErrorReported += (source, error) => errors.Add(source + " " + error.Message);
        var model = new RunStatusModel(session, new WorkflowView(session), new ToolsView(session));
        var page = new RuntimeStatusView(model, session);
        var window = new Window { Content = page, Width = 1100, Height = 740, Left = -20000, Top = -20000,
            WindowStyle = WindowStyle.None, ShowInTaskbar = false, ShowActivated = false };
        window.Show();
        Pump();
        var publish = typeof(DesktopSession).GetMethod("Publish", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var view = (ProgressTreeView)page.FreightHost.Content;
        string? drinkId = null, failedId = null;
        var cups = new List<int>();
        Point? firstCupPose = null;
        bool recruited = false, settled = false, driving = false, consumedWater = false, marketSeen = false;
        try
        {
            foreach (var line in File.ReadLines(file))
            {
                var packet = JsonNode.Parse(line)!.AsObject();
                publish.Invoke(session, [packet]);
                Pump();
                if (model.Current.Freight is not { } freight || !page.FreightHost.IsVisible) continue;
                var snapshot = freight.TreeSnapshot(model.Current.State);
                var nodes = Flatten(snapshot.Nodes).ToDictionary(node => node.Id, StringComparer.Ordinal);
                var target = nodes.GetValueOrDefault(snapshot.ActiveNodeId);
                if (target != null)
                {
                    var cardId = "FreightProgressNode-" + target.Id;
                    Require(Elements(view.Diagram).Any(e => AutomationProperties.GetAutomationId(e) == cardId),
                        $"active node outside the expanded path: {target.Id}");
                }

                if (failedId != null)
                    Require(target?.Id == failedId && target.State == "failed", "a later wrapper displaced the actual failure");
                if (packet["event"]?.ToString() != "progress" || packet["data"]?["payload"] is not JsonObject payload) continue;
                var state = payload["state"]?.ToString();
                var data = payload["data"] as JsonObject;
                var operation = data?["operation"] as JsonObject;
                var opKey = operation?["key"]?.ToString();
                var opState = operation?["state"]?.ToString();
                switch (payload["stage"]?.ToString())
                {
                    case "task" when state == "started":
                        CheckPreparationPreview(snapshot);
                        break;
                    case "market" when state == "started":
                        if (!fail)
                        {
                            CheckMarketSequence(window, page, view, snapshot, screenshots);
                            CheckFreightSummaryLayout(window, view, snapshot);
                        }
                        marketSeen = true;
                        break;
                    case "market" when state == "completed":
                        Require(nodes["freight/preparation/market"].State == "completed" &&
                            nodes["freight/preparation/planning"].State == "waiting",
                            "a market receipt advanced the route planner");
                        break;
                    case "planning" when state == "started" && !freight.HasPlan:
                        Require(target?.Id == "freight/preparation/planning" && target.State == "running" &&
                            nodes["freight/preparation/market"].State == "completed",
                            "the initial planner did not take over after the market receipt");
                        break;
                    case "planning" when state == "completed" && freight.Cities.Count > 0:
                        Require(!nodes.ContainsKey("freight/route") && nodes.Keys.Any(id =>
                                id.StartsWith("freight/visit/", StringComparison.Ordinal)),
                            "received a route but kept the unknown-route placeholder");
                        break;
                    case "passenger_recruit" when state is "started" or "submitted":
                        var phase = nodes.Values.Single(n => n.Id.EndsWith("/passenger_recruit", StringComparison.Ordinal) &&
                            n.Children.Any(c => c.Id == n.Id + "/submit") && n.State == "running");
                        var receipt = nodes[phase.Id + "/receipt"].State;
                        var submission = nodes[phase.Id + "/submit"].State;
                        Require(receipt == "waiting" && submission == (state == "submitted" ? "completed" : "running"),
                            $"during {state}, flyer submission was {submission} and its debit receipt was {receipt}");
                        break;
                    case "passenger_recruit" when state == "completed":
                        var used = data?["recruitment"]?["flyers_used"]?.ToString();
                        Require(!string.IsNullOrEmpty(used) && nodes.Values.Any(n => n.State == "completed" &&
                            (n.Label + n.Detail).Contains(used)), "missing confirmed flyer usage");
                        recruited = true;
                        if (!fail)
                        {
                            CheckRecruitmentLayout(window, page, view, snapshot.ActiveNodeId);
                            Require(CheckLaneContext(view, snapshot) > 0,
                                "the long recruitment lane did not exercise the offscreen-station label");
                            if (screenshots != null)
                            {
                                SettleLayout(window);
                                SaveRegion(page.FreightHost, screenshots, "freight-recruitment.png", view);
                            }
                        }
                        CheckBrowsing(view, snapshot.Nodes, snapshot.ActiveNodeId);
                        break;
                    case "travel" when opKey == "travel.road_visible":
                        Require(freight.RuntimeSegment?.DepartureConfirmed == true, "an observed departure lost its segment");
                        driving = true;
                        break;
                    case "passenger_settlement" when state == "completed":
                        Require(recruited && driving && nodes.Values.Any(n => n.State == "completed" &&
                            (n.Label + n.Detail).Contains("结算")), "missing passenger settlement after departure");
                        settled = true;
                        break;
                    case "sparkling_water" when opKey == "sparkling_water.consume" && opState == "started":
                        var number = operation!["detail"]!["number"]!.GetValue<int>();
                        Require(settled && target?.State == "running" &&
                            (target.Label + target.Detail).Contains(number.ToString()), $"missing displayed cup {number}");
                        drinkId ??= target!.Id;
                        Require(drinkId == target!.Id, "each cup created a separate camera target");
                        if (!fail && number == 1) CheckWaterLayout(window, page, view, snapshot.ActiveNodeId);
                        var pose = CheckCupFraming(view, snapshot);
                        CheckLaneContext(view, snapshot);
                        firstCupPose ??= pose;
                        Require((pose - firstCupPose.Value).Length < 2, "the camera moved between cups at the same node");
                        cups.Add(number);
                        break;
                    case "sparkling_water" when state == "completed":
                        consumedWater = (data?["result"]?["completed_count"]?.GetValue<int>() ?? 0) > 0;
                        break;
                    case "sparkling_water" when state == "failed":
                        Require(target?.State == "failed" && target.Id == drinkId, "failure lost the current cup");
                        failedId = target!.Id;
                        break;
                }
            }
            Require(errors.Count == 0, string.Join(Environment.NewLine, errors));
            Require(marketSeen && settled && cups.Count > 0 && cups.SequenceEqual(Enumerable.Range(1, cups.Count)), "out-of-order action evidence");
            Require(fail ? failedId != null && !consumedWater : consumedWater && cups.Count == 3, "wrong water outcome");
            Require(model.Current.State == (fail ? "failed" : "completed"), "wrong terminal workflow state");
        }
        finally { window.Close(); }
    }

    [STAThread]
    private static void Main(string[] args)
    {
        bool record = args.Length == 3 && args[0] is "--record" or "--record-reveal";
        if (!record && args.Length != 2 && !(args.Length == 4 && args[2] == "--screenshots"))
            throw new ArgumentException("Expected success.jsonl failure.jsonl [--screenshots directory] or --record/--record-reveal success.jsonl directory");
        string? screenshots = args.Length == 4 ? Directory.CreateDirectory(args[3]).FullName : null;
#pragma warning disable WPF0001
        var app = new Application { ThemeMode = ThemeMode.Light, ShutdownMode = ShutdownMode.OnExplicitShutdown };
#pragma warning restore WPF0001
        app.Resources.MergedDictionaries.Add(new ResourceDictionary
            { Source = new Uri("/Aura.Wpf;component/Theme.xaml", UriKind.Relative) });
        AppearanceTypography.Apply(14);
        using var palette = new FluentPalette(app);
        if (record)
        {
            RecordFreight(args[1], Directory.CreateDirectory(args[2]), reveal: args[0] == "--record-reveal");
            return;
        }
        ProgressIntegrity.Check(args[0]);
        CheckFreightCamera();
        CheckFreightReveal();
        Replay(args[0], false, screenshots);
        Replay(args[1], true, null);
        CheckNestedSequence(screenshots);
        Console.WriteLine("Both desktop freight tree replays passed.");
    }
}
