using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Aura.Wpf;

internal static partial class Program
{
    private const int RecordingFps = 25;

    private sealed record Beat(string Stage, string State, int Frames, string Key = "", string OperationState = "",
        bool FirstVisible = false)
    {
        internal bool Matches(JsonObject message)
        {
            if (message["event"]?.ToString() != "progress" ||
                message["data"]?["payload"] is not JsonObject payload ||
                payload["schema"]?.ToString() != "resonance_pc.trade_progress.v1" ||
                payload["stage"]?.ToString() != Stage || payload["state"]?.ToString() != State)
                return false;
            var op = payload["data"]?["operation"];
            return (op?["key"]?.ToString() ?? "") == Key && (op?["state"]?.ToString() ?? "") == OperationState;
        }
    }

    private sealed record Clip(string Name, double WindowHeight, Beat[] Beats, bool Reveal = false);

    private static void RecordFreight(string trace, DirectoryInfo media, bool reveal)
    {
        var packets = File.ReadLines(trace).Select(line => JsonNode.Parse(line)!.AsObject()).ToList();
        if (reveal)
        {
            var entrance = new Clip("freight-step-reveal", 592, [
                new("preparation", "visible", 43, FirstVisible: true), new("passenger_startup", "started", 19),
                new("market", "started", 22), new("planning", "started", 17),
                new("planning", "completed", 32), new("city_trade", "progress", 23, "city_trade.return", "completed"),
                new("passenger_planning", "completed", 23),
                new("passenger_recruit", "started", 45), new("passenger_recruit", "submitted", 16),
                new("passenger_recruit", "completed", 32)
            ], Reveal: true);
            RecordClip(entrance, packets, media);
            return;
        }
        Clip market = new("market-planning", 489, [
            new("city", "completed", 13), new("market", "started", 40), new("market", "completed", 24),
            new("planning", "started", 41), new("planning", "completed", 54)
        ]);
        Clip passenger = new("passenger-settlement", 570, [
            new("passenger_recruit", "started", 29), new("passenger_recruit", "submitted", 38),
            new("passenger_recruit", "completed", 52), new("travel", "started", 17),
            new("travel", "progress", 14, "travel.destination", "started"),
            new("travel", "progress", 13, "travel.destination", "completed"),
            new("travel", "progress", 17, "travel.departure_confirming", "started"),
            new("travel", "progress", 18, "travel.departure_confirming", "progress"),
            new("travel", "progress", 16, "travel.wait_arrival", "started"),
            new("travel", "progress", 45, "travel.road_visible", "completed"),
            new("travel", "progress", 26, "travel.wait_arrival", "completed"),
            new("arrival", "completed", 26), new("passenger_settlement", "started", 28),
            new("passenger_settlement", "completed", 60)
        ]);
        foreach (var clip in new[] { market, passenger }) RecordClip(clip, packets, media);
    }

    private static void RecordClip(Clip clip, List<JsonObject> packets, DirectoryInfo media)
    {
        var session = new DesktopSession(Directory.GetCurrentDirectory(), Dispatcher.CurrentDispatcher);
        var errors = new List<string>();
        session.ErrorReported += (source, error) => errors.Add(source + " " + error.Message);
        var model = new RunStatusModel(session, new WorkflowView(session), new ToolsView(session));
        var page = new RuntimeStatusView(model, session);
        var tree = (ProgressTreeView)page.FreightHost.Content;
        var window = new Window { Content = page, Width = clip.Reveal ? 1340 : 1150, Height = clip.WindowHeight, Left = -20000, Top = -20000,
            WindowStyle = WindowStyle.None, ShowInTaskbar = false, ShowActivated = false };
        var publish = typeof(DesktopSession).GetMethod("Publish", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var work = Directory.CreateDirectory(Path.Combine(media.Parent!.FullName, "recording-frames", clip.Name));
        var samples = new List<object>();
        var marks = new List<object>();
        var entrances = new List<object>();
        int cursor = 0, frame = 0;
        FrameSequence? sequence = null;
        try
        {
            window.Show();
            foreach (var beat in clip.Beats)
            {
                // Publish every intervening envelope in order. Hold only when an observed business event matches.
                int index;
                if (beat.FirstVisible)
                {
                    // Do not settle the initial tree: the first section appears before the business task-start packet.
                    do
                    {
                        Require(cursor < packets.Count, "no preparation row in this replay");
                        index = cursor++;
                        publish.Invoke(session, [packets[index]]);
                        Pump();
                    } while (!page.FreightHost.IsVisible || FreightCard(tree, Preparation + "/target") == null);
                    window.UpdateLayout();
                }
                else
                {
                    index = packets.FindIndex(cursor, beat.Matches);
                    Require(index >= cursor, $"missing replay event: {beat}");
                    while (cursor <= index) { publish.Invoke(session, [packets[cursor++]]); Pump(); }
                }
                if (sequence == null)
                {
                    if (!beat.FirstVisible) SettleLayout(window);
                    Require(page.FreightHost.IsVisible, "the freight tree was not shown by the runtime page");
                    sequence = new FrameSequence(page.FreightHost, work);
                }
                var startFrame = frame;
                var surfaces = clip.Reveal ? RevealSurfaces(tree) : [];
                var timer = Stopwatch.StartNew();
                for (int i = 0; i < beat.Frames; i++)
                {
                    while (timer.Elapsed.TotalSeconds < (double)i / RecordingFps)
                    {
                        Pump();
                        Thread.Sleep(1);
                    }
                    Pump();
                    window.UpdateLayout();
                    sequence.Capture(frame);
                    foreach (var (id, owner, surface) in surfaces)
                    {
                        var local = Bounds(surface, owner);
                        var onScreen = Bounds(surface, page.FreightHost);
                        entrances.Add(new { frame, id, opacity = Math.Round(surface.Opacity, 3),
                            dx = Math.Round(local.X, 1), dy = Math.Round(local.Y, 1),
                            x = Math.Round(onScreen.X, 1), y = Math.Round(onScreen.Y, 1),
                            w = Math.Round(onScreen.Width, 1), h = Math.Round(onScreen.Height, 1) });
                    }
                    samples.Add(new { frame, ms = Math.Round(timer.Elapsed.TotalMilliseconds, 1),
                        x = Math.Round(tree.Diagram.HorizontalOffset, 2), y = Math.Round(tree.Diagram.VerticalOffset, 2) });
                    frame++;
                }
                var snapshot = model.Current.Freight?.TreeSnapshot(model.Current.State)
                    ?? throw new InvalidOperationException("missing freight evidence");
                var node = Flatten(snapshot.Nodes).Single(n => n.Id == snapshot.ActiveNodeId);
                var card = RequiredCard(tree, node.Id);
                var bounds = Bounds(card, page.FreightHost);
                bool inFrame = sequence.Area.Contains(bounds);
                // Quick events can interrupt a camera move. At reading stops, the active card must be fully visible.
                if (beat.Frames >= RecordingFps * 1.2)
                    Require(inFrame, $"active card escaped the fixed crop at {beat.Stage}/{beat.State}: {bounds}");
                string Caption(string key) => tree.FindName(key) is TextBlock { IsVisible: true } t ? t.Text : "";
                marks.Add(new { beat.Stage, beat.State, beat.Key, beat.OperationState, line = index + 1, startFrame,
                    endFrame = frame, id = node.Id, node.Label, node.Detail, displayed = tree.PathCaption.Text,
                    context = Caption("FreightContextCaption"), evidence = Caption("FreightEvidenceCaption"),
                    details = Caption("FreightDetailCaption"), next = Caption("NextCaption"), inFrame });
            }
            Require(errors.Count == 0, string.Join(Environment.NewLine, errors));
            var manifest = sequence!.Finish(frame);
            File.WriteAllText(Path.Combine(work.FullName, "capture.json"), JsonSerializer.Serialize(new {
                fps = RecordingFps, samples, marks, entrances, uniqueFrames = sequence.UniqueFrames,
                width = sequence.Width, height = sequence.Height
            }));
            window.Close();
            EncodeClip(manifest, Path.Combine(media.FullName, clip.Name));
            Console.WriteLine($"{clip.Name}: {frame} samples at {RecordingFps} fps; {sequence.UniqueFrames} distinct images.");
        }
        finally
        {
            sequence?.WaitForImages();
            if (window.IsVisible) window.Close();
        }

    }

    private static List<(string Id, ContentControl Card, FrameworkElement Surface)> RevealSurfaces(ProgressTreeView tree)
    {
        const string prefix = "FreightProgressNode-";
        var result = new List<(string, ContentControl, FrameworkElement)>();
        foreach (var card in Elements(tree.Diagram).OfType<ContentControl>())
        {
            var automationId = AutomationProperties.GetAutomationId(card);
            if (automationId.StartsWith(prefix, StringComparison.Ordinal) &&
                card.Template?.FindName("FreightRevealSurface", card) is FrameworkElement surface)
                result.Add((automationId[prefix.Length..], card, surface));
        }
        return result;
    }

    // Store each new WPF image once. The concat timestamps hold a stationary view without replaying duplicate frames.
    private sealed class FrameSequence
    {
        private const double Dpi = 120;
        private readonly FrameworkElement _host;
        private readonly DirectoryInfo _work;
        private readonly Queue<Task> _encoding = new();
        private readonly List<(int Start, string File)> _images = [];
        private byte[] _previous;
        private byte[] _current;
        internal Rect Area { get; }
        internal int Width { get; }
        internal int Height { get; }
        internal int UniqueFrames => _images.Count;
        internal FrameSequence(FrameworkElement host, DirectoryInfo work)
        {
            _host = host;
            _work = work;
            Width = (int)(host.ActualWidth * Dpi / 96) / 2 * 2;
            Height = (int)(host.ActualHeight * Dpi / 96) / 2 * 2;
            Require(Width > 0 && Height > 0, "empty freight recording surface");
            Area = new Rect(0, 0, Width * 96 / Dpi, Height * 96 / Dpi);
            _previous = new byte[Width * Height * 4];
            _current = new byte[_previous.Length];
        }

        internal void Capture(int frame)
        {
            var visual = new DrawingVisual();
            using (var draw = visual.RenderOpen())
            {
                draw.DrawRectangle((Brush)_host.FindResource("AppBackgroundBrush"), null, Area);
                draw.DrawRectangle(new VisualBrush(_host) { Viewbox = Area,
                    ViewboxUnits = BrushMappingMode.Absolute, Stretch = Stretch.Fill }, null, Area);
            }
            var bmp = new RenderTargetBitmap(Width, Height, Dpi, Dpi, PixelFormats.Pbgra32);
            bmp.Render(visual);
            bmp.CopyPixels(_current, Width * 4, 0);
            if (_images.Count != 0 && _current.AsSpan().SequenceEqual(_previous)) return;
            (_previous, _current) = (_current, _previous);
            string file = $"frame-{_images.Count:D4}.png";
            _images.Add((frame, file));
            bmp.Freeze();
            if (_encoding.Count >= 3) _encoding.Dequeue().GetAwaiter().GetResult();
            _encoding.Enqueue(Task.Run(() =>
            {
                var encoder = new PngBitmapEncoder();
                encoder.Frames.Add(BitmapFrame.Create(bmp));
                using var stream = File.Create(Path.Combine(_work.FullName, file));
                encoder.Save(stream);
            }));
        }

        internal void WaitForImages()
        {
            while (_encoding.Count > 0) _encoding.Dequeue().GetAwaiter().GetResult();
        }

        internal string Finish(int endFrame)
        {
            WaitForImages();
            var manifest = Path.Combine(_work.FullName, "frames.ffconcat");
            using var writer = new StreamWriter(manifest, false, new UTF8Encoding(false));
            writer.WriteLine("ffconcat version 1.0");
            for (int i = 0; i < _images.Count; i++)
            {
                var current = _images[i];
                int next = i + 1 < _images.Count ? _images[i + 1].Start : endFrame - 1;
                writer.WriteLine($"file '{current.File}'");
                if (next <= current.Start) continue;
                writer.WriteLine("duration " + ((double)(next - current.Start) / RecordingFps)
                    .ToString("0.00", CultureInfo.InvariantCulture));
                if (i == _images.Count - 1) writer.WriteLine($"file '{current.File}'");
            }
            return manifest;
        }
    }

    private static void EncodeClip(string manifest, string output)
    {
        void Ffmpeg(params string[] flags)
        {
            var info = new ProcessStartInfo("ffmpeg") { UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardError = true };
            foreach (var flag in new[] { "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", manifest }.Concat(flags))
                info.ArgumentList.Add(flag);
            using var proc = Process.Start(info) ?? throw new IOException("Could not start ffmpeg");
            var error = proc.StandardError.ReadToEnd();
            proc.WaitForExit();
            Require(proc.ExitCode == 0, "ffmpeg failed: " + error);
        }
        Ffmpeg("-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-bf", "0", "-pix_fmt", "yuv420p",
            "-fps_mode", "vfr", "-movflags", "+faststart", output + ".mp4");
        Ffmpeg("-filter_complex", "[0:v]split[a][b];[a]palettegen=max_colors=256[p];[b][p]paletteuse=dither=none",
            "-fps_mode", "vfr", "-loop", "0", "-final_delay", "4", output + ".gif");
    }
}
