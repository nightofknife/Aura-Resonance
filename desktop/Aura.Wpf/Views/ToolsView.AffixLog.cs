using System.Buffers;
using System.IO;
using System.Text;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Threading;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

internal sealed class AffixLogBuffer
{
    private readonly Queue<string> _lines = new();
    private readonly ArrayBufferWriter<byte> _partial = new();
    private bool _dirty;
    private string _cid = "", _tag = "", _field = "";

    internal void Clear()
    {
        _lines.Clear();
        _dirty = false;
        DiscardPartial();
    }

    internal void DiscardPartial() => _partial.ResetWrittenCount();

    internal void Append(string line, string cid)
    {
        if (cid.Length == 0 || !line.Contains("[AffixRefreshOCR]", StringComparison.Ordinal)) return;
        if (_cid != cid)
        {
            _cid = cid;
            _tag = $"[cid:{cid}]";
            _field = $"cid={cid} ";
        }
        if (!line.Contains(_tag, StringComparison.Ordinal) && !line.Contains(_field, StringComparison.Ordinal)) return;
        _lines.Enqueue(line);
        if (_lines.Count > 2000) _lines.Dequeue();
        _dirty = true;
    }

    internal void Consume(ReadOnlySpan<byte> bytes, string cid)
    {
        // Decode only complete lines. A UTF-8 character can straddle two reads.
        int end;
        while ((end = bytes.IndexOf((byte)'\n')) >= 0)
        {
            var line = bytes[..end];
            if (_partial.WrittenCount > 0)
            {
                _partial.Write(line);
                line = _partial.WrittenSpan;
            }
            if (line.IndexOf("[AffixRefreshOCR]"u8) >= 0)
                Append(Encoding.UTF8.GetString(line).TrimEnd('\r'), cid);
            DiscardPartial();
            bytes = bytes[(end + 1)..];
        }
        if (_partial.WrittenCount + bytes.Length > 262144)
            DiscardPartial();
        else if (!bytes.IsEmpty)
            _partial.Write(bytes);
    }

    internal string? TakeText()
    {
        if (!_dirty) return null;
        _dirty = false;
        return string.Join(Environment.NewLine, _lines);
    }
}

public partial class ToolsView
{
    private sealed class AffixLogView(Expander panel, TextBox text, Button open)
    {
        internal Expander Panel { get; } = panel;
        internal TextBox Text { get; } = text;
        internal Button Open { get; } = open;
        internal AffixLogBuffer Buffer { get; } = new();
        internal FileInfo? File { get; set; }
        internal string Cid { get; set; } = "";
        internal long Offset { get; set; }
        internal bool Following { get; set; }
        internal bool Reading { get; set; }
        internal bool Pending { get; set; }
    }

    private readonly Dictionary<string, AffixLogView> _affixLogs = new(StringComparer.Ordinal);
    private DispatcherTimer _affixLogTimer = null!;

    private void InitializeAffixLogs()
    {
        _affixLogs["run"] = BuildAffixLog();
        _affixLogs["read"] = BuildAffixLog();
        _affixLogTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(500) };
        _affixLogTimer.Tick += (_, _) =>
        {
            if (_run is { PageId: Affix } active)
                _ = ReadAffixLogAsync(_affixLogs[active.Action.Mode]);
            else
                _affixLogTimer.Stop();
        };
    }

    private AffixLogView BuildAffixLog()
    {
        var open = Button("打开日志文件");
        open.IsEnabled = false;
        var text = new TextBox
        {
            IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Height = 165
        };
        AutomationProperties.SetName(text, "OCR 原文、置信度和解析结果");
        var content = Stack();
        content.Children.Add(open);
        content.Children.Add(text);
        var panel = new Expander { Header = "OCR 日志", Content = content, Margin = new Thickness(0, 6, 0, 0) };
        var log = new AffixLogView(panel, text, open);
        open.Click += (_, _) => OpenLocalFile(log.File?.FullName ?? "", "OCR 日志");
        text.IsVisibleChanged += (_, args) =>
        {
            UpdateAffixLogTimer();
            if (args.NewValue is true)
            {
                PaintAffixLog(log);
                _ = ReadAffixLogAsync(log);
            }
        };
        return log;
    }

    private void UpdateAffixLogTimer()
    {
        // The text box is hidden when the expander, the report or the whole page is closed.
        _affixLogTimer.IsEnabled = _run is { PageId: Affix } run &&
            _affixLogs[run.Action.Mode] is { Following: true, Text.IsVisible: true, File: not null };
    }

    private static void ResetAffixLog(AffixLogView log)
    {
        log.File = null;
        log.Cid = "";
        log.Offset = 0;
        log.Following = log.Pending = false;
        log.Buffer.Clear();
        log.Text.Clear();
        log.Open.IsEnabled = false;
        log.Open.ToolTip = null;
    }

    private void UpdateAffixLog(ToolRun run, JsonObject data, bool active)
    {
        var log = _affixLogs[run.Action.Mode];
        var raw = Field(data, "ocr_log_path");
        var cid = First(Field(data, "cid"), run.Cid);
        if (raw.Length > 0 && cid.Length > 0)
        {
            try
            {
                var path = Path.GetFullPath(raw, _session.RootPath);
                if (log.File?.FullName != path || log.Cid != cid)
                {
                    ResetAffixLog(log);
                    log.File = new FileInfo(path);
                    log.Cid = cid;
                    log.Open.IsEnabled = log.File.Exists;
                    log.Open.ToolTip = path;
                }
            }
            catch (Exception error) when (error is ArgumentException or NotSupportedException or IOException) { }
        }
        log.Following = active;
        UpdateAffixLogTimer();
        if (!active)
            _ = ReadAffixLogAsync(log);
    }

    private void AppendAffixHostLog(ToolRun run, JsonObject data)
    {
        var log = _affixLogs[run.Action.Mode];
        if (log.File is not null)
            return;
        var line = First(Field(data, "message"), Field(data, "text"));
        log.Buffer.Append(line, run.Cid);
        PaintAffixLog(log);
    }

    private static void PaintAffixLog(AffixLogView log)
    {
        if (!log.Text.IsVisible || log.Buffer.TakeText() is not { } content)
            return;
        var text = log.Text;
        var follow = text.VerticalOffset >= text.ExtentHeight - text.ViewportHeight - 2;
        var offset = text.VerticalOffset;
        text.Text = content;
        if (follow)
            text.ScrollToEnd();
        else
            text.ScrollToVerticalOffset(offset);
    }

    private async Task ReadAffixLogAsync(AffixLogView log)
    {
        if (!log.Text.IsVisible || log.File is not { } file)
            return;
        if (log.Reading)
        {
            // A terminal event or a different run may arrive while a read is in flight.
            log.Pending = true;
            return;
        }

        const int chunkSize = 65536;
        log.Reading = true;
        byte[]? buffer = null;
        try
        {
            file.Refresh();
            if (!file.Exists)
            {
                log.Open.IsEnabled = false;
                return;
            }
            if (file.Length == log.Offset)
            {
                if (!log.Open.IsEnabled) log.Open.IsEnabled = true;
                return;
            }

            await using var stream = new FileStream(file.FullName, FileMode.Open, FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete, 1, FileOptions.Asynchronous | FileOptions.SequentialScan);
            if (stream.Length < log.Offset)
            {
                log.Offset = 0;
                log.Buffer.DiscardPartial();
            }
            stream.Position = log.Offset;
            buffer = ArrayPool<byte>.Shared.Rent(chunkSize);
            for (var chunk = 0; chunk < 4 && stream.Position < stream.Length; chunk++)
            {
                var count = await stream.ReadAsync(buffer.AsMemory(0, chunkSize));
                if (log.File != file)
                    return;
                if (count <= 0)
                    break;
                log.Buffer.Consume(buffer.AsSpan(0, count), log.Cid);
                log.Offset = stream.Position;
            }
            log.Open.IsEnabled = true;
            if (!log.Following && stream.Position < stream.Length)
                log.Pending = true;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            if (log.File == file) log.Open.IsEnabled = false;
        }
        finally
        {
            if (buffer is not null) ArrayPool<byte>.Shared.Return(buffer);
            log.Reading = false;
            PaintAffixLog(log);
            if (log.Pending)
            {
                log.Pending = false;
                ScheduleAffixRead(log);
            }
        }
    }

    // Keep the dispatcher callback allocation off the unchanged-file path.
    private void ScheduleAffixRead(AffixLogView log) =>
        _ = Dispatcher.InvokeAsync(() => ReadAffixLogAsync(log), DispatcherPriority.Background);
}
