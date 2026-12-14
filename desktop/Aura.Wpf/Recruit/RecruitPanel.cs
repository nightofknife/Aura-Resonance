using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Win32;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class RecruitPanel
{
    private const string JsonFilter = "抽卡数据 (*.json)|*.json";
    private readonly string _root;
    private readonly RecruitStore _store;
    private readonly StackPanel _body = Stack();
    private readonly TextBlock _message = Caption();
    private readonly ComboBox _account = new() { MinWidth = 168, MinHeight = 34, Margin = new Thickness(0, 2, 8, 2) };
    private readonly Button _export;
    private readonly ScrollViewer _view;
    private RecruitData? _current;
    private bool _refreshing;
    internal FrameworkElement View => _view;

    internal RecruitPanel(string root)
    {
        _root = root;
        _store = new RecruitStore(root);
        var page = Stack();
        var toolbar = Buttons();
        AutomationProperties.SetName(_account, "本地抽卡档案");
        toolbar.Children.Add(_account);
        toolbar.Children.Add(Button("导入 JSON", () => Guard(Import)));
        _export = Button("导出 JSON", () => Guard(Export));
        _export.IsEnabled = false;
        toolbar.Children.Add(_export);
        page.Children.Add(toolbar);
        page.Children.Add(_message);
        page.Children.Add(_body);
        _view = Scroll(page);
        _account.SelectionChanged += (_, _) =>
        {
            if (_refreshing || _account.SelectedItem is not Option<string> selected) return;
            Guard(() =>
            {
                try { Show(_store.Load(selected.Value), ""); }
                catch
                {
                    _refreshing = true;
                    try
                    {
                        _account.SelectedItem = _account.Items.Cast<Option<string>>()
                            .FirstOrDefault(o => o.Value == _current?.AccountId);
                    }
                    finally { _refreshing = false; }
                    throw;
                }
            });
        };
        Guard(() =>
        {
            var ids = _store.Accounts();
            Show(ids.Length == 0 ? null : _store.Load(ids[0]), "");
        });
    }

    private void Guard(Action operation)
    {
        try { operation(); }
        catch (Exception error)
        {
            _message.SetResourceReference(TextBlock.ForegroundProperty, "ErrorBrush");
            LiveText(_message, error.Message);
        }
    }

    private static string AccountName(string id) => id.StartsWith("offline-", StringComparison.Ordinal)
        ? "离线档案 · " + id[8..] : "账号 · " + id;

    private void SelectAccount(string? id)
    {
        _refreshing = true;
        try
        {
            var items = _store.Accounts().Select(key => new Option<string>(key, AccountName(key))).ToArray();
            _account.ItemsSource = items;
            _account.SelectedItem = items.FirstOrDefault(item => item.Value == id);
            _account.IsEnabled = items.Length > 0;
        }
        finally { _refreshing = false; }
    }

    internal string Sync(JsonObject snapshot)
    {
        var incoming = RecruitData.Parse(snapshot.ToJsonString());
        if (string.IsNullOrEmpty(incoming.AccountId) || !incoming.AccountId.All(char.IsAsciiDigit))
            throw new InvalidDataException("游戏没有返回有效的账号标识，已保留原有记录。");
        return Merge(incoming, incoming.AccountId, true);
    }

    private string Merge(RecruitData incoming, string target, bool game)
    {
        var previous = _store.Load(target)?.Rows.Count ?? 0;
        var result = _store.Merge(incoming, target, game);
        var message = $"{(game ? "同步" : "导入")}完成，新增 {result.Rows.Count - previous:N0} 抽，档案共 {result.Rows.Count:N0} 抽。";
        Show(result, message);
        return message;
    }

    private void Import()
    {
        var owner = Window.GetWindow(_view);
        var picker = new OpenFileDialog { Title = "导入抽卡数据", Filter = JsonFilter, DefaultExt = ".json" };
        if (picker.ShowDialog(owner) != true) return;
        var incoming = RecruitData.Read(picker.FileName);
        var target = incoming.AccountId;
        if (target.Length == 0)
        {
            var dialog = Dialog(_view, "选择记录归属", 460, 264, 360, 245);
            var panel = Stack();
            panel.Margin = new Thickness(20);
            panel.Children.Add(Text($"这份 JSON 有 {incoming.Rows.Count:N0} 条记录，未包含账号标识。", true));
            panel.Children.Add(Caption("默认新建离线档案。仅在确认是同一账号时，才合并到已有档案。"));
            var options = _store.Accounts().Select(key => new Option<string>(key, AccountName(key)))
                .Prepend(new Option<string>("", "新建离线档案"));
            var choice = Choice(options, "");
            Row(panel, "保存到", choice);
            var buttons = Buttons();
            buttons.Children.Add(Button("确认导入", () => dialog.DialogResult = true));
            buttons.Children.Add(Button("取消", dialog.Close));
            panel.Children.Add(buttons);
            dialog.Content = Scroll(panel);
            if (dialog.ShowDialog() != true) return;
            target = Pick<string>(choice);
            if (target.Length == 0) target = "offline-" + Guid.NewGuid().ToString("N")[..8];
        }
        else if (MessageBox.Show(owner,
            $"将 {incoming.Rows.Count:N0} 条记录导入「{AccountName(target)}」。已有记录会保留，重复记录只计一次。",
            "导入抽卡数据", MessageBoxButton.OKCancel, MessageBoxImage.Information) != MessageBoxResult.OK) return;
        Merge(incoming, target, false);
    }

    private void Export()
    {
        if (_current is not { } data) return;
        var picker = new SaveFileDialog
        {
            Title = "导出完整档案（含账号标识及头像信息）", Filter = JsonFilter, DefaultExt = ".json",
            FileName = $"抽卡数据-{DateTime.Now:yyyyMMdd-HHmmss}.json", OverwritePrompt = true
        };
        if (picker.ShowDialog(Window.GetWindow(_view)) != true) return;
        var folder = Path.GetFullPath(Path.Combine(_root, "user-data", "recruit")) + Path.DirectorySeparatorChar;
        if (Path.GetFullPath(picker.FileName).StartsWith(folder, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("请选择抽卡档案目录以外的位置保存备份。");
        data.Export(picker.FileName);
        _message.SetResourceReference(TextBlock.ForegroundProperty, "CaptionBrush");
        LiveText(_message, $"已导出当前账号全部 {data.Rows.Count:N0} 抽，文件含账号标识，请妥善保管。");
    }

    private void Show(RecruitData? data, string message)
    {
        SelectAccount(data?.AccountId);
        _current = data;
        _export.IsEnabled = data is { Rows.Count: > 0 };
        _message.SetResourceReference(TextBlock.ForegroundProperty, "CaptionBrush");
        LiveText(_message, message);
        _body.Children.Clear();
        _view.ScrollToTop();
        if (data is null || data.Rows.Count == 0)
        {
            _body.Children.Add(Group("还没有抽卡记录", Text("将游戏停在主界面后点击「同步抽卡数据」，或导入之前导出的 JSON 文件。多数卡池仅能查询最近六个月，本地会保留已同步的历史记录。")));
            return;
        }
        var summary = RecruitAwards.Evaluate(data.Rows);
        var metrics = new UniformGrid { Columns = 4 };
        void Metric(string label, string value)
        {
            var item = Stack();
            item.Children.Add(Caption(label));
            var number = Text(value, true);
            number.FontSize = 22;
            number.SetResourceReference(TextBlock.ForegroundProperty, "AccentBrush");
            item.Children.Add(number);
            metrics.Children.Add(item);
        }
        Metric("平均五星抽数", summary.Average?.ToString("F2") ?? "—");
        Metric("累计招募", summary.Total.ToString("N0"));
        Metric("五星乘员", summary.Five.ToString("N0"));
        Metric("五星出货率", summary.Rate.ToString("P2"));
        _body.Children.Add(Group("", metrics));
        _body.Children.Add(Caption($"{DateOf(data.Rows[^1].Time):yyyy.MM.dd} — {DateOf(data.Rows[0].Time):yyyy.MM.dd}  ·  本地已收录记录，均抽按总抽数 ÷ 五星数计算。"));
        var pages = new ContentControl { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        var switches = Buttons();
        var tabs = new List<Button>();
        void Open(int index)
        {
            for (int i = 0; i < tabs.Count; i++)
                tabs[i].SetResourceReference(FrameworkElement.StyleProperty, i == index ? "PrimaryButtonStyle" : "QuietButtonStyle");
            pages.Content = index switch
            {
                0 => Overview(data, summary),
                1 => Records(data),
                _ => Collection(data, summary)
            };
        }
        foreach (var title in new[] { "统计概览", "招募明细", $"称号卡  {summary.Awards.Count(a => a.Unlocked)}/{summary.Awards.Count}" })
        {
            var index = tabs.Count;
            var button = Button(title, () => Open(index));
            tabs.Add(button);
            switches.Children.Add(button);
        }
        _body.Children.Add(switches);
        _body.Children.Add(pages);
        Open(0);
    }

    private static DateTimeOffset DateOf(long seconds) =>
        DateTimeOffset.FromUnixTimeSeconds(seconds).ToOffset(TimeSpan.FromHours(8));

    private static string PoolName(RecruitRow row) => row.Pool.Length > 0 ? row.Pool
        : row.CardId.Length > 0 ? $"卡池 {row.CardId}" : $"分组 {row.Tag}";

    private FrameworkElement Overview(RecruitData data, RecruitSummary summary)
    {
        var panel = Stack();
        if (summary.Recommended is { } title)
            panel.Children.Add(TitlePanel(data, summary, title));
        else panel.Children.Add(Caption("获得第一个五星后显示综合称号。"));
        var best = summary.Best?.ToString() ?? "—";
        var worst = summary.Worst?.ToString() ?? "—";
        panel.Children.Add(Text($"最短 / 最长五星间隔    {best} / {worst} 抽      ·      双黄 {summary.Doubles} 次      ·      三黄及以上 {summary.Triples} 次", true));
        panel.Children.Add(Caption("间隔只计算同组相邻五星。十连按同组、同池、同秒恰好 10 条记录推算。"));
        panel.Children.Add(Heading("卡池统计"));
        panel.Children.Add(Table(["卡池", "抽数", "五星", "均抽", "出货率"],
            data.Rows.GroupBy(PoolName).Select(group =>
            {
                int total = group.Count(), five = group.Count(r => r.Quality >= 4);
                return new[] { group.Key, total.ToString(), five.ToString(),
                    five == 0 ? "—" : ((double)total / five).ToString("F2"), ((double)five / total).ToString("P2") };
            })));
        panel.Children.Add(Heading("最近五星"));
        panel.Children.Add(HistoryTable(data.Rows.Where(r => r.Quality >= 4).Take(10)));
        panel.Children.Add(Caption("多数卡池只返回近六个月记录。同步会保留更早的本地数据，常驻与专列的共享记录只计算一次。"));
        return panel;
    }

    private static DataGrid HistoryTable(IEnumerable<RecruitRow> rows) =>
        Table(["时间（北京时间）", "卡池", "角色", "稀有度"], rows.Select(row => new[]
        {
            DateOf(row.Time).ToString("yyyy-MM-dd HH:mm:ss"), PoolName(row), row.Name,
            row.Quality >= 4 ? "SSR" : row.Quality == 3 ? "SR" : "R"
        }), 440);

    private static FrameworkElement Records(RecruitData data)
    {
        var panel = Stack();
        var tools = Buttons();
        var pool = Choice(data.Rows.Select(PoolName).Distinct().Select(name => new Option<string>(name, name))
            .Prepend(new Option<string>("", "全部卡池")), "");
        pool.MaxWidth = 270;
        AutomationProperties.SetName(pool, "选择卡池");
        var five = Check("仅五星");
        five.Margin = new Thickness(12, 0, 0, 0);
        tools.Children.Add(pool);
        tools.Children.Add(five);
        var results = new ContentControl { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        var nav = Buttons();
        var status = Text();
        var page = 0;
        const int size = 100;
        void Refresh(int index)
        {
            var poolName = Pick<string>(pool);
            var rows = data.Rows.Where(r => (poolName == "" || PoolName(r) == poolName) &&
                (five.IsChecked != true || r.Quality >= 4)).ToArray();
            var pages = Math.Max(1, (rows.Length + size - 1) / size);
            page = Math.Clamp(index, 0, pages - 1);
            status.Text = $"共 {rows.Length:N0} 条  ·  第 {page+1} / {pages} 页";
            results.Content = HistoryTable(rows.Skip(page * size).Take(size));
            nav.Children[0].IsEnabled = page > 0;
            nav.Children[1].IsEnabled = page+1 < pages;
        }
        nav.Children.Add(Button("上一页", () => Refresh(page-1)));
        nav.Children.Add(Button("下一页", () => Refresh(page+1)));
        nav.Children.Add(status);
        panel.Children.Add(tools);
        panel.Children.Add(nav);
        panel.Children.Add(results);
        pool.SelectionChanged += (_, _) => Refresh(0);
        five.Click += (_, _) => Refresh(0);
        Refresh(0);
        return panel;
    }
}
