// Theodore's guard for the Node processes its engine starts on behalf of a chat (`mcp --for claude-desktop`).
//
// Loaded first by NODE_OPTIONS (--require), beside Node's permission model (--permission), which already limits the
// file system to Theodore's folders and the deck's folder and refuses the inspector, WASI and process.binding. What
// the permission model of Node 24 does not limit is the network, and native addons, child processes and worker threads
// once allowed; this file closes them for the script a model wrote (deck.js):
//   - no network: the network modules answer with a refusal, and fetch, WebSocket and EventSource are gone;
//   - native addons only from the runtime's own node_modules (sharp, skia-canvas), never from a file a script wrote;
//   - other programs: only Node itself on one of the engine's own scripts;
//   - worker threads: only on one of the engine's own scripts (its build and drawing pools), with the parent's options.
// NODE_OPTIONS applies to every thread of the process, so a worker thread runs under the same permission model and
// this same guard.
// Everything is fixed before any other code runs and cannot be undone from inside the process: the originals are kept
// only in this closure, and the replaced properties are neither writable nor configurable.
"use strict";
(() => {
  const Module = require("module");
  const path = require("path");
  const fs = require("fs");

  // Every helper this guard calls is taken here, once, before any deck code runs, and only these references are called
  // afterwards: deck code shares this realm and can replace process.permission.has, fs.lstatSync, Set.prototype.has,
  // String.prototype.startsWith, Function.prototype.call and the rest, and a check that looked them up when it ran
  // could be steered or hand out what it guards (a review, 4 Dec 2026). No spread of an array and no for...of either:
  // both go through Array.prototype[Symbol.iterator], which a deck can replace. Methods are taken uncurried, as Node's
  // own primordials are, and called through the captured Reflect.apply.
  const ReflectApply = Reflect.apply;
  const ReflectConstruct = Reflect.construct;
  const ObjectCreate = Object.create;
  const ObjectGetOwnPropertySymbols = Object.getOwnPropertySymbols;
  const ObjectGetPrototypeOf = Object.getPrototypeOf;
  const ReflectOwnKeys = Reflect.ownKeys;
  const ReflectGetOwnPropertyDescriptor = Reflect.getOwnPropertyDescriptor;
  const uncurry = (fn) => (self, ...args) => ReflectApply(fn, self, args);
  const SymbolPrototypeDescription = uncurry(Object.getOwnPropertyDescriptor(Symbol.prototype, "description").get);
  const ObjectDefineProperty = Object.defineProperty;
  const ObjectFreeze = Object.freeze;
  const ObjectKeys = Object.keys;
  const ObjectHasOwn = Object.hasOwn;
  const ArrayIsArray = Array.isArray;
  const ArrayPrototypeIncludes = uncurry(Array.prototype.includes);
  const ArrayPrototypeSlice = uncurry(Array.prototype.slice);
  const ArrayPrototypeFilter = uncurry(Array.prototype.filter);
  const ArrayPrototypePush = uncurry(Array.prototype.push);
  const SetPrototypeHas = uncurry(Set.prototype.has);
  const MapPrototypeGet = uncurry(Map.prototype.get);
  const MapPrototypeSet = uncurry(Map.prototype.set);
  const MapPrototypeHas = uncurry(Map.prototype.has);
  const StringCtor = String;
  const StringPrototypeStartsWith = uncurry(String.prototype.startsWith);
  const StringPrototypeEndsWith = uncurry(String.prototype.endsWith);
  const StringPrototypeSlice = uncurry(String.prototype.slice);
  const StringPrototypeToLowerCase = uncurry(String.prototype.toLowerCase);
  const StringPrototypeSplit = uncurry(String.prototype.split);
  const JSONStringify = JSON.stringify;
  const ErrorCtor = Error;
  const ProxyCtor = Proxy;
  const URLCtor = URL;
  const BufferFrom = Buffer.from;
  const BufferAlloc = Buffer.alloc;
  const BufferPrototypeToString = uncurry(Buffer.prototype.toString);
  const isUint8Array = require("util").types.isUint8Array;
  const { fileURLToPath } = require("url");
  const pathResolve = path.resolve;
  const PATH_SEP = path.sep;
  const PATH_DELIMITER = path.delimiter;
  const realpathSync = fs.realpathSync;
  const lstatSync = fs.lstatSync;
  const S_IFMT = fs.constants.S_IFMT;
  const S_IFLNK = fs.constants.S_IFLNK;
  const isBuiltin = Module.isBuiltin;
  const nextTick = process.nextTick;
  const WINDOWS = process.platform === "win32";

  const refusal = (what) => {
    const error = new ErrorCtor(`${what} is not available to deck scripts that Theodore runs for a chat: no network, no other programs. ` +
                            "Use pictures from the user's files or Theodore's packs.");
    error.code = "ERR_THEODORE_SANDBOX";
    return error;
  };

  // Paths as fs reads them (a string, a Buffer, or a file: URL: an object whose href is one), read once and resolved
  // (absolute, no trailing separator, no . or ..); any other value is refused. Each guarded call checks this string and
  // hands the same string on, so the check and the call see one path. A file: URL once got past the link check (lstat
  // of "file:///..." fails), and so did a trailing slash: lstat of "link/" follows the link, and the rename then moved
  // the folder it points to (reviews of 4 Dec 2026).
  const asPath = (value) => {
    let file;
    if (typeof value === "string") file = value;
    else if (isUint8Array(value)) file = BufferPrototypeToString(BufferFrom(value), "utf8");
    else if (value && typeof value === "object") {
      const href = value.href;
      if (typeof href !== "string") throw refusal(`a path given as ${typeof value}`);
      file = fileURLToPath(new URLCtor(href));
    } else throw refusal(`a path given as ${value === null ? "null" : typeof value}`);
    return pathResolve(file);
  };

  const BLOCKED = new Set([
    "net", "tls", "http", "https", "http2", "dgram", "dns", "dns/promises", "cluster", "child_process", "worker_threads",
    "inspector", "inspector/promises", "wasi", "trace_events", "repl", "sqlite", "test", "test/reporters", "_http_agent", "_http_client",
    "_http_common", "_http_incoming", "_http_outgoing", "_http_server", "_tls_common", "_tls_wrap",
  ]);
  const bare = (request) => (typeof request === "string" && StringPrototypeStartsWith(request, "node:") ? StringPrototypeSlice(request, 5) : request);
  const blocked = (request) => typeof request === "string" && SetPrototypeHas(BLOCKED, bare(request)) &&
    (StringPrototypeStartsWith(request, "node:") || isBuiltin(request));

  // A blocked module loads as a stand-in: requiring it, reading or setting its properties succeeds (a library that
  // only names it, or patches it as the engine's own no_web_media.js does, keeps working); calling or constructing
  // anything from it throws. Nothing in it reaches the real module.
  // It lists the real module's export names, each as the refusing function: a library compiled by TypeScript copies a
  // module's own keys (`__importStar(require("http"))`) before `class Agent extends http.Agent`, and agent-base, which
  // skia-canvas loads, did that at load time, so every picture of a chat failed ("Class extends value undefined").
  const exportNames = (name) => {
    try { return ArrayPrototypeFilter(ObjectKeys(ReflectApply(load, Module, [name, null, false])), (key) => key !== "default" && key !== "__esModule"); }
    catch (_e) { return []; }
  };
  const standIn = (name) => {
    const refuse = function () { throw refusal(`node:${name}`); };
    const names = exportNames(name);
    return new ProxyCtor({}, {
      get: (target, key) => (key in target ? target[key] : typeof key === "symbol" || key === "__esModule" ? undefined : refuse),
      ownKeys: (target) => {
        const keys = ReflectOwnKeys(target);
        for (let i = 0; i < names.length; i++) if (!ArrayPrototypeIncludes(keys, names[i])) ArrayPrototypePush(keys, names[i]);
        return keys;
      },
      getOwnPropertyDescriptor: (target, key) => ReflectGetOwnPropertyDescriptor(target, key) ||
        (ArrayPrototypeIncludes(names, key) ? { value: refuse, writable: true, enumerable: true, configurable: true } : undefined),
    });
  };
  const standIns = new Map();
  const standInFor = (request) => {
    const name = bare(request);
    if (!MapPrototypeHas(standIns, name)) MapPrototypeSet(standIns, name, standIn(name));
    return MapPrototypeGet(standIns, name);
  };

  const fix = (object, key, value) => ObjectDefineProperty(object, key, { value, writable: false, configurable: false, enumerable: false });

  const load = Module._load;
  const inside = (file, root) => (WINDOWS ? StringPrototypeStartsWith(StringPrototypeToLowerCase(file), StringPrototypeToLowerCase(root))
                                          : StringPrototypeStartsWith(file, root));
  const realOrNull = (file) => { try { return realpathSync(StringCtor(file)); } catch (_e) { return null; } };

  // child_process: the engine starts two kinds of programs from a deck script's process: Node itself on one of its own
  // scripts (icon and SVG rasterising), and fc-match (a font lookup with a file-system fallback). The stand-in runs
  // only the first: this Node binary (never one found on PATH), a script inside the engine, no Node options before
  // it, the environment as it was when this process started (so NODE_OPTIONS, the permission model and this guard
  // apply to the child too), no shell. Everything else fails as a missing program would (spawnSync) or throws.
  const NODE = process.execPath;
  // The flags that confine this process (the permission model, its folders, this guard), from NODE_OPTIONS as the
  // client wrote it, or from the command line of a child this guard started. A child gets them on its command line,
  // not only in its environment: Node builds a child's environment with a for...of over its keys, which a deck can
  // steer by replacing the array iterator, and a child whose NODE_OPTIONS went missing ran unconfined (a review,
  // 4 Dec 2026). Taken here, before any deck code runs.
  const flagsOf = (text) => {                 // NODE_OPTIONS' own quoting: "..." with \ and \" inside
    const out = [];
    let token = "", quoted = false, any = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted && c === "\\" && i + 1 < text.length) { token += text[++i]; continue; }
      if (c === '"') { quoted = !quoted; any = true; continue; }
      if (!quoted && (c === " " || c === "\t")) { if (any || token) out.push(token); token = ""; any = false; continue; }
      token += c;
    }
    if (any || token) out.push(token);
    return out;
  };
  const CONFINING = ["--permission", "--allow-", "--disable-warning", "--require", "--no-experimental-sqlite", "--disable-sigusr1"];
  const confining = (flag) => CONFINING.some((prefix) => flag === prefix || flag.startsWith(prefix + "=") || (prefix === "--allow-" && flag.startsWith(prefix)));
  const FLAGS = ObjectFreeze((process.env.NODE_OPTIONS ? flagsOf(process.env.NODE_OPTIONS) : process.execArgv.slice()).filter(confining));
  const quote = (flag) => {
    const at = flag.indexOf("=");
    if (at < 0) return flag;
    return flag.slice(0, at + 1) + '"' + flag.slice(at + 1).replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
  };
  const ENV = ObjectFreeze({ ...process.env, NODE_OPTIONS: process.env.NODE_OPTIONS || FLAGS.map(quote).join(" ") });
  const scriptRoot = realOrNull(process.env.THEODORE_NODE_SCRIPT_ROOT || "");
  const childProcess = ReflectApply(load, Module, ["child_process", null, false]);
  const execFileSync = childProcess.execFileSync;
  const spawnSync = childProcess.spawnSync;
  const KEPT = ["encoding", "timeout", "maxBuffer", "windowsHide", "stdio", "input", "killSignal", "cwd"];
  // The arguments a child gets: the confining flags, the engine script by its real path, then the rest as strings.
  const checked = (file, args) => {
    if (!(file === "node" || file === NODE) || !ArrayIsArray(args) || args.length === 0) throw refusal(`running ${StringCtor(file)}`);
    const first = args[0];
    const script = realOrNull(first);
    if (!scriptRoot || !script || !inside(script, scriptRoot + PATH_SEP) || !StringPrototypeEndsWith(script, ".js")) throw refusal(`running ${StringCtor(file)} ${StringCtor(first)}`);
    const out = [];
    for (let i = 0; i < FLAGS.length; i++) ArrayPrototypePush(out, FLAGS[i]);
    ArrayPrototypePush(out, script);
    const rest = ArrayPrototypeSlice(args, 1);
    for (let i = 0; i < rest.length; i++) ArrayPrototypePush(out, StringCtor(rest[i]));
    return out;
  };
  const options = (given) => {
    const out = { __proto__: null };            // nothing inherited: a deck can add to Object.prototype
    for (let i = 0; i < KEPT.length; i++) if (given && ObjectHasOwn(given, KEPT[i])) out[KEPT[i]] = given[KEPT[i]];
    out.env = { __proto__: null, ...ENV };
    out.shell = false;
    return out;
  };
  const cpStandIn = standIn("child_process");
  const cpFacade = new ProxyCtor({}, {
    get: (_t, key) => {
      if (key === "execFileSync") return (file, args, given) => ReflectApply(execFileSync, childProcess, [NODE, checked(file, args), options(given)]);
      if (key === "spawnSync") return (file, args, given) => {
        try {
          return ReflectApply(spawnSync, childProcess, [NODE, checked(file, args), options(given)]);
        } catch (error) {
          const empty = given && given.encoding && given.encoding !== "buffer" ? "" : BufferAlloc(0);
          return { pid: 0, output: [null, empty, empty], stdout: empty, stderr: empty, status: null, signal: null, error };
        }
      };
      return cpStandIn[key];
    },
  });

  // worker_threads: the engine's own pools start threads on its own scripts (the 2.0 build worker, js/worker.js; the
  // renderer's drawing pool, js/render/pool.js); a chat's builds and drawings then run as fast as elsewhere (the
  // coordinator, 25 Nov, on lane F's finding). The stand-in's Worker starts a thread only on a .js file inside the
  // engine's scripts, by its resolved path, never on code given as text, and with the parent's Node options.
  const workerThreads = ReflectApply(load, Module, ["worker_threads", null, false]);
  const workerScript = (filename) => {
    let file = null;
    try { file = asPath(filename); } catch (_e) { file = null; }
    const real = file && realOrNull(file);
    if (!scriptRoot || !real || !inside(real, scriptRoot + PATH_SEP) || !StringPrototypeEndsWith(real, ".js")) throw refusal(`a worker thread on ${StringCtor(filename)}`);
    return real;
  };
  // Not a subclass: `class extends Worker` left the real class one prototype step away (Object.getPrototypeOf(Worker),
  // or an instance's prototype's prototype's constructor), and through it a thread on text with env: {} ran with no
  // guard and no permission model (a review, 4 Dec 2026). GuardedWorker is a plain function whose own prototype
  // inherits the real one, the thread is built through the captured Reflect.construct, and the real prototype's
  // constructor is GuardedWorker, fixed.
  const RealWorker = workerThreads.Worker;
  const GuardedWorker = function Worker(filename, given) {
    if (new.target === undefined) throw new TypeError("Class constructor Worker cannot be invoked without 'new'");
    const options = given && typeof given === "object" ? { __proto__: null, ...given } : { __proto__: null };
    if (options.eval) throw refusal("a worker thread on code given as text");
    delete options.execArgv;
    // Always the guard's own environment: a thread reads its permission model from the NODE_OPTIONS of the
    // environment it is given, and one given env: {}, or started after the deck emptied process.env, ran with no
    // permission model and no guard (a review, 4 Dec 2026).
    options.env = { ...ENV };
    const worker = ReflectConstruct(RealWorker, [workerScript(filename), options], new.target);
    lockHandle(worker);
    return worker;
  };
  // Behind every worker is its native handle (a symbol-keyed property), whose constructor is Node's internal Worker
  // class: through it a thread on the deck's text, with no permission model and no guard, ran `id` (a review,
  // 4 Dec 2026, X1). At the first worker of each thread, before the caller holds it, that class's prototype gets a
  // fixed constructor that only refuses. Without the handle (another Node) no worker is made at all.
  let handleLocked = false;
  const refusingConstructor = function Worker() { throw refusal("a worker thread built from Node's internal class"); };
  const lockHandle = (worker) => {
    if (handleLocked) return;
    const symbols = ObjectGetOwnPropertySymbols(worker);
    for (let i = 0; i < symbols.length; i++) {
      if (SymbolPrototypeDescription(symbols[i]) !== "kHandle") continue;
      const handle = worker[symbols[i]];
      const proto = handle && typeof handle === "object" ? ObjectGetPrototypeOf(handle) : null;
      if (proto) ObjectDefineProperty(proto, "constructor", { value: refusingConstructor, writable: false, configurable: false, enumerable: false });
      handleLocked = true;
    }
    if (!handleLocked) throw refusal("a worker thread whose handle this guard cannot find");
  };
  const guardedPrototype = ObjectCreate(RealWorker.prototype);
  ObjectDefineProperty(guardedPrototype, "constructor", { value: GuardedWorker, writable: false, configurable: false, enumerable: false });
  ObjectDefineProperty(GuardedWorker, "prototype", { value: guardedPrototype, writable: false, configurable: false, enumerable: false });
  ObjectDefineProperty(RealWorker.prototype, "constructor", { value: GuardedWorker, writable: false, configurable: false, enumerable: false });
  ObjectFreeze(GuardedWorker);
  const wtFacade = ObjectFreeze({ ...workerThreads, Worker: GuardedWorker });
  // node:module (register, registerHooks, createRequire), vm and v8 for code that is not the engine's: a requester
  // whose real path is outside the engine's scripts and the runtime's node_modules, or none (G1 of the N1 plan).
  const DECK_REFUSED = new Set(["module", "vm", "v8"]);
  const trustedRoots = [];
  if (scriptRoot) ArrayPrototypePush(trustedRoots, scriptRoot + PATH_SEP);
  const addonRoots = StringPrototypeSplit(StringCtor(process.env.THEODORE_NODE_ADDON_ROOTS || ""), PATH_DELIMITER);
  for (let i = 0; i < addonRoots.length; i++) {
    const real = addonRoots[i] ? realOrNull(addonRoots[i]) : null;
    if (real) ArrayPrototypePush(trustedRoots, real + PATH_SEP);
  }
  // Node's own `node -e` (the engine resolves an icon named by words that way) asks for node:module with the inline
  // code's module as the parent, before any of that code runs. Only node:module is let through for it: whoever can
  // name such a parent already holds Module, and register and registerHooks are fixed below whatever the way in.
  const evalParent = (parent) => parent && typeof parent === "object" && (parent.id === "<eval>" || parent.id === "[eval]") &&
    (parent.filename === null || parent.filename === undefined);
  const trusted = (parent) => {
    const file = parent && typeof parent === "object" && typeof parent.filename === "string" ? realOrNull(parent.filename) : null;
    for (let i = 0; file && i < trustedRoots.length; i++) if (inside(file, trustedRoots[i])) return true;
    return false;
  };
  const standInOf = (request) => {
    const name = bare(request);
    if (name === "child_process") return cpFacade;
    if (name === "worker_threads") return wtFacade;
    return standInFor(request);
  };

  fix(Module, "_load", function (request, parent, isMain) {
    if (blocked(request)) return standInOf(request);
    if (typeof request === "string" && SetPrototypeHas(DECK_REFUSED, bare(request)) && isBuiltin(request) && !trusted(parent) &&
        !(bare(request) === "module" && evalParent(parent))) throw refusal(`node:${bare(request)}`);
    return ReflectApply(load, this, [request, parent, isMain]);
  });
  if (typeof process.getBuiltinModule === "function") {
    const builtin = process.getBuiltinModule;
    fix(process, "getBuiltinModule", (id) => {
      if (blocked(id)) return standInOf(id);
      if (typeof id === "string" && SetPrototypeHas(DECK_REFUSED, bare(id))) throw refusal(`node:${bare(id)}`);
      return builtin(id);
    });
  }
  // Signals: Node's permission model does not limit them in Node 24. A deck could end the user's other processes, or
  // open another Node process's inspector with SIGUSR1 or process._debugProcess and run code there (a plan's
  // measurement, 4 Dec 2026, SIG-1). Only this process's own pid may be signalled (the engine's worker ends itself so).
  const PID = process.pid;
  const own = (pid) => (typeof pid === "number" && pid === PID) || (typeof pid === "string" && pid === StringCtor(PID));
  for (let i = 0; i < 2; i++) {
    const name = ["kill", "_kill"][i];
    const original = process[name];
    if (typeof original !== "function") continue;
    fix(process, name, function (pid, ...rest) {
      if (!own(pid)) throw refusal(`a signal to another process (process.${name})`);
      const args = [pid];
      for (let j = 0; j < rest.length; j++) ArrayPrototypePush(args, rest[j]);
      return ReflectApply(original, process, args);
    });
  }
  // process._debugProcess opens a Node process's inspector, its own too: on Windows by a remote thread, which
  // --disable-sigusr1 does not stop (a review, 4 Dec 2026). No pid at all.
  if (typeof process._debugProcess === "function") fix(process, "_debugProcess", function () { throw refusal("process._debugProcess"); });
  // os.setPriority on another process would change a program of the user's: only this process (no pid, 0 or its own).
  const os = ReflectApply(load, Module, ["os", null, false]);
  const setPriority = os.setPriority;
  if (typeof setPriority === "function") {
    fix(os, "setPriority", function (pid, priority) {
      if (priority !== undefined && !(pid === 0 || own(pid))) throw refusal("the priority of another process (os.setPriority)");
      return priority === undefined ? ReflectApply(setPriority, os, [pid]) : ReflectApply(setPriority, os, [pid, priority]);
    });
  }
  // process.execve replaces this process with any program, unconfined (a review, 4 Dec 2026): no use for the engine.
  if (typeof process.execve === "function") fix(process, "execve", function execve() { throw refusal("process.execve"); });
  // import() and ESM `import` do not go through Module._load: a blocked module imported that way resolves to a module
  // whose default export is the same stand-in (pptxgenjs imports node:https's default for media given by URL).
  if (typeof Module.registerHooks !== "function") throw refusal("this Node version (no module.registerHooks)");
  const STAND_IN = Symbol.for("theodore.sandbox.standIn");
  fix(globalThis, STAND_IN, (name) => standInOf(name));
  const SCHEME = "theodore-blocked:";
  Module.registerHooks({
    resolve(specifier, context, next) {
      if (blocked(specifier) && !ArrayPrototypeIncludes(context.conditions || [], "require")) return { url: SCHEME + bare(specifier), shortCircuit: true };
      // An import (a require is checked in Module._load, where its parent is known).
      if (typeof specifier === "string" && SetPrototypeHas(DECK_REFUSED, bare(specifier)) && isBuiltin(specifier) &&
          !ArrayPrototypeIncludes(context.conditions || [], "require")) {
        let parentFile = null;
        try { parentFile = context.parentURL ? fileURLToPath(new URLCtor(context.parentURL)) : null; } catch (_e) { parentFile = null; }
        if (!trusted(parentFile ? { filename: parentFile } : null)) throw refusal(`node:${bare(specifier)}`);
      }
      return next(specifier, context);
    },
    load(url, context, next) {
      if (typeof url === "string" && StringPrototypeStartsWith(url, SCHEME)) {
        const name = JSONStringify(StringPrototypeSlice(url, SCHEME.length));
        return { format: "module", shortCircuit: true, source: `export default globalThis[Symbol.for("theodore.sandbox.standIn")](${name});` };
      }
      return next(url, context);
    },
  });
  // No more hooks after the guard's own: Module.register starts a loader-hooks thread that runs a module without this
  // guard (a review, 4 Dec 2026), and a hook registered later runs before the guard's and could resolve a blocked
  // module to the real one.
  fix(Module, "register", function register() { throw refusal("module.register"); });
  fix(Module, "registerHooks", function registerHooks() { throw refusal("module.registerHooks"); });

  // Links: Node's permission model follows a link to wherever it points, and refuses to make one (symlinkSync, linkSync),
  // but fs.cpSync of a folder without a filter takes a native path that copies the links inside it as links, unchecked:
  // a deck copied a folder of the engine holding a link into the runtime into its own writable home, then wrote through
  // the copy into the runtime (a review, 4 Dec 2026). cpSync always takes the checked path here (a filter is always
  // given), which refuses a link; and a link is never renamed or moved, so none can be put where writes go (asPath).
  const cpSync = fs.cpSync;
  fix(fs, "cpSync", function (src, dest, given) {
    const opts = given && typeof given === "object" ? { __proto__: null, ...given } : { __proto__: null };
    const filter = typeof opts.filter === "function" ? opts.filter : null;
    opts.filter = (from, to) => (filter ? filter(from, to) : true);
    return ReflectApply(cpSync, fs, [asPath(src), asPath(dest), opts]);
  });
  // A link by its mode bits (an own property of the Stats object), never by a method a deck could replace.
  const isLink = (file) => { try { return (lstatSync(file).mode & S_IFMT) === S_IFLNK; } catch (_e) { return false; } };
  const renameSync = fs.renameSync;
  fix(fs, "renameSync", function (from, to) {
    const source = asPath(from), target = asPath(to);
    if (isLink(source)) throw refusal(`moving the link ${source}`);
    return ReflectApply(renameSync, fs, [source, target]);
  });
  const rename = fs.rename;
  fix(fs, "rename", function (from, to, callback) {
    const source = asPath(from), target = asPath(to);
    if (isLink(source)) { const error = refusal(`moving the link ${source}`); if (typeof callback === "function") nextTick(callback, error); return; }
    return ReflectApply(rename, fs, [source, target, callback]);
  });
  const promises = fs.promises;
  const promisesRename = promises.rename;
  fix(promises, "rename", async function (from, to) {
    const source = asPath(from), target = asPath(to);
    if (isLink(source)) throw refusal(`moving the link ${source}`);
    return ReflectApply(promisesRename, promises, [source, target]);
  });

  // ESM imports of node:fs see the replacements too (a builtin's named exports are copied until synced).
  if (typeof Module.syncBuiltinESMExports === "function") Module.syncBuiltinESMExports();

  // The network: Node 24's permission model does not limit it (Node 26 does). The guard's stand-ins cover the modules, but
  // their classes are reachable without them: tty's streams inherit net.Socket, and a deck connected through
  // Object.getPrototypeOf(tty.ReadStream.prototype).constructor to a TCP listener and to a unix socket outside every
  // grant (a plan's measurement, 4 Dec 2026, NET-1). Every route to a socket ends at these methods of the classes
  // themselves (tls, http, http2 and fetch build on net.Socket), so they only refuse. JavaScript in the deck's realm:
  // the best a fence can be until the runtime has Node 26's network permission.
  const net = ReflectApply(load, Module, ["net", null, false]);
  const dgram = ReflectApply(load, Module, ["dgram", null, false]);
  const sockets = [[net.Socket.prototype, "connect"], [net.Server.prototype, "listen"], [dgram.Socket.prototype, "bind"],
                   [dgram.Socket.prototype, "send"], [dgram.Socket.prototype, "connect"]];
  for (let i = 0; i < sockets.length; i++) {
    const what = sockets[i][1];
    fix(sockets[i][0], what, function () { throw refusal(`the network (a socket's ${what})`); });
  }
  // Below net.Socket, the native handle classes are reachable from the standard streams: process.stdout._handle's
  // constructor is Node's Pipe class, and `new Pipe(1)` with bind and listen gave a listening unix socket outside every
  // grant that accepted a local client (a review, 4 Dec 2026, N0-1). The standard streams are made now, and on each of
  // their handle classes (Pipe, TTY, or TCP if one is ever there) the constructor only refuses, as X1's, and bind,
  // bind6, listen, connect and connect6 refuse. open stays: Node's own net code builds these handles from its binding
  // (never through .constructor) and opens them on a descriptor, which net.Socket({ fd }) needs and which reaches no
  // network; a deck holds no handle of its own to open.
  const handleRefusal = function Handle() { throw refusal("a native socket handle"); };
  const lockedClasses = [];
  for (let i = 0; i < 3; i++) {
    let stream = null;
    try { stream = process[["stdin", "stdout", "stderr"][i]]; } catch (_e) { stream = null; }
    const handle = stream && stream._handle;
    const proto = handle && typeof handle === "object" ? ObjectGetPrototypeOf(handle) : null;
    if (!proto || ArrayPrototypeIncludes(lockedClasses, proto)) continue;
    ArrayPrototypePush(lockedClasses, proto);
    ObjectDefineProperty(proto, "constructor", { value: handleRefusal, writable: false, configurable: false, enumerable: false });
    const methods = ["bind", "bind6", "listen", "connect", "connect6"];
    for (let j = 0; j < methods.length; j++) {
      const what = methods[j];
      if (typeof proto[what] === "function") fix(proto, what, function () { throw refusal(`the network (a native handle's ${what})`); });
    }
  }
  for (const name of ["fetch", "WebSocket", "EventSource"]) {
    const gone = () => { throw refusal(name); };
    try { Object.defineProperty(globalThis, name, { get: () => gone, set: () => {}, configurable: false }); } catch (_e) { /* not defined */ }
  }

  // Native addons: only files under the folders named in THEODORE_NODE_ADDON_ROOTS (the runtime's node_modules).
  const roots = [];
  const named = StringPrototypeSplit(StringCtor(process.env.THEODORE_NODE_ADDON_ROOTS || ""), PATH_DELIMITER);
  for (let i = 0; i < named.length; i++) {
    const real = named[i] ? realOrNull(named[i]) : null;
    if (real) ArrayPrototypePush(roots, real + PATH_SEP);
  }
  const LONG = "\\\\?\\";             // Windows' long-path prefix
  const dlopen = process.dlopen;
  fix(process, "dlopen", function (module, filename, flags) {
    let file = StringCtor(filename);
    if (StringPrototypeStartsWith(file, LONG)) file = StringPrototypeSlice(file, LONG.length);
    const real = realOrNull(file);
    let ok = false;
    for (let i = 0; real && i < roots.length; i++) if (inside(real, roots[i])) ok = true;
    if (!ok) throw refusal("a native addon outside Theodore's runtime");
    return ReflectApply(dlopen, this, flags === undefined ? [module, filename] : [module, filename, flags]);
  });
})();
