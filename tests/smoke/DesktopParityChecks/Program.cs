using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        if (args.SequenceEqual(new[] { "-u", "-m", "packages.resonance_desktop_host" }))
        {
            ProtocolPeer.Run();
            return 0;
        }
        if (args.Length != 0) throw new ArgumentException("Unexpected arguments to the WPF parity check.");
        var root = Directory.GetCurrentDirectory();
        if (!File.Exists(Path.Combine(root, "desktop", "Aura.Wpf", "Aura.Wpf.csproj")) || DesktopSession.IsInstalled(root))
            throw new InvalidOperationException("Run from the source repository root.");
        var artifacts = Path.Combine(root, ".pytest_tmp", "desktop-parity", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(artifacts);
        ProtocolPeer.SetDirectory(artifacts);
        var peerExecutable = Path.Combine(AppContext.BaseDirectory, "DesktopParityChecks.exe");
        if (!File.Exists(peerExecutable)) throw new FileNotFoundException("The protocol peer was not built.", peerExecutable);
        Environment.SetEnvironmentVariable("AURA_WPF_PYTHON", peerExecutable);
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        app.Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri("/Aura.Wpf;component/Theme.xaml", UriKind.Relative) });
        AppearanceTypography.Apply(14);
        using var palette = new FluentPalette(app);
        app.Startup += async (_, _) =>
        {
            try { await Check(root); app.Shutdown(0); }
            catch (Exception ex) { Console.Error.WriteLine(ex); app.Shutdown(1); }
        };
        return app.Run();
    }

    private static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    private static async Task Until(Func<bool> ready, string message, Func<string>? detail = null)
    {
        var deadline = Stopwatch.StartNew();
        while (!ready())
        {
            if (deadline.Elapsed > TimeSpan.FromSeconds(12))
                throw new TimeoutException(message + " " + detail?.Invoke() + " (requests: " + ProtocolPeer.Journal + ")");
            await Task.Delay(20);
        }
    }

    private static readonly List<JsonObject> ReceivedRequests = [];
    private static IEnumerable<JsonObject> Requests(string command) =>
        ReceivedRequests.Where(row => row["command"]?.ToString() == command);
    private static JsonObject LastArgs(string command) => Requests(command).Last()["args"]!.AsObject();
    private static void Click(Button button)
    {
        Require(button.IsVisible && button.IsEnabled, "Action unavailable: " + button.Name);
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    }

    private static async Task Check(string root)
    {
        await CheckStartup(root);
        var session = new DesktopSession(root, Dispatcher.CurrentDispatcher);
        var errors = new List<string>();
        session.ErrorReported += (source, error) =>
        {
            if (source != "保存设置失败" || error.Message != "模拟设置写入失败")
                errors.Add(source + ": " + error.Message);
        };
        session.Received += packet =>
        {
            if (packet["event"]?.ToString() == "test_request") ReceivedRequests.Add(packet["data"]!.AsObject());
        };
        var window = new Window { Width = 1200, Height = 800, Left = -20000, Top = -20000,
            ShowInTaskbar = false, ShowActivated = false, WindowStyle = WindowStyle.None };
        try
        {
            var baseline = await session.CallAsync("get_state");
            Require(baseline["parity_peer"]?.GetValue<bool>() == true, "A test protocol peer must own the action transport.");
            window.Show();
            await CheckSettings(window, session);
            CheckPrisonStageEditor(window);
            await CheckFreightStartupOptions(window, session);
            var workflow = new WorkflowView(session);
            var tools = new ToolsView(session);
            await CheckWorkflow(window, session, workflow, tools);
            await CheckTools(window, session, workflow, tools);
            await CheckWitches(window, session);
            await CheckPrisonWorkflow(window, session, workflow);
            Require(errors.Count == 0, string.Join(Environment.NewLine, errors));
            Console.WriteLine("WPF settings, freight startup options, workflow ordering, freight preview, tools, cancellation, busy locks and prison migration passed.");
        }
        finally
        {
            await session.RequestShutdownAsync(false);
            await session.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(8));
            window.Close();
        }
    }

    private static IEnumerable<T> Controls<T>(DependencyObject parent) where T : FrameworkElement
    {
        for (int i = 0; i < VisualTreeHelper.GetChildrenCount(parent); i++)
        {
            var child = VisualTreeHelper.GetChild(parent, i);
            if (child is T control) yield return control;
            foreach (var nested in Controls<T>(child)) yield return nested;
        }
    }

    private static void CheckPrisonStageEditor(Window window)
    {
        var editor = new PrisonStageEditor();
        window.Content = editor;
        window.UpdateLayout();
        var operation = Controls<ComboBox>(editor).Single();
        var add = Controls<Button>(editor).Single(b => b.Content?.ToString() == "加入执行顺序");
        // These public action IDs also form the PRISON_STAGE_TASKS contract validated by the host tests.
        string[] stages = ["inspect_people", "admit", "facility", "procurement", "collect_raw", "maintain_raw",
            "staff", "collect_products", "schedule", "verify_production", "read_orders", "deliver_orders",
            "weekly_orders", "inventory", "withdraw", "capture"];
        Require(operation.Items.Count == stages.Length, "Unexpected prison stage options");
        foreach (string id in stages)
        {
            operation.SelectedItem = operation.Items.Cast<IndependentUi.Option<string>>().Single(item => item.Value == id);
            Click(add);
        }
        var draft = editor.ReadStages();
        Require(draft.Select(node => node!["operation"]!.ToString()).SequenceEqual(stages.Prepend("capture").SkipLast(1)),
            "Prison editor did not preserve stage ordering or move capture to the first step.");
        Require(draft.First(row => row!["operation"]!.ToString() == "schedule")!["inputs"]?["duration_hours"]?.GetValue<int>() == 8,
            "Production scheduling lost its example inputs.");
    }

    private static async Task CheckSettings(Window window, DesktopSession session)
    {
        var settings = new SettingsView(session, new DesktopUpdateCoordinator(session.RootPath, Dispatcher.CurrentDispatcher));
        window.Content = settings;
        settings.Activate();
        await Until(() => settings.TargetExecutablePath.Text == @"C:\Parity\Client.exe", "Settings page did not load its configuration");
        int savesBefore = Requests("save_config").Count();
        settings.WindowTimeout.SetText("601");
        await Until(() => settings.SaveButton.IsVisible && settings.SaveButton.IsEnabled, "Invalid draft did not remain editable");
        Click(settings.SaveButton);
        await Until(() => settings.SaveResult.Text.Contains("600"), "Out-of-range window timeout was not explained");
        Require(Requests("save_config").Count() == savesBefore, "Invalid settings reached persistence.");
        Click(settings.DiscardButton);
        Require(settings.WindowTimeout.ValueText == "90", "Discard retained an invalid numeric draft.");
        settings.CloseOnFailure.IsChecked = true;
        await Until(() => settings.SaveButton.IsVisible && settings.SaveButton.IsEnabled, "Edited settings were not savable");
        bool saveErrorShown = false;
        void ObserveError(string source, Exception error)
        {
            if (source == "保存设置失败")
                saveErrorShown = settings.SaveResult.Text.Contains("模拟设置写入失败") || settings.SettingsFeedback.Text.Contains("模拟设置写入失败");
        }
        session.ErrorReported += ObserveError;
        await session.CallAsync("test_fail_next_save");
        Click(settings.SaveButton);
        await Until(() => saveErrorShown && settings.SaveButton.IsEnabled,
            "Failed save did not show the error and enable retry");
        session.ErrorReported -= ObserveError;
        Require(settings.CloseOnFailure.IsChecked == true, "Failed save discarded the user's edit.");
        Click(settings.SaveButton);
        await Until(() => settings.SettingsFeedback.Text.Contains("已保存"), "Settings did not acknowledge the save");
        var sent = LastArgs("save_config");
        Require(sent["section"]?.ToString() == "settings" && sent["value"]?["close_on_failure"]?.GetValue<bool>() == true,
            "Settings editor did not save the changed option");
        settings.CloseOnFailure.IsChecked = false;
        await Until(() => settings.DiscardButton.IsVisible && settings.DiscardButton.IsEnabled, "Unsaved edit cannot be discarded");
        Click(settings.DiscardButton);
        Require(settings.CloseOnFailure.IsChecked == true && Requests("save_config").Count() == savesBefore + 2,
            "Discard did not restore the saved value locally.");
        settings.Deactivate();
    }

    private static async Task CheckWorkflow(Window window, DesktopSession session, WorkflowView workflow, ToolsView tools)
    {
        window.Content = workflow;
        await Until(() => workflow.RunButton.IsEnabled, "Workflow parameters did not initialize");
        Click(workflow.RunButton);
        await Until(() => Requests("run_workflow").Any() && workflow.RunButton.Content?.ToString()?.Contains("停止") == true,
            "Workflow request was not accepted", () => $"{workflow.RunButton.ToolTip} {workflow.ParameterNotice.Text} {workflow.RunSummary.Text}");
        var steps = LastArgs("run_workflow")["steps"]!.AsArray();
        Require(steps.Select(step => step!["id"]!.ToString()).SequenceEqual(new[] { "rewards", "trade" }),
            "Workflow changed the enabled steps or their saved order");
        var rewards = steps[0]!["inputs"]!;
        Require(rewards["commission_dispatch"]!.GetValue<bool>() && !rewards["daily_mission"]!.GetValue<bool>(),
            "Reward selections were lost in dispatch.");
        Require(steps[1]!["inputs"]!["available_city_ids"]!.AsArray().Count == 2, "Workflow freight lost its cities.");
        Require(WorkflowUi.Keys(steps[1]!["inputs"]!["startup_refresh"]).SequenceEqual(
                new[] { "cargo", "city_reputation", "sparkling_water" }),
            "Workflow freight lost the saved independent readings.");
        await session.CallAsync("test_next_step");
        await Until(() => session.LastState["step"]?.ToString() == "trade" && workflow.RunButton.IsEnabled &&
            workflow.RunButton.Content?.ToString()?.Contains("停止") == true, "Handoff to freight lost workflow ownership.");

        window.Content = tools;
        tools.SelectTask("read_train_carriage_counts");
        await Until(() => tools.RunButton.IsVisible, "Independent tools did not initialize");
        Require(!tools.RunButton.IsEnabled, "Independent tool could start during a workflow.");
        window.Content = workflow;
        await Until(() => workflow.RunButton.IsVisible && workflow.RunButton.IsEnabled, "Workflow stop became unavailable");
        Click(workflow.RunButton);
        await Until(() => Requests("cancel").Count() == 1 && !workflow.RunButton.IsEnabled, "Stopping did not hold the workflow controls");
        await session.CallAsync("test_release");
        await Until(() => workflow.RunButton.IsEnabled && workflow.RunButton.Content?.ToString()?.Contains("停止") == false,
            "Workflow could not run after the terminal receipt.");
    }

    private static async Task CheckFreightStartupOptions(Window window, DesktopSession session)
    {
        var editor = new FreightEditor(session);
        window.Content = editor;
        var tabs = (TabControl)editor.FindName("ParameterTabs");
        Require(tabs.Items.Count == 0 && editor.OverviewSummary == "", "Freight controls were built before loading.");
        editor.SetEditingEnabled(false);
        await Task.WhenAll(editor.LoadAsync(), editor.LoadAsync());
        Require(tabs.Items.Count == 5 && tabs.Items.Cast<TabItem>().All(tab =>
            tab.Content is ScrollViewer { Content: StackPanel { IsEnabled: false } }),
            "Deferred freight tabs ignored the editing lock.");
        editor.SetEditingEnabled(true);

        CheckBox Check(string tab, string label)
        {
            tabs.SelectedItem = tabs.Items.Cast<TabItem>().Single(item => Equals(item.Header, tab));
            window.UpdateLayout();
            return Controls<CheckBox>(tabs).Single(check => AutomationProperties.GetName(check) == label);
        }

        async Task Set(string tab, string label, bool selected)
        {
            var check = Check(tab, label);
            Require(check.IsVisible && check.IsEnabled, "Freight option was not editable: " + label);
            check.IsChecked = selected;
            check.RaiseEvent(new RoutedEventArgs(CheckBox.ClickEvent));
            await Until(() => !editor.IsSaving, "Freight option did not finish saving.");
        }

        const string startup = "开局识别", recovery = "疲劳恢复", reading = "气泡水剩余次数", autoWater = "自动喝气泡水";
        var inventory = Check(startup, "列车和车库");
        Require(inventory.IsEnabled && inventory.IsChecked == false,
            "Inventory should be optional when additional passenger service is off.");
        await Set("附加任务", "附加客运", true);
        inventory = Check(startup, "列车和车库");
        Require(inventory.IsChecked == true && !inventory.IsEnabled,
            "Additional passenger service did not require the opening inventory.");
        await Set("附加任务", "附加客运", false);
        inventory = Check(startup, "列车和车库");
        Require(inventory.IsEnabled && inventory.IsChecked == false,
            "Disabling additional passenger service did not restore the inventory preference.");
        await Set(recovery, autoWater, true);
        var water = Check(startup, reading);
        var fatigue = Check(startup, "疲劳");
        Require(water.IsChecked == true && !water.IsEnabled && fatigue.IsChecked == true && !fatigue.IsEnabled,
            "Automatic water did not lock both required readings.");
        var forced = await WorkflowUi.Config(session, "trade");
        Require(!WorkflowUi.Keys(forced["startup_refresh"]).Any(), "A forced reading was stored as a manual preference.");

        await Set(recovery, autoWater, false);
        water = Check(startup, reading);
        Require(water.IsEnabled && water.IsChecked == false, "The water checkbox did not return to its default preference.");
        await Set(startup, reading, true);
        await Set(recovery, autoWater, true);
        await Set(recovery, autoWater, false);
        water = Check(startup, reading);
        fatigue = Check(startup, "疲劳");
        Require(water.IsEnabled && water.IsChecked == true && fatigue.IsEnabled && fatigue.IsChecked == false,
            "Clearing the requirement did not restore the manual selection.");
        await Set(startup, "货舱容量", true);
        await Set(startup, "城市声望", true);
    }

    private static async Task CheckTools(Window window, DesktopSession session, WorkflowView workflow, ToolsView tools)
    {
        await CheckDeferredRendering(window, session, workflow, tools);
        window.Content = tools;
        tools.SelectTask("trade_preview");
        await Until(() => tools.RunButton.IsEnabled && tools.RunButton.IsVisible, "Freight preview parameters were not ready");
        Click(tools.RunButton);
        await Until(() => Requests("run_tool").Count() == 1 && tools.StopButton.IsEnabled, "Tool preview did not start");
        var preview = LastArgs("run_tool");
        Require(preview["mode"]?.ToString() == "preview" && preview["inputs"]?["start_city_id"]?.ToString() == "1",
            "Standalone preview lost its mode or start city.");
        Require(preview["inputs"]?["startup_refresh"] is null, "Freight preview tried to refresh live player data.");
        await session.CallAsync("test_foreign_result");
        Require(tools.StopButton.IsVisible && tools.StopButton.IsEnabled, "Another task's result closed the active preview.");
        window.Content = workflow;
        Require(!workflow.RunButton.IsEnabled, "A new workflow could launch while an independent tool was running.");
        window.Content = tools;
        await Until(() => tools.StopButton.IsVisible && tools.StopButton.IsEnabled, "Active preview could not be stopped after navigation");
        Click(tools.StopButton);
        await Until(() => Requests("cancel").Count() == 2 && !tools.StopButton.IsEnabled, "Tool stop was not pending");
        await session.CallAsync("test_release");
        await Until(() => !tools.StopButton.IsVisible, "Cancelled tool still owned the run");
        tools.SelectTask("consciousness_deep_dive");
        await Until(() => tools.RunButton.IsVisible && tools.RunButton.IsEnabled, "Deep Dive could not run after cancellation");
        ComboBox Strategy(ToolsView page) => Controls<ComboBox>(page)
            .Single(control => AutomationProperties.GetName(control) == "运行打法");
        var strategy = Strategy(tools);
        Require(strategy.Items.Cast<object>().Select(item => item.ToString()).SequenceEqual(new[] { "刷灵感", "刷分", "速通" }) &&
            strategy.SelectedItem?.ToString() == "刷灵感", "Fresh settings did not offer all three modes with inspiration selected");
        strategy.SelectedIndex = 1;
        await Until(() => Requests("save_config").Any(request =>
            request["args"]?["value"]?["deep_dive"]?["strategy"]?.ToString() == "score"),
            "Changing strategy did not save it before starting a task");
        Click(tools.RunButton);
        await Until(() => Requests("run_tool").Count() == 2 && tools.StopButton.IsEnabled, "Deep Dive did not start");
        var loop = LastArgs("run_tool");
        Require(loop["mode"]?.ToString() == "loop" && loop["inputs"]?["strategy"]?.ToString() == "score" &&
            loop["task_ref"]?.ToString() == "tasks:consciousness_deep_dive_loop_pc.yaml:consciousness_deep_dive_loop_pc",
            "Deep Dive UI selected a different operation");
        await CheckDiveScenes(window, session, workflow, tools);
        await session.CallAsync("test_release");
        await Until(() => !tools.StopButton.IsVisible, "Successful tool still held the run");
        Controls<RadioButton>(tools.ModeBar).Single(button => Equals(button.Content, "关卡内自动运行")).IsChecked = true;
        Require(Strategy(tools).SelectedItem?.ToString() == "刷分", "Changing entry lost the selected strategy");
        strategy.SelectedIndex = 2;
        await Until(() => tools.RunButton.IsVisible && tools.RunButton.IsEnabled &&
            Equals(tools.RunButton.Content, "运行当前关卡"), "Current level entry did not become available");
        Click(tools.RunButton);
        await Until(() => Requests("run_tool").Count() == 3 && tools.StopButton.IsEnabled, "Current level did not start");
        var single = LastArgs("run_tool");
        Require(single["mode"]?.ToString() == "planned_run" && single["inputs"]?["strategy"]?.ToString() == "speedrun" &&
            single["inputs"]?["opening_strategy"] is null, "Current level submitted incorrect inputs");
        await session.CallAsync("test_release");
        await Until(() => !tools.StopButton.IsVisible && Requests("save_config").Any(request =>
            request["args"]?["value"]?["deep_dive"]?["strategy"]?.ToString() == "speedrun"), "Strategy was not saved");
        var reopened = new ToolsView(session);
        window.Content = reopened;
        reopened.SelectTask("consciousness_deep_dive");
        await Until(() => Controls<ComboBox>(reopened).Any(control => AutomationProperties.GetName(control) == "运行打法" &&
            control.SelectedItem?.ToString() == "速通"), "Reopening Deep Dive did not restore the saved strategy");
    }
}
