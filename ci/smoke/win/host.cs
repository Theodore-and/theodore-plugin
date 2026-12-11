// win-jump's stand-in for an assistant's tool runner (design B.1): runs one command the way Claude Code's Bash tool
// does on Windows: CREATE_NO_WINDOW, stdin closed, stdout and stderr through pipes, the environment of this process
// (arrange and act set CLAUDE_CODE_SESSION_ID, CLAUDE_CONFIG_DIR and THEODORE_HOME before they call it). Theodore's
// detached jobs then inherit "no console", as they do under an assistant, so any console window they show is theirs.
//
//   host.exe <timeout seconds> <program> [args...]
//
// The command's output is copied to this process's stdout and stderr; the exit code is the command's, 124 on timeout
// (the command's whole tree is then killed).
using System;
using System.Diagnostics;
using System.Text;

static class Host
{
    // The quoting CommandLineToArgvW and the C runtime undo (the rules .NET Core's ArgumentList uses).
    static string Quote(string arg)
    {
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return arg;
        var b = new StringBuilder("\"");
        for (int i = 0; i < arg.Length; i++)
        {
            int slashes = 0;
            while (i < arg.Length && arg[i] == '\\') { slashes++; i++; }
            if (i == arg.Length) { b.Append('\\', slashes * 2); break; }
            if (arg[i] == '"') b.Append('\\', slashes * 2 + 1).Append('"');
            else b.Append('\\', slashes).Append(arg[i]);
        }
        return b.Append('"').ToString();
    }

    static int Main(string[] args)
    {
        if (args.Length < 2) { Console.Error.WriteLine("usage: host.exe <timeout seconds> <program> [args...]"); return 64; }
        int timeout = int.Parse(args[0]);
        var parts = new string[args.Length - 2];
        for (int i = 2; i < args.Length; i++) parts[i - 2] = Quote(args[i]);
        var info = new ProcessStartInfo(args[1], string.Join(" ", parts)) {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
        using (var p = new Process { StartInfo = info })
        {
            p.OutputDataReceived += (s, e) => { if (e.Data != null) Console.Out.WriteLine(e.Data); };
            p.ErrorDataReceived += (s, e) => { if (e.Data != null) Console.Error.WriteLine(e.Data); };
            p.Start();
            p.StandardInput.Close();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            if (!p.WaitForExit(timeout * 1000))
            {
                Console.Error.WriteLine("host.exe: timed out after " + timeout + " s: " + args[1]);
                Process.Start(new ProcessStartInfo("taskkill.exe", "/T /F /PID " + p.Id) { UseShellExecute = false, CreateNoWindow = true }).WaitForExit();
                return 124;
            }
            // A detached child of the command may hold the pipes open: wait for them a short while only.
            p.WaitForExit(2000);
            return p.ExitCode;
        }
    }
}
