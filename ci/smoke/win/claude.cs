// win-jump's stand-in for Claude Code's CLI (design B.1), installed at %USERPROFILE%\.local\bin\claude.exe, where the
// client's core.host_executable looks after PATH. It implements the plugin commands Theodore runs, on Claude Code's own
// on-disk layout under CLAUDE_CONFIG_DIR (default %USERPROFILE%\.claude):
//
//   claude plugin marketplace add <url|folder>     plugins/known_marketplaces.json: theodore -> the url or the folder
//   claude plugin marketplace update theodore      fetch that url (or the folder's .claude-plugin/marketplace.json)
//                                                  into plugins/marketplaces/theodore/marketplace.json
//   claude plugin install theodore@theodore        download the archive the marketplace names, check its sha256,
//   claude plugin update theodore@theodore         unpack into plugins/cache/theodore/theodore/<version>/ and record it
//                                                  in plugins/installed_plugins.json (update: only when newer); a
//                                                  folder marketplace's "./plugins/theodore" is copied instead
//   claude plugin list --json                      the installed rows, as Claude Code prints them
//   claude plugin marketplace list                 the known marketplaces, a name a line
//   claude --version                               "2.0.0 (win-jump stand-in)"
//
// Every call appends one JSON line to %THEODORE_STANDIN_LOG% (default %TEMP%\standin-claude.jsonl): argv, its own pid
// and parent pid, GetConsoleWindow() and whether that window is visible. A call from a process started without
// CREATE_NO_WINDOW gets a console window of its own, so the stand-in is its own console detector.
// THEODORE_STANDIN_FROM=<v> (arrange only): `plugin install` takes theodore-<v>.zip from THEODORE_STANDIN_DL (the
// environment's download host) instead of the marketplace's current build, so the start state is the `from` version.
// Compiled on the runner with the inbox csc.exe (.NET Framework 4): System.IO.Compression for the zip, no package.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

static class StandIn
{
    [DllImport("kernel32.dll")] static extern IntPtr GetConsoleWindow();
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);

    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    static string Base { get { var d = Environment.GetEnvironmentVariable("CLAUDE_CONFIG_DIR"); return string.IsNullOrEmpty(d) ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".claude") : d; } }
    static string Plugins { get { return Path.Combine(Base, "plugins"); } }

    static int ParentPid()
    {
        try
        {
            using (var q = new System.Management.ManagementObjectSearcher("SELECT ParentProcessId FROM Win32_Process WHERE ProcessId=" + Process.GetCurrentProcess().Id))
                foreach (System.Management.ManagementObject o in q.Get()) return Convert.ToInt32(o["ParentProcessId"]);
        }
        catch (Exception) { }
        return -1;
    }

    static void Log(string[] args)
    {
        string path = Environment.GetEnvironmentVariable("THEODORE_STANDIN_LOG");
        if (string.IsNullOrEmpty(path)) path = Path.Combine(Path.GetTempPath(), "standin-claude.jsonl");
        IntPtr console = GetConsoleWindow();
        var row = new Dictionary<string, object> {
            { "t", (long)(DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalMilliseconds }, { "argv", args },
            { "pid", Process.GetCurrentProcess().Id }, { "ppid", ParentPid() },
            { "console", console.ToInt64() }, { "console_visible", console != IntPtr.Zero && IsWindowVisible(console) } };
        for (int i = 0; i < 20; i++)
        {
            try { File.AppendAllText(path, Json.Serialize(row) + "\n", new UTF8Encoding(false)); return; }
            catch (IOException) { System.Threading.Thread.Sleep(50); }
        }
    }

    static Dictionary<string, object> ReadJson(string path)
    {
        if (!File.Exists(path)) return new Dictionary<string, object>();
        return Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(path)) ?? new Dictionary<string, object>();
    }

    static void WriteJson(string path, object data)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        File.WriteAllText(path + ".tmp", Json.Serialize(data), new UTF8Encoding(false));
        if (File.Exists(path)) File.Delete(path);
        File.Move(path + ".tmp", path);
    }

    static byte[] Fetch(string url)
    {
        ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
        using (var web = new WebClient()) { web.Headers.Add("User-Agent", "win-jump-standin"); return web.DownloadData(url); }
    }

    static string Sha256(byte[] data)
    {
        using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(data)).Replace("-", "").ToLowerInvariant();
    }

    static int[] VersionKey(string v)
    {
        var m = Regex.Match(v ?? "", @"^(\d+)\.(\d+)\.(\d+)");
        return m.Success ? new[] { int.Parse(m.Groups[1].Value), int.Parse(m.Groups[2].Value), int.Parse(m.Groups[3].Value) } : new[] { -1, -1, -1 };
    }

    static bool Newer(string a, string b)
    {
        int[] x = VersionKey(a), y = VersionKey(b);
        for (int i = 0; i < 3; i++) if (x[i] != y[i]) return x[i] > y[i];
        return false;
    }

    static string MarketplaceFile { get { return Path.Combine(Plugins, "marketplaces", "theodore", "marketplace.json"); } }

    static int MarketplaceAdd(string url)
    {
        var known = ReadJson(Path.Combine(Plugins, "known_marketplaces.json"));
        bool local = Directory.Exists(url);      // a folder holding .claude-plugin/marketplace.json (Theodore's own copy)
        known["theodore"] = new Dictionary<string, object> {
            { "source", local ? new Dictionary<string, object> { { "source", "directory" }, { "path", Path.GetFullPath(url) } }
                              : new Dictionary<string, object> { { "source", "url" }, { "url", url } } },
            { "installLocation", Path.GetDirectoryName(MarketplaceFile) }, { "lastUpdated", DateTime.UtcNow.ToString("o") } };
        WriteJson(Path.Combine(Plugins, "known_marketplaces.json"), known);
        return MarketplaceUpdate("theodore");
    }

    static int MarketplaceUpdate(string name)
    {
        var known = ReadJson(Path.Combine(Plugins, "known_marketplaces.json"));
        if (!known.ContainsKey(name)) { Console.Error.WriteLine("Marketplace '" + name + "' not found"); return 1; }
        var source = (Dictionary<string, object>)((Dictionary<string, object>)known[name])["source"];
        byte[] body = source.ContainsKey("url") ? Fetch((string)source["url"])
            : File.ReadAllBytes(Path.Combine((string)source["path"], ".claude-plugin", "marketplace.json"));
        Directory.CreateDirectory(Path.GetDirectoryName(MarketplaceFile));
        File.WriteAllBytes(MarketplaceFile, body);
        Console.WriteLine("Successfully updated marketplace: " + name);
        return 0;
    }

    static Dictionary<string, object> MarketplacePlugin()
    {
        var market = ReadJson(MarketplaceFile);
        foreach (var p in (System.Collections.IEnumerable)market["plugins"])
        {
            var row = (Dictionary<string, object>)p;
            if ((string)row["name"] == "theodore") return row;
        }
        throw new Exception("the marketplace names no plugin theodore");
    }

    static string InstalledVersion()
    {
        var record = ReadJson(Path.Combine(Plugins, "installed_plugins.json"));
        if (!record.ContainsKey("plugins")) return null;
        var plugins = (Dictionary<string, object>)record["plugins"];
        if (!plugins.ContainsKey("theodore@theodore")) return null;
        foreach (var row in (System.Collections.IEnumerable)plugins["theodore@theodore"])
            return (string)((Dictionary<string, object>)row)["version"];
        return null;
    }

    static int Install(bool update)
    {
        string version, url, sha = null;
        string from = Environment.GetEnvironmentVariable("THEODORE_STANDIN_FROM");
        if (!update && !string.IsNullOrEmpty(from))
        {
            version = from;
            url = Environment.GetEnvironmentVariable("THEODORE_STANDIN_DL").TrimEnd('/') + "/plugin/theodore-" + from + ".zip";
        }
        else
        {
            var plugin = MarketplacePlugin();
            if (plugin["source"] is string)      // a local marketplace: "./plugins/theodore" under the marketplace folder
                return InstallFolder(update, (string)plugin["source"]);
            version = (string)plugin["version"];
            var source = (Dictionary<string, object>)plugin["source"];
            url = (string)source["url"];
            sha = source.ContainsKey("sha256") ? (string)source["sha256"] : null;
        }
        string have = InstalledVersion();
        if (update && have != null && !Newer(version, have))
        {
            Console.WriteLine("theodore@theodore is already at the latest version (" + have + ").");
            return 0;
        }
        byte[] zip = Fetch(url);
        if (sha != null && Sha256(zip) != sha.ToLowerInvariant()) { Console.Error.WriteLine("sha256 mismatch for " + url); return 1; }
        string dir = Path.Combine(Plugins, "cache", "theodore", "theodore", version);
        if (Directory.Exists(dir)) Directory.Delete(dir, true);
        Directory.CreateDirectory(dir);
        using (var archive = new ZipArchive(new MemoryStream(zip)))
            foreach (var entry in archive.Entries)
            {
                string target = Path.GetFullPath(Path.Combine(dir, entry.FullName));
                if (!target.StartsWith(Path.GetFullPath(dir) + Path.DirectorySeparatorChar)) throw new Exception("zip entry outside the folder: " + entry.FullName);
                if (entry.FullName.EndsWith("/")) { Directory.CreateDirectory(target); continue; }
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                entry.ExtractToFile(target, true);
            }
        Record(dir, version);
        Console.WriteLine((update ? "Plugin updated: theodore@theodore " + (have ?? "?") + " -> " : "Plugin installed: theodore@theodore ") + version);
        return 0;
    }

    static string LocalRoot()
    {
        var known = ReadJson(Path.Combine(Plugins, "known_marketplaces.json"));
        var source = (Dictionary<string, object>)((Dictionary<string, object>)known["theodore"])["source"];
        return source.ContainsKey("path") ? (string)source["path"] : null;
    }

    static int InstallFolder(bool update, string relative)
    {
        string root = LocalRoot();
        if (root == null) throw new Exception("a folder source in a marketplace that is not a folder");
        string from = Path.GetFullPath(Path.Combine(root, relative));
        var manifest = ReadJson(Path.Combine(from, ".claude-plugin", "plugin.json"));
        string version = (string)manifest["version"], have = InstalledVersion();
        if (update && have != null && !Newer(version, have))
        {
            Console.WriteLine("theodore@theodore is already at the latest version (" + have + ").");
            return 0;
        }
        string dir = Path.Combine(Plugins, "cache", "theodore", "theodore", version);
        if (Directory.Exists(dir)) Directory.Delete(dir, true);
        foreach (string file in Directory.GetFiles(from, "*", SearchOption.AllDirectories))
        {
            string target = Path.Combine(dir, file.Substring(from.Length).TrimStart(Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(target));
            File.Copy(file, target, true);
        }
        Record(dir, version);
        Console.WriteLine((update ? "Plugin updated: theodore@theodore " + (have ?? "?") + " -> " : "Plugin installed: theodore@theodore ") + version);
        return 0;
    }

    static void Record(string dir, string version)
    {
        var record = ReadJson(Path.Combine(Plugins, "installed_plugins.json"));
        record["version"] = 2;
        var plugins = record.ContainsKey("plugins") ? (Dictionary<string, object>)record["plugins"] : new Dictionary<string, object>();
        string now = DateTime.UtcNow.ToString("o");
        plugins["theodore@theodore"] = new object[] { new Dictionary<string, object> {
            { "scope", "user" }, { "installPath", dir }, { "version", version }, { "installedAt", now }, { "lastUpdated", now } } };
        record["plugins"] = plugins;
        WriteJson(Path.Combine(Plugins, "installed_plugins.json"), record);
    }

    static int List()
    {
        var rows = new List<object>();
        string v = InstalledVersion();
        if (v != null) rows.Add(new Dictionary<string, object> { { "id", "theodore@theodore" }, { "version", v }, { "scope", "user" }, { "enabled", true } });
        Console.WriteLine(Json.Serialize(rows));
        return 0;
    }

    static int Main(string[] args)
    {
        Log(args);
        try
        {
            string line = string.Join(" ", args);
            if (line == "--version") { Console.WriteLine("2.0.0 (win-jump stand-in)"); return 0; }
            if (args.Length == 4 && line.StartsWith("plugin marketplace add ")) return MarketplaceAdd(args[3]);
            if (line == "plugin marketplace update theodore") return MarketplaceUpdate("theodore");
            if (line == "plugin marketplace list") { foreach (var k in ReadJson(Path.Combine(Plugins, "known_marketplaces.json")).Keys) Console.WriteLine(k); return 0; }
            if (line == "plugin install theodore@theodore" || line == "plugin install theodore@theodore --scope user") return Install(false);
            if (line == "plugin update theodore@theodore") return Install(true);
            if (line == "plugin list --json") return List();
            Console.Error.WriteLine("win-jump stand-in: unsupported: claude " + line);
            return 2;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("win-jump stand-in: " + e.Message);
            return 1;
        }
    }
}
