using System.Diagnostics;
using System.Text.Json.Nodes;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class Program
{
    private static async Task CheckStartup(string root)
    {
        var deadline = TimeSpan.FromSeconds(12);
        var executable = Environment.GetEnvironmentVariable("AURA_WPF_PYTHON");
        var failed = new DesktopSession(root, Dispatcher.CurrentDispatcher);
        try
        {
            Environment.SetEnvironmentVariable("AURA_WPF_PYTHON",
                System.IO.Path.Combine(root, ".pytest_tmp", "missing-host-" + Guid.NewGuid().ToString("N") + ".exe"));
            try
            {
                await failed.StartAsync().WaitAsync(deadline);
                throw new InvalidOperationException("Missing host was incorrectly reported as connected.");
            }
            catch (System.IO.FileNotFoundException)
            {
                Require(failed.ConnectionFailed && failed.RuntimeBlockReason.Contains("重新启动"),
                    "A failed connection incorrectly offered worker-only retry.");
            }
            await failed.RequestShutdownAsync(false).WaitAsync(deadline);
            Require(failed.HasExited, "Failed launch left a pending transport.");
        }
        finally
        {
            Environment.SetEnvironmentVariable("AURA_WPF_PYTHON", executable);
            failed.Finish();
        }

        var closing = new DesktopSession(root, Dispatcher.CurrentDispatcher);
        try
        {
            var launching = closing.StartTransportAsync();
            Require(ReferenceEquals(launching, closing.StartTransportAsync()), "A second host launch was started.");
            var shutdown = closing.RequestShutdownAsync(false);
            var exit = closing.WaitForExitAsync();
            await Task.WhenAll(launching, shutdown, exit).WaitAsync(deadline);
            Require(closing.HasExited && closing.ExitCode == 0, "An early close abandoned its protocol peer.");
        }
        finally
        {
            if (!closing.HasExited) await closing.ReclaimHostAsync();
            closing.Finish();
        }

        var session = new DesktopSession(root, Dispatcher.CurrentDispatcher)
        {
            PrepareInBackground = true,
            UiStartedAt = Stopwatch.GetTimestamp()
        };
        var states = new List<bool>();
        var commands = new List<string>();
        JsonObject? timings = null;
        session.Subscribe(message =>
        {
            var data = message["data"]!.AsObject();
            states.Add(data["runtime_preparing"]!.GetValue<bool>());
            data["runtime_preparing"] = false;
        }, "state");
        session.Subscribe(message =>
        {
            var request = message["data"]!.AsObject();
            commands.Add(request["command"]!.ToString());
            if (commands.Last() == "startup_timings") timings = request["args"]!.AsObject();
        }, "test_request");
        try
        {
            await session.StartTransportAsync().WaitAsync(deadline);
            var workflow = await session.ReadInitialConfigAsync("workflow").WaitAsync(deadline);
            await Until(() => states.Count == 2, "Ready event missing after desktop handshake.");
            Require(states.SequenceEqual(new[] { true, false }), "Readiness events changed order.");
            Require(session.RuntimeBlockReason.Length == 0 && session.LastState["tasks"] is JsonArray { Count: 1 },
                "Partial state lost the catalog or kept the execution lock.");
            Require(!session.LastState.ContainsKey("initial_config") && workflow["enabled"] is JsonArray,
                "Initial settings were not separated from the public state.");
            Require(commands.SequenceEqual(new[] { "get_state" }), "Startup queried a section twice.");
            foreach (var phase in new[] { "first_render", "freight_ready", "battle_ready", "hotkeys_finished",
                                          "workflow_editable", "editors_finished", "editors_finished" })
                session.MarkStartup(phase);
            await Until(() => timings is not null, "Missing startup timings");
            Require(timings!.ContainsKey("process_init") && timings.ContainsKey("freight_ready") &&
                timings.ContainsKey("battle_ready") && commands.Count(c => c == "startup_timings") == 1,
                "Startup timings did not capture both editors exactly once.");
            await session.CallAsync("save_config", new { section = "game", value = new { launch_if_not_running = true } });
            var game = await session.ReadInitialConfigAsync("game");
            Require(game["launch_if_not_running"]!.GetValue<bool>() && commands.Last() == "get_config",
                "A saved section was shadowed by stale startup values.");
            await session.RequestShutdownAsync(false).WaitAsync(deadline);
            await session.WaitForExitAsync().WaitAsync(deadline);
            Require(session.ExitCode == 0, "Background startup peer failed to exit.");
        }
        finally
        {
            if (!session.HasExited) await session.ReclaimHostAsync();
            session.Finish();
        }
    }
}
