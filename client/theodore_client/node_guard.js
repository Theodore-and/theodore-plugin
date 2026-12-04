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
  const ReflectOwnKeys = Reflect.ownKeys;
  const ReflectGetOwnPropertyDescriptor = Reflect.getOwnPropertyDescriptor;
  const uncurry = (fn) => (self, ...args) => ReflectApply(fn, self, args);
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
  const statSync = fs.statSync;
  const JSONParse = JSON.parse;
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
    "inspector", "inspector/promises", "wasi", "trace_events", "repl", "sqlite", "_http_agent", "_http_client",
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
  const CONFINING = ["--permission", "--allow-", "--disable-warning", "--require"];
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
  class GuardedWorker extends workerThreads.Worker {
    constructor(filename, given) {
      const options = given && typeof given === "object" ? { __proto__: null, ...given } : { __proto__: null };
      if (options.eval) throw refusal("a worker thread on code given as text");
      delete options.execArgv;
      // Always the guard's own environment: a thread reads its permission model from the NODE_OPTIONS of the
      // environment it is given, and one given env: {}, or started after the deck emptied process.env, ran with no
      // permission model and no guard (a review, 4 Dec 2026).
      options.env = { ...ENV };
      super(workerScript(filename), options);
    }
  }
  const wtFacade = ObjectFreeze({ ...workerThreads, Worker: GuardedWorker });
  const standInOf = (request) => {
    const name = bare(request);
    if (name === "child_process") return cpFacade;
    if (name === "worker_threads") return wtFacade;
    return standInFor(request);
  };

  fix(Module, "_load", function (request, parent, isMain) {
    if (blocked(request)) return standInOf(request);
    return ReflectApply(load, this, [request, parent, isMain]);
  });
  if (typeof process.getBuiltinModule === "function") {
    const builtin = process.getBuiltinModule;
    fix(process, "getBuiltinModule", (id) => (blocked(id) ? standInOf(id) : builtin(id)));
  }
  // import() and ESM `import` do not go through Module._load: a blocked module imported that way resolves to a module
  // whose default export is the same stand-in (pptxgenjs imports node:https's default for media given by URL).
  if (typeof Module.registerHooks !== "function") throw refusal("this Node version (no module.registerHooks)");
  const STAND_IN = Symbol.for("theodore.sandbox.standIn");
  fix(globalThis, STAND_IN, (name) => standInOf(name));
  const SCHEME = "theodore-blocked:";
  Module.registerHooks({
    resolve(specifier, context, next) {
      if (blocked(specifier) && !ArrayPrototypeIncludes(context.conditions || [], "require")) return { url: SCHEME + bare(specifier), shortCircuit: true };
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

  for (const name of ["fetch", "WebSocket", "EventSource"]) {
    const gone = () => { throw refusal(name); };
    try { Object.defineProperty(globalThis, name, { get: () => gone, set: () => {}, configurable: false }); } catch (_e) { /* not defined */ }
  }

  // Native addons: exactly the binding files the client named in THEODORE_NODE_ADDONS (their real paths and sizes; the
  // client pins each by SHA-256), never a file a script wrote. Each load is wrapped, every time (loading a binding
  // again gives fresh raw functions): the raw dlopen fills an object of this guard's own, never the caller's (a setter
  // there would see the raw exports); the binding's export names must be exactly those of a table below, or the load
  // is refused; and the caller gets only a frozen facade of closures, built by that table's policy (a review,
  // 4 Dec 2026). No seal by count: each thread loads its own copy, and the renderer's pool threads load skia-canvas
  // after the main thread has.
  const SHARP = ObjectFreeze(["metadata", "pipeline", "cache", "concurrency", "counters", "simd", "libvipsVersion", "format",
                              "block", "_maxColourDistance", "_isUsingJemalloc", "_isUsingX64V2", "stats"]);   // sharp 0.35.5
  const SKIA = ObjectFreeze([                       // skia-canvas 3.0.8
    "Image_new", "Image_get_src", "Image_set_src", "Image_set_data", "Image_get_width", "Image_get_height",
    "Image_get_complete", "Image_pixels", "Path2D_new", "Path2D_from_path", "Path2D_from_svg", "Path2D_addPath",
    "Path2D_closePath", "Path2D_moveTo", "Path2D_lineTo", "Path2D_bezierCurveTo", "Path2D_quadraticCurveTo",
    "Path2D_conicCurveTo", "Path2D_arc", "Path2D_arcTo", "Path2D_ellipse", "Path2D_rect", "Path2D_roundRect",
    "Path2D_op", "Path2D_interpolate", "Path2D_simplify", "Path2D_unwind", "Path2D_round", "Path2D_trim",
    "Path2D_jitter", "Path2D_offset", "Path2D_transform", "Path2D_bounds", "Path2D_contains", "Path2D_edges",
    "Path2D_get_d", "Path2D_set_d", "CanvasGradient_linear", "CanvasGradient_radial", "CanvasGradient_conic",
    "CanvasGradient_addColorStop", "CanvasGradient_repr", "CanvasPattern_from_image", "CanvasPattern_from_image_data",
    "CanvasPattern_from_canvas", "CanvasPattern_setTransform", "CanvasPattern_repr", "CanvasTexture_new",
    "CanvasTexture_repr", "FontLibrary_get_families", "FontLibrary_has", "FontLibrary_family",
    "FontLibrary_addFamily", "FontLibrary_reset", "Canvas_new", "Canvas_get_engine", "Canvas_set_engine",
    "Canvas_get_engine_status", "Canvas_get_width", "Canvas_set_width", "Canvas_get_height", "Canvas_set_height",
    "Canvas_save", "Canvas_saveSync", "Canvas_toBuffer", "Canvas_toBufferSync", "CanvasRenderingContext2D_new",
    "CanvasRenderingContext2D_resetSize", "CanvasRenderingContext2D_get_size", "CanvasRenderingContext2D_set_size",
    "CanvasRenderingContext2D_reset", "CanvasRenderingContext2D_save", "CanvasRenderingContext2D_restore",
    "CanvasRenderingContext2D_transform", "CanvasRenderingContext2D_translate", "CanvasRenderingContext2D_scale",
    "CanvasRenderingContext2D_rotate", "CanvasRenderingContext2D_resetTransform",
    "CanvasRenderingContext2D_get_currentTransform", "CanvasRenderingContext2D_set_currentTransform",
    "CanvasRenderingContext2D_createProjection", "CanvasRenderingContext2D_beginPath",
    "CanvasRenderingContext2D_rect", "CanvasRenderingContext2D_roundRect", "CanvasRenderingContext2D_arc",
    "CanvasRenderingContext2D_ellipse", "CanvasRenderingContext2D_moveTo", "CanvasRenderingContext2D_lineTo",
    "CanvasRenderingContext2D_arcTo", "CanvasRenderingContext2D_bezierCurveTo",
    "CanvasRenderingContext2D_quadraticCurveTo", "CanvasRenderingContext2D_conicCurveTo",
    "CanvasRenderingContext2D_closePath", "CanvasRenderingContext2D_isPointInPath",
    "CanvasRenderingContext2D_isPointInStroke", "CanvasRenderingContext2D_clip", "CanvasRenderingContext2D_fill",
    "CanvasRenderingContext2D_stroke", "CanvasRenderingContext2D_fillRect", "CanvasRenderingContext2D_strokeRect",
    "CanvasRenderingContext2D_clearRect", "CanvasRenderingContext2D_get_fillStyle",
    "CanvasRenderingContext2D_set_fillStyle", "CanvasRenderingContext2D_get_strokeStyle",
    "CanvasRenderingContext2D_set_strokeStyle", "CanvasRenderingContext2D_getLineDash",
    "CanvasRenderingContext2D_setLineDash", "CanvasRenderingContext2D_get_lineCap",
    "CanvasRenderingContext2D_set_lineCap", "CanvasRenderingContext2D_get_lineDashFit",
    "CanvasRenderingContext2D_set_lineDashFit", "CanvasRenderingContext2D_get_lineDashMarker",
    "CanvasRenderingContext2D_set_lineDashMarker", "CanvasRenderingContext2D_get_lineDashOffset",
    "CanvasRenderingContext2D_set_lineDashOffset", "CanvasRenderingContext2D_get_lineJoin",
    "CanvasRenderingContext2D_set_lineJoin", "CanvasRenderingContext2D_get_lineWidth",
    "CanvasRenderingContext2D_set_lineWidth", "CanvasRenderingContext2D_get_miterLimit",
    "CanvasRenderingContext2D_set_miterLimit", "CanvasRenderingContext2D_drawImage",
    "CanvasRenderingContext2D_drawCanvas", "CanvasRenderingContext2D_getImageData",
    "CanvasRenderingContext2D_putImageData", "CanvasRenderingContext2D_get_imageSmoothingEnabled",
    "CanvasRenderingContext2D_set_imageSmoothingEnabled", "CanvasRenderingContext2D_get_imageSmoothingQuality",
    "CanvasRenderingContext2D_set_imageSmoothingQuality", "CanvasRenderingContext2D_fillText",
    "CanvasRenderingContext2D_strokeText", "CanvasRenderingContext2D_measureText",
    "CanvasRenderingContext2D_outlineText", "CanvasRenderingContext2D_get_font", "CanvasRenderingContext2D_set_font",
    "CanvasRenderingContext2D_get_textAlign", "CanvasRenderingContext2D_set_textAlign",
    "CanvasRenderingContext2D_get_textBaseline", "CanvasRenderingContext2D_set_textBaseline",
    "CanvasRenderingContext2D_get_direction", "CanvasRenderingContext2D_set_direction",
    "CanvasRenderingContext2D_get_letterSpacing", "CanvasRenderingContext2D_set_letterSpacing",
    "CanvasRenderingContext2D_get_wordSpacing", "CanvasRenderingContext2D_set_wordSpacing",
    "CanvasRenderingContext2D_get_fontHinting", "CanvasRenderingContext2D_set_fontHinting",
    "CanvasRenderingContext2D_get_fontVariant", "CanvasRenderingContext2D_set_fontVariant",
    "CanvasRenderingContext2D_get_fontStretch", "CanvasRenderingContext2D_set_fontStretch",
    "CanvasRenderingContext2D_get_textWrap", "CanvasRenderingContext2D_set_textWrap",
    "CanvasRenderingContext2D_get_textDecoration", "CanvasRenderingContext2D_set_textDecoration",
    "CanvasRenderingContext2D_get_globalAlpha", "CanvasRenderingContext2D_set_globalAlpha",
    "CanvasRenderingContext2D_get_globalCompositeOperation", "CanvasRenderingContext2D_set_globalCompositeOperation",
    "CanvasRenderingContext2D_get_filter", "CanvasRenderingContext2D_set_filter",
    "CanvasRenderingContext2D_get_shadowBlur", "CanvasRenderingContext2D_set_shadowBlur",
    "CanvasRenderingContext2D_get_shadowColor", "CanvasRenderingContext2D_set_shadowColor",
    "CanvasRenderingContext2D_get_shadowOffsetX", "CanvasRenderingContext2D_get_shadowOffsetY",
    "CanvasRenderingContext2D_set_shadowOffsetX", "CanvasRenderingContext2D_set_shadowOffsetY", "App_register",
    "App_activate", "App_quit", "App_closeWindow", "App_openWindow", "App_setRate", "App_setMode",
  ]);
  const ADDONS = [];
  try {
    const given = JSONParse(StringCtor(process.env.THEODORE_NODE_ADDONS || "[]"));
    for (let i = 0; ArrayIsArray(given) && i < given.length; i++) {
      const entry = given[i];
      if (entry && typeof entry.path === "string" && typeof entry.size === "number") ArrayPrototypePush(ADDONS, ObjectFreeze({ path: entry.path, size: entry.size }));
    }
  } catch (_e) { /* none: no native addon loads */ }
  const sameFile = (a, b) => (WINDOWS ? StringPrototypeToLowerCase(a) === StringPrototypeToLowerCase(b) : a === b);
  const addonFor = (real) => {
    for (let i = 0; i < ADDONS.length; i++) if (sameFile(ADDONS[i].path, real)) return ADDONS[i];
    return null;
  };
  const sameNames = (names, table) => {
    if (names.length !== table.length) return false;
    for (let i = 0; i < table.length; i++) if (!ArrayPrototypeIncludes(names, table[i])) return false;
    return true;
  };
  // A function of the binding called with its own arguments and the raw binding as `this`, which never leaves here.
  const passThrough = (raw, fn) => function (...args) { return ReflectApply(fn, raw, args); };
  const POLICIES = [
    { table: SHARP, policy: (name, fn, raw) => passThrough(raw, fn) },
    { table: SKIA, policy: (name, fn, raw) => passThrough(raw, fn) },
  ];
  const facadeFor = (raw) => {
    const names = ObjectKeys(raw);
    let chosen = null;
    for (let i = 0; i < POLICIES.length; i++) if (sameNames(names, POLICIES[i].table)) chosen = POLICIES[i];
    if (!chosen) throw refusal("a native addon this guard has no table for");
    const facade = { __proto__: null };
    for (let i = 0; i < names.length; i++) {
      const fn = raw[names[i]];
      if (typeof fn !== "function") throw refusal("a native addon this guard has no table for");
      facade[names[i]] = chosen.policy(names[i], fn, raw);
    }
    return ObjectFreeze(facade);
  };
  const LONG = "\\\\?\\";             // Windows' long-path prefix
  const dlopen = process.dlopen;
  fix(process, "dlopen", function (module, filename, flags) {
    let file = StringCtor(filename);
    if (StringPrototypeStartsWith(file, LONG)) file = StringPrototypeSlice(file, LONG.length);
    const real = realOrNull(file);
    const entry = real && addonFor(real);
    if (!entry) throw refusal("a native addon outside Theodore's runtime");
    let size = -1;
    try { size = statSync(real).size; } catch (_e) { size = -1; }
    if (size !== entry.size) throw refusal("a native addon that changed since Theodore checked it");
    const own = { __proto__: null, exports: {} };
    ReflectApply(dlopen, this, flags === undefined ? [own, filename] : [own, filename, flags]);
    const facade = facadeFor(own.exports);
    own.exports = null;
    module.exports = facade;
  });
})();
