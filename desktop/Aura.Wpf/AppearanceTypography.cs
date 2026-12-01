using System.Globalization;
using System.Windows;
using System.Windows.Controls;

namespace Aura.Wpf;

internal static class AppearanceTypography
{
    private const int DefaultBodySize = 14;
    internal const string BodySizeResourceKey = "Aura.FontSize.14";

    // Each key records the original size of its text role at the 14 DIP baseline.
    // The larger values also include the line bounds for two-line route labels.
    private static readonly int[] BaselineSizes = [11, 12, 13, 14, 15, 16, 17, 19, 20, 21, 22, 26, 30, 34];

    internal static void Apply(int bodySize)
    {
        if (bodySize is not (12 or 14 or 16 or 18))
            bodySize = DefaultBodySize;

        var resources = Application.Current.Resources;
        foreach (int baselineSize in BaselineSizes)
            resources[SizeResourceKey(baselineSize)] = baselineSize * bodySize / (double)DefaultBodySize;
    }

    internal static string SizeResourceKey(int baselineSize) =>
        "Aura.FontSize." + baselineSize.ToString(CultureInfo.InvariantCulture);

    internal static void UseSize(TextBlock text, int baselineSize) =>
        text.SetResourceReference(TextBlock.FontSizeProperty, SizeResourceKey(baselineSize));
}
