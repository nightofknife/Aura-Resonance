using System.ComponentModel;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Windows.Input;
using System.Windows.Interop;

namespace Aura.Wpf;

internal readonly record struct DesktopShortcut(string Text, uint Modifiers, uint Key)
{
    private const uint Alt = 0x01;
    private const uint Control = 0x02;
    private const uint Shift = 0x04;

    private static readonly Dictionary<uint, string> SpecialKeys = new()
    {
        [0x08] = "Backspace", [0x09] = "Tab", [0x0D] = "Return", [0x13] = "Pause",
        [0x14] = "CapsLock", [0x1B] = "Esc", [0x20] = "Space", [0x21] = "PgUp",
        [0x22] = "PgDown", [0x23] = "End", [0x24] = "Home", [0x25] = "Left",
        [0x26] = "Up", [0x27] = "Right", [0x28] = "Down", [0x2D] = "Ins",
        [0x2E] = "Del", [0x90] = "NumLock", [0x91] = "ScrollLock"
    };
    private static readonly Dictionary<uint, string> Punctuation = new()
    {
        [0xBA] = ";:", [0xBB] = "=+", [0xBC] = ",<", [0xBD] = "-_", [0xBE] = ".>",
        [0xBF] = "/?", [0xC0] = "`~", [0xDB] = "[{", [0xDC] = "\\|", [0xDD] = "]}",
        [0xDE] = "'\""
    };
    private const string ShiftedDigits = ")!@#$%^&*(";

    internal static DesktopShortcut Parse(string value)
    {
        var remaining = value.Trim();
        if (remaining.Length == 0)
            return new("", 0, 0);

        uint modifiers = 0;
        while (remaining.IndexOf('+') > 0)
        {
            var index = remaining.IndexOf('+');
            var prefix = remaining[..index].Trim().ToLowerInvariant();
            var flag = prefix switch { "ctrl" or "control" => Control, "alt" => Alt, "shift" => Shift, _ => 0u };
            if (prefix is "meta" or "win" or "windows" or "num" or "altgr")
                throw new ArgumentException("不支持 Windows 键、AltGr 或区分数字小键盘的组合。");
            if (flag == 0 || (flag & modifiers) != 0)
                throw new ArgumentException("快捷键只能包含一次同时按键。");
            modifiers |= flag;
            remaining = remaining[(index + 1)..].Trim();
        }

        var keyText = remaining.ToUpperInvariant() switch
        {
            "ESCAPE" => "Esc", "INSERT" => "Ins", "DELETE" => "Del",
            "PAGEUP" => "PgUp", "PAGEDOWN" => "PgDown", "ENTER" => "Return",
            "BACKTAB" => "Tab", _ => remaining
        };
        if (remaining.Equals("Backtab", StringComparison.OrdinalIgnoreCase))
            modifiers |= Shift;
        if (keyText.Equals("PrintScreen", StringComparison.OrdinalIgnoreCase)
            || keyText.Equals("Print", StringComparison.OrdinalIgnoreCase))
        {
            throw new ArgumentException("F12 与 PrintScreen 是系统保留按键。");
        }

        var named = SpecialKeys.FirstOrDefault(pair => pair.Value.Equals(keyText, StringComparison.OrdinalIgnoreCase));
        if (named.Key != 0)
            return Create(named.Value, modifiers, named.Key);
        if (keyText.Length is 2 or 3 && char.ToUpperInvariant(keyText[0]) == 'F' &&
            uint.TryParse(keyText.AsSpan(1), NumberStyles.None, CultureInfo.InvariantCulture, out var function) &&
            function is >= 1 and <= 24)
        {
            return Create($"F{function}", modifiers, 0x6F + function);
        }
        if (keyText.Length == 1)
        {
            var symbol = char.ToUpperInvariant(keyText[0]);
            if (symbol is >= 'A' and <= 'Z' or >= '0' and <= '9')
                return Create(symbol.ToString(), modifiers, symbol);
            var digit = ShiftedDigits.IndexOf(symbol);
            if (digit >= 0)
                return Create(symbol.ToString(), modifiers, (uint)('0' + digit), Shift);
            foreach (var (key, characters) in Punctuation)
            {
                var index = characters.IndexOf(symbol);
                if (index >= 0)
                    return Create(symbol.ToString(), modifiers, key, index == 1 ? Shift : 0);
            }
        }
        throw new ArgumentException("快捷键需要一个 Windows 全局快捷键支持的主键。");
    }

    internal static DesktopShortcut FromKey(Key key, ModifierKeys pressed)
    {
        if ((pressed & ModifierKeys.Windows) != 0 ||
            ((pressed & ModifierKeys.Control) != 0 && Keyboard.IsKeyDown(System.Windows.Input.Key.RightAlt)))
        {
            throw new ArgumentException("不支持 Windows 键或 AltGr 组合。");
        }

        var virtualKey = (uint)KeyInterop.VirtualKeyFromKey(key);
        var modifiers = ((pressed & ModifierKeys.Alt) != 0 ? Alt : 0) |
                        ((pressed & ModifierKeys.Control) != 0 ? Control : 0) |
                        ((pressed & ModifierKeys.Shift) != 0 ? Shift : 0);
        if (virtualKey == 0x2C)
            throw new ArgumentException("F12 与 PrintScreen 是系统保留按键。");
        if (virtualKey is >= 0x30 and <= 0x39 or >= 0x41 and <= 0x5A)
            return Create(((char)virtualKey).ToString(), modifiers, virtualKey);
        if (virtualKey is >= 0x70 and <= 0x87)
            return Create($"F{virtualKey - 0x6F}", modifiers, virtualKey);
        if (SpecialKeys.TryGetValue(virtualKey, out var name))
            return Create(name, modifiers, virtualKey);
        if (Punctuation.TryGetValue(virtualKey, out var characters))
            return Create(characters[0].ToString(), modifiers, virtualKey);
        throw new ArgumentException("此按键不支持 Windows 全局快捷键。");
    }

    private static DesktopShortcut Create(string keyText, uint modifiers, uint key, uint implicitModifiers = 0)
    {
        var physicalModifiers = modifiers | implicitModifiers;
        if (key == 0x7B)
            throw new ArgumentException("F12 与 PrintScreen 是系统保留按键。");
        if (((physicalModifiers & Alt) != 0 && key is 0x09 or 0x1B or 0x20 or 0x73) ||
            ((physicalModifiers & Control) != 0 && key == 0x1B) ||
            ((physicalModifiers & (Control | Alt)) == (Control | Alt) && key == 0x2E))
        {
            throw new ArgumentException("此组合为 Windows 系统保留快捷键。");
        }

        var text = ((modifiers & Control) != 0 ? "Ctrl+" : "") +
                   ((modifiers & Alt) != 0 ? "Alt+" : "") +
                   ((modifiers & Shift) != 0 ? "Shift+" : "") + keyText;
        return new(text, physicalModifiers, key);
    }
}

internal sealed class NativeHotkeys : IDisposable
{
    private const int StartId = 0x6000;
    private const int StopId = 0x6001;
    private const int HotkeyMessage = 0x0312;
    private const uint NoRepeat = 0x4000;
    private readonly HwndSource _source;
    private readonly Dictionary<int, DesktopShortcut> _registered = new();
    private (DesktopShortcut Start, DesktopShortcut Stop) _configured =
        (DesktopShortcut.Parse(""), DesktopShortcut.Parse(""));
    private bool _suspended;
    private bool _disposed;

    internal NativeHotkeys(HwndSource source)
    {
        _source = source;
        _source.AddHook(HandleMessage);
    }

    internal event Action<bool>? Activated;
    internal string Status => _registered.Count > 0 ? "全局快捷键已生效" : "未设置快捷键";

    internal Action Configure(string start, string stop)
    {
        var first = DesktopShortcut.Parse(start);
        var second = DesktopShortcut.Parse(stop);
        if (first.Key != 0 && first.Key == second.Key && first.Modifiers == second.Modifiers)
            throw new ArgumentException("开始与停止快捷键不能相同。");
        var previous = _configured;
        ConfigurePair(first, second);
        return () => ConfigurePair(previous.Start, previous.Stop);
    }

    internal void Suspend(bool value)
    {
        if (_disposed || _suspended == value)
            return;
        _suspended = value;
        if (value)
            Replace(new Dictionary<int, DesktopShortcut>());
        else
            ConfigurePair(_configured.Start, _configured.Stop);
    }

    private void ConfigurePair(DesktopShortcut start, DesktopShortcut stop)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        if (!_suspended)
        {
            var desired = new Dictionary<int, DesktopShortcut>();
            if (start.Key != 0)
                desired.Add(StartId, start);
            if (stop.Key != 0)
                desired.Add(StopId, stop);
            Replace(desired);
        }
        _configured = (start, stop);
    }

    private void Replace(Dictionary<int, DesktopShortcut> desired)
    {
        var previous = new Dictionary<int, DesktopShortcut>(_registered);
        try
        {
            Apply(desired);
        }
        catch (Win32Exception error)
        {
            string recovery;
            try
            {
                Apply(previous);
                recovery = previous.Count > 0 ? "原快捷键已恢复。" : "当前未注册快捷键。";
            }
            catch (Win32Exception rollback)
            {
                recovery = $"原快捷键恢复失败：{rollback.Message}";
            }
            throw new InvalidOperationException($"快捷键配置失败，可能已被占用。{error.Message} {recovery}", error);
        }
    }

    private void Apply(Dictionary<int, DesktopShortcut> desired)
    {
        foreach (var (id, binding) in _registered.ToArray())
        {
            if (desired.TryGetValue(id, out var next) && SameCombination(binding, next))
                continue;
            if (!UnregisterHotKey(_source.Handle, id))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            _registered.Remove(id);
        }
        foreach (var (id, binding) in desired)
        {
            if (_registered.ContainsKey(id))
                continue;
            if (!RegisterHotKey(_source.Handle, id, binding.Modifiers | NoRepeat, binding.Key))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            _registered.Add(id, binding);
        }
    }

    private static bool SameCombination(DesktopShortcut first, DesktopShortcut second) =>
        (first.Key, first.Modifiers) == (second.Key, second.Modifiers);

    private IntPtr HandleMessage(IntPtr hwnd, int message, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (message != HotkeyMessage)
            return IntPtr.Zero;
        var id = wParam.ToInt32();
        if (id is not (StartId or StopId))
            return IntPtr.Zero;
        handled = true;
        if (!_disposed && !_suspended && _registered.TryGetValue(id, out var binding))
        {
            var expected = id == StartId ? _configured.Start : _configured.Stop;
            var packed = (uint)lParam.ToInt64();
            if (SameCombination(binding, expected) && (packed & 0x07) == binding.Modifiers
                && (packed >> 16) == binding.Key)
            {
                Activated?.Invoke(id == StartId);
            }
        }
        return IntPtr.Zero;
    }

    public void Dispose()
    {
        if (_disposed)
            return;
        _disposed = true;
        foreach (var id in _registered.Keys)
            UnregisterHotKey(_source.Handle, id);
        _registered.Clear();
        _source.RemoveHook(HandleMessage);
    }

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool RegisterHotKey(IntPtr hwnd, int id, uint modifiers, uint virtualKey);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnregisterHotKey(IntPtr hwnd, int id);
}
