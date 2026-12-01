using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using static Aura.Wpf.FreightProgress;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

internal partial class RuntimeFreightView : UserControl
{
    private const double RouteStationSize = 24;
    private const double RailRowPadding = 8;

    private sealed record TrackItem(string Key, string Label, string Caption, string State, bool Current, string OutgoingBrush);
    private readonly record struct RouteEdge(long Revision, bool Reposition, int Leg, int FromVisit, int ToVisit);

    private readonly Track route;
    private readonly Track phases;
    private FreightProgress? progress;
    private string outerState = "idle";
    private (long Revision, int? Visit, int? RepositionVisit, int? Leg, bool Reposition)? scene;
    private RouteEdge? vehicleEdge;
    private bool vehicleNeedsBaseline = true;
    private (int? Visit, string Phase, string Operation)? operation;
    private string? activePhase;
    private string? operationColor;

    internal RuntimeFreightView()
    {
        InitializeComponent();
        RouteVehicleAnchor.Height = RouteStationSize + RailRowPadding;
        RouteVehicleFit.Margin = new Thickness(RouteStationSize / 2 + 1, 0, RouteStationSize / 2 + 1, 0);
        route = new Track(RouteTrack);
        phases = new Track(PhaseTrack);
        IsVisibleChanged += (_, change) =>
        {
            if (change.NewValue is false) vehicleNeedsBaseline = true;
        };
        Unloaded += (_, _) => vehicleNeedsBaseline = true;
        SizeChanged += (_, change) =>
        {
            if (change.WidthChanged) Render(animate: false);
        };
    }

    internal void Update(FreightProgress? freight, string runtimeState)
    {
        var sameRun = ReferenceEquals(progress, freight);
        progress = freight;
        outerState = runtimeState;
        if (!sameRun)
        {
            StopMotion();
            scene = null;
            operation = null;
            activePhase = null;
        }
        Render(animate: sameRun);
        // The status page supplies its current snapshot as it reopens, before child visibility can propagate.
        vehicleNeedsBaseline = false;
    }

    private void Render(bool animate)
    {
        Show(FreightSurface, progress != null);
        if (progress is not { } freight)
        {
            RenderRouteVehicle(null, -1, animate: false);
            return;
        }
        var segment = freight.RuntimeSegment;
        var city = segment == null ? freight.Cities.Find(c => c.Index == freight.RuntimeVisit) : null;
        var state = DisplayState(freight);
        var frozen = state is "stopping" or "stopped" or "failed" or "waiting_confirmation" or "disconnected";
        var nextScene = (freight.RuntimePlanRevision, freight.RuntimeVisit, freight.RuntimeRepositionVisit,
            segment?.Index, segment?.Reposition == true);
        var width = ActualWidth > 0 ? ActualWidth : 620;
        if (frozen || state == "completed") StopMotion();
        var canAnimate = animate && !frozen && state == "running" && SurfaceMotion.Enabled && IsVisible && scene != null;

        var animateVehicle = canAnimate && !vehicleNeedsBaseline && scene?.Revision == freight.RuntimePlanRevision;
        RenderRoute(freight, segment, city, state, width, animateVehicle);
        Show(CityBlock, city != null);
        if (city != null)
        {
            var position = freight.Cities.IndexOf(city) + 1;
            var role = city.Role switch { "initial" => "起点", "terminal" => "终点", _ => "中途站" };
            SetText(CityCaption, $"{role} · 第 {position} / {freight.Cities.Count} 站");
            SetText(CityName, city.Name);
            var activity = freight.RuntimeActivity;
            var current = activity?.Visit == city.Index ? activity?.Phase : null;
            var items = city.Phases.Where(ShowPhase).Select(p => PhaseItem(p, current, frozen ? state : null)).ToArray();
            Show(CitySubhead, items.Length > 0);
            Show(PhaseTrack, items.Length > 0);
            phases.Update(items, vertical: items.Length * 108 > width, compact: false);
            var nextActive = items.FirstOrDefault(item => item.Current)?.Key;
            if (canAnimate && scene == nextScene && activePhase != nextActive && nextActive != null)
                phases.Reveal(nextActive);
            activePhase = nextActive;
        }
        else activePhase = null;

        RenderOperation(freight.RuntimeActivity, state, canAnimate && scene == nextScene, narrow: width < 300);
        if (canAnimate && scene != nextScene)
        {
            if (vehicleEdge == null) SurfaceMotion.Reveal(RouteCard, backwards: city != null);
            if (city != null) SurfaceMotion.Reveal(CityBlock);
        }
        scene = nextScene;
    }

    private void RenderRoute(FreightProgress freight, Segment? segment, City? city, string state, double width,
        bool animateVehicle)
    {
        var compact = city != null;
        var positioning = city == null && (segment?.Reposition == true || freight.RuntimeRepositionVisit != null ||
            freight.RuntimeVisit == null && Objects(freight.Reposition["route"]).Any());
        SetText(RouteHeading, positioning ? "前往线路起点" : "路线");
        var routeState = state is "running" or "starting" ? (compact, segment) switch
        {
            (true, _) => "站内", (_, { DepartureConfirmed: true }) => "区间运行", (_, not null) => "等待到站", _ => ""
        } : StatusText(state);
        Put(RouteState, routeState, state is "running" or "starting" ? "ShellCueBrush" : StateBrush(state));
        Show(RouteLeadBlock, !compact);
        if (!compact)
        {
            var planningStatus = Text(freight.Summary["planning_status"] ?? freight.Summary["status"]);
            var noRoute = freight.HasPlan && !freight.PlanAdopted;
            var lead = segment != null ? $"{segment.From} → {segment.To}" : noRoute ? "本次没有可执行路线" :
                First(freight.RuntimeCityName, freight.PlanAdopted ? "当前位置尚待确认" :
                    state is "starting" or "running" ? "正在准备货运路线" : "路线尚未确定");
            var note = segment switch
            {
                { DepartureConfirmed: true } => "出发已确认，尚未收到到站确认。",
                not null => "已进入到站等待，出发尚未单独核实。",
                _ when noRoute => First(RuntimeText(Text(freight.Summary["reason"])), RuntimeText(planningStatus)),
                _ when positioning => "完成接驳后进入货运路线。",
                _ when freight.PlanAdopted && state is ("running" or "starting") => "等待确认本次到访城市。",
                _ => ""
            };
            SetText(RouteLead, lead);
            Put(RouteNote, note);
        }

        var pendingState = state is "running" or "starting" ? "running" : state == "completed" ? "waiting" : state;
        var entries = positioning ? RepositionItems(freight, segment, pendingState) : freight.Cities.Select((visit, i) =>
        {
            var confirmed = freight.ConfirmedVisits.Contains(visit.Index);
            var current = city?.Index == visit.Index || segment?.ToVisit == visit.Index;
            var link = segment?.FromVisit == visit.Index || confirmed && i + 1 < freight.Cities.Count &&
                freight.ConfirmedVisits.Contains(freight.Cities[i + 1].Index);
            var caption = i == 0 ? "起点" : i == freight.Cities.Count - 1 ? "终点" : $"第 {i + 1} 站";
            var scope = i > 0 ? LegScope(freight.Summary, i - 1) : "";
            return new TrackItem(visit.Index.ToString(), visit.Name, scope == "后续预览" ? scope : compact ? "" : caption,
                confirmed ? "completed" : current ? pendingState : "waiting", current, link ? "ShellCueBrush" : "ShellDividerBrush");
        }).ToArray();
        RouteEdge? edge = segment switch
        {
            { DepartureConfirmed: true, Reposition: true } =>
                new RouteEdge(freight.RuntimePlanRevision, true, segment.Index, segment.Index, segment.Index + 1),
            { DepartureConfirmed: true, FromVisit: int from, ToVisit: int to } =>
                new RouteEdge(freight.RuntimePlanRevision, false, segment.Index, from, to),
            _ => null
        };
        var edgeStart = -1;
        if (edge is { } active)
        {
            // A reposition snapshot may contain only the two endpoints of its current leg.
            var source = active.Reposition && entries.Length == 2 ? 0 : active.Leg;
            if (source >= 0 && source < entries.Length - 1 && entries[source].Key == active.FromVisit.ToString() &&
                entries[source + 1].Key == active.ToVisit.ToString()) edgeStart = source;
        }
        var count = Math.Clamp((int)((width - 30) / (compact ? 95 : 108)), 2, 7);
        var focus = System.Array.FindIndex(entries, item => item.Current);
        var start = Math.Clamp(focus >= 0 ? focus - count / 2 : 0, 0, Math.Max(0, entries.Length - count));
        if (edgeStart >= 0)
            start = Math.Clamp(start, Math.Max(0, edgeStart + 2 - count), edgeStart);
        var shown = entries.Skip(start).Take(count).ToArray();
        Show(RouteTrack, shown.Length > 0);
        route.Update(shown, vertical: false, compact);
        RenderRouteVehicle(edgeStart >= 0 ? edge : null, edgeStart - start, animateVehicle);
        Put(RouteRange, shown.Length < entries.Length ? $"显示第 {start + 1}–{start + shown.Length} 站，共 {entries.Length} 站" : "");
    }

    private void RenderRouteVehicle(RouteEdge? edge, int column, bool animate)
    {
        var changed = vehicleEdge != edge;
        vehicleEdge = edge;
        var shifted = edge != null && Grid.GetColumn(RouteVehicleAnchor) != column;
        if (changed || shifted) SurfaceMotion.EndReveal(RouteVehicleGlyph);
        if (shifted) Grid.SetColumn(RouteVehicleAnchor, column);
        Show(RouteVehicleAnchor, edge != null);
        if (changed && edge != null)
        {
            // Keep the track and chip in place while the glyph eases in.
            SurfaceMotion.EndReveal(RouteCard);
            if (animate) SurfaceMotion.Reveal(RouteVehicleGlyph);
        }
    }

    private static TrackItem[] RepositionItems(FreightProgress freight, Segment? segment, string pendingState)
    {
        var legs = Objects(freight.Reposition["route"]).ToArray();
        var showPlan = legs.Length > 0 && (segment is not { Reposition: true } || segment.Index < legs.Length);
        var names = showPlan ? new[] { Text(legs[0]["from_city"]) }.Concat(legs.Select(leg => Text(leg["to_city"]))).ToArray() :
            segment is { Reposition: true } ? [segment.From, segment.To] : [];
        if (showPlan && segment is { Reposition: true, DepartureConfirmed: true })
        {
            names[segment.Index] = segment.From;
            names[segment.Index + 1] = segment.To;
        }
        var offset = showPlan ? 0 : segment?.Index ?? 0;
        var terminal = showPlan ? legs.Length : Int(freight.Reposition["leg_count"], -1);
        return names.Select((name, i) =>
        {
            var index = i + offset;
            var current = segment is { Reposition: true } && index == segment.Index + 1 ||
                segment == null && freight.RuntimeRepositionVisit == index;
            var confirmed = freight.ConfirmedRepositionVisits.Contains(index) ||
                index == 0 && freight.RuntimeRepositionVisit == null && name.Length > 0 && freight.RuntimeCityName == name;
            var link = confirmed && freight.ConfirmedRepositionVisits.Contains(index + 1) ||
                segment is { Reposition: true } && index == segment.Index;
            return new TrackItem(index.ToString(), First(name, $"第 {index + 1} 站"), index == terminal ? "线路起点" : "",
                confirmed ? "completed" : current ? pendingState : "waiting", current, link ? "ShellCueBrush" : "ShellDividerBrush");
        }).ToArray();
    }

    private static bool ShowPhase(Phase phase)
    {
        if (phase.Key is ("passenger_settlement" or "passenger_recruit") && !phase.Observed && !phase.PassengerScheduled)
            return false;
        if (phase.State != "skipped" || phase.CompletedCheckpoint) return true;
        if (!phase.Observed && UnavailablePhase(phase.PlanDetail) || UnavailablePhase(phase.EventReason)) return false;
        return phase.Observed || phase.PassengerScheduled || phase.PlanDetail.Length > 0;
    }

    private static TrackItem PhaseItem(Phase phase, string? current, string? freeze)
    {
        var label = PhaseName(phase.Key);
        var state = phase.State == "skipped" && phase.CompletedCheckpoint ? "completed" : phase.State;
        var active = phase.Key == current && state is not ("completed" or "skipped" or "waiting");
        if (active && freeze != null) state = freeze;
        var status = First(StatusText(state), "待执行");
        if (state == "skipped") status = $"已跳过 · {First(RuntimeText(phase.Detail), RuntimeText(phase.EventReason), RuntimeText(phase.PlanDetail), "本次无需执行")}";
        if (state == "completed" && phase.Key == "arrival") status = "已到站";
        return new(phase.Key, label, status, state, active, state == "completed" ? "ShellCueBrush" : "ShellDividerBrush");
    }

    private void RenderOperation(Activity? current, string state, bool animate, bool narrow)
    {
        Show(OperationCard, current != null);
        if (current == null)
        {
            operation = null;
            return;
        }
        Show(OperationIconPlate, !narrow);
        var displayState = state is "stopping" or "stopped" or "failed" or "waiting_confirmation" or "disconnected"
            ? state : current.State;
        var last = state is "completed" or "stopped" or "failed" or "disconnected";
        var caption = current.Phase == current.Key && PhaseName(current.Phase) == current.Label ? "" : PhaseName(current.Phase);
        Put(OperationCaption, string.Join(" · ", new[] { last ? "最后记录" : "当前操作", caption, StatusText(displayState) }
            .Where(value => value.Length > 0)), StateBrush(displayState));
        SetText(OperationTitle, current.Label);
        Put(OperationDetail, current.Detail);
        SetText(OperationIcon, OperationGlyph(current.Phase, current.Key));
        var color = StateBrush(displayState);
        if (operationColor != color)
        {
            operationColor = color;
            OperationIcon.SetResourceReference(TextBlock.ForegroundProperty, color);
            OperationCard.SetResourceReference(Border.BorderBrushProperty,
                displayState is "running" or "starting" ? "ShellSelectionStrokeBrush" : "BorderBrush");
        }
        var next = (current.Visit, current.Phase, current.Key);
        if (animate && operation != next) SurfaceMotion.Reveal(OperationCard);
        operation = next;
    }

    private string DisplayState(FreightProgress freight) => outerState switch
    {
        "stopping" or "stopped" or "failed" or "waiting_confirmation" or "disconnected" => outerState,
        _ when freight.FrozenState is "blocked" or "waiting_confirmation" or "awaiting_confirmation" => "waiting_confirmation",
        _ when freight.FrozenState is "cancelled" or "stopped" => "stopped",
        _ when freight.FrozenState.Length > 0 => freight.FrozenState,
        _ when freight.State == "completed" => "completed",
        _ => outerState
    };

    private void StopMotion()
    {
        SurfaceMotion.EndReveal(RouteCard);
        SurfaceMotion.EndReveal(RouteVehicleGlyph);
        SurfaceMotion.EndReveal(CityBlock);
        SurfaceMotion.EndReveal(OperationCard);
        phases.EndReveal();
    }

    private static string PhaseName(string phase) => phase switch
    {
        "arrival" => "到站", "travel" => "离城", _ => StageLabel(phase)
    };

    private static string OperationGlyph(string phase, string key) => key switch
    {
        "buy.selection" or "sell.selection" => "\uE721",
        "buy.confirming" or "sell.confirming" => "\uE73E",
        "travel.destination" => "\uE707",
        "travel.wait_arrival" => "\uE823",
        _ => phase switch
        {
            "sell" or "final_sale" => "\uE719", "books" => "\uE82D", "buy" or "black_moon_local_purchase" => "\uE7BF",
            "arrival" => "\uE707", "travel" or "reposition" => "\uE7C0", "rubbish_recycling" => "\uE74D",
            "passenger_recruit" or "passenger_settlement" => "\uE77B", _ => "\uE9D5"
        }
    };

    private static string StatusText(string state) => state switch
    {
        "running" or "starting" => "进行中", "completed" => "已完成", "waiting" => "待执行", "skipped" => "已跳过",
        "stopping" => "正在停止", "stopped" or "cancelled" => "已停止", "failed" => "失败",
        "blocked" or "waiting_confirmation" or "awaiting_confirmation" => "等待确认", "disconnected" => "已断开", _ => ""
    };

    private static string StateBrush(string state) => state switch
    {
        "running" or "starting" => "ShellCueBrush", "completed" => "SuccessBrush", "failed" => "ErrorBrush",
        "blocked" or "waiting_confirmation" or "awaiting_confirmation" or "stopping" or "stopped" or "cancelled" or "disconnected"
            => "WarningBrush", _ => "CaptionBrush"
    };

    private static void Show(UIElement element, bool visible)
    {
        var target = visible ? Visibility.Visible : Visibility.Collapsed;
        if (element.Visibility != target) element.Visibility = target;
    }

    private static void SetText(TextBlock block, string value)
    {
        if (block.Text != value) block.Text = value;
    }

    private static void Put(TextBlock block, string value, string? brush = null)
    {
        SetText(block, value);
        Show(block, value.Length > 0);
        if (brush != null && !Equals(block.Tag, brush))
        {
            block.Tag = brush;
            block.SetResourceReference(TextBlock.ForegroundProperty, brush);
        }
    }

    private sealed class Track(Grid host)
    {
        private readonly List<Marker> markers = new();
        private (bool Vertical, bool Compact)? layout;

        internal void Update(TrackItem[] items, bool vertical, bool compact)
        {
            if (layout != (vertical, compact) || markers.Count != items.Length)
            {
                EndReveal();
                foreach (var marker in markers) host.Children.Remove(marker.Root);
                host.ColumnDefinitions.Clear();
                host.RowDefinitions.Clear();
                markers.Clear();
                layout = (vertical, compact);
                for (var i = 0; i < items.Length; i++)
                {
                    var marker = new Marker(vertical, compact);
                    markers.Add(marker);
                    if (vertical)
                    {
                        host.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
                        Grid.SetRow(marker.Root, i);
                    }
                    else
                    {
                        host.ColumnDefinitions.Add(new ColumnDefinition());
                        Grid.SetColumn(marker.Root, i);
                    }
                    host.Children.Add(marker.Root);
                }
            }

            for (var i = 0; i < items.Length; i++)
                markers[i].Update(items[i], i > 0 ? items[i - 1].OutgoingBrush : null, i + 1 < items.Length);
        }

        private Marker? revealing;

        internal void Reveal(string key)
        {
            EndReveal();
            revealing = markers.Find(marker => marker.Key == key);
            if (revealing != null) SurfaceMotion.Reveal(revealing.Cue);
        }

        internal void EndReveal()
        {
            if (revealing == null) return;
            SurfaceMotion.EndReveal(revealing.Cue);
            revealing = null;
        }
    }

    private sealed class Marker
    {
        private readonly Border left = new();
        private readonly Border right = new();
        private readonly Border plate = new() { CornerRadius = new(8), BorderThickness = new(1), IsHitTestVisible = false };
        private readonly Border circle;
        private readonly Ellipse dot = new()
        {
            Width = 5, Height = 5, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center
        };
        private readonly Border dash = new()
        {
            Width = 9, Height = 2, CornerRadius = new(1), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center
        };
        private readonly DecorativeNavigationGlyph glyph = new() { HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        private readonly TextBlock label = new() { TextWrapping = TextWrapping.Wrap, FontWeight = FontWeights.SemiBold };
        private readonly TextBlock caption = new() { TextWrapping = TextWrapping.Wrap, Margin = new(0, 2, 0, 0) };
        private readonly bool compact;
        private (TrackItem Item, string? Incoming, bool HasNext)? rendered;

        internal Grid Root { get; } = new();
        internal FrameworkElement Cue => circle;
        internal string? Key => rendered?.Item.Key;

        internal Marker(bool vertical, bool compact)
        {
            this.compact = compact;
            var size = compact ? 16 : RouteStationSize;
            var symbol = new Grid();
            symbol.Children.Add(glyph);
            symbol.Children.Add(dot);
            symbol.Children.Add(dash);
            circle = new Border
            {
                Width = size, Height = size, CornerRadius = new(size / 2d), BorderThickness = new(1.5),
                HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
                Child = symbol, UseLayoutRounding = false, IsHitTestVisible = false
            };
            glyph.FontSize = compact ? 8 : 11;
            glyph.SetResourceReference(TextBlock.FontFamilyProperty, "ShellIconFontFamily");
            AppearanceTypography.UseSize(label, compact ? 12 : 13);
            AppearanceTypography.UseSize(caption, 11);
            var titles = new StackPanel { Margin = vertical ? new Thickness(8, 5, 7, 8) : new Thickness(3, 4, 3, 7) };
            titles.Children.Add(label);
            titles.Children.Add(caption);
            Root.Children.Add(plate);
            if (vertical)
            {
                Root.ColumnDefinitions.Add(new ColumnDefinition { Width = new(32) });
                Root.ColumnDefinitions.Add(new ColumnDefinition());
                Grid.SetColumn(plate, 1);
                Grid.SetColumn(titles, 1);
                var rail = new Grid();
                rail.RowDefinitions.Add(new RowDefinition { Height = new(18) });
                rail.RowDefinitions.Add(new RowDefinition());
                left.Width = right.Width = 2;
                Grid.SetRow(right, 1);
                circle.VerticalAlignment = VerticalAlignment.Top;
                circle.Margin = new Thickness(0, 6, 0, 0);
                Grid.SetRowSpan(circle, 2);
                rail.Children.Add(left);
                rail.Children.Add(right);
                rail.Children.Add(circle);
                Root.Children.Add(rail);
            }
            else
            {
                Root.RowDefinitions.Add(new RowDefinition { Height = new(size + RailRowPadding) });
                Root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
                Grid.SetRowSpan(plate, 2);
                Grid.SetRow(titles, 1);
                plate.Margin = new Thickness(3, 0, 3, 0);
                label.TextAlignment = caption.TextAlignment = TextAlignment.Center;
                label.SetResourceReference(TextBlock.LineHeightProperty, AppearanceTypography.SizeResourceKey(compact ? 15 : 17));
                label.SetResourceReference(FrameworkElement.MaxHeightProperty, AppearanceTypography.SizeResourceKey(compact ? 30 : 34));
                label.LineStackingStrategy = LineStackingStrategy.BlockLineHeight;
                label.TextTrimming = TextTrimming.CharacterEllipsis;
                var rail = new Grid();
                rail.ColumnDefinitions.Add(new ColumnDefinition());
                rail.ColumnDefinitions.Add(new ColumnDefinition());
                left.Height = right.Height = 2;
                Grid.SetColumn(right, 1);
                Grid.SetColumnSpan(circle, 2);
                rail.Children.Add(left);
                rail.Children.Add(right);
                rail.Children.Add(circle);
                Root.Children.Add(rail);
            }
            Root.Children.Add(titles);
        }

        internal void Update(TrackItem item, string? incoming, bool hasNext)
        {
            var next = (item, incoming, hasNext);
            if (rendered == next) return;
            rendered = next;
            Show(left, incoming != null);
            Show(right, hasNext);
            if (incoming != null) left.SetResourceReference(Border.BackgroundProperty, incoming);
            right.SetResourceReference(Border.BackgroundProperty, item.OutgoingBrush);
            var cue = item.Current ? StateBrush(item.State == "completed" ? "running" : item.State) : StateBrush(item.State);
            Show(plate, !compact && item.Current);
            plate.SetResourceReference(Border.BackgroundProperty, "ShellSelectionBrush");
            plate.SetResourceReference(Border.BorderBrushProperty, "ShellSelectionStrokeBrush");
            circle.SetResourceReference(Border.BackgroundProperty, "PanelBrush");
            circle.SetResourceReference(Border.BorderBrushProperty, item.State == "waiting" && !item.Current ? "ShellPickerStrokeBrush" : cue);
            circle.BorderThickness = new Thickness(item.Current ? 2 : 1.5);
            glyph.SetResourceReference(TextBlock.ForegroundProperty, cue);
            Put(glyph, item.State switch
            {
                "completed" => "\uE73E", "failed" => "\uE783",
                "blocked" or "waiting_confirmation" or "awaiting_confirmation" => "\uE7BA",
                "stopping" or "stopped" or "cancelled" or "disconnected" => "\uE71A", _ => ""
            });
            Show(dot, item.Current && item.State == "running");
            dot.SetResourceReference(Shape.FillProperty, cue);
            Show(dash, item.State == "skipped");
            dash.SetResourceReference(Border.BackgroundProperty, cue);
            SetText(label, item.Label);
            Put(caption, item.Caption, item.Current || item.State == "completed" ? cue : "CaptionBrush");
            var details = string.Join(" · ", new[] { item.Label, item.Caption }.Where(value => value.Length > 0));
            var accessible = First(item.Caption, StatusText(item.State));
            AutomationProperties.SetName(label, item.Label);
            AutomationProperties.SetItemStatus(label, accessible);
            Root.ToolTip = details;
        }
    }
}
