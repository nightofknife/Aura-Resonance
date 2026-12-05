using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed class ScufflePriorityEditor : StackPanel
{
    private enum Slot { Weapon, Armor, Support }

    private sealed record Entry(int Id, string Name, string Rarity, int Rank, Slot? Type);

    private readonly string _root;
    private readonly JsonArray _savedCharacters;
    private readonly JsonArray _savedEquipment;
    private Order? _characters;
    private Order? _equipment;

    internal ScufflePriorityEditor(string root, JsonNode? config)
    {
        _root = root;
        _savedCharacters = Copy(Get(config, "character_priority"));
        _savedEquipment = Copy(Get(config, "equipment_priority"));
        var actions = Buttons();
        actions.Children.Add(Button("角色优先级", () => Open(equipment: false)));
        actions.Children.Add(Button("装备优先级", () => Open(equipment: true)));
        Children.Add(actions);
    }

    internal event Action? Changed;

    internal JsonArray CollectCharacterPriority() => _characters?.Collect() ?? Copy(_savedCharacters);
    internal JsonArray CollectEquipmentPriority() => _equipment?.Collect() ?? Copy(_savedEquipment);

    private static JsonArray Copy(JsonNode? value) => value is JsonArray array ? (JsonArray)array.DeepClone() : new();

    private void Open(bool equipment)
    {
        try
        {
            if (_characters is null || _equipment is null)
            {
                var catalog = ReadCatalog(_root, "data/meta/eternal_scuffle.json");
                var characters = ReadOrder(catalog["characters"], _savedCharacters, equipment: false);
                var gear = ReadOrder(catalog["equipment"], _savedEquipment, equipment: true);
                _characters = characters;
                _equipment = gear;
            }
        }
        catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or JsonException)
        {
            WorkflowUi.Error(this, "读取无垠乱斗目录失败", error);
            return;
        }

        var window = Dialog(this, equipment ? "装备优先级" : "角色优先级", 760, 650, 490, 390);
        var layout = new DockPanel { Margin = new Thickness(14) };
        var close = Button("完成", window.Close);
        close.HorizontalAlignment = HorizontalAlignment.Right;
        close.Margin = new Thickness(0, 8, 0, 0);
        DockPanel.SetDock(close, Dock.Bottom);
        layout.Children.Add(close);

        if (equipment)
        {
            var tabs = new TabControl();
            tabs.Resources.MergedDictionaries.Add(new ResourceDictionary
            {
                Source = new Uri("/Aura.Wpf;component/Views/WorkflowControls.xaml", UriKind.Relative)
            });
            tabs.SetResourceReference(StyleProperty, "WorkflowTabsStyle");
            AutomationProperties.SetName(tabs, "装备类型");
            AddTab("全部装备", null);
            AddTab("武器", Slot.Weapon);
            AddTab("防具", Slot.Armor);
            AddTab("辅助", Slot.Support);
            tabs.SelectionChanged += (_, e) =>
            {
                if (ReferenceEquals(e.Source, tabs) && tabs.SelectedItem is TabItem { Content: PriorityList list })
                    list.Populate();
            };
            layout.Children.Add(tabs);
            ((PriorityList)((TabItem)tabs.Items[0]).Content).Populate();

            void AddTab(string header, Slot? slot) => tabs.Items.Add(new TabItem
            {
                Header = header, Content = new PriorityList(_equipment!, equipment: true, slot, NotifyChanged)
            });
        }
        else
        {
            var list = new PriorityList(_characters!, equipment: false, null, NotifyChanged);
            list.Populate();
            layout.Children.Add(list);
        }

        window.Content = layout;
        window.PreviewKeyDown += (_, e) =>
        {
            if (e.Key != Key.Escape) return;
            e.Handled = true;
            window.Close();
        };
        window.ShowDialog();
    }

    private void NotifyChanged() => Changed?.Invoke();

    private static Order ReadOrder(JsonNode? rows, JsonArray saved, bool equipment)
    {
        var entries = new List<Entry>();
        var ids = new HashSet<int>();
        foreach (var row in Objects(rows))
        {
            var slot = Field(row, "slot_type") switch
            {
                "attack" => Slot.Weapon,
                "defense" => Slot.Armor,
                "support" => Slot.Support,
                _ => (Slot?)null
            };
            if (Int(row["id"]) is not int id || id <= 0 || !ids.Add(id) ||
                Int(row["rank"]) is not int rank || rank <= 0 || equipment && slot is null)
                throw new InvalidDataException("乱斗目录的条目 ID、名次或装备类型无效。");
            entries.Add(new Entry(id, Field(row, "name"), Field(row, "rarity"), rank, slot));
        }
        if (rows is not JsonArray array || entries.Count == 0 || entries.Count != array.Count)
            throw new InvalidDataException("乱斗目录的条目缺失。");
        return new Order(entries.OrderBy(entry => entry.Rank).ToList(), saved);
    }

    private sealed class Order
    {
        private readonly List<Entry> _defaults;
        internal List<Entry> Current { get; private set; }

        internal Order(List<Entry> defaults, JsonArray saved)
        {
            _defaults = defaults;
            var byId = defaults.ToDictionary(entry => entry.Id);
            var used = new HashSet<int>();
            Current = [];
            foreach (var item in saved)
                if (item is JsonValue value && value.TryGetValue<int>(out var id) &&
                    byId.TryGetValue(id, out var savedEntry) && used.Add(id))
                    Current.Add(savedEntry);
            Current.AddRange(defaults.Where(entry => !used.Contains(entry.Id)));
        }

        internal IReadOnlyList<Entry> Filter(Slot? slot) => Items(Current, slot);
        internal bool IsDefault(Slot? slot) => Filter(slot).SequenceEqual(Items(_defaults, slot));
        internal JsonArray Collect() => IsDefault(null) ? new() : ArrayOf(Current.Select(entry => entry.Id));

        internal void Move(Slot? slot, int from, int to)
        {
            var reordered = Filter(slot).ToList();
            var entry = reordered[from];
            reordered.RemoveAt(from);
            reordered.Insert(to, entry);
            Apply(slot, reordered);
        }

        internal void Reset(Slot? slot) => Apply(slot, Items(_defaults, slot).ToList());

        private void Apply(Slot? slot, List<Entry> reordered)
        {
            if (slot is null)
            {
                Current = reordered;
                return;
            }

            // A category edit changes which item fills each of its existing positions.
            var source = 0;
            for (var index = 0; index < Current.Count; index++)
                if (Current[index].Type == slot)
                    Current[index] = reordered[source++];
        }

        private static IReadOnlyList<Entry> Items(List<Entry> items, Slot? slot) =>
            slot is null ? items : items.Where(entry => entry.Type == slot).ToList();
    }

    private static string SlotName(Slot slot) => slot switch
    {
        Slot.Weapon => "武器",
        Slot.Armor => "防具",
        _ => "辅助"
    };

    private sealed class PriorityList : DockPanel
    {
        private static readonly Geometry WeaponIcon = Geometry.Parse("M15,2 L14,7 7,14 M15,2 L10,3 4,10 M4,10 L8,14 M5,13 L2,16 M3,9 L9,15");
        private static readonly Geometry ArmorIcon = Geometry.Parse("M8,1 L14,4 14,8 Q14,13 8,16 Q2,13 2,8 L2,4 Z");
        private static readonly Geometry SupportIcon = Geometry.Parse("M5,1 H11 V5 H15 V11 H11 V15 H5 V11 H1 V5 H5 Z");

        private readonly Order _order;
        private readonly Slot? _slot;
        private readonly bool _showType;
        private readonly Action _changed;
        private readonly ListBox _list = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        private readonly Canvas _dragOverlay = new() { IsHitTestVisible = false, ClipToBounds = true };
        private readonly Border _marker = new() { Height = 2, Visibility = Visibility.Collapsed };
        private readonly DispatcherTimer _scrollTimer = new() { Interval = TimeSpan.FromMilliseconds(65) };
        private readonly TextBox _query = new() { MinHeight = 34, VerticalContentAlignment = VerticalAlignment.Center };
        private readonly TextBlock _searchStatus = Caption();
        private readonly Button _top = Button("移到首位");
        private readonly Button _up = Button("上移");
        private readonly Button _down = Button("下移");
        private readonly Button _reset;
        private int? _draggedId;
        private double _dragY;

        internal PriorityList(Order order, bool equipment, Slot? slot, Action changed)
        {
            _order = order;
            _slot = slot;
            _showType = equipment && slot is null;
            _changed = changed;
            Margin = new Thickness(8);

            var toolbar = Stack();
            toolbar.Children.Add(Caption(slot is null
                ? "拖动手柄调整优先级，排在前面的候选优先选取。"
                : "拖动调整本类顺序，其他类型在总表中的位置保持原位。"));
            toolbar.Children.Add(BuildSearch());
            var actions = Buttons();
            _top.Click += (_, _) => Move(0);
            _up.Click += (_, _) => Move(_list.SelectedIndex - 1);
            _down.Click += (_, _) => Move(_list.SelectedIndex + 1);
            _reset = Button(slot is null ? "恢复默认" : "恢复本类默认", Reset);
            foreach (var button in new[] { _top, _up, _down, _reset })
                actions.Children.Add(button);
            toolbar.Children.Add(actions);
            var rankLabel = _showType ? "总名次" : slot is null ? "名次" : "本类名次";
            toolbar.Children.Add(BuildColumns(rankLabel, "名称", "品质", "总名次", header: true));
            SetDock(toolbar, Dock.Top);
            Children.Add(toolbar);

            var listSurface = new Grid();
            listSurface.Children.Add(_list);
            _marker.SetResourceReference(Border.BackgroundProperty, "AccentBrush");
            _dragOverlay.Children.Add(_marker);
            listSurface.Children.Add(_dragOverlay);
            Children.Add(listSurface);

            AutomationProperties.SetName(_list, slot is { } type ? SlotName(type) + "优先级" : equipment ? "全部装备优先级" : "角色优先级");
            AutomationProperties.SetHelpText(_list, "Alt 加上、下方向键移动所选项目，Alt 加 Home 移到首位。");
            _list.SetResourceReference(Control.BackgroundProperty, "InsetBrush");
            _list.SetResourceReference(Control.BorderBrushProperty, "BorderBrush");
            _list.SetResourceReference(Control.ForegroundProperty, "ForegroundBrush");
            ScrollViewer.SetHorizontalScrollBarVisibility(_list, ScrollBarVisibility.Disabled);
            _list.SelectionChanged += (_, _) => SyncActions();
            _list.PreviewKeyDown += OnListKeyDown;
            _list.AllowDrop = true;
            _list.DragOver += OnDragOver;
            _list.DragLeave += (_, e) =>
            {
                // Child rows receive leave events when the drag moves between them.
                if (!new Rect(_list.RenderSize).Contains(e.GetPosition(_list))) ClearMarker();
            };
            _list.Drop += OnDrop;
            _scrollTimer.Tick += (_, _) => ScrollDuringDrag();
            Unloaded += (_, _) => ClearMarker();
        }

        internal void Populate(int? id = null, bool focus = false)
        {
            id ??= SelectedId;
            var ranks = _order.Current.Select((entry, index) => (entry.Id, Rank: index + 1))
                .ToDictionary(pair => pair.Id, pair => pair.Rank);
            var entries = _order.Filter(_slot);
            _list.Items.Clear();
            for (var index = 0; index < entries.Count; index++)
            {
                var entry = entries[index];
                var item = BuildRow(entry, index + 1, ranks[entry.Id]);
                _list.Items.Add(item);
                if (entry.Id == id)
                    _list.SelectedItem = item;
            }
            RevealSelection(focus);
            SyncActions();
        }

        private int? SelectedId => (_list.SelectedItem as ListBoxItem)?.Tag is int id ? id : null;

        private Grid BuildSearch()
        {
            var search = new Grid { Margin = new Thickness(0, 2, 0, 2) };
            search.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            search.ColumnDefinitions.Add(new ColumnDefinition());
            search.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            search.RowDefinitions.Add(new RowDefinition());
            search.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var label = Cell("名称");
            label.Margin = new Thickness(0, 0, 8, 0);
            search.Children.Add(label);
            AutomationProperties.SetName(_query, "按名称定位");
            Grid.SetColumn(_query, 1);
            search.Children.Add(_query);
            var locate = Button("定位", Locate);
            locate.Margin = new Thickness(6, 0, 0, 0);
            locate.IsEnabled = false;
            Grid.SetColumn(locate, 2);
            search.Children.Add(locate);
            _searchStatus.Visibility = Visibility.Collapsed;
            AutomationProperties.SetLiveSetting(_searchStatus, AutomationLiveSetting.Polite);
            Grid.SetRow(_searchStatus, 1);
            Grid.SetColumnSpan(_searchStatus, 3);
            search.Children.Add(_searchStatus);
            _query.TextChanged += (_, _) =>
            {
                locate.IsEnabled = !string.IsNullOrWhiteSpace(_query.Text);
                _searchStatus.Visibility = Visibility.Collapsed;
            };
            _query.KeyDown += (_, e) =>
            {
                if (e.Key != Key.Enter) return;
                e.Handled = true;
                Locate();
            };
            return search;
        }

        private void Locate()
        {
            var name = _query.Text.Trim();
            if (name.Length == 0) return;
            var entries = _order.Filter(_slot);
            for (var offset = 1; offset <= entries.Count; offset++)
            {
                var index = (_list.SelectedIndex + offset) % entries.Count;
                if (!entries[index].Name.Contains(name, StringComparison.OrdinalIgnoreCase)) continue;
                _searchStatus.Visibility = Visibility.Collapsed;
                _list.SelectedIndex = index;
                RevealSelection(focus: true);
                return;
            }
            _searchStatus.Visibility = Visibility.Visible;
            LiveText(_searchStatus, "没有找到匹配的名称。");
        }

        private void RevealSelection(bool focus)
        {
            if (_list.SelectedItem is not ListBoxItem item) return;
            _list.ScrollIntoView(item);
            if (focus && !item.Focus())
                Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() =>
                {
                    if (ReferenceEquals(_list.SelectedItem, item) && item.IsVisible) item.Focus();
                }));
        }

        private ListBoxItem BuildRow(Entry entry, int rank, int globalRank)
        {
            var grid = BuildColumns(rank.ToString(), "", entry.Rarity, globalRank.ToString());
            var item = new ListBoxItem { Content = grid, Tag = entry.Id, MinHeight = 32, HorizontalContentAlignment = HorizontalAlignment.Stretch };
            item.SetResourceReference(StyleProperty, "ShellPickerResultStyle");
            var position = _slot is null ? $"第 {rank} 名" : $"本类第 {rank} 名，总表第 {globalRank} 名";
            var type = entry.Type is { } slot ? SlotName(slot) : "";
            AutomationProperties.SetName(item, $"{position}，{entry.Name}，{entry.Rarity} {type}");

            var detail = new DockPanel();
            if (_showType && entry.Type is { } kind)
            {
                var icon = TypeIcon(kind);
                SetDock(icon, Dock.Left);
                detail.Children.Add(icon);
            }
            var name = Cell(entry.Name);
            name.TextTrimming = TextTrimming.CharacterEllipsis;
            name.ToolTip = entry.Name;
            detail.Children.Add(name);
            Grid.SetColumn(detail, 2);
            grid.Children.Add(detail);

            var handle = new Border
            {
                Width = 24, Height = 26, HorizontalAlignment = HorizontalAlignment.Left, Background = Brushes.Transparent,
                Cursor = Cursors.SizeNS, ToolTip = "拖动调整顺序",
                Child = new TextBlock { Text = "☰", HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center }
            };
            grid.Children.Add(handle);
            WireDrag(entry.Id, item, handle);
            return item;
        }

        private Grid BuildColumns(string rank, string name, string rarity, string globalRank, bool header = false)
        {
            var row = new Grid { Margin = header ? new Thickness(4, 0, 17, 0) : new Thickness(1, 0, 2, 0) };
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(29) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(66) });
            row.ColumnDefinitions.Add(new ColumnDefinition());
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(48) });
            if (_slot is not null)
                row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(60) });
            Add(rank, 1);
            Add(name, 2);
            Add(rarity, 3);
            if (_slot is not null)
                Add(globalRank, 4);
            return row;

            void Add(string text, int column)
            {
                if (text.Length == 0) return;
                var cell = header ? Caption(text) : Cell(text);
                cell.Margin = new Thickness(0, 0, 5, 0);
                Grid.SetColumn(cell, column);
                row.Children.Add(cell);
            }
        }

        private static TextBlock Cell(string text) => new() { Text = text, VerticalAlignment = VerticalAlignment.Center };

        private static FrameworkElement TypeIcon(Slot type)
        {
            var icon = new System.Windows.Shapes.Path
            {
                Data = type switch { Slot.Weapon => WeaponIcon, Slot.Armor => ArmorIcon, _ => SupportIcon },
                Width = 15, Height = 15, StrokeThickness = 1.4, StrokeLineJoin = PenLineJoin.Round,
                Stretch = Stretch.Uniform, VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 6, 0), ToolTip = SlotName(type)
            };
            icon.SetResourceReference(System.Windows.Shapes.Path.StrokeProperty, "ForegroundBrush");
            AutomationProperties.SetName(icon, SlotName(type));
            return icon;
        }

        private void SyncActions()
        {
            var index = _list.SelectedIndex;
            _top.IsEnabled = _up.IsEnabled = index > 0;
            _down.IsEnabled = index >= 0 && index < _list.Items.Count - 1;
            _reset.IsEnabled = !_order.IsDefault(_slot);
        }

        private void Move(int to)
        {
            var from = _list.SelectedIndex;
            if (from < 0 || to < 0 || to >= _list.Items.Count || from == to) return;
            var id = SelectedId;
            _order.Move(_slot, from, to);
            Populate(id, focus: true);
            _changed();
        }

        private void Reset()
        {
            _order.Reset(_slot);
            Populate(SelectedId);
            _changed();
        }

        private void OnListKeyDown(object sender, KeyEventArgs e)
        {
            if (Keyboard.Modifiers != ModifierKeys.Alt) return;
            switch (e.SystemKey)
            {
                case Key.Up: Move(_list.SelectedIndex - 1); break;
                case Key.Down: Move(_list.SelectedIndex + 1); break;
                case Key.Home: Move(0); break;
                default: return;
            }
            e.Handled = true;
        }

        private void WireDrag(int id, ListBoxItem item, Border handle)
        {
            Point? origin = null;
            handle.PreviewMouseLeftButtonDown += (_, e) =>
            {
                item.IsSelected = true;
                item.Focus();
                if (handle.CaptureMouse()) origin = e.GetPosition(_list);
                e.Handled = true;
            };
            handle.PreviewMouseLeftButtonUp += (_, _) => handle.ReleaseMouseCapture();
            handle.LostMouseCapture += (_, _) => origin = null;
            handle.PreviewMouseMove += (_, e) =>
            {
                if (origin is not { } start || e.LeftButton != MouseButtonState.Pressed) return;
                var offset = e.GetPosition(_list) - start;
                if (Math.Abs(offset.X) < SystemParameters.MinimumHorizontalDragDistance &&
                    Math.Abs(offset.Y) < SystemParameters.MinimumVerticalDragDistance) return;
                handle.ReleaseMouseCapture();
                _draggedId = id;
                try { DragDrop.DoDragDrop(handle, new DataObject("Aura.ScufflePriority", id), DragDropEffects.Move); }
                finally { _draggedId = null; ClearMarker(); }
            };
        }

        private void OnDragOver(object sender, DragEventArgs e)
        {
            e.Handled = true;
            e.Effects = DragDropEffects.None;
            if (!IsActiveDrag(e)) return;
            _dragY = e.GetPosition(_list).Y;
            UpdateMarker();
            _scrollTimer.Start();
            e.Effects = DragDropEffects.Move;
        }

        private void OnDrop(object sender, DragEventArgs e)
        {
            ClearMarker();
            if (!IsActiveDrag(e)) return;
            e.Handled = true;
            e.Effects = DragDropEffects.Move;
            var from = _list.SelectedIndex;
            var (index, _) = Insertion(e.GetPosition(_list).Y);
            Move(index > from ? index - 1 : index);
        }

        private bool IsActiveDrag(DragEventArgs e) => _draggedId is int id && SelectedId == id &&
            e.Data.GetDataPresent("Aura.ScufflePriority", autoConvert: false);

        private void ClearMarker()
        {
            _marker.Visibility = Visibility.Collapsed;
            _scrollTimer.Stop();
        }

        private void ScrollDuringDrag()
        {
            if (_draggedId is null || FindScrollViewer(_list) is not { } scroll) return;
            var (top, bottom) = VerticalViewport(scroll);
            if (_dragY < top + 22)
                scroll.LineUp();
            else if (_dragY > bottom - 22)
                scroll.LineDown();
            else
                return;
            scroll.UpdateLayout();
            UpdateMarker();
        }

        private void UpdateMarker()
        {
            var (_, y) = Insertion(_dragY);
            Canvas.SetTop(_marker, y);
            Canvas.SetLeft(_marker, 5);
            _marker.Width = Math.Max(0, _list.ActualWidth - SystemParameters.VerticalScrollBarWidth - 9);
            _marker.Visibility = Visibility.Visible;
        }

        private (int Index, double Y) Insertion(double y)
        {
            var (top, bottom) = VerticalViewport(FindScrollViewer(_list));
            y = Math.Clamp(y, top, bottom);
            var trailingIndex = _list.Items.Count;
            var trailingY = top;
            for (var index = 0; index < _list.Items.Count; index++)
            {
                if (_list.ItemContainerGenerator.ContainerFromIndex(index) is not ListBoxItem item || !_list.IsAncestorOf(item))
                    continue;
                var bounds = item.TransformToAncestor(_list).TransformBounds(new Rect(item.RenderSize));
                if (bounds.Bottom <= top || bounds.Top >= bottom) continue;
                if (y < bounds.Top + bounds.Height / 2)
                    return (index, Math.Max(top, bounds.Top));
                trailingIndex = index + 1;
                trailingY = Math.Clamp(bounds.Bottom - 1, top, bottom - 1);
            }
            return (trailingIndex, trailingY);
        }

        private (double Top, double Bottom) VerticalViewport(ScrollViewer? scroll)
        {
            if (scroll?.Template?.FindName("PART_ScrollContentPresenter", scroll) is ScrollContentPresenter viewport && viewport.ActualHeight > 1)
            {
                var top = viewport.TranslatePoint(new Point(0, 0), _list).Y;
                return (top, top + viewport.ActualHeight);
            }
            return (0, Math.Max(1, _list.ActualHeight));
        }

        private static ScrollViewer? FindScrollViewer(DependencyObject parent)
        {
            for (var index = 0; index < VisualTreeHelper.GetChildrenCount(parent); index++)
            {
                var child = VisualTreeHelper.GetChild(parent, index);
                if (child is ScrollViewer scroll) return scroll;
                if (FindScrollViewer(child) is { } nested) return nested;
            }
            return null;
        }
    }
}
