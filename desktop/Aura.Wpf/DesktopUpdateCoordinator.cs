using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Numerics;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows.Threading;
using Microsoft.Win32.SafeHandles;

namespace Aura.Wpf;

internal enum DesktopUpdateState { Idle, Checking, Current, Available, Downloading, Ready, Cancelling, Error }
internal enum DesktopUpdateMethod { Incremental, Full }

// UI state belongs to the dispatcher. Each child owns its pipes and can finish after the view is unloaded.
internal sealed class DesktopUpdateCoordinator
{
    private const int MaxReceiptBytes = 16 * 1024;
    private const int MaxReleaseLabelLength = 255;
    private const int MaxReceiptDetailLength = 240;
    private static readonly Encoding Utf8 = new UTF8Encoding(false);
    private static readonly Regex ReleaseLabel = new(
        @"\Av([0-9]+)\.([0-9]+)\.([0-9]+)(?<experimental>-E(?:\.(?<serial>[1-9][0-9]*))?)?\z",
        RegexOptions.CultureInvariant);
    private static readonly Regex Sha256 = new(@"\A[0-9a-fA-F]{64}\z", RegexOptions.CultureInvariant);
    private readonly string _root;
    private readonly Dispatcher _dispatcher;
    private readonly bool _installedPath;
    private readonly bool _source;
    private Operation? _operation;
    private CheckResult? _check;
    private DesktopUpdateMethod _preferredMethod;
    private bool _hasProgress;
    private bool _closed;

    internal DesktopUpdateCoordinator(string root, Dispatcher dispatcher)
    {
        _root = Path.TrimEndingDirectorySeparator(Path.GetFullPath(root));
        _dispatcher = dispatcher;
        _source = IsSourceTree();
        _installedPath = !_source && IsInstalledExecutable();
        var installed = _installedPath ? ReadInstalledVersion() : "";
        Current = ShellJson.First(installed, ShellVersion.Read(_root));
        Channel = InstalledChannel;
        CanCheckHere = installed.Length > 0 || _source;
        _preferredMethod = installed.Length > 0 ? ReadPreferredMethod() : DesktopUpdateMethod.Incremental;
        if (_source)
            LocationNote = "源码运行支持检查版本。请在 CPU 便携版中下载和安装更新。";
        else if (!CanCheckHere)
            LocationNote = "应用内更新需要从有效的 CPU 便携版启动。";

        // A receipt describes the previous session. Only a new operation changes the update state.
        if (installed.Length > 0 && ReadLastInstallStatus(installed) is { } lastInstall)
            Status = lastInstall;
    }

    internal event Action? Changed;
    internal DesktopUpdateState State { get; private set; }
    internal string Current { get; private set; }
    internal string InstalledChannel => Current.Contains("-E", StringComparison.Ordinal) ? "experimental" : "stable";
    internal string Channel { get; private set; }
    internal string Latest { get; private set; } = "";
    internal string Status { get; private set; } = "尚未检查更新。";
    internal string LocationNote { get; } = "";
    internal long Done { get; private set; }
    internal long Total { get; private set; }
    internal bool HasProgress => _hasProgress;
    internal bool CanCheckHere { get; }
    internal bool FullAvailable => _check?.Identity?.FullAvailable == true;
    internal bool IncrementalAvailable => _check?.Identity?.SidecarSha256 is not null;
    internal DesktopUpdateMethod? SelectedMethod => _preferredMethod switch
    {
        DesktopUpdateMethod.Full when FullAvailable => DesktopUpdateMethod.Full,
        _ when IncrementalAvailable => DesktopUpdateMethod.Incremental,
        _ when FullAvailable => DesktopUpdateMethod.Full,
        _ => null
    };
    internal bool CanSelectChannel => !_closed && CanCheckHere && _operation is null;
    internal bool CanCheck => CanSelectChannel;
    private bool CanPrepareUpdate => CanCheck && _installedPath && _check is { Installable: true, Identity: not null };
    internal bool CanSelectMethod => CanPrepareUpdate && FullAvailable && IncrementalAvailable;
    internal bool CanDownload => CanPrepareUpdate && State == DesktopUpdateState.Available;
    internal bool CanRetry => CanCheck && State == DesktopUpdateState.Error;
    internal bool CanCancel => State is DesktopUpdateState.Checking or DesktopUpdateState.Downloading or DesktopUpdateState.Ready;
    internal bool CanApply => State == DesktopUpdateState.Ready && _operation?.CanApply == true;

    internal void SelectChannel(string channel)
    {
        if (!CanSelectChannel || channel == Channel || channel is not ("stable" or "experimental"))
            return;
        Channel = channel;
        Latest = "";
        _check = null;
        ResetProgress();
        SetState(DesktopUpdateState.Idle, "已切换更新渠道，请检查更新。");
    }

    internal void SelectMethod(DesktopUpdateMethod method)
    {
        if (!CanSelectMethod || method == SelectedMethod)
            return;
        _preferredMethod = method;
        SavePreferredMethod(method);
        Changed?.Invoke();
    }

    internal void Check()
    {
        if (!CanCheck)
            return;
        Latest = "";
        _check = null;
        Start();
    }

    internal void Download()
    {
        if (CanDownload)
            StartSelectedDownload();
    }

    internal void Retry()
    {
        if (!CanRetry)
            return;
        if (CanPrepareUpdate)
            StartSelectedDownload();
        else
            Check();
    }

    internal void Cancel()
    {
        if (!CanCancel || _operation is not { } operation)
            return;
        SetState(DesktopUpdateState.Cancelling, "正在取消…");
        operation.Cancel();
    }

    internal Task<bool>? RequestApplyOnOwnerClosed()
    {
        if (!CanApply || _operation is not { } operation || !operation.TryApply())
            return null;
        return operation.Approval;
    }

    internal void OwnerClosing()
    {
        _closed = true;
        _operation?.Cancel();
    }

    private void StartSelectedDownload()
    {
        if (_check?.Identity is { } identity && SelectedMethod is { } method)
            Start(new UpdateRequest(identity, method));
    }

    private void Start(UpdateRequest? request = null)
    {
        ResetProgress();
        var operation = new Operation(Channel, request);
        _operation = operation;
        var status = request?.Method switch
        {
            DesktopUpdateMethod.Full => "正在准备完整包下载…",
            DesktopUpdateMethod.Incremental => "正在准备增量下载…",
            _ => "正在检查更新…"
        };
        SetState(operation.IsUpdate ? DesktopUpdateState.Downloading : DesktopUpdateState.Checking, status);
        _ = Task.Run(() => RunAsync(operation));
    }

    private void ResetProgress()
    {
        _hasProgress = false;
        Done = Total = 0;
    }

    private void SetState(DesktopUpdateState state, string status)
    {
        State = state;
        Status = status;
        Changed?.Invoke();
    }

    private async Task RunAsync(Operation operation)
    {
        CheckResult? result = null;
        string? failure = null;
        string? helperPath = null;
        try
        {
            if (operation.IsCancelled)
                return;
            var info = CreateStartInfo(operation, ref helperPath);
            if (operation.IsCancelled)
                return;
            using var process = Process.Start(info) ?? throw new IOException("无法启动更新器。");
            operation.Attach(process);
            var stderr = DrainErrorsAsync(process.StandardError);
            try
            {
                while (await process.StandardOutput.ReadLineAsync().ConfigureAwait(false) is { } line)
                {
                    if (operation.IsCancelled)
                        continue;
                    if (JsonNode.Parse(line) is not JsonObject message)
                        throw new IOException("更新器返回了无效的消息。");
                    switch (ShellJson.Text(message, "event"))
                    {
                        case "check" when !operation.IsUpdate:
                            if (result is not null)
                                throw new IOException("更新器返回了重复的版本检查结果。");
                            result = ParseCheck(message, operation.Channel);
                            break;
                        case "progress" when operation.IsUpdate:
                            long done = ReadCount(message, "done");
                            long total = ReadCount(message, "total");
                            if (done < 0 || total < 0 || (total > 0 && done > total))
                                throw new IOException("更新器返回的下载进度无效。");
                            await DispatchAsync(operation, () => ShowProgress(operation, done, total)).ConfigureAwait(false);
                            break;
                        case "ready" when operation.IsUpdate:
                            if (ShellJson.Text(message, "target") != operation.Target)
                                throw new IOException("下载完成的版本与所选版本不一致。");
                            await DispatchAsync(operation, () =>
                            {
                                if (State != DesktopUpdateState.Downloading)
                                    return;
                                SetState(DesktopUpdateState.Ready, $"已下载 {operation.Target}，等待重启并安装。");
                            }).ConfigureAwait(false);
                            break;
                        case "accepted" when operation.IsUpdate && ShellJson.Text(message, "target") == operation.Target:
                            operation.AcceptApply();
                            break;
                        case "error":
                            throw new IOException(ShellJson.First(ShellJson.Text(message, "message"), "更新器执行失败。"));
                    }
                }
                await process.WaitForExitAsync().ConfigureAwait(false);
                var diagnostic = await stderr.ConfigureAwait(false);
                if (!operation.IsCancelled && !operation.IsApplied)
                {
                    if (process.ExitCode != 0)
                        throw new IOException(ShellJson.First(diagnostic, $"更新器已退出（代码 {process.ExitCode}）。"));
                    if (operation.IsUpdate || result is null)
                        throw new IOException(operation.IsUpdate ? "更新器已退出，请重试下载。" : "更新器未返回版本检查结果。");
                }
            }
            finally
            {
                operation.StopUncommittedProcess();
                await process.WaitForExitAsync().ConfigureAwait(false);
                await stderr.ConfigureAwait(false);
                operation.Detach();
            }
        }
        catch (Exception error) when (error is IOException or InvalidOperationException or Win32Exception
            or UnauthorizedAccessException or JsonException or ArgumentException or SecurityException or NotSupportedException)
        {
            failure = error.Message;
        }
        finally
        {
            operation.EndApproval();
            RemoveHelper(helperPath);
            await DispatchAsync(operation, () => Finish(operation, result, failure)).ConfigureAwait(false);
        }
    }

    private async Task DispatchAsync(Operation operation, Action action)
    {
        if (_dispatcher.HasShutdownStarted)
            return;
        try
        {
            await _dispatcher.InvokeAsync(() =>
            {
                if (!_closed && ReferenceEquals(_operation, operation))
                    action();
            }, DispatcherPriority.Background);
        }
        catch (OperationCanceledException) { }
    }

    private void Finish(Operation operation, CheckResult? result, string? failure)
    {
        _operation = null;
        if (operation.IsCancelled)
        {
            ResetProgress();
            SetState(operation.IsUpdate ? DesktopUpdateState.Available : DesktopUpdateState.Idle, "已取消更新操作。");
            return;
        }
        if (failure is not null)
        {
            ResetProgress();
            if (operation.Request is { } request)
                failure = (request.Method == DesktopUpdateMethod.Full ? "完整包下载失败。" : "增量下载失败。") + failure;
            SetState(DesktopUpdateState.Error, failure);
            return;
        }
        if (result is not { } check)
            return;
        Current = ShellJson.First(check.Current, Current);
        Latest = check.Target;
        _check = check;
        var status = check.Available
            ? $"发现新版本 {Latest}。"
            : Latest == Current ? "当前已是此渠道的最新版本。" : "所选渠道暂无可用更新。";
        if (check.Reason.Length > 0 && (check.Available || _installedPath && Latest != Current))
            status += " " + check.Reason;
        SetState(check.Available ? DesktopUpdateState.Available : DesktopUpdateState.Current, status);
    }

    private void ShowProgress(Operation operation, long done, long total)
    {
        if (State != DesktopUpdateState.Downloading)
            return;
        _hasProgress = true;
        Done = done;
        Total = total;
        SetState(DesktopUpdateState.Downloading, operation.Request?.Method == DesktopUpdateMethod.Full
            ? "正在下载完整包…" : "正在下载有变更的文件…");
    }

    private ProcessStartInfo CreateStartInfo(Operation operation, ref string? helperPath)
    {
        string executable;
        var updater = Path.Combine(_root, "更新.exe");
        if (operation.Request is { Identity: var expected })
        {
            if (!IsInstalledExecutable() || ReadInstalledVersion().Length == 0 ||
                expected.Channel != operation.Channel)
                throw new IOException("应用内安装需要有效的 CPU 便携版和对应渠道的发布版本。");
            helperPath = CopyUpdateHelper(updater);
            executable = helperPath;
        }
        else if (_installedPath)
        {
            if (!IsInstalledExecutable() || ReadInstalledVersion().Length == 0)
                throw new IOException("无法读取有效的 CPU 便携版安装信息。");
            executable = updater;
        }
        else if (_source)
        {
            var configured = Environment.GetEnvironmentVariable("AURA_WPF_PYTHON");
            executable = string.IsNullOrWhiteSpace(configured)
                ? Path.Combine(_root, ".venv", "Scripts", "python.exe")
                : Path.GetFullPath(Environment.ExpandEnvironmentVariables(configured), _root);
            if (!File.Exists(executable))
                throw new FileNotFoundException($"找不到 Python 运行环境：{executable}。请准备项目虚拟环境或设置 AURA_WPF_PYTHON。");
        }
        else
        {
            throw new IOException("无法识别应用的运行目录。");
        }

        var info = new ProcessStartInfo(executable)
        {
            WorkingDirectory = _root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = Utf8,
            StandardOutputEncoding = Utf8,
            StandardErrorEncoding = Utf8
        };
        if (_source)
        {
            info.ArgumentList.Add("-m");
            info.ArgumentList.Add("updater.aura_updater");
        }
        foreach (var arg in new[] { "--desktop-mode", operation.IsUpdate ? "update" : "check",
                     "--apply-root", _root, "--channel", operation.Channel })
            info.ArgumentList.Add(arg);
        if (operation.Request is { } request)
        {
            var identity = request.Identity;
            if (identity.UsesMethodArgument)
            {
                info.ArgumentList.Add("--update-method");
                info.ArgumentList.Add(request.Method == DesktopUpdateMethod.Full ? "full" : "incremental");
            }
            info.ArgumentList.Add("--target-tag");
            info.ArgumentList.Add(identity.Tag);
            info.ArgumentList.Add("--expected-tag");
            info.ArgumentList.Add(identity.Tag);
            info.ArgumentList.Add("--expected-channel");
            info.ArgumentList.Add(identity.Channel);
            info.ArgumentList.Add("--expected-cpu-sha256");
            info.ArgumentList.Add(identity.CpuSha256);
            if (request.Method == DesktopUpdateMethod.Incremental)
            {
                info.ArgumentList.Add("--expected-sidecar-sha256");
                info.ArgumentList.Add(identity.SidecarSha256 ?? throw new IOException("增量更新缺少索引校验值。"));
            }
            info.ArgumentList.Add("--parent-pid");
            info.ArgumentList.Add(Environment.ProcessId.ToString(CultureInfo.InvariantCulture));
        }
        info.Environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
        info.Environment["PYTHONIOENCODING"] = "utf-8";
        info.Environment["PYTHONUNBUFFERED"] = "1";
        return info;
    }

    private bool IsInstalledExecutable() =>
        Environment.ProcessPath is { } path &&
        string.Equals(Path.GetFullPath(path), Path.Combine(_root, "runtime", "wpf", "Aura.Wpf.exe"),
            StringComparison.OrdinalIgnoreCase) &&
        !Path.Exists(Path.Combine(_root, ".git"));

    private bool IsSourceTree() => File.Exists(Path.Combine(_root, "updater", "aura_updater.py")) &&
        File.Exists(Path.Combine(_root, "packages", "resonance_desktop", "__init__.py"));

    private string MethodPreferencePath => Path.Combine(_root, "user-data", "wpf-update-method.txt");

    private DesktopUpdateMethod ReadPreferredMethod()
    {
        try
        {
            using var stream = new FileStream(MethodPreferencePath, FileMode.Open, FileAccess.Read,
                FileShare.Read | FileShare.Delete);
            using var reader = new StreamReader(stream, Utf8);
            if (reader.ReadToEnd().Trim() == nameof(DesktopUpdateMethod.Full))
                return DesktopUpdateMethod.Full;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException)
        {
            if (error is not (FileNotFoundException or DirectoryNotFoundException))
                Debug.WriteLine(error.Message);
        }
        return DesktopUpdateMethod.Incremental;
    }

    private void SavePreferredMethod(DesktopUpdateMethod method)
    {
        var path = MethodPreferencePath;
        var stagingPath = path + $".{Guid.NewGuid():N}.tmp";
        bool ownsStaging = false;
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path)!);
            using (var stream = new FileStream(stagingPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                ownsStaging = true;
                using var writer = new StreamWriter(stream, Utf8);
                writer.Write(method.ToString());
            }
            File.Move(stagingPath, path, overwrite: true);
            ownsStaging = false;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException)
        {
            Debug.WriteLine(error.Message);
        }
        finally
        {
            if (ownsStaging)
            {
                try { File.Delete(stagingPath); }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException)
                {
                    Debug.WriteLine(error.Message);
                }
            }
        }
    }

    private string ReadInstalledVersion()
    {
        try
        {
            if (IsSourceTree())
                return "";
            var metadata = Path.Combine(_root, "BUILD-INFO.json");
            var host = Path.Combine(_root, "runtime", "AuraDesktopHost.exe");
            var updater = Path.Combine(_root, "更新.exe");
            foreach (var path in new[] { metadata, host, updater, Environment.ProcessPath! })
            {
                if (!File.Exists(path))
                    return "";
                RejectReparseAncestry(path);
            }
            var info = JsonNode.Parse(File.ReadAllText(metadata)) as JsonObject;
            var tag = ShellJson.Text(info, "release_label").Trim();
            var profile = ShellJson.Text(info, "profile").Trim();
            return ReleaseLabel.IsMatch(tag) && profile.Equals("cpu", StringComparison.OrdinalIgnoreCase) ? tag : "";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or SecurityException)
        {
            return "";
        }
    }

    private string? ReadLastInstallStatus(string installed)
    {
        var directory = Path.Combine(_root, ".update-work");
        var path = Path.Combine(directory, "desktop-update-result.json");
        try
        {
            RejectReparseAncestry(directory);
            using var handle = OpenReceipt(path);
            if (handle.IsInvalid || (File.GetAttributes(handle) & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
                return null;
            RejectReparseAncestry(path);

            var metadata = new FileInfo(Path.Combine(_root, "BUILD-INFO.json"));
            var receiptTime = File.GetLastWriteTimeUtc(handle);
            // A standalone install can replace BUILD-INFO without replacing the desktop receipt.
            if (!metadata.Exists || receiptTime < metadata.LastWriteTimeUtc || receiptTime < metadata.CreationTimeUtc)
                return null;

            using var stream = new FileStream(handle, FileAccess.Read, bufferSize: 1);
            if (!stream.CanSeek || stream.Length is <= 0 or > MaxReceiptBytes)
                return null;
            var buffer = new byte[MaxReceiptBytes + 1];
            var count = stream.ReadAtLeast(buffer, buffer.Length, false);
            if (count is 0 or > MaxReceiptBytes ||
                JsonNode.Parse(buffer.AsSpan(0, count)) is not JsonObject receipt ||
                receipt["event"] is not JsonValue eventValue || !eventValue.TryGetValue<string>(out var outcome) ||
                receipt["target"] is not JsonValue targetValue || !targetValue.TryGetValue<string>(out var target) ||
                receipt["message"] is not JsonValue messageValue || !messageValue.TryGetValue<string>(out var message) ||
                target is null || target.Length > MaxReleaseLabelLength || message is null)
                return null;

            var targetLabel = ReleaseLabel.Match(target);
            if (!targetLabel.Success || targetLabel.Groups["experimental"].Success && !targetLabel.Groups["serial"].Success)
                return null;
            if (outcome == "complete")
                return target == installed && message.Length == 0 ? $"上次更新已完成，当前版本为 {installed}。" : null;
            if (outcome != "error" || installed.Length > MaxReleaseLabelLength)
                return null;

            var detail = Regex.Replace(message, @"[\s\p{Cc}\p{Cf}]+", " ").Trim();
            if (detail.Length == 0)
                return null;
            if (detail.Length > MaxReceiptDetailLength)
            {
                var end = char.IsHighSurrogate(detail[MaxReceiptDetailLength - 1])
                    ? MaxReceiptDetailLength - 1 : MaxReceiptDetailLength;
                detail = detail[..end].TrimEnd() + "…";
            }

            // A restart error after a committed install can name the running version.
            if (target == installed)
                return $"上次更新出现错误，当前版本为 {installed}。{detail}";

            var currentRelease = ReleaseOrder(ReleaseLabel.Match(installed));
            var targetRelease = ReleaseOrder(targetLabel);
            // Match the updater's eligibility rule, including formal to experimental on the same base version.
            if (targetRelease.CompareTo(currentRelease) <= 0 &&
                !(currentRelease.Stable && !targetRelease.Stable && currentRelease.Core == targetRelease.Core))
                return null;

            return $"上次更新至 {target} 失败，当前仍为 {installed}。{detail}";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException
            or JsonException or ArgumentException or InvalidOperationException or NotSupportedException)
        {
            Debug.WriteLine(error.Message);
            return null;
        }
    }

    private static ((BigInteger Major, BigInteger Minor, BigInteger Patch) Core, bool Stable, BigInteger Serial)
        ReleaseOrder(Match label) =>
        ((BigInteger.Parse(label.Groups[1].Value, CultureInfo.InvariantCulture),
          BigInteger.Parse(label.Groups[2].Value, CultureInfo.InvariantCulture),
          BigInteger.Parse(label.Groups[3].Value, CultureInfo.InvariantCulture)),
         !label.Groups["experimental"].Success,
         label.Groups["serial"].Success ? BigInteger.Parse(label.Groups["serial"].Value, CultureInfo.InvariantCulture) : BigInteger.Zero);

    private static SafeFileHandle OpenReceipt(string path)
    {
        const uint genericRead = 0x80000000;
        const uint openReparsePoint = 0x00200000;
        var nativePath = path.StartsWith(@"\\?\", StringComparison.Ordinal) ? path :
            path.StartsWith(@"\\", StringComparison.Ordinal) ? @"\\?\UNC\" + path[2..] : @"\\?\" + path;
        var handle = CreateFileW(nativePath, genericRead, FileShare.Read | FileShare.Delete, IntPtr.Zero,
            FileMode.Open, openReparsePoint, IntPtr.Zero);
        if (handle.IsInvalid)
            return handle;

        // An ancestor can change during open. Verify the resolved handle before reading any bytes.
        var resolved = new StringBuilder(nativePath.Length + 1);
        if (GetFinalPathNameByHandleW(handle, resolved, resolved.Capacity, 0) == nativePath.Length &&
            string.Equals(resolved.ToString(), nativePath, StringComparison.OrdinalIgnoreCase))
            return handle;

        handle.Dispose();
        throw new IOException("无法确认更新结果位于当前安装目录。");
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern SafeFileHandle CreateFileW(string path, uint access, FileShare share, IntPtr security,
        FileMode mode, uint flags, IntPtr template);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, StringBuilder path, int capacity, uint flags);

    private string CopyUpdateHelper(string updater)
    {
        var directory = Path.Combine(_root, ".update-work", "helpers", Guid.NewGuid().ToString("N"));
        var helper = Path.Combine(directory, "AuraUpdateHelper.exe");
        RejectReparseAncestry(updater);
        RejectReparseAncestry(helper);
        try
        {
            Directory.CreateDirectory(directory);
            RejectReparseAncestry(helper);
            File.Copy(updater, helper);
            RejectReparseAncestry(helper);
            return helper;
        }
        catch
        {
            RemoveHelper(helper);
            throw;
        }
    }

    private static void RejectReparseAncestry(string path)
    {
        for (string? item = path; item is not null; item = Path.GetDirectoryName(item))
        {
            try
            {
                if ((File.GetAttributes(item) & FileAttributes.ReparsePoint) != 0)
                    throw new IOException($"更新路径不能穿过链接：{item}");
            }
            catch (Exception error) when (error is FileNotFoundException or DirectoryNotFoundException) { }
        }
    }

    private static void RemoveHelper(string? path)
    {
        if (path is null)
            return;
        try
        {
            RejectReparseAncestry(path);
            File.Delete(path);
            Directory.Delete(Path.GetDirectoryName(path)!);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException)
        {
            Debug.WriteLine(error.Message);
        }
    }

    private static async Task<string> DrainErrorsAsync(StreamReader reader)
    {
        string last = "";
        while (await reader.ReadLineAsync().ConfigureAwait(false) is { } line)
        {
            if (!string.IsNullOrWhiteSpace(line))
                last = line.Length <= 800 ? line : line[..800];
        }
        return last;
    }

    private static long ReadCount(JsonObject message, string key) =>
        message[key] is JsonValue value && value.TryGetValue<long>(out var count) ? count : -1;

    private static string? ReadSha256(JsonObject message, string key) =>
        message[key] is JsonValue value && value.TryGetValue<string>(out var digest) &&
            digest is not null && Sha256.IsMatch(digest) ? digest.ToLowerInvariant() : null;

    private static bool? ReadOptionalFlag(JsonObject message, string key)
    {
        if (!message.TryGetPropertyValue(key, out var node))
            return null;
        if (node is JsonValue value && value.TryGetValue<bool>(out var flag))
            return flag;
        throw new IOException($"更新器返回的 {key} 字段无效。");
    }

    private static CheckResult ParseCheck(JsonObject message, string channel)
    {
        var current = ShellJson.Text(message, "current");
        var target = ShellJson.Text(message, "target");
        var label = ReleaseLabel.Match(target);
        if (message["available"] is not JsonValue availableValue || !availableValue.TryGetValue<bool>(out bool available) ||
            message["installable"] is not JsonValue installableValue || !installableValue.TryGetValue<bool>(out bool installable) ||
            (target.Length > 0 && !label.Success) || (available && target.Length == 0))
            throw new IOException("更新器返回的版本检查结果无效。");
        var matchesChannel = channel == "experimental" ? label.Groups["serial"].Success :
            channel == "stable" && !label.Groups["experimental"].Success;
        bool? full = ReadOptionalFlag(message, "full_available");
        bool? delta = ReadOptionalFlag(message, "delta_available");
        // Old helpers take only the pinned incremental arguments and require both hashes.
        bool legacyProtocol = full is null && delta is null;
        string? cpuSha256 = ReadSha256(message, "cpu_sha256");
        string? sidecarSha256 = legacyProtocol || delta == true ? ReadSha256(message, "sidecar_sha256") : null;
        if (((full == true || delta == true) && cpuSha256 is null) || (delta == true && sidecarSha256 is null))
            throw new IOException("更新器返回的发布校验值无效，请重新检查更新。");
        UpdateIdentity? identity = null;
        if (available && matchesChannel && cpuSha256 is not null && (full == true || sidecarSha256 is not null))
            identity = new UpdateIdentity(target, channel, cpuSha256, sidecarSha256, full == true, !legacyProtocol);
        return new(current, target, available, installable, ShellJson.Text(message, "reason"), identity);
    }

    private sealed record UpdateIdentity(string Tag, string Channel, string CpuSha256, string? SidecarSha256,
        bool FullAvailable, bool UsesMethodArgument);

    private sealed record CheckResult(string Current, string Target, bool Available, bool Installable,
        string Reason, UpdateIdentity? Identity);

    private sealed record UpdateRequest(UpdateIdentity Identity, DesktopUpdateMethod Method);

    private sealed class Operation(string channel, UpdateRequest? request)
    {
        private readonly object _gate = new();
        private readonly TaskCompletionSource<bool> _approval = new(TaskCreationOptions.RunContinuationsAsynchronously);
        private Process? _process;
        private volatile bool _cancelled;
        private volatile bool _applied;

        internal string Channel { get; } = channel;
        internal UpdateRequest? Request { get; } = request;
        internal string Target => Request?.Identity.Tag ?? "";
        internal bool IsUpdate => Request is not null;
        internal bool IsCancelled => _cancelled;
        internal bool IsApplied => _applied;
        internal Task<bool> Approval => _approval.Task;
        internal bool CanApply
        {
            get
            {
                lock (_gate)
                    return !_cancelled && !_applied && _process is { HasExited: false };
            }
        }

        internal void Attach(Process process)
        {
            lock (_gate)
            {
                _process = process;
                process.StandardInput.NewLine = "\n";
                if (_cancelled)
                    StopUncommittedProcess();
            }
        }

        internal void Detach()
        {
            lock (_gate)
                _process = null;
        }

        internal void AcceptApply()
        {
            lock (_gate)
            {
                if (_applied)
                    _approval.TrySetResult(true);
            }
        }

        internal void EndApproval() => _approval.TrySetResult(false);

        internal void Cancel()
        {
            lock (_gate)
            {
                if (_applied)
                    return;
                _cancelled = true;
                StopUncommittedProcess();
            }
        }

        internal void StopUncommittedProcess()
        {
            lock (_gate)
            {
                if (_applied || _process is not { } process)
                    return;
                try
                {
                    process.StandardInput.Close();
                    if (!IsUpdate && !process.HasExited)
                        process.Kill(entireProcessTree: true);
                }
                catch (Exception error) when (error is IOException or InvalidOperationException or Win32Exception
                    or AggregateException)
                {
                    Debug.WriteLine(error.Message);
                }
            }
        }

        internal bool TryApply()
        {
            lock (_gate)
            {
                if (!CanApply || _process is not { } process)
                    return false;
                try
                {
                    process.StandardInput.WriteLine("apply");
                    process.StandardInput.Flush();
                    _applied = true;
                    return true;
                }
                catch (Exception error) when (error is IOException or InvalidOperationException)
                {
                    Debug.WriteLine(error.Message);
                    return false;
                }
            }
        }
    }
}
