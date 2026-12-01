using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;

namespace Aura.Wpf;

internal static class HistoryDiagnostics
{
    private static readonly Regex ManagedScreenshot = new(@"\Aerrors[/\\][A-Za-z0-9_-]{1,80}[/\\][A-Za-z0-9_-]{1,120}\.png\z");

    internal static void Show(Window? owner, DesktopSession session, string summary, JsonObject payload)
    {
        var result = (JsonObject)payload.DeepClone();
        if (result["final_result"] is not null)
            result.Remove("final_result_json");
        var report = new JsonObject
        {
            ["version"] = ShellVersion.Read(session.RootPath),
            ["run_id"] = HistoryView.RunId(payload),
            ["result"] = result
        };
        var text = report.ToJsonString(ShellJson.DisplayOptions);
        var dialog = new Window
        {
            Title = "排查信息",
            Owner = owner,
            WindowStartupLocation = owner is null ? WindowStartupLocation.CenterScreen : WindowStartupLocation.CenterOwner,
            Width = Math.Min(720, SystemParameters.WorkArea.Width),
            Height = Math.Min(480, SystemParameters.WorkArea.Height),
            ShowInTaskbar = false
        };
        dialog.SetResourceReference(Control.BackgroundProperty, "AppBackgroundBrush");
        dialog.SetResourceReference(Control.ForegroundProperty, "ForegroundBrush");
        var layout = new Grid { Margin = new Thickness(16) };
        layout.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        layout.RowDefinitions.Add(new RowDefinition());
        layout.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        var summaryText = new TextBlock { Text = summary, TextWrapping = TextWrapping.Wrap };
        AutomationProperties.SetName(summaryText, summary);
        layout.Children.Add(new ScrollViewer
        {
            Content = summaryText, MaxHeight = 96, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Margin = new Thickness(0, 0, 0, 10)
        });

        var footer = new DockPanel { Margin = new Thickness(0, 8, 0, 0) };
        Grid.SetRow(footer, 2);
        var close = new Button { Content = "关闭", IsCancel = true, MinHeight = 32, VerticalAlignment = VerticalAlignment.Top };
        DockPanel.SetDock(close, Dock.Right);
        footer.Children.Add(close);
        var actions = new WrapPanel();
        footer.Children.Add(actions);
        AddAction(dialog, actions, "复制排查信息", () => Clipboard.SetText($"{summary}\n\n{text}"));
        AddFileActions(dialog, actions, session, payload);

        var details = new TextBox
        {
            Text = text, IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.NoWrap,
            VerticalContentAlignment = VerticalAlignment.Top, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Auto, FontFamily = new FontFamily("Consolas")
        };
        Grid.SetRow(details, 1);
        AutomationProperties.SetName(details, "排查详情");
        layout.Children.Add(details);
        layout.Children.Add(footer);
        dialog.Content = layout;
        dialog.Loaded += (_, _) => Keyboard.Focus(details);
        dialog.ShowDialog();
    }

    internal static void AddFileActions(Window dialog, Panel actions, DesktopSession session, JsonObject? payload)
    {
        var logRoot = LogRoot(session);
        if (logRoot is null)
            return;

        List<string> screenshots = payload is null ? [] : FindScreenshots(payload, logRoot).ToList();
        if (screenshots.Count == 1)
        {
            AddAction(dialog, actions, "查看截图", () => OpenScreenshot(screenshots[0]));
        }
        else if (screenshots.Count > 1)
        {
            var button = new Button { Content = "查看截图", MinHeight = 32, Margin = new Thickness(0, 0, 6, 0) };
            var menu = new ContextMenu { PlacementTarget = button, Placement = PlacementMode.Bottom };
            for (var index = 0; index < screenshots.Count; index++)
            {
                var relative = screenshots[index];
                var item = new MenuItem { Header = $"失败截图 {index + 1}" };
                item.Click += (_, _) => TryAction(dialog, () => OpenScreenshot(relative));
                menu.Items.Add(item);
            }
            button.Click += (_, _) => menu.IsOpen = true;
            button.ContextMenu = menu;
            actions.Children.Add(button);
        }
        AddAction(dialog, actions, "打开日志目录", () =>
        {
            if (!IsSafeDirectory(new DirectoryInfo(logRoot)))
                throw new DirectoryNotFoundException("日志目录已移动或无法读取。");
            Open(logRoot);
        });

        void OpenScreenshot(string relative)
        {
            var image = TryScreenshot(logRoot, relative) ?? throw new FileNotFoundException("截图已移动或无法读取。");
            Open(image);
        }
    }

    private static void AddAction(Window dialog, Panel actions, string label, Action action)
    {
        var button = new Button { Content = label, MinHeight = 32, Margin = new Thickness(0, 0, 6, 0) };
        button.Click += (_, _) => TryAction(dialog, action);
        actions.Children.Add(button);
    }

    private static void TryAction(Window dialog, Action action)
    {
        try
        {
            action();
        }
        catch (Exception error) when (error is ExternalException or IOException or InvalidOperationException or UnauthorizedAccessException)
        {
            MessageBox.Show(dialog, error.Message, dialog.Title, MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private static void Open(string path) =>
        Process.Start(new ProcessStartInfo(path) { UseShellExecute = true })?.Dispose();

    private static string? LogRoot(DesktopSession session)
    {
        try
        {
            string configured;
            if (session.LastState.TryGetPropertyValue("log_root", out var value))
            {
                if (value is not JsonValue path || !path.TryGetValue<string>(out var root) ||
                    string.IsNullOrEmpty(root) || !Path.IsPathFullyQualified(root))
                    return null;
                configured = root;
            }
            else
            {
                configured = ShellJson.First(Environment.GetEnvironmentVariable("AURA_LOG_ROOT") ?? "", "logs");
            }

            var fullPath = Path.GetFullPath(configured, session.RootPath);
            return IsSafeDirectory(new DirectoryInfo(fullPath)) ? fullPath : null;
        }
        catch (Exception error) when (error is ArgumentException or IOException or NotSupportedException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    private static IEnumerable<string> FindScreenshots(JsonObject payload, string logRoot)
    {
        var detail = (payload["run"] as JsonObject)?["detail"] as JsonObject ?? payload["detail"] as JsonObject;
        var pending = new Queue<JsonObject>(new[] { payload, detail, payload["final_result"] as JsonObject,
            detail?["final_result"] as JsonObject }.OfType<JsonObject>());
        var visited = new HashSet<JsonObject>(ReferenceEqualityComparer.Instance);
        var found = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        while (pending.TryDequeue(out var entry))
        {
            if (!visited.Add(entry))
                continue;
            if (entry["failure_evidence"] is JsonArray references)
            {
                foreach (var reference in references.OfType<JsonObject>())
                {
                    var relative = ShellJson.Text(reference, "screenshot");
                    if (TryScreenshot(logRoot, relative) is string image && found.Add(image))
                        yield return relative;
                }
            }
            foreach (var key in new[] { "error", "detail", "details", "cause" })
            {
                if (entry[key] is JsonObject child)
                    pending.Enqueue(child);
            }
        }
    }

    private static string? TryScreenshot(string logRoot, string relative)
    {
        if (!ManagedScreenshot.IsMatch(relative))
            return null;
        try
        {
            var file = new FileInfo(Path.Combine(logRoot, relative));
            if (!file.Exists || (file.Attributes & FileAttributes.ReparsePoint) != 0 || !IsSafeDirectory(file.Directory))
                return null;
            return file.FullName;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException)
        {
            return null;
        }
    }

    private static bool IsSafeDirectory(DirectoryInfo? directory)
    {
        if (directory is null || !directory.Exists)
            return false;
        for (; directory is not null; directory = directory.Parent)
        {
            if ((directory.Attributes & FileAttributes.ReparsePoint) != 0)
                return false;
        }
        return true;
    }
}
