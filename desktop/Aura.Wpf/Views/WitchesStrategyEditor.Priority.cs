using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class WitchesStrategyEditor
{
    // The right pane contains only explicit preferences. Automatic items never
    // acquire ranks just because the user opened or filtered the catalogue.
    private sealed class PriorityPane : Grid
    {
        private sealed class RankDrag { }

        private readonly string _key;
        private readonly JsonObject _draft;
        private readonly Dictionary<string, Entry> _entries;
        private readonly ListBox _library = List("候选目录");
        private readonly ListBox _ranked = List("优先顺序");
        private readonly TextBox _query = new() { VerticalContentAlignment = VerticalAlignment.Center, MinHeight = 34 };
        private readonly TextBlock _hint = Caption();
        private readonly TextBlock _results = Text("", true);
        private readonly TextBlock _count = Text("", true);
        private readonly TextBlock _empty = Caption();
        private readonly TextBlock _noResults = Caption("没有匹配项，请尝试其他名称或效果。");
        private readonly Button _add;
        private readonly Button _up = Button("上移");
        private readonly Button _down = Button("下移");
        private readonly Button _remove = Button("移除");
        private readonly Button _reset = Button("清空");
        private readonly WrapPanel _actions = Buttons();
        private readonly Border _marker = new() { Visibility = Visibility.Collapsed, Height = 2, IsHitTestVisible = false };
        private readonly Dictionary<string, TextBlock> _badges = new();
        private List<string> _ids = [];
        private bool _follow;
        private long _scrollAfter;

        internal PriorityPane(string key, IReadOnlyList<Entry> entries, JsonObject draft)
        {
            _key = key;
            _draft = draft;
            _entries = entries.ToDictionary(entry => entry.Id);
            _add = Button(key == Blocked ? "禁止装配" : "加入优先", AddSelected);
            _remove.Content = key == Blocked ? "允许装配" : "移除";
            _reset.Content = key == Blocked ? "清空名单" : "恢复自动";
            _up.Click += (_, _) => Move(_ranked.SelectedIndex, _ranked.SelectedIndex - 1);
            _down.Click += (_, _) => Move(_ranked.SelectedIndex, _ranked.SelectedIndex + 1);
            _remove.Click += (_, _) => RemoveSelected();
            _reset.Click += (_, _) => { _ids.Clear(); Commit(); };
            if (key != Blocked)
            {
                _actions.Children.Add(_up);
                _actions.Children.Add(_down);
                WorkflowUi.Reorder<RankDrag>(_ranked, Move, () => !_follow);
                _ranked.PreviewDragOver += PreviewRank;
                _ranked.PreviewDrop += (_, _) => _marker.Visibility = Visibility.Collapsed;
                _ranked.DragLeave += (_, _) => _marker.Visibility = Visibility.Collapsed;
            }
            _actions.Children.Add(_remove);
            _actions.Children.Add(_reset);
            _library.SelectionChanged += (_, _) => EnableActions();
            _ranked.SelectionChanged += (_, _) => EnableActions();
            _ranked.PreviewKeyDown += HandleRankKey;
            _library.PreviewKeyDown += (_, e) =>
            {
                if (e.Key != Key.Enter) return;
                e.Handled = true;
                AddSelected();
            };
            ScrollViewer.SetCanContentScroll(_ranked, false);
            var fields = Stack();
            fields.Children.Add(_hint);
            var search = new DockPanel { Margin = new Thickness(0, 2, 0, 10) };
            var title = Text(key == Fire ? "名称、效果或颜色" : "名称或效果");
            title.Margin = new Thickness(0, 0, 8, 0);
            title.VerticalAlignment = VerticalAlignment.Center;
            AutomationProperties.SetName(_query, "搜索" + title.Text);
            search.Children.Add(title);
            _query.TextChanged += (_, _) => Filter();
            _query.PreviewKeyDown += (_, e) =>
            {
                if (e.Key is not (Key.Enter or Key.Down) || _library.Items.Count == 0) return;
                e.Handled = true;
                Select(_library, 0, true);
            };
            search.Children.Add(_query);
            fields.Children.Add(search);
            RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            RowDefinitions.Add(new RowDefinition());
            ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1.2, GridUnitType.Star) });
            ColumnDefinitions.Add(new ColumnDefinition());
            SetColumnSpan(fields, 2);
            Children.Add(fields);

            var available = Column(_results, _library, _noResults, _add);
            available.Margin = new Thickness(0, 0, 6, 0);
            SetRow(available, 1);
            Children.Add(available);
            var chosen = Column(_count, _ranked, _empty, _actions, _marker);
            chosen.Margin = new Thickness(6, 0, 0, 0);
            SetColumn(chosen, 1);
            SetRow(chosen, 1);
            Children.Add(chosen);
            AutomationProperties.SetName(_ranked, key == Blocked ? "禁止装配名单" : "优先顺序");
            AutomationProperties.SetLiveSetting(_results, AutomationLiveSetting.Polite);
            AutomationProperties.SetLiveSetting(_count, AutomationLiveSetting.Polite);
            AutomationProperties.SetHelpText(_library, "双击或按回车加入右侧列表。");
            AutomationProperties.SetHelpText(_ranked, key == Blocked ? "按 Delete 移出名单。" :
                "按 Alt 加上下方向键调整顺序，Alt 加 Home 移到首位，Delete 移除。");
            ShowItems(key == Upgrade && Bool(draft["upgrade_follow_books"]) != false);
        }

        private static ListBox List(string label)
        {
            var list = new ListBox { HorizontalContentAlignment = HorizontalAlignment.Stretch };
            list.SetResourceReference(Control.BackgroundProperty, "InsetBrush");
            list.SetResourceReference(Control.BorderBrushProperty, "BorderBrush");
            list.SetResourceReference(Control.ForegroundProperty, "ForegroundBrush");
            ScrollViewer.SetHorizontalScrollBarVisibility(list, ScrollBarVisibility.Disabled);
            AutomationProperties.SetName(list, label);
            return list;
        }

        private static DockPanel Column(TextBlock title, ListBox list, TextBlock empty, UIElement actions, Border? marker = null)
        {
            var column = new DockPanel();
            DockPanel.SetDock(title, Dock.Top);
            column.Children.Add(title);
            DockPanel.SetDock(actions, Dock.Bottom);
            column.Children.Add(actions);
            var body = new Grid();
            body.Children.Add(list);
            empty.Margin = new Thickness(18);
            empty.TextAlignment = TextAlignment.Center;
            empty.VerticalAlignment = VerticalAlignment.Center;
            empty.IsHitTestVisible = false;
            body.Children.Add(empty);
            if (marker is not null)
            {
                var canvas = new Canvas { IsHitTestVisible = false, ClipToBounds = true };
                marker.SetResourceReference(Border.BackgroundProperty, "AccentBrush");
                canvas.Children.Add(marker);
                body.Children.Add(canvas);
            }
            column.Children.Add(body);
            return column;
        }

        private bool IsBlocked(string id) => Entries(_draft[Blocked]).Any(n => Str(n) == id);

        internal void ShowItems(bool follow = false)
        {
            _follow = follow;
            _ids = Entries(_draft[follow ? Book : _key]).Select(Str).Distinct().Where(id =>
                _entries.ContainsKey(id) && (!follow || !IsBlocked(id)) && (_key != Blocked || _entries[id].Safe)).ToList();
            _hint.Text = _key switch
            {
                Route => "拖动右侧事件调整顺序。选路时还会考虑精力、可达格和后续收益。",
                Book => "先选你指定的书，其余按效果与可用空间选择。小书封面显示初始占位，标有「仅收藏」的书不自动装配。",
                Upgrade when follow => "装帧会跟随优先获取的顺序，跳过禁装书。取消勾选后可单独排序。",
                Upgrade => "只装帧已装配且可升级的书。禁止装配的书保留排序，但不会装帧。",
                Blocked => "名单内的书仍可获取，不自动装配或装帧，不拆下已有装配。标有「仅收藏」的书默认禁装。",
                Fire => "按右侧顺序优先凑齐火焰组合。可搜索「红红黄黄」或「2红2黄」等颜色组合。",
                _ => "遇到茶歇时优先选择右侧增益，未指定的增益沿用智能判断。"
            };
            _actions.Visibility = _add.Visibility = follow ? Visibility.Collapsed : Visibility.Visible;
            _empty.Text = _key == Blocked ? "没有额外禁装的书" : follow ? "未指定优先书籍，自动选择装帧对象" :
                "双击左侧条目加入这里。\n留空时自动选择。";
            // Filter the existing containers while typing so their vector marks
            // and accessible names only need rebuilding when the tab changes.
            _library.Items.Filter = null;
            _library.Items.Clear();
            _badges.Clear();
            foreach (var entry in _entries.Values) _library.Items.Add(Item(entry, 0));
            Filter();
            RenderOrder();
        }

        private void Filter()
        {
            var search = _query.Text.Trim();
            var colors = _key == Fire ? ColorQuery(search) : "";
            _library.Items.Filter = search.Length == 0 ? null : item =>
                item is ListBoxItem { Tag: Entry entry } &&
                (entry.Name.Contains(search, StringComparison.OrdinalIgnoreCase) ||
                 entry.Effect.Contains(search, StringComparison.OrdinalIgnoreCase) ||
                 (colors.Length > 0 && colors.GroupBy(c => c).All(group =>
                     entry.Colors.Count(c => c == group.Key) >= group.Count())));
            if (_library.SelectedIndex < 0 && _library.Items.Count > 0) _library.SelectedIndex = 0;
            _noResults.Visibility = _library.Items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            if (_library.SelectedItem is not null) _library.ScrollIntoView(_library.SelectedItem);
            LiveText(_results, $"候选目录 · {_library.Items.Count}");
            EnableActions();
        }

        // Allow players to enter the four colors in any order, e.g. 黄红红黄 or 2黄2红.
        private static string ColorQuery(string search)
        {
            var colors = "";
            var count = 1;
            foreach (var c in search)
            {
                if (char.IsWhiteSpace(c)) continue;
                if (c is >= '1' and <= '4') { count = c - '0'; continue; }
                if (!"红黄蓝紫".Contains(c) || colors.Length + count > 4) return "";
                colors += new string(c, count);
                count = 1;
            }
            return colors;
        }

        private void UpdateBadges()
        {
            foreach (var (id, badge) in _badges)
            {
                var pos = _ids.IndexOf(id);
                badge.Text = pos < 0 ? "" : _key == Blocked ? "禁装" : $"#{pos + 1}";
            }
            EnableActions();
        }

        private void RenderOrder(int selection = -1, bool focus = false)
        {
            _ranked.Items.Clear();
            for (var i = 0; i < _ids.Count; i++) _ranked.Items.Add(Item(_entries[_ids[i]], i + 1));
            _empty.Visibility = _ids.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
            var name = _key == Blocked ? "手动禁装" : _follow ? "跟随选书" : "优先顺序";
            LiveText(_count, $"{name} · {_ids.Count}");
            Select(_ranked, selection, focus);
            UpdateBadges();
        }

        private static void Select(ListBox list, int index, bool focus)
        {
            if (index < 0 || index >= list.Items.Count || list.Items[index] is not ListBoxItem item) return;
            item.IsSelected = true;
            list.ScrollIntoView(item);
            if (focus) item.Focus();
        }

        private ListBoxItem Item(Entry entry, int position)
        {
            var ranked = position > 0;
            var panel = new DockPanel { Margin = new Thickness(7, 6, 4, 6) };
            if (ranked && _key != Blocked)
            {
                var rank = Text((_follow ? "" : "☰  ") + position, true);
                rank.VerticalAlignment = VerticalAlignment.Center;
                rank.MinWidth = _follow ? 28 : 48;
                rank.Margin = new Thickness(0, 0, 6, 0);
                rank.SetResourceReference(TextBlock.ForegroundProperty, "AccentBrush");
                if (!_follow)
                {
                    rank.Cursor = Cursors.SizeNS;
                    rank.ToolTip = "拖动调整顺序，也可按 Alt 加上下方向键。";
                }
                panel.Children.Add(rank);
            }
            if (!ranked)
            {
                var badge = Text("", true);
                badge.Margin = new Thickness(5, 0, 0, 0);
                badge.VerticalAlignment = VerticalAlignment.Center;
                badge.SetResourceReference(TextBlock.ForegroundProperty, "AccentBrush");
                DockPanel.SetDock(badge, Dock.Right);
                panel.Children.Add(badge);
                _badges.Add(entry.Id, badge);
            }
            if (_key is Book or Upgrade or Blocked)
            {
                var book = BookMark(entry.Data);
                book.Margin = new Thickness(0, 0, 9, 0);
                panel.Children.Add(book);
            }
            var info = Stack();
            if (_key == Fire)
            {
                var colors = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 3) };
                foreach (var color in Entries(entry.Data["colors"])) colors.Children.Add(FlameMark(Int(color) ?? 0));
                info.Children.Add(colors);
            }
            var status = !entry.Safe ? " · 仅收藏" :
                (_key is Book or Upgrade) && IsBlocked(entry.Id) ? " · 禁装" : "";
            var label = Text(entry.Label + status, true);
            label.Margin = new Thickness(0);
            info.Children.Add(label);
            if (!ranked)
            {
                var effect = Caption(entry.Effect);
                effect.Margin = new Thickness(0, 3, 0, 0);
                info.Children.Add(effect);
            }
            panel.Children.Add(info);
            var item = new ListBoxItem
            {
                Tag = entry, Content = panel, MinHeight = 42,
                ToolTip = entry.Effect, HorizontalContentAlignment = HorizontalAlignment.Stretch
            };
            item.SetResourceReference(StyleProperty, "ShellPickerResultStyle");
            AutomationProperties.SetAutomationId(item, $"{_key}_{(ranked ? "rank" : "item")}_{entry.Id}");
            var prefix = ranked && _key != Blocked ? $"第 {position} 位，" : "";
            AutomationProperties.SetName(item, $"{prefix}{label.Text}，{entry.Effect}");
            item.MouseDoubleClick += (_, e) =>
            {
                if (e.ChangedButton != MouseButton.Left || _follow) return;
                e.Handled = true;
                item.IsSelected = true;
                if (ranked) RemoveSelected();
                else AddSelected();
            };
            return item;
        }

        private void EnableActions()
        {
            _add.IsEnabled = !_follow && _library.SelectedItem is ListBoxItem { Tag: Entry entry }
                && !_ids.Contains(entry.Id) && (_key != Blocked || entry.Safe);
            var index = _ranked.SelectedIndex;
            _remove.IsEnabled = !_follow && index >= 0;
            _up.IsEnabled = !_follow && index > 0;
            _down.IsEnabled = !_follow && index >= 0 && index < _ids.Count - 1;
            _reset.IsEnabled = !_follow && _ids.Count > 0;
        }

        private void Commit(int position = -1, bool focus = false)
        {
            _draft[_key] = new JsonArray(_ids.Select(id => _entries[id].Data["id"]!.DeepClone()).ToArray());
            RenderOrder(position, focus);
        }

        private void AddSelected()
        {
            if (!_add.IsEnabled || _library.SelectedItem is not ListBoxItem { Tag: Entry entry }) return;
            _ids.Add(entry.Id);
            Commit(_ids.Count - 1);
            _library.Focus();
        }

        private void RemoveSelected()
        {
            if (!_remove.IsEnabled) return;
            var index = _ranked.SelectedIndex;
            _ids.RemoveAt(index);
            Commit(Math.Min(index, _ids.Count - 1), true);
        }

        private void Move(int from, int to)
        {
            if (_follow || _key == Blocked || from == to || from < 0 || from >= _ids.Count || to < 0 || to >= _ids.Count) return;
            var id = _ids[from];
            _ids.RemoveAt(from);
            _ids.Insert(to, id);
            Commit(to, true);
        }

        private void HandleRankKey(object sender, KeyEventArgs args)
        {
            if (_follow) return;
            var index = _ranked.SelectedIndex;
            if (args.Key == Key.Delete) RemoveSelected();
            else if (_key != Blocked && Keyboard.Modifiers == ModifierKeys.Alt)
            {
                switch (args.SystemKey)
                {
                    case Key.Up: Move(index, index - 1); break;
                    case Key.Down: Move(index, index + 1); break;
                    case Key.Home: Move(index, 0); break;
                    default: return;
                }
            }
            else return;
            args.Handled = true;
        }

        private void PreviewRank(object sender, DragEventArgs args)
        {
            if (_follow || !args.Data.GetDataPresent(typeof(RankDrag))) return;
            var container = args.OriginalSource is DependencyObject child
                ? ItemsControl.ContainerFromElement(_ranked, child) as ListBoxItem : null;
            if (container is null) { _marker.Visibility = Visibility.Collapsed; return; }
            var index = _ranked.ItemContainerGenerator.IndexFromContainer(container);
            var y = args.GetPosition(_ranked).Y;
            if (Environment.TickCount64 >= _scrollAfter && (y < 24 || y > _ranked.ActualHeight - 24))
            {
                var next = y < 24 ? index - 1 : index + 1;
                if (next >= 0 && next < _ids.Count) _ranked.ScrollIntoView(_ranked.Items[next]);
                _scrollAfter = Environment.TickCount64 + 80;
            }
            var start = container.TranslatePoint(new Point(), _ranked).Y;
            if (args.GetPosition(container).Y >= container.ActualHeight / 2) start += container.ActualHeight;
            Canvas.SetTop(_marker, start - 1);
            _marker.Width = Math.Max(0, _ranked.ActualWidth - SystemParameters.VerticalScrollBarWidth - 2);
            _marker.Visibility = Visibility.Visible;
        }
    }
}
