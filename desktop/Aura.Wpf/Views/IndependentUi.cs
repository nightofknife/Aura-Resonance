using System;
using System.Collections.Generic;
using System.Data;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Input;

namespace Aura.Wpf;

internal static class IndependentUi
{
    internal static JsonNode? Get(JsonNode? parent, string key) => (parent as JsonObject)?[key];

    internal static string Str(JsonNode? value) =>
        value is JsonValue scalar && scalar.TryGetValue<string>(out var text) ? text : value?.ToJsonString() ?? "";

    internal static string Field(JsonNode? value, string key) => Str(Get(value, key));

    internal static string First(params string[] values) =>
        values.FirstOrDefault(value => !string.IsNullOrWhiteSpace(value)) ?? "";

    internal static string Display(JsonNode? value) => First(Str(value), "—");

    internal static int? Int(JsonNode? value) =>
        int.TryParse(Str(value), NumberStyles.Integer, CultureInfo.InvariantCulture, out var number) ? number : null;

    internal static double? Number(JsonNode? value) =>
        double.TryParse(Str(value), NumberStyles.Float, CultureInfo.InvariantCulture, out var number) &&
        double.IsFinite(number) ? number : null;

    internal static bool? Bool(JsonNode? value) => Str(value).Trim().ToLowerInvariant() switch
    {
        "true" or "1" or "yes" or "on" => true,
        "false" or "0" or "no" or "off" => false,
        _ => null
    };

    internal static IEnumerable<JsonNode?> Entries(JsonNode? value) =>
        value is JsonArray array ? array : Enumerable.Empty<JsonNode?>();

    internal static IEnumerable<JsonObject> Objects(JsonNode? value) => Entries(value).OfType<JsonObject>();

    internal static JsonArray ArrayOf(IEnumerable<string> values) =>
        new(values.Select(value => (JsonNode?)JsonValue.Create(value)).ToArray());

    internal static JsonArray ArrayOf(IEnumerable<int> values) =>
        new(values.Select(value => (JsonNode?)JsonValue.Create(value)).ToArray());

    internal static void Merge(JsonObject destination, JsonObject source)
    {
        foreach (var (key, value) in source)
            destination[key] = value?.DeepClone();
    }

    internal static string Timestamp(JsonNode? value) =>
        DateTimeOffset.TryParse(Str(value), CultureInfo.InvariantCulture, DateTimeStyles.AssumeLocal, out var timestamp)
            ? timestamp.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.CurrentCulture)
            : First(Str(value), "从未更新");

    internal static string NumericText(JsonNode? value) =>
        Number(value) is { } number ? number.ToString("#,0.####", CultureInfo.CurrentCulture) : Display(value);

    internal static JsonObject ReadCatalog(string root, string relative) =>
        JsonNode.Parse(File.ReadAllText(Path.Combine(root, "plans", "resonance_pc", relative))) as JsonObject
        ?? throw new InvalidDataException("目录格式错误：" + relative);

    internal static StackPanel Stack() => new();

    internal static WrapPanel Buttons() => new() { Margin = new Thickness(0, 1, 0, 5) };

    internal static TextBlock Text(string value = "", bool bold = false) => new()
    {
        Text = value,
        TextWrapping = TextWrapping.Wrap,
        FontWeight = bold ? FontWeights.SemiBold : FontWeights.Normal,
        Margin = new Thickness(0, 0, 0, 5)
    };

    internal static TextBlock Heading(string title)
    {
        var heading = Text(title, true);
        heading.SetResourceReference(FrameworkElement.StyleProperty, "SectionTitleStyle");
        AutomationProperties.SetHeadingLevel(heading, AutomationHeadingLevel.Level3);
        return heading;
    }

    internal static TextBlock Caption(string value = "")
    {
        var caption = Text(value);
        caption.SetResourceReference(FrameworkElement.StyleProperty, "CaptionStyle");
        return caption;
    }

    internal static void LiveText(TextBlock target, string text)
    {
        if (target.Text == text)
            return;
        target.Text = text;
        if (target.IsVisible)
            FrameworkElementAutomationPeer.FromElement(target)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    internal static Button Button(string label, Action? action = null)
    {
        var button = new Button
        {
            Content = label,
            MinHeight = 34,
            Padding = new Thickness(9, 3, 9, 3),
            Margin = new Thickness(0, 2, 6, 2)
        };
        button.SetResourceReference(FrameworkElement.StyleProperty, "QuietButtonStyle");
        if (action is not null)
            button.Click += (_, _) => action();
        return button;
    }

    internal static Button AsyncButton(string label, Func<System.Threading.Tasks.Task> action)
    {
        var button = Button(label);
        button.Click += async (_, _) => await action();
        return button;
    }

    internal static CheckBox Check(string label, bool value = false) => new()
    {
        Content = label,
        IsChecked = value,
        MinHeight = 32,
        Margin = new Thickness(0, 0, 10, 0),
        VerticalContentAlignment = VerticalAlignment.Center
    };

    internal sealed record Option<T>(T Value, string Label)
    {
        public override string ToString() => Label;
    }

    internal static ComboBox Choice<T>(IEnumerable<Option<T>> options, T initial)
    {
        var combo = new ComboBox { ItemsSource = options.ToArray(), MinWidth = 115, MinHeight = 34, Margin = new Thickness(0, 2, 0, 2) };
        combo.SelectedItem = combo.Items.Cast<Option<T>>().FirstOrDefault(option => EqualityComparer<T>.Default.Equals(option.Value, initial));
        if (combo.SelectedIndex < 0 && combo.Items.Count > 0)
            combo.SelectedIndex = 0;
        return combo;
    }

    internal static T Pick<T>(ComboBox combo) => combo.SelectedItem is Option<T> option
        ? option.Value : throw new InvalidOperationException("请先选择一项。");

    internal static Border Group(string title, UIElement content)
    {
        var body = Stack();
        if (!string.IsNullOrEmpty(title))
            body.Children.Add(Heading(title));
        body.Children.Add(content);
        var section = new Border { Padding = new Thickness(10), Margin = new Thickness(0, 3, 0, 6), Child = body };
        section.SetResourceReference(FrameworkElement.StyleProperty, "PanelStyle");
        section.SetResourceReference(Border.BackgroundProperty, "FieldBrush");
        return section;
    }

    internal static void Row(Panel parent, string label, FrameworkElement control)
    {
        var row = new Grid { Margin = new Thickness(0, 1, 0, 4) };
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(2, GridUnitType.Star), MaxWidth = 230 });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(3, GridUnitType.Star) });
        var caption = Text(label);
        caption.VerticalAlignment = VerticalAlignment.Center;
        caption.Margin = new Thickness(0, 0, 9, 0);
        AutomationProperties.SetName(control, label);
        AutomationProperties.SetLabeledBy(control, caption);
        if (control is TextBox textBox)
            textBox.MinHeight = Math.Max(34, textBox.MinHeight);
        row.Children.Add(caption);
        Grid.SetColumn(control, 1);
        row.Children.Add(control);
        parent.Children.Add(row);
    }

    internal static ScrollViewer Scroll(UIElement child) => new()
    {
        Content = child,
        VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
        HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
        Padding = new Thickness(0, 0, 4, 0)
    };

    internal static Window Dialog(FrameworkElement element, string title, double width, double height,
        double minWidth, double minHeight)
    {
        var owner = Window.GetWindow(element);
        var workArea = SystemParameters.WorkArea;
        var availableWidth = owner is { ActualWidth: > 0 } ? Math.Min(owner.ActualWidth, workArea.Width) : workArea.Width;
        var availableHeight = owner is { ActualHeight: > 0 } ? Math.Min(owner.ActualHeight, workArea.Height) : workArea.Height;
        var window = new Window
        {
            Title = title, Owner = owner, ShowInTaskbar = false,
            WindowStartupLocation = owner is null ? WindowStartupLocation.CenterScreen : WindowStartupLocation.CenterOwner,
            Width = Math.Clamp(availableWidth - 40, minWidth, width),
            Height = Math.Clamp(availableHeight - 40, minHeight, height),
            MinWidth = minWidth, MinHeight = minHeight
        };
        window.SetResourceReference(Control.BackgroundProperty, "AppBackgroundBrush");
        window.SetResourceReference(Control.ForegroundProperty, "ForegroundBrush");
        return window;
    }

    internal static void Facts(Panel parent, IEnumerable<(string Label, string Value)> values)
    {
        foreach (var (label, value) in values.Where(pair => !string.IsNullOrWhiteSpace(pair.Value)))
            parent.Children.Add(Text(label.Length == 0 ? value : $"{label}：{value}"));
    }

    internal static IEnumerable<(string Label, string Value)> Fields(JsonNode? payload, params (string Key, string Label)[] fields) =>
        fields.Select(field => (field.Label, Field(payload, field.Key)));

    internal static DataGrid Table(string[] headers, IEnumerable<string[]> rows, double maxHeight = 330)
    {
        var table = new DataTable { Locale = CultureInfo.InvariantCulture };
        var grid = new DataGrid
        {
            AutoGenerateColumns = false,
            IsReadOnly = true,
            CanUserAddRows = false,
            CanUserDeleteRows = false,
            HeadersVisibility = DataGridHeadersVisibility.Column,
            SelectionMode = DataGridSelectionMode.Single,
            MinRowHeight = 32,
            MaxHeight = maxHeight,
            ItemsSource = table.DefaultView,
            Margin = new Thickness(0, 2, 0, 6)
        };
        AutomationProperties.SetName(grid, headers[0]);
        var headerTemplate = (DataTemplate)grid.FindResource("TableColumnHeaderTemplate");
        var cellStyle = new Style(typeof(TextBlock), DataGridTextColumn.DefaultElementStyle);
        cellStyle.Setters.Add(new Setter(TextBlock.TextWrappingProperty, TextWrapping.Wrap));
        for (var index = 0; index < headers.Length; index++)
        {
            var key = "Column" + index;
            table.Columns.Add(key);
            grid.Columns.Add(new DataGridTextColumn
            {
                Header = headers[index],
                HeaderTemplate = headerTemplate,
                Binding = new Binding(key),
                ElementStyle = cellStyle,
                MinWidth = 58,
                Width = new DataGridLength(index == 0 ? 1.6 : 1, DataGridLengthUnitType.Star)
            });
        }

        foreach (var row in rows)
            table.Rows.Add(row.Cast<object>().ToArray());
        return grid;
    }

    internal sealed class IntegerBox : DockPanel
    {
        private readonly TextBox _text;
        private readonly int _minimum;
        private readonly int _maximum;
        private readonly string _label;

        internal IntegerBox(string label, int minimum, int maximum, int value)
        {
            _label = label;
            _minimum = minimum;
            _maximum = maximum;
            var controls = new StackPanel { Orientation = Orientation.Horizontal };
            var minus = Button("−", () => Step(-1));
            var plus = Button("+", () => Step(1));
            AutomationProperties.SetName(minus, "减少" + label);
            AutomationProperties.SetName(plus, "增加" + label);
            KeyboardNavigation.SetTabNavigation(this, KeyboardNavigationMode.Local);
            KeyboardNavigation.SetTabIndex(minus, 1);
            KeyboardNavigation.SetTabIndex(plus, 2);
            controls.Children.Add(minus);
            controls.Children.Add(plus);
            SetDock(controls, Dock.Right);
            Children.Add(controls);
            _text = new TextBox
            {
                Text = Math.Clamp(value, minimum, maximum).ToString(CultureInfo.InvariantCulture),
                MinWidth = 45,
                MinHeight = 34,
                VerticalContentAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 2, 3, 2)
            };
            AutomationProperties.SetName(_text, label);
            KeyboardNavigation.SetTabIndex(_text, 0);
            Children.Add(_text);
            _text.TextChanged += (_, _) => Changed?.Invoke();
        }

        internal event Action? Changed;

        internal int Value => int.TryParse(_text.Text, NumberStyles.Integer, CultureInfo.InvariantCulture, out var value)
            && value >= _minimum && value <= _maximum
            ? value : throw new InvalidOperationException($"{_label}必须是 {_minimum}～{_maximum} 的整数。");

        private void Step(int direction)
        {
            var current = int.TryParse(_text.Text, out var value) ? value : _minimum;
            _text.Text = Math.Clamp((long)current + direction, _minimum, _maximum).ToString(CultureInfo.InvariantCulture);
        }
    }
}
