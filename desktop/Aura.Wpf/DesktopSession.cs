using System.Collections.Concurrent;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows.Threading;

namespace Aura.Wpf;

public sealed class DesktopSession
{
    private static readonly Encoding Utf8 = new UTF8Encoding(false);
    private static readonly TimeSpan RequestTimeout = TimeSpan.FromSeconds(90);
    private readonly Dispatcher _dispatcher;
    private readonly Dictionary<Action<JsonObject>, string[]> _eventNames = new();
    private JsonObject? _initialConfig;
    private readonly SemaphoreSlim _writeLock = new(1);
    private sealed record PendingRequest(string Command, TaskCompletionSource<JsonObject> Completion);
    private readonly ConcurrentDictionary<long, PendingRequest> _pending = new();
    private readonly Queue<string> _stderr = new();
    private readonly CancellationTokenSource _streams = new();
    private Process? _process;
    private Task? _transport;
    private Task? _startup;
    private Task? _exit;
    private Task? _stderrReader;
    private Exception? _transportFailure;
    private long _nextId;
    private bool _shuttingDown;
    private bool _disposed;
    private bool _connected;

    public DesktopSession(string rootPath, Dispatcher dispatcher)
    {
        RootPath = Path.GetFullPath(rootPath);
        _dispatcher = dispatcher;
    }

    public event Action<JsonObject>? Received;

    // Window-lifetime subscribers opt in by event type. Keep the existing
    // multicast order and isolate each recipient's mutable JSON as before.
    internal void Subscribe(Action<JsonObject> listener, params string[] names)
    {
        _eventNames.Add(listener, names);
        Received += listener;
    }
    public event Action<string>? ConfigSaved;
    internal event Action<string>? NavigationRequested;
    internal event Action<string, Exception>? ErrorReported;

    public string RootPath { get; }
    public JsonObject LastState { get; private set; } = new();
    internal bool PrepareInBackground { get; init; }
    internal long UiStartedAt { get; init; }
    private readonly Dictionary<string, long> _startupTimes = new();
    private bool _timingsSent;

    internal void MarkStartup(string phase)
    {
        if (!PrepareInBackground || UiStartedAt == 0 || _timingsSent || _shuttingDown) return;
        _startupTimes.TryAdd(phase, (long)Stopwatch.GetElapsedTime(UiStartedAt).TotalMilliseconds);
        if (!_startupTimes.ContainsKey("first_render") || !_startupTimes.ContainsKey("host_connected") ||
            !_startupTimes.ContainsKey("hotkeys_finished") || !_startupTimes.ContainsKey("editors_finished") ||
            !_startupTimes.ContainsKey("runtime_finished")) return;
        _timingsSent = true;
        _ = ReportStartupAsync();
    }

    private async Task ReportStartupAsync()
    {
        // Estimate the WPF runtime's startup cost after the UI is ready. The
        // individual UI milestones always use the monotonic OnStartup clock.
        try
        {
            using var process = Process.GetCurrentProcess();
            var start = process.StartTime.ToUniversalTime();
            var initialization = DateTime.UtcNow - start - Stopwatch.GetElapsedTime(UiStartedAt);
            if (initialization >= TimeSpan.Zero)
                _startupTimes["process_init"] = (long)initialization.TotalMilliseconds;
        }
        catch (Exception error) { Debug.WriteLine(error.Message); }
        try { await SendAsync("startup_timings", _startupTimes, TimeSpan.FromSeconds(5)); }
        catch (Exception error) { Debug.WriteLine(error.Message); } // Diagnostics never block startup.
    }

    internal bool ConnectionFailed => _startup?.IsFaulted == true || _transportFailure is not null;

    internal string RuntimeBlockReason =>
        ConnectionFailed ? "后端连接失败，请重新启动应用。" :
        ShellJson.Flag(LastState, "runtime_preparing") ? "正在准备执行端，可以先编辑参数。" :
        ShellJson.Text(LastState, "runtime_error").Length > 0 ? "执行端初始化失败，请点击刷新目标重试。" : "";

    internal async Task<JsonObject> ReadInitialConfigAsync(string section)
    {
        await StartAsync();
        if (_initialConfig?[section] is JsonObject initial)
        {
            _initialConfig.Remove(section);
            return initial;
        }
        var response = await CallAsync("get_config", new { section });
        return response["value"] as JsonObject ?? throw new DesktopProtocolException($"无法读取 {section} 设置。");
    }
    internal bool IsShuttingDown => _shuttingDown;
    internal bool HasExited => _exit?.IsCompleted ?? (_transport is null || _transport.IsCompleted);
    internal int? ExitCode => _process?.HasExited == true ? _process.ExitCode : null;

    internal static string FindRoot()
    {
        var configured = Environment.GetEnvironmentVariable("AURA_WPF_ROOT");
        if (!string.IsNullOrWhiteSpace(configured))
        {
            var directory = Path.GetFullPath(configured);
            return IsInstalled(directory) || IsWorktree(directory) ? directory :
                throw new DirectoryNotFoundException($"找不到 Aura 安装目录或源码目录：{directory}");
        }

        // The packaged executable lives in <root>/runtime/wpf and can be opened from any working directory.
        var runtime = new DirectoryInfo(AppContext.BaseDirectory).Parent;
        if (string.Equals(runtime?.Name, "runtime", StringComparison.OrdinalIgnoreCase) &&
            runtime?.Parent is { } installed && IsInstalled(installed.FullName))
        {
            return installed.FullName;
        }

        foreach (var start in new[] { Directory.GetCurrentDirectory(), AppContext.BaseDirectory })
        {
            for (DirectoryInfo? directory = new(start); directory is not null; directory = directory.Parent)
            {
                if (IsWorktree(directory.FullName))
                    return directory.FullName;
            }
        }
        throw new DirectoryNotFoundException("找不到完整的 Aura 便携安装或源码目录。请解压完整安装包，或从源码工作树运行 scripts/run_wpf.ps1。");
    }

    internal static bool IsInstalled(string path) =>
        File.Exists(Path.Combine(path, "BUILD-INFO.json")) &&
        File.Exists(PackagedHostPath(path)) &&
        File.Exists(Path.Combine(path, "plans", "resonance_pc", "manifest.yaml"));

    private static string PackagedHostPath(string path) => Path.Combine(path, "runtime", "AuraDesktopHost.exe");

    private static bool IsWorktree(string path) =>
        Directory.Exists(Path.Combine(path, "plans", "resonance_pc")) &&
        Directory.Exists(Path.Combine(path, "packages", "resonance_desktop"));

    public void Go(string destination)
    {
        if (!_dispatcher.CheckAccess())
        {
            _dispatcher.BeginInvoke(() => Go(destination));
            return;
        }
        NavigationRequested?.Invoke(destination);
    }

    public void ReportError(string operation, Exception error)
    {
        if (!_dispatcher.CheckAccess())
        {
            _dispatcher.BeginInvoke(() => ReportError(operation, error));
            return;
        }
        ErrorReported?.Invoke(operation, error);
    }

    internal Task StartAsync()
    {
        _dispatcher.VerifyAccess();
        if (_shuttingDown)
            return Task.FromException(new InvalidOperationException("后端正在退出。"));
        return _startup ??= StartCoreAsync();
    }

    // Overlap process creation and Python imports with WPF construction. The
    // initial state request still waits until the window has subscribed.
    internal Task StartTransportAsync()
    {
        _dispatcher.VerifyAccess();
        if (_shuttingDown)
            return Task.FromException(new InvalidOperationException("后端正在退出。"));
        return _transport ??= OpenTransportAsync();
    }

    private async Task StartCoreAsync()
    {
        await Dispatcher.Yield();
        await StartTransportAsync();
        if (_shuttingDown)
            throw new InvalidOperationException("后端正在退出。");
        await SendAsync("get_state", PrepareInBackground ? new { desktop_startup = true } : null, RequestTimeout);
    }

    private async Task OpenTransportAsync()
    {
        _process = await Task.Run(StartHostProcess);
        _exit = _process.WaitForExitAsync();
        _process.StandardInput.NewLine = "\n";
        _stderrReader = ReadStderrAsync(_process.StandardError);
        _ = ReadMessagesAsync(_process.StandardOutput);
    }

    private Process StartHostProcess()
    {
        var installed = IsInstalled(RootPath);
        var host = installed ? PackagedHostPath(RootPath) : FindSourcePython();

        ProcessStartInfo info = new(host)
        {
            WorkingDirectory = RootPath,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = Utf8,
            StandardOutputEncoding = Utf8,
            StandardErrorEncoding = Utf8
        };
        if (!installed)
        {
            info.ArgumentList.Add("-u");
            info.ArgumentList.Add("-m");
            info.ArgumentList.Add("packages.resonance_desktop_host");
        }
        info.Environment["PYTHONIOENCODING"] = "utf-8";
        info.Environment["PYTHONUNBUFFERED"] = "1";
        info.Environment["PYTHONNOUSERSITE"] = "1";
        info.Environment["AURA_BASE_PATH"] = RootPath;

        return Process.Start(info) ?? throw new InvalidOperationException("无法启动 Python 后端。");
    }

    private string FindSourcePython()
    {
        var configured = Environment.GetEnvironmentVariable("AURA_WPF_PYTHON");
        var python = string.IsNullOrWhiteSpace(configured)
            ? Path.Combine(RootPath, ".venv", "Scripts", "python.exe")
            : Path.GetFullPath(Environment.ExpandEnvironmentVariables(configured), RootPath);
        if (!File.Exists(python))
            throw new FileNotFoundException($"找不到 Python 运行环境：{python}。请准备项目虚拟环境或设置 AURA_WPF_PYTHON。");
        return python;
    }

    public async Task<JsonObject> CallAsync(string command, object? args = null)
    {
        if (!_dispatcher.CheckAccess())
            return await (await _dispatcher.InvokeAsync(() => CallAsync(command, args)));

        await StartAsync();
        if (_shuttingDown)
            throw new InvalidOperationException("后端正在退出。");

        // Persistence requests report their actual outcome before the caller rolls back UI state.
        var timeout = command == "save_config" ? Timeout.InfiniteTimeSpan : RequestTimeout;
        if (command == "save_config")
            _initialConfig = null;
        var result = await SendAsync(command, args, timeout);
        if (command == "save_config")
        {
            var fields = args as JsonObject ?? JsonSerializer.SerializeToNode(args) as JsonObject;
            var section = ShellJson.Text(fields, "section");
            foreach (var listener in ConfigSaved?.GetInvocationList() ?? [])
            {
                try
                {
                    ((Action<string>)listener)(section);
                }
                catch (Exception error)
                {
                    ReportError("更新参数显示失败", error);
                }
            }
        }
        return result;
    }

    private async Task WaitForLaunchAsync()
    {
        // A close may arrive before Process.Start has returned. Only wait for
        // ownership of the pipes, never for the potentially slow get_state.
        if (_transport is null) return;
        try { await _transport; }
        catch (Exception) when (_process is null) { } // StartAsync reports the launch failure.
    }

    internal async Task RequestShutdownAsync(bool force)
    {
        _dispatcher.VerifyAccess();
        _shuttingDown = true;
        await WaitForLaunchAsync();
        if (_process is not null && !HasExited)
            await SendAsync("shutdown", new { force }, force ? RequestTimeout : Timeout.InfiniteTimeSpan);
    }

    internal async Task WaitForExitAsync()
    {
        await WaitForLaunchAsync();
        if (_exit is not null) await _exit;
    }

    internal async Task ReclaimHostAsync()
    {
        _dispatcher.VerifyAccess();
        await WaitForLaunchAsync();
        if (_process is null || HasExited)
            return;
        var packagedWorker = IsInstalled(RootPath)
            ? Path.Combine(RootPath, "runtime", "AuraActionWorker.exe")
            : null;
        await Task.Run(() => OwnedPythonProcesses.Stop(_process, packagedWorker));
        await WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(5));
    }

    internal void Finish()
    {
        _dispatcher.VerifyAccess();
        if (_disposed)
            return;
        _disposed = true;
        _streams.Cancel();
        CompletePending(new IOException("Python 后端连接已关闭。"));
        _process?.Dispose();
    }

    private async Task<JsonObject> SendAsync(string command, object? args, TimeSpan timeout)
    {
        if (_process is null || HasExited || _transportFailure is not null)
            throw _transportFailure ?? new IOException("Python 后端已经退出。");
        var id = Interlocked.Increment(ref _nextId);
        var arguments = args is null ? new JsonObject() : JsonSerializer.SerializeToNode(args) as JsonObject
            ?? throw new ArgumentException("命令参数必须为 JSON 对象。", nameof(args));
        var request = new JsonObject { ["id"] = id, ["command"] = command, ["args"] = arguments };
        var completion = new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        _pending.TryAdd(id, new PendingRequest(command, completion));
        try
        {
            using var deadline = new CancellationTokenSource(timeout);
            using var lifetime = CancellationTokenSource.CreateLinkedTokenSource(deadline.Token, _streams.Token);
            await _writeLock.WaitAsync(lifetime.Token);
            try
            {
                await _process.StandardInput.WriteLineAsync(request.ToJsonString().AsMemory(), _streams.Token);
                await _process.StandardInput.FlushAsync(_streams.Token);
            }
            finally
            {
                _writeLock.Release();
            }
            return await completion.Task.WaitAsync(lifetime.Token);
        }
        catch (OperationCanceledException) when (_streams.IsCancellationRequested)
        {
            throw new IOException("Python 后端连接已关闭。");
        }
        catch (OperationCanceledException)
        {
            throw new TimeoutException($"Python 后端响应超时（{command}）。");
        }
        finally
        {
            _pending.TryRemove(id, out _);
        }
    }

    private async Task ReadMessagesAsync(StreamReader reader)
    {
        Exception? fault = null;
        try
        {
            while (await reader.ReadLineAsync(_streams.Token).ConfigureAwait(false) is { } line)
            {
                if (string.IsNullOrWhiteSpace(line))
                    continue;
                if (JsonNode.Parse(line) is not JsonObject message)
                    throw new DesktopProtocolException("Python 后端返回了非对象消息。");
                await _dispatcher.InvokeAsync(() => ReceiveMessage(message), DispatcherPriority.Normal, _streams.Token);
            }
        }
        catch (OperationCanceledException) when (_streams.IsCancellationRequested)
        {
            return;
        }
        catch (Exception error)
        {
            fault = error;
        }

        if (_streams.IsCancellationRequested || _dispatcher.HasShutdownStarted)
            return;
        if (fault is null && _exit is not null)
            await Task.WhenAny(_exit, Task.Delay(300)).ConfigureAwait(false);
        if (fault is null && _stderrReader is not null)
            await Task.WhenAny(_stderrReader, Task.Delay(300)).ConfigureAwait(false);
        await _dispatcher.InvokeAsync(() => EndTransport(fault));
    }

    private void ReceiveMessage(JsonObject message)
    {
        if (message.ContainsKey("event"))
        {
            if (string.IsNullOrWhiteSpace(ShellJson.Text(message, "event")) || message["data"] is not JsonObject)
                throw new DesktopProtocolException("Python 后端返回的事件缺少名称或数据。");
            Publish(message);
            return;
        }

        if (!long.TryParse(ShellJson.Text(message, "id"), NumberStyles.None, CultureInfo.InvariantCulture, out var id) ||
            message["ok"] is not JsonValue accepted || !accepted.TryGetValue<bool>(out var ok))
        {
            throw new DesktopProtocolException("Python 后端返回的响应缺少请求编号或状态。");
        }
        if (!_pending.TryGetValue(id, out var request))
            return;
        var completion = request.Completion;
        if (!ok)
        {
            completion.TrySetException(new DesktopCommandException(
                ShellJson.First(ShellJson.Text(message, "error"), "Python 后端拒绝了请求。")));
        }
        else if (message["result"] is JsonObject result)
        {
            // Publish on the reader's dispatcher turn. A later ready event must
            // never be overwritten by the continuation of an earlier request.
            if (request.Command == "get_state")
            {
                if (!_connected)
                {
                    if (result["busy"] is not JsonValue busy || !busy.TryGetValue<bool>(out _) ||
                        result["workflow_active"] is not JsonValue workflow || !workflow.TryGetValue<bool>(out _) ||
                        result["tasks"] is not JsonArray)
                    {
                        completion.TrySetException(new DesktopProtocolException("Python 后端返回的启动状态与桌面协议不兼容。"));
                        return;
                    }
                    _connected = true;
                    _initialConfig = result["initial_config"] as JsonObject;
                    result.Remove("initial_config");
                    MarkStartup("host_connected");
                }
                Publish(new JsonObject { ["event"] = "state", ["data"] = result.DeepClone() });
            }
            completion.TrySetResult(result);
        }
        else
        {
            completion.TrySetException(new DesktopProtocolException("Python 后端响应缺少结果对象。"));
        }
    }

    private void Publish(JsonObject message)
    {
        var name = ShellJson.Text(message, "event");
        if (name == "state" && message["data"] is JsonObject state)
        {
            var merged = new JsonObject();
            foreach (var (key, previous) in LastState)
                if (!state.ContainsKey(key)) merged[key] = previous?.DeepClone();
            foreach (var (key, value) in state)
                merged[key] = value?.DeepClone();
            LastState = merged;
            if (state["runtime_preparing"] is JsonValue preparing && preparing.TryGetValue<bool>(out var pending) && !pending)
                MarkStartup("runtime_finished");
        }

        foreach (var listener in Received?.GetInvocationList() ?? [])
        {
            try
            {
                var receive = (Action<JsonObject>)listener;
                if (!_eventNames.TryGetValue(receive, out var names) || Array.IndexOf(names, name) >= 0)
                    receive((JsonObject)message.DeepClone());
            }
            catch (Exception error)
            {
                ReportError("处理后端事件失败", error);
            }
        }
    }

    private void EndTransport(Exception? fault)
    {
        if (_disposed)
            return;
        string tail;
        lock (_stderr)
            tail = string.Join(Environment.NewLine, _stderr);
        var status = _process?.HasExited == true ? $"，退出码 {_process.ExitCode}" : "";
        var heading = fault is null ? $"Python 后端连接已断开{status}。" : $"Python 后端通信失败：{fault.Message}";
        var message = string.IsNullOrWhiteSpace(tail) ? heading : $"{heading}{Environment.NewLine}{tail}";
        var failure = new IOException(message, fault);
        _transportFailure = failure;
        CompletePending(failure);
        if (!_shuttingDown)
            ReportError("后端连接中断", failure);
    }

    private void CompletePending(Exception error)
    {
        foreach (var request in _pending.Values)
            request.Completion.TrySetException(error);
    }

    private async Task ReadStderrAsync(StreamReader reader)
    {
        try
        {
            while (await reader.ReadLineAsync(_streams.Token).ConfigureAwait(false) is { } line)
            {
                lock (_stderr)
                {
                    _stderr.Enqueue(line.Length > 2000 ? line[..2000] : line);
                    if (_stderr.Count > 24)
                        _stderr.Dequeue();
                }
            }
        }
        catch (Exception error) when (error is OperationCanceledException or IOException or ObjectDisposedException)
        {
            Debug.WriteLine(error.Message);
        }
    }
}

internal sealed class DesktopProtocolException(string message) : IOException(message) { }
internal sealed class DesktopCommandException(string message) : InvalidOperationException(message) { }
