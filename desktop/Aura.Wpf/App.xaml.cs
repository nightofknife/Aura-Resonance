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

    protected override async void OnStartup(StartupEventArgs e)
    {
        var startedAt = System.Diagnostics.Stopwatch.GetTimestamp();
        bool selfCheck = e.Args.Contains("--self-check");
        DesktopSession? session = null;
        try
        {
            var rootPath = DesktopSession.FindRoot();
            Appearance = AppearanceSettings.Load(rootPath);
            ApplyAppearanceTheme(Appearance.Theme);
            base.OnStartup(e);
            AppearanceTypography.Apply(Appearance.BodySize);

            session = new DesktopSession(rootPath, Dispatcher) { PrepareInBackground = !selfCheck, UiStartedAt = startedAt };
            if (!selfCheck) _ = session.StartTransportAsync();
            var window = new MainWindow(session);
            session.MarkStartup("window_created");
            window.ContentRendered += (_, _) => session.MarkStartup("first_render");
            MainWindow = window;
            if (selfCheck)
            {
                ShutdownMode = ShutdownMode.OnExplicitShutdown;
                try
                {
                    var state = await session.CallAsync("get_state");
                    if (!state.ContainsKey("busy"))
                        throw new InvalidOperationException("Desktop host returned an invalid runtime state.");
                    await session.CallAsync("history");
                    await session.RequestShutdownAsync(force: false);
                    await session.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(30));
                    if (session.ExitCode != 0)
                        throw new InvalidOperationException("Desktop host self-check did not exit normally.");
                }
                finally
                {
                    if (!session.HasExited) await session.ReclaimHostAsync();
                    session.Finish();
                }
                Shutdown(0);
                return;
            }
            var baseTitle = window.Title;
            session.Subscribe(message =>
            {
                if (ShellJson.Text(message, "event") != "update_available" || message["data"] is not JsonObject data ||
                    session.IsShuttingDown || window.Title != baseTitle)
                    return;

                var latestTag = ShellJson.Text(data, "latest_tag");
                if (!string.IsNullOrWhiteSpace(latestTag))
                    window.Title = $"{baseTitle} · 发现新版本 {latestTag}";
            }, "update_available");
            window.Show();
        }
        catch (Exception error)
        {
            if (!selfCheck && session is not null)
            {
                try { await session.ReclaimHostAsync(); }
                catch (Exception cleanupError) { System.Diagnostics.Trace.TraceError(cleanupError.ToString()); }
                finally { session.Finish(); }
            }
            if (selfCheck)
                Console.Error.WriteLine(error);
            else
                MessageBox.Show($"无法启动 Aura 雷索纳斯控制台。\n\n{error.Message}", "Aura 雷索纳斯控制台",
                    MessageBoxButton.OK, MessageBoxImage.Error);
            Shutdown(1);
        }
    }
}
