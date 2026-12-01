using System.Text.Json.Nodes;
using System.Windows;

namespace Aura.Wpf;

public partial class App : Application
{
    internal AppearanceSettings Appearance { get; private set; } = AppearanceSettings.Default;

    internal void ApplyAppearance(AppearanceSettings appearance)
    {
        var previous = Appearance;
        Appearance = appearance;
        if (appearance.Theme != previous.Theme)
            ApplyAppearanceTheme(appearance.Theme);
        if (appearance.BodySize != previous.BodySize)
            AppearanceTypography.Apply(appearance.BodySize);
    }

    private void ApplyAppearanceTheme(string theme)
    {
#pragma warning disable WPF0001
        ThemeMode = theme switch
        {
            "light" => System.Windows.ThemeMode.Light,
            "dark" => System.Windows.ThemeMode.Dark,
            _ => System.Windows.ThemeMode.System
        };
#pragma warning restore WPF0001
    }

    protected override void OnStartup(StartupEventArgs e)
    {
        try
        {
            var rootPath = DesktopSession.FindRoot();
            Appearance = AppearanceSettings.Load(rootPath);
            ApplyAppearanceTheme(Appearance.Theme);
            base.OnStartup(e);
            AppearanceTypography.Apply(Appearance.BodySize);

            var session = new DesktopSession(rootPath, Dispatcher);
            var window = new MainWindow(session);
            MainWindow = window;
            var baseTitle = window.Title;
            session.Received += message =>
            {
                if (ShellJson.Text(message, "event") != "update_available" || message["data"] is not JsonObject data ||
                    session.IsShuttingDown || window.Title != baseTitle)
                    return;

                var latestTag = ShellJson.Text(data, "latest_tag");
                if (!string.IsNullOrWhiteSpace(latestTag))
                    window.Title = $"{baseTitle} · 发现新版本 {latestTag}";
            };
            window.Show();
        }
        catch (Exception error)
        {
            MessageBox.Show($"无法启动 Aura 雷索纳斯控制台。\n\n{error.Message}", "Aura 雷索纳斯控制台",
                MessageBoxButton.OK, MessageBoxImage.Error);
            Shutdown(1);
        }
    }
}
