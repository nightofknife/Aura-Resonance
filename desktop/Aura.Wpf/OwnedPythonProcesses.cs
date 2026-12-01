using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using Microsoft.Win32.SafeHandles;

namespace Aura.Wpf;

internal static class OwnedPythonProcesses
{
    internal static void Stop(Process host, string? packagedWorker)
    {
        if (host.HasExited)
            return;

        var owned = new List<Process>();
        try
        {
            // A startup task may have launched the game as a descendant. Only
            // follow Python-to-Python links from this specific host process.
            var children = Snapshot().ToLookup(entry => entry.ParentPid);
            var image = Path.GetFileName(host.StartInfo.FileName);
            var packagedWorkerImage = Path.GetFileName(packagedWorker);
            Collect(host);
            var errors = new List<Exception>();
            foreach (var process in owned.Prepend(host))
            {
                try
                {
                    if (!process.HasExited)
                        process.Kill();
                }
                catch (InvalidOperationException) when (process.HasExited)
                {
                }
                catch (Win32Exception error) when (!process.HasExited)
                {
                    errors.Add(error);
                }
                catch (Win32Exception)
                {
                }
            }
            if (errors.Count > 0)
                throw new AggregateException("无法回收本次运行的 Python 工作进程。", errors);

            void Collect(Process parent)
            {
                if (parent.HasExited)
                    return;
                var parentStart = parent.StartTime;
                foreach (var child in children[(uint)parent.Id])
                {
                    var isPackagedWorker = child.Executable.Equals(packagedWorkerImage, StringComparison.OrdinalIgnoreCase);
                    if (!isPackagedWorker && !child.Executable.Equals(image, StringComparison.OrdinalIgnoreCase)
                        && !Regex.IsMatch(child.Executable, @"^python(?:[0-9]+(?:\.[0-9]+)?t?)?w?\.exe$",
                            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant))
                    {
                        continue;
                    }

                    Process? process = null;
                    try
                    {
                        process = Process.GetProcessById(checked((int)child.Pid));
                        if (process.HasExited || process.StartTime < parentStart
                            || !process.ProcessName.Equals(Path.GetFileNameWithoutExtension(child.Executable),
                                StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }
                        if (isPackagedWorker && !string.Equals(process.MainModule?.FileName, packagedWorker,
                                StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }
                        _ = process.Handle;
                        owned.Add(process);
                        var ownedChild = process;
                        process = null;
                        Collect(ownedChild);
                    }
                    catch (ArgumentException)
                    {
                        // The process exited between the snapshot and opening it.
                    }
                    catch (InvalidOperationException) when (process?.HasExited != false)
                    {
                    }
                    catch (Win32Exception) when (process?.HasExited != false)
                    {
                    }
                    finally
                    {
                        process?.Dispose();
                    }
                }
            }
        }
        finally
        {
            foreach (var process in owned)
                process.Dispose();
        }
    }

    private static IEnumerable<Entry> Snapshot()
    {
        using var snapshot = CreateToolhelp32Snapshot(0x00000002, 0);
        if (snapshot.IsInvalid)
            throw new Win32Exception(Marshal.GetLastWin32Error());

        var entry = new Entry { Size = (uint)Marshal.SizeOf<Entry>() };
        if (!Process32FirstW(snapshot, ref entry))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        do
        {
            yield return entry;
        } while (Process32NextW(snapshot, ref entry));
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct Entry
    {
        public uint Size;
        public uint Usage;
        public uint Pid;
        public nuint DefaultHeap;
        public uint ModuleId;
        public uint ThreadCount;
        public uint ParentPid;
        public int BasePriority;
        public uint Flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string Executable;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern SafeFileHandle CreateToolhelp32Snapshot(uint flags, uint processId);

    [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool Process32FirstW(SafeFileHandle snapshot, ref Entry entry);

    [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool Process32NextW(SafeFileHandle snapshot, ref Entry entry);
}
