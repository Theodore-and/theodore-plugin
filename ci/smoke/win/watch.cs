// win-jump's console-window watcher (design B.1). Runs for the whole job and writes one JSON line per top-level
// console window that is created or shown on this desktop: conhost's ConsoleWindowClass and Windows Terminal's
// CASCADIA_HOSTING_WINDOW_CLASS. An out-of-context WinEvent hook with a message loop sees a window that exists for
// 50 ms; polling EnumWindows would miss it.
//
//   watch.exe <windows.jsonl> <ready-file>
//
// Built as a windowless program (/target:winexe), so it has no console of its own: errors go to <ready-file>.err.
// The ready file is written once the hook is registered (arrange waits for it before the positive control). Each line:
// {"t": <unix ms>, "event": "create"|"show", "hwnd", "class", "pid", "tid", "image", "title", "visible", "session"}.
// pid is GetWindowThreadProcessId of the window: for a conhost window that is the console's client once conhost has
// named it (show), conhost itself before (create). The 4688 tree attributes either.
// Compiled on the runner with the inbox csc.exe (.NET Framework 4), no package.
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

static class Watch
{
    delegate void WinEventProc(IntPtr hook, uint ev, IntPtr hwnd, int idObject, int idChild, uint thread, uint time);

    [DllImport("user32.dll")] static extern IntPtr SetWinEventHook(uint min, uint max, IntPtr mod, WinEventProc proc, uint pid, uint tid, uint flags);
    [DllImport("user32.dll")] static extern int GetMessage(out MSG msg, IntPtr hwnd, uint min, uint max);
    [DllImport("user32.dll")] static extern bool TranslateMessage(ref MSG msg);
    [DllImport("user32.dll")] static extern IntPtr DispatchMessage(ref MSG msg);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd, StringBuilder name, int max);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int max);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr hwnd, uint flags);
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool QueryFullProcessImageName(IntPtr h, uint flags, StringBuilder name, ref int size);
    [DllImport("kernel32.dll")] static extern bool ProcessIdToSessionId(uint pid, out uint session);

    [StructLayout(LayoutKind.Sequential)]
    struct MSG { public IntPtr hwnd; public uint message; public IntPtr wParam; public IntPtr lParam; public uint time; public int x; public int y; }

    const uint EVENT_OBJECT_CREATE = 0x8000, EVENT_OBJECT_SHOW = 0x8002, WINEVENT_OUTOFCONTEXT = 0, GA_ROOT = 2;
    static StreamWriter output;
    static WinEventProc keep;   // the delegate must outlive the hook

    static string Json(string s)
    {
        if (s == null) return "null";
        var b = new StringBuilder("\"");
        foreach (char c in s)
        {
            if (c == '"' || c == '\\') b.Append('\\').Append(c);
            else if (c < 0x20) b.AppendFormat("\\u{0:x4}", (int)c);
            else b.Append(c);
        }
        return b.Append('"').ToString();
    }

    static string Image(uint pid)
    {
        IntPtr h = OpenProcess(0x1000 /* QUERY_LIMITED_INFORMATION */, false, pid);
        if (h == IntPtr.Zero) return null;
        try { var b = new StringBuilder(1024); int n = b.Capacity; return QueryFullProcessImageName(h, 0, b, ref n) ? b.ToString() : null; }
        finally { CloseHandle(h); }
    }

    static void OnEvent(IntPtr hook, uint ev, IntPtr hwnd, int idObject, int idChild, uint thread, uint time)
    {
        if (idObject != 0 || idChild != 0 || hwnd == IntPtr.Zero) return;            // OBJID_WINDOW itself only
        if (GetAncestor(hwnd, GA_ROOT) != hwnd) return;                                // top-level windows only
        var cls = new StringBuilder(256);
        GetClassName(hwnd, cls, cls.Capacity);
        string name = cls.ToString();
        if (name != "ConsoleWindowClass" && name != "CASCADIA_HOSTING_WINDOW_CLASS" && name != "PseudoConsoleWindow") return;
        uint pid;
        uint tid = GetWindowThreadProcessId(hwnd, out pid);
        var title = new StringBuilder(512);
        GetWindowText(hwnd, title, title.Capacity);
        uint session; if (!ProcessIdToSessionId(pid, out session)) session = uint.MaxValue;
        long ms = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds;
        string line = "{\"t\": " + ms + ", \"event\": \"" + (ev == EVENT_OBJECT_SHOW ? "show" : "create") + "\", \"hwnd\": " + hwnd.ToInt64()
            + ", \"class\": " + Json(name) + ", \"pid\": " + pid + ", \"tid\": " + tid + ", \"image\": " + Json(Image(pid))
            + ", \"title\": " + Json(title.ToString()) + ", \"visible\": " + (IsWindowVisible(hwnd) ? "true" : "false")
            + ", \"session\": " + session + "}";
        lock (output) { output.WriteLine(line); output.Flush(); }
    }

    static int Main(string[] args)
    {
        if (args.Length != 2) return 64;
        output = new StreamWriter(new FileStream(args[0], FileMode.Append, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false));
        keep = OnEvent;
        IntPtr hook = SetWinEventHook(EVENT_OBJECT_CREATE, EVENT_OBJECT_SHOW, IntPtr.Zero, keep, 0, 0, WINEVENT_OUTOFCONTEXT);
        if (hook == IntPtr.Zero) { File.WriteAllText(args[1] + ".err", "SetWinEventHook failed: " + Marshal.GetLastWin32Error()); return 1; }
        uint session; ProcessIdToSessionId((uint)System.Diagnostics.Process.GetCurrentProcess().Id, out session);
        File.WriteAllText(args[1], "{\"pid\": " + System.Diagnostics.Process.GetCurrentProcess().Id + ", \"session\": " + session + "}");
        MSG msg;
        while (GetMessage(out msg, IntPtr.Zero, 0, 0) > 0) { TranslateMessage(ref msg); DispatchMessage(ref msg); }
        return 0;
    }
}
