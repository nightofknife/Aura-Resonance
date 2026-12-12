using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private const string DeveloperLabel = "识海开发工具";
    private const string DeveloperDescription = "扫描当前棋盘与目标位置，或用布局文件离线规划移动。";

    private readonly Dictionary<string, Button> _catalogCards = new(StringComparer.Ordinal);
    private ToolPage? _modePage;
    private string? _catalogSelection;
    private double _catalogOffset;
    private bool _developerListed;

    private static bool PointerNavigation =>
        InputManager.Current.MostRecentInputDevice is MouseDevice or TouchDevice or StylusDevice;

    private bool IsDetailVisible => _selected.Length > 0;

    private void InitializeCatalog()
    {
        DataToolsHeading.Text = DataGroup;
        ActivityToolsHeading.Text = ActivityGroup;
        var tileStyle = (Style)FindResource("ToolCardStyle");
        var tileContent = (DataTemplate)FindResource("ToolCardContent");
        foreach (var tool in ToolList)
        {
            var card = new Button { Style = tileStyle, Content = tool, ContentTemplate = tileContent };
            AutomationProperties.SetName(card, tool.Label);
            AutomationProperties.SetHelpText(card, tool.Summary);
            AutomationProperties.SetAutomationId(card, "ToolCard_" + tool.Id);
            card.Click += (_, _) => OpenTool(tool.Id, PointerNavigation, fromCatalog: true);
            _catalogCards.Add(tool.Id, card);
            (tool.Group == DataGroup ? DataToolsGrid : ActivityToolsGrid).Children.Add(card);
        }

        CatalogSearch.TextChanged += (_, _) =>
        {
            FilterCatalog();
            CatalogScroll.ScrollToTop();
        };
        ClearSearchButton.Click += (_, _) => ClearCatalogSearch();
        EmptyClearButton.Click += (_, _) => ClearCatalogSearch();
        CatalogScroll.SizeChanged += (_, args) =>
        {
            var columns = args.NewSize.Width switch { >= 694 => 3, >= 426 => 2, _ => 1 };
            DataToolsGrid.Columns = ActivityToolsGrid.Columns = columns;
        };
        PreviewKeyDown += CatalogKeyDown;
        ModeBar.PreviewKeyDown += ModeKeyDown;
        DeveloperButton.Click += (_, _) => OpenTool(Developer, PointerNavigation, fromCatalog: true);
        BackButton.Click += (_, _) => BackToCatalog(PointerNavigation);
        OperationLink.Click += (_, _) => OpenOperation(PointerNavigation);
        FilterCatalog();
        RefreshCatalogCards();
    }

    private void CatalogKeyDown(object sender, KeyEventArgs e)
    {
        if (IsDetailVisible)
            return;
        if (e.Key == Key.F && Keyboard.Modifiers == ModifierKeys.Control)
        {
            CatalogSearch.Focus();
            CatalogSearch.SelectAll();
            e.Handled = true;
        }
        else if (CatalogSearch.IsKeyboardFocused && e.Key == Key.Down && Keyboard.Modifiers == ModifierKeys.None)
        {
            var first = ToolList.Select(tool => _catalogCards[tool.Id]).FirstOrDefault(card => card.IsVisible) ?? DeveloperButton;
            if (first.IsVisible)
                e.Handled = first.Focus();
        }
        else if (CatalogSearch.IsKeyboardFocused && e.Key == Key.Escape && CatalogSearch.Text.Length > 0)
        {
            ClearCatalogSearch();
            e.Handled = true;
        }
    }

    private void ClearCatalogSearch()
    {
        CatalogSearch.Clear();
        CatalogSearch.Focus();
    }

    private void ModeKeyDown(object sender, KeyEventArgs e)
    {
        if (Keyboard.Modifiers != ModifierKeys.None || e.Key is not (Key.Left or Key.Right) ||
            Keyboard.FocusedElement is not RadioButton current)
            return;

        var index = ModeBar.Children.IndexOf(current);
        var count = ModeBar.Children.Count;
        if (index < 0 || count < 2)
            return;

        var next = (index + count + (e.Key == Key.Right ? 1 : -1)) % count;
        var button = (RadioButton)ModeBar.Children[next];
        button.IsChecked = true;
        button.Focus();
        e.Handled = true;
    }

    private void FilterCatalog()
    {
        var query = CatalogSearch.Text;
        var terms = query.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        bool Matches(string fields) => terms.All(term => fields.Contains(term, StringComparison.OrdinalIgnoreCase));

        var dataMatches = false;
        var activityMatches = false;
        foreach (var tool in ToolList)
        {
            var matches = Matches($"{tool.Label} {tool.Group} {tool.Summary} {tool.Description} {tool.Keywords}");
            _catalogCards[tool.Id].Visibility = matches ? Visibility.Visible : Visibility.Collapsed;
            if (tool.Group == DataGroup)
                dataMatches |= matches;
            else
                activityMatches |= matches;
        }

        var developerMatches = _developerListed && Matches($"{DeveloperLabel} {DeveloperDescription}");
        var empty = !dataMatches && !activityMatches && !developerMatches;
        DataToolsGroup.Visibility = dataMatches ? Visibility.Visible : Visibility.Collapsed;
        ActivityToolsGroup.Visibility = activityMatches ? Visibility.Visible : Visibility.Collapsed;
        DeveloperButton.Visibility = developerMatches ? Visibility.Visible : Visibility.Collapsed;
        CatalogEmpty.Visibility = empty ? Visibility.Visible : Visibility.Collapsed;
        LiveText(CatalogEmptyMessage, empty ? "未找到匹配的工具" : "");
        SearchHint.Visibility = query.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        ClearSearchButton.Visibility = query.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void RefreshCatalogCards()
    {
        foreach (var tool in ToolList)
        {
            var card = _catalogCards[tool.Id];
            var active = _run?.PageId == tool.Id;
            var tag = active ? "active" : _catalogSelection == tool.Id ? "selected" : null;
            if (Equals(card.Tag, tag)) continue;
            card.Tag = tag;
            AutomationProperties.SetHelpText(card, active ? tool.Summary + " 此工具正在执行。" : tool.Summary);
        }
    }

    public void SelectTask(string id) => OpenTool(id, animate: false);

    private bool CanOpenTool(string id) => id == Developer ? DeveloperAvailable : _navigation.ContainsKey(id);

    private void OpenTool(string id, bool animate, bool fromCatalog = false, bool restoreSelection = false)
    {
        if (!CanOpenTool(id))
            return;

        var openingFromCatalog = !IsDetailVisible;
        if (openingFromCatalog)
            _catalogOffset = CatalogScroll.VerticalOffset;
        if (fromCatalog || _catalogSelection is null)
            _catalogSelection = id;
        EnsureToolPage(id);
        if (id == Witches && !restoreSelection && _run?.PageId != Witches && _pages.TryGetValue(id, out var page))
        {
            // Entering from the catalog or quick jump always defaults to inspection.
            page.Mode = 0;
            page.OpenReports.Clear();
        }

        var changed = _selected != id;
        ShowTask(id);
        if (animate && changed)
            SurfaceMotion.Reveal(DetailPane);
        if (fromCatalog && !ToolTitle.Focus())
            BackButton.Focus();
    }

    private void ClearDetailContent()
    {
        if (_displayedPage is null) return;
        EditorHost.Content = null;
        ResultHost.Content = null;
        ReportDetails.Children.Clear();
        ReportView.Visibility = Visibility.Collapsed;
        DetailCommands.Visibility = Visibility.Collapsed;
        _displayedPage = null;
        _renderedReport = null;
        _showingReport = false;
    }

    private void BackToCatalog(bool animate, bool restoreFocus = true)
    {
        ClearPageError();
        _selected = "";
        ClearDetailContent();
        ModeBar.Children.Clear();
        _modePage = null;
        DetailPane.Visibility = Visibility.Collapsed;
        CatalogPane.Visibility = Visibility.Visible;
        RefreshActions();
        CatalogScroll.ScrollToVerticalOffset(_catalogOffset);
        if (restoreFocus)
        {
            var card = _catalogSelection == Developer ? DeveloperButton
                : _catalogSelection is { } id ? _catalogCards.GetValueOrDefault(id) : null;
            var target = card is { IsVisible: true } ? (Control)card : CatalogSearch;
            if (target.Focus())
                target.BringIntoView();
            else
            {
                Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
                {
                    if (CatalogPane.IsVisible && target.IsVisible && target.Focus())
                        target.BringIntoView();
                }));
            }
        }
        if (animate)
            SurfaceMotion.Reveal(CatalogPane, backwards: true);
    }

    private void OpenOperation(bool animate)
    {
        if (OpenShellOperation(animate))
            FocusReport();
    }

    internal bool FocusReport()
    {
        if (ReportView.IsVisible && ReportView.Focus())
            return true;
        if (ReportToggle.IsVisible && ReportToggle.Focus())
            return true;
        return IsDetailVisible ? BackButton.Focus() : CatalogSearch.Focus();
    }

    private void ShowTask(string id)
    {
        _selected = id;
        var tool = _navigation.GetValueOrDefault(id);
        ToolTitle.Text = tool?.Label ?? DeveloperLabel;
        ToolDescription.Text = tool?.Description ?? DeveloperDescription;
        ToolIcon.Content = tool;
        var page = _pages.GetValueOrDefault(id);
        _changingPage = true;
        if (!ReferenceEquals(page, _modePage))
        {
            _modePage = page;
            ModeBar.Children.Clear();
            if (page is not null)
            {
                var modeStyle = (Style)FindResource("ToolModeStyle");
                foreach (var mode in page.Modes)
                {
                    var button = new RadioButton { Content = mode.Label, Style = modeStyle };
                    AutomationProperties.SetName(button, mode.Label);
                    button.Checked += (_, _) => ChangeMode(mode.Value, PointerNavigation);
                    ModeBar.Children.Add(button);
                }
            }
        }
        ModeBar.Visibility = page is { Modes.Length: > 0 } ? Visibility.Visible : Visibility.Collapsed;
        if (page is not null)
        {
            if (page.Modes.Length > 0)
                ((RadioButton)ModeBar.Children[page.Mode]).IsChecked = true;
            page.ModeChanged?.Invoke(page.Mode);
        }
        _changingPage = false;

        CatalogPane.Visibility = Visibility.Collapsed;
        DetailPane.Visibility = Visibility.Visible;
        RefreshReport();
        UpdateControls();
        if (page is not null && id == Trade && !_freight.IsReady)
            _ = LoadFreightAsync();
    }

    private void ChangeMode(int index, bool animate)
    {
        if (_changingPage || !_pages.TryGetValue(_selected, out var page) || page.Mode == index)
            return;
        page.Mode = index;
        page.ModeChanged?.Invoke(index);
        RefreshReport();
        UpdateControls();
        if (animate)
            SurfaceMotion.Reveal(_showingReport ? ReportView : EditorHost);
    }
}
