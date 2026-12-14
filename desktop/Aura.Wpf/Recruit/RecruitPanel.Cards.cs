using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using Microsoft.Win32;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed partial class RecruitPanel
{
    private ImageSource? AvatarImage(RecruitData data)
    {
        if (data.Avatar.Id.Length == 0 || !data.Avatar.Id.All(char.IsAsciiDigit)) return null;
        var path = Path.Combine(_root, "user-data", "recruit-avatars", data.Avatar.Id + ".png");
        if (!File.Exists(path)) return null;
        try
        {
            using var stream = File.OpenRead(path);
            var bitmap = BitmapFrame.Create(stream, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            bitmap.Freeze();
            return bitmap;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or NotSupportedException or ArgumentException)
        {
            return null;
        }
    }

    private FrameworkElement TitlePanel(RecruitData data, RecruitSummary summary, RecruitAward award)
    {
        var content = Stack();
        var header = new DockPanel();
        var photo = AvatarImage(data);
        if (photo is not null)
        {
            var icon = new Image { Source = photo, Width = 50, Height = 50, Margin = new Thickness(0, 0, 12, 0) };
            AutomationProperties.SetName(icon, data.Avatar.Name);
            header.Children.Add(icon);
        }
        var details = Stack();
        var name = (award.Foil ? "✦ " : "") + (award.Rank.Length > 0 ? award.Rank + "  ·  " : "") + award.Title;
        details.Children.Add(Heading(name));
        details.Children.Add(Text(award.Quote));
        header.Children.Add(details);
        content.Children.Add(header);
        if (award.Category != "rank" || award.Rank == "SP") content.Children.Add(Text(award.Rule));
        content.Children.Add(Caption(award.Note));
        var buttons = Buttons();
        var fallback = Check("使用默认头像", photo is null);
        fallback.IsEnabled = photo is not null;
        var generate = Button(award.Unlocked ? "生成并复制分享图" : "预览样卡",
            () => Guard(() => Preview(summary, award, fallback.IsChecked == true ? null : photo)));
        buttons.Children.Add(generate);
        buttons.Children.Add(fallback);
        content.Children.Add(buttons);
        if (photo is null) content.Children.Add(Caption("本机暂无头像缓存，分享图使用默认列车长。"));
        return Group("", content);
    }

    private FrameworkElement Collection(RecruitData data, RecruitSummary summary)
    {
        var content = Stack();
        var filters = Buttons();
        var categories = Choice(new Option<string>[] {
            new("earned", "已解锁"), new("all", "全部称号"), new("foil", "✦ 闪光款"),
            new("rank", "综合与特别款"), new("ten", "十连"), new("streak", "连出"),
            new("pity", "保底"), new("up", "歪池"), new("rail", "铁路"), new("secret", "彩蛋")
        }, summary.Awards.Any(a => a.Unlocked) ? "earned" : "all");
        var picker = new ComboBox { MinHeight = 34, MaxWidth = 335, MinWidth = 205, Margin = new Thickness(6, 2, 0, 2) };
        AutomationProperties.SetName(categories, "称号分类");
        AutomationProperties.SetName(picker, "选择称号");
        filters.Children.Add(categories);
        filters.Children.Add(picker);
        content.Children.Add(filters);
        var detail = new ContentControl { HorizontalContentAlignment = HorizontalAlignment.Stretch };
        content.Children.Add(detail);
        content.Children.Add(Caption("按当前档案评定。闪光款在预览中有扫光效果，PNG 保留静态镭射效果。未解锁的称号仅供预览。"));
        void Filter()
        {
            var category = Pick<string>(categories);
            picker.ItemsSource = summary.Awards.Where(a => category switch
            {
                "earned" => a.Unlocked, "all" => true, "foil" => a.Foil, _ => category == a.Category
            }).OrderByDescending(a => a.Unlocked)
              .Select(a => new Option<RecruitAward>(a, (a.Foil ? "✦ " : "") + a.Title + (a.Unlocked ? "" : " · 未解锁"))).ToArray();
            picker.SelectedIndex = picker.Items.Count > 0 ? 0 : -1;
            if (picker.SelectedIndex < 0) detail.Content = Caption("当前分类暂无已解锁的称号。");
        }
        picker.SelectionChanged += (_, _) =>
        {
            if (picker.SelectedItem is Option<RecruitAward> selected)
                detail.Content = TitlePanel(data, summary, selected.Value);
        };
        categories.SelectionChanged += (_, _) => Filter();
        Filter();
        return content;
    }

    private void Preview(RecruitSummary summary, RecruitAward award, ImageSource? photo)
    {
        var image = RecruitCardRenderer.Render(award, summary.Total, summary.Five, photo,
            award.Unlocked ? "已收录记录" : "未解锁 · 样卡");
        var dialog = Dialog(_view, award.Title + (award.Foil ? " · 闪光款" : ""), 585, 805, 350, 428);
        var panel = new DockPanel { Margin = new Thickness(14) };
        var footer = Stack();
        DockPanel.SetDock(footer, Dock.Bottom);
        panel.Children.Add(footer);
        var buttons = Buttons();
        var message = Caption();
        void Copy()
        {
            try
            {
                Clipboard.SetImage(image);
                LiveText(message, "已复制，可直接粘贴到聊天窗口。");
            }
            catch (Exception) { LiveText(message, "系统剪贴板忙，请重试或保存图片。"); }
        }
        if (award.Unlocked)
        {
            buttons.Children.Add(Button("复制图片", Copy));
            buttons.Children.Add(Button("保存 PNG", () =>
            {
                var picker = new SaveFileDialog
                {
                    Title = "保存称号卡", FileName = $"Aura-{award.Title}.png",
                    DefaultExt = ".png", Filter = "PNG 图片 (*.png)|*.png", OverwritePrompt = true
                };
                if (picker.ShowDialog(dialog) != true) return;
                try
                {
                    RecruitCardRenderer.SavePng(image, picker.FileName);
                    LiveText(message, "图片已保存。");
                }
                catch (Exception e) { LiveText(message, "保存失败，" + e.Message); }
            }));
            Copy();
        }
        else message.Text = "仅预览，当前记录尚未解锁此称号。";
        buttons.Children.Add(Button("关闭", dialog.Close));
        footer.Children.Add(buttons);
        footer.Children.Add(message);
        var visual = new Grid { ClipToBounds = true, Margin = new Thickness(0, 0, 0, 10) };
        var picture = new Image { Source = image, Stretch = Stretch.Uniform };
        visual.Children.Add(picture);
        if (award.Foil && SystemParameters.ClientAreaAnimation)
        {
            var gradient = new LinearGradientBrush
            {
                StartPoint = new Point(0, 0.3), EndPoint = new Point(1, 0.7),
                GradientStops = new GradientStopCollection
                {
                    new(Colors.Transparent, .35), new(Color.FromArgb(90, 230, 254, 255), .5),
                    new(Colors.Transparent, .65)
                }
            };
            var slide = new TranslateTransform();
            gradient.RelativeTransform = slide;
            var sweep = new Border { Background = gradient, IsHitTestVisible = false };
            visual.Children.Add(sweep);
            visual.SizeChanged += (_, _) =>
            {
                sweep.Width = Math.Min(visual.ActualWidth, visual.ActualHeight * .75);
                sweep.Height = sweep.Width / .75;
            };
            slide.BeginAnimation(TranslateTransform.XProperty, new DoubleAnimation(-1.5, 1.5, TimeSpan.FromSeconds(3.2))
                { RepeatBehavior = RepeatBehavior.Forever });
            dialog.Closed += (_, _) => slide.BeginAnimation(TranslateTransform.XProperty, null);
        }
        panel.Children.Add(visual);
        dialog.Content = panel;
        dialog.ShowDialog();
    }
}
