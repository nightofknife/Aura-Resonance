namespace Aura.Wpf;

public partial class WorkflowView
{
    internal bool IsShellDetailOpen => workspace != Workspace.Overview;

    internal void OpenShellRunDetails(bool animate) => ShowWorkspace(Workspace.Runtime, animate);

    internal void OpenShellRoot(bool animate, bool restoreFocus)
    {
        if (!IsShellDetailOpen)
            return;

        var previous = workspace;
        ShowWorkspace(Workspace.Overview, animate);
        if (!restoreFocus)
            return;
        if (previous == Workspace.Editor && (overviewReturnFocus?.Focus() == true || rail[selected].Edit.Focus()))
        {
            rail[selected].Item.BringIntoView();
            return;
        }
        if (!RunDetails.IsVisible || !RunDetails.Focus())
            TaskRail.Focus();
    }

    internal Action CaptureShellView()
    {
        var previous = workspace;
        var step = selected;
        var tab = previous == Workspace.Runtime ? RuntimeTabs.SelectedItem : null;
        var returnFocus = overviewReturnFocus;
        return () =>
        {
            if (previous == Workspace.Editor && (workspace != previous || selected != step))
                OpenStep(step, animate: false, focus: false, returnFocus: returnFocus);
            else if (workspace != previous)
                ShowWorkspace(previous, animate: false);

            if (tab is not null)
                RuntimeTabs.SelectedItem = tab;
        };
    }

    internal bool FocusShellDetail() => IsShellDetailOpen && BackToOverview.Focus();
}
