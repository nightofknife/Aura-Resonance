using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Aura.Wpf;

internal static partial class Program
{
    private static async Task CheckWitches(Window window, DesktopSession session)
    {
        var tools = new ToolsView(session);
        window.Content = tools;
        tools.SelectTask("witches");
        await Until(() => tools.RunButton.IsVisible && tools.RunButton.IsEnabled, "Witches was unavailable");
        Require(Equals(tools.RunButton.Content, "读取当前状态"), "Witches did not start in inspect mode");
        var before = Requests("run_tool").Count();
        Click(tools.RunButton);
        await Until(() => tools.StopButton.IsEnabled && Requests("run_tool").Count() == before + 1, "Inspection did not start");
        var inspect = LastArgs("run_tool");
        Require(inspect["mode"]?.ToString() == "inspect" && inspect["inputs"]!.AsObject().Count == 0,
            "Inspection sent parade inputs");
        await session.CallAsync("test_release", new { business = new { witches = new { status = "completed" } } });
        await Until(() => !tools.StopButton.IsVisible && tools.RunButton.IsEnabled, "Inspection did not finish");

        TextBox SelectParade(ToolsView view)
        {
            Controls<RadioButton>(view.ModeBar).Single(b => Equals(b.Content, "奇妙巡游")).IsChecked = true;
            window.UpdateLayout();
            return Controls<TextBox>(view.EditorHost).Single(box => AutomationProperties.GetName(box) == "巡游局数");
        }
        var count = SelectParade(tools);
        Require(count.IsVisible && count.Text == "1", "A new configuration must default to one parade");
        count.Text = "0";
        Require(!tools.RunButton.IsEnabled, "A zero run count allowed a new parade");
        Controls<RadioButton>(tools.EditorHost).Single(b => Equals(b.Content, "节省精力")).IsChecked = true;
        Require(!tools.RunButton.IsEnabled, "Changing a preset bypassed count validation");
        count.Text = "2";
        Controls<RadioButton>(tools.EditorHost).Single(b => Equals(b.Content, "智能均衡")).IsChecked = true;
        Controls<RadioButton>(tools.EditorHost).Single(b => Equals(b.Content, "节省精力")).IsChecked = true;
        Click(tools.RunButton);
        await Until(() => tools.StopButton.IsEnabled && Requests("run_tool").Count() == before + 2, "Parade did not start");
        var request = LastArgs("run_tool");
        Require(request["mode"]?.ToString() == "run" && request["inputs"]?["run_count"]?.GetValue<int>() == 2 &&
            request["inputs"]?["preset"]?.ToString() == "energy", "Changing presets reset the requested run count");

        object Sample(int sequence, int index, int done) => new
        {
            sequence, run_index = index, run_count = 2, completed_runs = done, parade = new { preset_name = "节省精力" },
            status = done == 2 ? "completed" : "running", message = $"第 {index}/2 局"
        };
        await session.CallAsync("test_witches_progress", new { sample = Sample(1, 1, 0) });
        await Until(() => tools.MeterText.IsVisible && tools.MeterText.Text.Contains("0 / 2"), "Missing parade meter");
        var follow = Controls<CheckBox>(tools.ResultHost).Single(box => Equals(box.Content, "跟随决策"));
        follow.IsChecked = false;
        await session.CallAsync("test_witches_progress", new { sample = Sample(2, 2, 1) });
        await Until(() => tools.MeterText.Text.Contains("1 / 2") && follow.IsChecked == true, "Next parade retained the old review");
        await session.CallAsync("test_release", new { business = new { witches = Sample(3, 2, 2) } });
        await Until(() => !tools.StopButton.IsVisible && tools.MeterText.Text.Contains("2 / 2"), "Missing completed parade count");
        Require(!tools.RunButton.IsVisible, "Parade report allowed an accidental restart");

        var reopened = new ToolsView(session);
        window.Content = reopened;
        reopened.SelectTask("witches");
        await Until(() => reopened.RunButton.IsEnabled && Equals(reopened.RunButton.Content, "读取当前状态"),
            "Reopening Witches unexpectedly re-armed the parade");
        Require(SelectParade(reopened).Text == "2" &&
            Controls<RadioButton>(reopened.EditorHost).Any(b => Equals(b.Content, "节省精力") && b.IsChecked == true),
            "Restoring the run count changed the saved preset");
    }
}
