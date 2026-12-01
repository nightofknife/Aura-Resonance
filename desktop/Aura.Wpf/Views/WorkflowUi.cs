using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Threading.Tasks;

namespace Aura.Wpf;

internal static class WorkflowUi
{
    internal sealed record Choice(string Key, string Label)
    {
        public override string ToString() => Label;
    }

    internal static string Text(JsonNode? node, string fallback = "") => node switch
    {
        null => fallback,
        JsonValue value when value.TryGetValue<string>(out var text) => text,
        _ => node.ToJsonString()
    };

    internal static bool Flag(JsonNode? node, bool fallback = false) =>
        node == null ? fallback : Text(node).ToLowerInvariant() is "true" or "1";

    internal static long Int(JsonNode? node, long fallback = 0) =>
        long.TryParse(Text(node), NumberStyles.Integer, CultureInfo.InvariantCulture, out var value) ? value : fallback;

    internal static IEnumerable<JsonObject> Objects(JsonNode? node) =>
        node is JsonArray array ? array.OfType<JsonObject>() : Enumerable.Empty<JsonObject>();

    internal static IEnumerable<string> Keys(JsonNode? node) =>
        node is JsonArray array ? array.Select(x => Text(x)).Where(x => x.Length > 0) :
        Text(node).Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);

    internal static JsonArray Array(IEnumerable<string> values) =>
        new(values.Select(value => (JsonNode?)JsonValue.Create(value)).ToArray());

    internal static JsonObject Object(JsonNode? node) => node as JsonObject ?? new();
    internal static JsonObject Clone(JsonObject value) => (JsonObject)value.DeepClone();

    internal static void Merge(JsonObject target, JsonObject patch)
    {
        foreach (var (key, value) in patch)
            target[key] = value?.DeepClone();
    }

    internal static async Task<JsonObject> Config(DesktopSession session, string section) =>
        (await session.CallAsync("get_config", new { section }))["value"] as JsonObject
            ?? throw new InvalidOperationException($"无法读取 {section} 设置。");

    internal static Task<JsonObject> Save(DesktopSession session, string section, JsonObject value) =>
        session.CallAsync("save_config", new { section, value });

    internal static JsonObject Catalog(DesktopSession session, string name)
    {
        var path = Path.Combine(session.RootPath, "plans", "resonance_pc", "data", "meta", name);
        return JsonNode.Parse(File.ReadAllText(path)) as JsonObject
            ?? throw new InvalidDataException($"目录格式无效：{name}");
    }

    internal static string Pretty(JsonNode? value) =>
        value?.ToJsonString(new JsonSerializerOptions
        {
            WriteIndented = true,
            Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
        }) ?? "";

    internal static TextBlock Label(string text = "", bool heading = false)
    {
        var label = new TextBlock
        {
            Text = text, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center,
            Margin = heading ? new Thickness(0, 12, 0, 5) : new Thickness(0, 3, 0, 3)
        };
        if (heading)
        {
            label.SetResourceReference(FrameworkElement.StyleProperty, "SectionTitleStyle");
            AutomationProperties.SetHeadingLevel(label, AutomationHeadingLevel.Level2);
        }
        return label;
    }

    internal static Button Button(string text, Action click)
    {
        var button = new Button
        {
            Content = text, MinHeight = 32, Margin = new Thickness(0, 2, 6, 2),
            Padding = new Thickness(10, 4, 10, 4)
        };
        button.Click += (_, _) => click();
        return button;
    }

    internal static CheckBox Check(string text)
    {
        var check = new CheckBox
        {
            Content = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap },
            MinHeight = 32, Margin = new Thickness(0, 2, 0, 2), VerticalContentAlignment = VerticalAlignment.Center
        };
        AutomationProperties.SetName(check, text);
        return check;
    }

    internal static ComboBox Combo(IEnumerable<Choice> choices) => new()
    {
        ItemsSource = choices, SelectedValuePath = nameof(Choice.Key), MinWidth = 78, MinHeight = 32,
        SelectedIndex = 0, VerticalContentAlignment = VerticalAlignment.Center
    };

    internal static ComboBox Combo(params (string Key, string Label)[] choices) =>
        Combo(choices.Select(x => new Choice(x.Key, x.Label)).ToArray());

    internal static TextBox Field(string text = "") => new()
    {
        Text = text, MinWidth = 78, MinHeight = 32, Padding = new Thickness(6, 3, 6, 3), VerticalContentAlignment = VerticalAlignment.Center
    };

    internal static Grid Row(Panel parent, string title, FrameworkElement field)
    {
        var row = new Grid { Margin = new Thickness(0, 3, 0, 3) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(146) });
        row.ColumnDefinitions.Add(new ColumnDefinition());
        var label = Label(title);
        label.Margin = new Thickness(0, 3, 10, 3);
        row.Children.Add(label);
        Grid.SetColumn(field, 1);
        row.Children.Add(field);
        AutomationProperties.SetLabeledBy(field, label);
        parent.Children.Add(row);
        return row;
    }

    internal static ScrollViewer Scroll(UIElement content) => new()
    {
        Content = content, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
        HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, PanningMode = PanningMode.VerticalOnly
    };

    internal static StackPanel Tab(TabControl tabs, string title)
    {
        var panel = new StackPanel { Margin = new Thickness(2, 2, 8, 8) };
        tabs.Items.Add(new TabItem { Header = title, Content = Scroll(panel) });
        return panel;
    }

    internal static void Visible(UIElement element, bool visible) =>
        element.Visibility = visible ? Visibility.Visible : Visibility.Collapsed;

    internal static Window EditorWindow(DependencyObject parent, string title, double width, double height)
    {
        var window = new Window
        {
            Owner = Window.GetWindow(parent), Title = title, MinWidth = 420, MinHeight = 330,
            Width = Math.Min(width, SystemParameters.WorkArea.Width),
            Height = Math.Min(height, SystemParameters.WorkArea.Height),
            ShowInTaskbar = false, WindowStartupLocation = WindowStartupLocation.CenterOwner
        };
        window.SetResourceReference(Window.BackgroundProperty, "AppBackgroundBrush");
        window.SetResourceReference(Window.ForegroundProperty, "ForegroundBrush");
        AutomationProperties.SetIsDialog(window, true);
        return window;
    }

    internal static void Error(DependencyObject parent, string title, Exception error)
    {
        if (Window.GetWindow(parent) is { } owner)
            MessageBox.Show(owner, error.Message, title, MessageBoxButton.OK, MessageBoxImage.Warning);
        else
            MessageBox.Show(error.Message, title, MessageBoxButton.OK, MessageBoxImage.Warning);
    }

    internal static DependencyObject? Parent(DependencyObject child) =>
        child is Visual or System.Windows.Media.Media3D.Visual3D
            ? VisualTreeHelper.GetParent(child)
            : LogicalTreeHelper.GetParent(child);

    internal static void Reorder<T>(ListBox list, Action<int, int> move, Func<bool>? enabled = null)
    {
        Point origin = default;
        var source = -1;
        list.AllowDrop = true;
        list.PreviewMouseLeftButtonDown += (_, e) =>
        {
            origin = e.GetPosition(list);
            source = Item(e.OriginalSource as DependencyObject, pickingUp: true) is { } row
                ? list.ItemContainerGenerator.IndexFromContainer(row) : -1;
        };
        list.PreviewMouseMove += (_, e) =>
        {
            if (e.LeftButton != MouseButtonState.Pressed || source < 0 || !list.IsEnabled || enabled?.Invoke() == false) return;
            var point = e.GetPosition(list);
            if (Math.Abs(point.X - origin.X) < SystemParameters.MinimumHorizontalDragDistance &&
                Math.Abs(point.Y - origin.Y) < SystemParameters.MinimumVerticalDragDistance) return;
            var start = source;
            source = -1;
            DragDrop.DoDragDrop(list, new DataObject(typeof(T), start), DragDropEffects.Move);
        };
        list.DragOver += (_, e) =>
        {
            e.Effects = e.Data.GetDataPresent(typeof(T)) && enabled?.Invoke() != false ? DragDropEffects.Move : DragDropEffects.None;
            e.Handled = true;
        };
        list.Drop += (_, e) =>
        {
            if (enabled?.Invoke() == false || e.Data.GetData(typeof(T)) is not int start) return;
            var insertion = list.Items.Count;
            if (Item(e.OriginalSource as DependencyObject, pickingUp: false) is { } row)
            {
                insertion = list.ItemContainerGenerator.IndexFromContainer(row);
                if (e.GetPosition(row).Y >= row.ActualHeight / 2) insertion++;
            }
            var target = insertion > start ? insertion - 1 : insertion;
            if (target >= 0 && target < list.Items.Count && start != target) move(start, target);
            e.Handled = true;
        };

        ListBoxItem? Item(DependencyObject? element, bool pickingUp)
        {
            for (; element != null && element != list; element = Parent(element))
            {
                if (pickingUp && element is (CheckBox or TextBox or System.Windows.Controls.Button)) return null;
                if (element is ListBoxItem item) return item;
            }
            return null;
        }
    }
}
