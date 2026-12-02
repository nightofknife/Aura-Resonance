using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Aura.Wpf;

internal static partial class Program
{
    private static void CheckFreightSummaryLayout(Window window, ProgressTreeView tree, ProgressTreeSnapshot snapshot)
    {
        var old = window.RenderSize;
        try
        {
            Resize(window, 1540, old.Height);
            var current = tree.PathCaption;
            var next = tree.NextCaption;
            Require(current.Text == "正在刷新市场" && next.Text.Contains("规划路线"),
                "market summary does not describe both actions");
            Require(tree.FreightContextCaption.Text.Contains("准备与路线规划"), "lost the parent in the summary");
            var a = Bounds(current, tree.TrackingBar);
            var b = Bounds(next, tree.TrackingBar);
            Require(b.Left >= a.Right && b.Left - a.Right <= 24 && b.Top < a.Bottom,
                "wide view separated current and next action");
            var leaf = RequiredCard(tree, snapshot.ActiveNodeId);
            var visibleText = Elements(tree.Diagram).OfType<TextBlock>().Where(t => t.IsVisible).Select(t => t.Text);
            Require(!visibleText.Any(t => t is "第 1 层" or "第 2 层"), "visible freight cards repeat depth badges");
            Require(AutomationProperties.GetHelpText(leaf).Contains("第 2 层"), "lost accessible hierarchy");
            // Use a narrow summary independently of the Window's chrome/minimum width.
            var header = tree.TrackingBar;
            var oldWidth = header.Width;
            try
            {
                header.Width = Math.Max(160, Math.Ceiling(Math.Max(a.Width, b.Width) + 38));
                SettleLayout(window);
                a = Bounds(current, header);
                b = Bounds(next, header);
                Require(b.Top >= a.Bottom - 1 && b.Right <= header.ActualWidth + 1 &&
                    a.Right <= header.ActualWidth + 1, "next action was clipped instead of wrapping");
            }
            finally { header.Width = oldWidth; }
        }
        finally { Resize(window, old.Width, old.Height); }
    }
}
