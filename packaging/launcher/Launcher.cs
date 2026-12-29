using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

internal static class Launcher
{
    // ProcessStartInfo on the Windows .NET Framework accepts a single command line.
    private static string Quote(string value)
    {
        var text = new StringBuilder("\"");
        var slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') text.Append('\\', slashes + 1);
            text.Append('\\', slashes).Append(c);
            slashes = 0;
        }
        return text.Append('\\', 2 * slashes).Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        var location = Assembly.GetExecutingAssembly().Location;
        var root = Path.GetDirectoryName(location);
        // The v1.12.2 updater requires the historical path in the incoming package.
        if (string.Equals(Path.GetFileName(location), "AuraResonanceRuntime.exe", StringComparison.OrdinalIgnoreCase))
            root = Directory.GetParent(root).FullName;
        var executable = Path.Combine(root, "runtime", "wpf", "Aura.Wpf.exe");
        var forwarded = new List<string>();
        bool check = false;
        for (int i = 0; i < args.Length; i++)
        {
            string arg = args[i];
            if (i == 0 && (arg == "--wpf" || arg == "--qt")) continue;
            if (arg == "--runtime-self-check") arg = "--self-check";
            if (arg == "--self-check") check = true;
            forwarded.Add(Quote(arg));
        }
        try
        {
            var info = new ProcessStartInfo(executable, string.Join(" ", forwarded));
            info.UseShellExecute = false;
            info.WorkingDirectory = root;
            info.EnvironmentVariables["AURA_WPF_ROOT"] = root;
            using (var process = Process.Start(info))
            {
                if (!check) return 0;
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            if (!check) MessageBox.Show(error.Message, "Aura Resonance", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
    }
}
