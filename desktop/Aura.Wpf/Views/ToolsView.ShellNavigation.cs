namespace Aura.Wpf;

public partial class ToolsView
{
    internal bool IsShellDetailOpen => IsDetailVisible;

    internal bool OpenShellOperation(bool animate)
    {
        if ((_run ?? _lastOperation) is not { } run || !CanOpenTool(run.PageId) ||
            !_pages.TryGetValue(run.PageId, out var page) || page.ReportFor(run.Action) is null)
            return false;

        var mode = Array.FindIndex(page.Actions, action => action.Mode == run.Action.Mode);
        if (mode < 0)
            return false;

        var sameTool = _selected == run.PageId;
        page.Mode = mode;
        page.OpenReports.Add(run.Action.Mode);
        OpenTool(run.PageId, animate, restoreSelection: true);
        if (animate && sameTool)
            SurfaceMotion.Reveal(ReportView);
        return true;
    }

    internal void OpenShellRoot(bool animate, bool restoreFocus)
    {
        if (IsDetailVisible)
            BackToCatalog(animate, restoreFocus);
    }

    internal Action CaptureShellView()
    {
        var tool = _selected;
        _pages.TryGetValue(tool, out var page);
        var mode = page?.Mode;
        var reportKey = page?.Action.Mode;
        var reportOpen = page is not null && reportKey is not null && page.OpenReports.Contains(reportKey);
        return () =>
        {
            if (!CanOpenTool(tool))
            {
                OpenShellRoot(animate: false, restoreFocus: false);
                return;
            }

            var changed = tool != _selected;
            if (page is not null && mode is { } previousMode && reportKey is not null)
            {
                changed |= page.Mode != previousMode;
                page.Mode = previousMode;
                changed |= reportOpen ? page.OpenReports.Add(reportKey) : page.OpenReports.Remove(reportKey);
            }
            if (changed)
                OpenTool(tool, animate: false, restoreSelection: true);
        };
    }

    internal bool FocusShellDetail() => IsDetailVisible && BackButton.Focus();
}
