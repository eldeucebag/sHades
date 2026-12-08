/* The Linux backend's harness: v86 (the x86 emulator) driven inside
 * QuickJS, which is itself WebAssembly -- so the emulated Linux runs
 * entirely inside the client's wasm runtime.
 *
 * The host (tools/wasi/qjs_host.c) gives this script four things:
 *   __host_read_file(path)   -> an ArrayBuffer with the file's bytes
 *   __host_read_text(path)   -> the file as a string
 *   __host_write_file(path, bytes) -> write bytes out
 *   __host_now()             -> milliseconds
 *
 * QuickJS has no timers, so setTimeout/setInterval are shimmed onto a
 * queue the script drains itself; that is also how the emulator is
 * stepped: each pump runs the emulator's pending work.
 *
 * The script:
 *   1. loads v86's JavaScript build;
 *   2. boots the Buildroot kernel image (its rootfs is embedded in the
 *      kernel, so one file is a whole Linux);
 *   3. watches the serial console;
 *   4. runs the command in /cmd.txt (if present) and prints the output
 *      between markers, so the host can pick it out of stdout.
 */

/* ---- shims QuickJS does not have ------------------------------------- */
var __timers = [];
/* the extra arguments matter: v86's scheduler calls
 * setTimeout(tick => ..., t, tick) and the tick is passed that way */
globalThis.setTimeout = function(fn, ms) {
    var args = Array.prototype.slice.call(arguments, 2);
    __timers.push(function() { fn.apply(null, args); });
    return __timers.length;
};
globalThis.clearTimeout = function() {};
globalThis.setInterval = function(fn, ms) {
    var args = Array.prototype.slice.call(arguments, 2);
    __timers.push(function() { fn.apply(null, args); });
    return __timers.length;
};
globalThis.clearInterval = function() {};
globalThis.requestAnimationFrame = function(fn) {
    __timers.push(function() { fn(0); });
    return 1;
};
globalThis.cancelAnimationFrame = function() {};
globalThis.performance = { now: function() { return __host_now(); } };
globalThis.setImmediate = function(fn) {
    var args = Array.prototype.slice.call(arguments, 1);
    __timers.push(function() { fn.apply(null, args); });
    return 1;
};
globalThis.clearImmediate = function() {};
/* Node's alias for the global object: v86's scheduler calls
 * global.setImmediate when it sees a process */
globalThis.global = globalThis;
globalThis.Date = Date || function() { return { getTime: function() { return __host_now(); } }; };

/* v86 checks for a browser first and for node second; give it the
 * smallest environment it accepts. */
globalThis.window = globalThis;
globalThis.navigator = { platform: "linux", userAgent: "quickjs", language: "en" };
/* QuickJS has no WebAssembly: v86's pure-JavaScript emulator only probes
 * for it, so a stub that refuses is enough (the wasm core cannot run
 * inside another wasm module anyway). */
globalThis.WebAssembly = {
    instantiate: function() { throw new Error("no WebAssembly here"); },
    compile: function() { throw new Error("no WebAssembly here"); },
    validate: function() { return false; },
    Module: function() {}, Instance: function() {},
    Memory: function() {}, Table: function() {},
    RuntimeError: Error, CompileError: Error, LinkError: Error,
};
/* QuickJS has no TextEncoder/TextDecoder */
globalThis.TextEncoder = function() {
    this.encode = function(s) {
        var bytes = [];
        for (var i = 0; i < s.length; i++) {
            var c = s.charCodeAt(i);
            if (c < 0x80) {
                bytes.push(c);
            } else if (c < 0x800) {
                bytes.push(0xc0 | (c >> 6), 0x80 | (c & 63));
            } else {
                bytes.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63),
                           0x80 | (c & 63));
            }
        }
        return new Uint8Array(bytes);
    };
};
globalThis.TextDecoder = function() {
    this.decode = function(arr) {
        var s = "";
        for (var i = 0; i < arr.length; i++) s += String.fromCharCode(arr[i]);
        return s;
    };
};
/* v86 is a Node/browser library; it reaches for require() and Buffer */
globalThis.require = function(name) {
    if (name === "os") {
        return { platform: "linux", EOL: "\n", arch: "x64",
                 tmpdir: function() { return "/tmp"; },
                 release: function() { return "5.6"; } };
    }
    if (name === "fs") {
        return { readFileSync: function(p) { return __host_read_text(p); },
                 existsSync: function(p) {
                     try { __host_read_text(p); return true; }
                     catch (e) { return false; } } };
    }
    if (name === "path") {
        return { join: function() {
                    return Array.prototype.join.call(arguments, "/"); },
                 dirname: function(p) { return p.replace(/\/[^/]*$/, ""); } };
    }
    if (name === "process") return globalThis.process;
    if (name === "buffer") return { Buffer: globalThis.Buffer };
    return {};
};
globalThis.Buffer = globalThis.Buffer || {
    from: function(a) { return { toString: function() { return String(a); } }; },
    isBuffer: function() { return false; },
    alloc: function(n) { return { length: n }; },
};
globalThis.process = {
    argv: ["quickjs"], platform: "linux", version: "v20.0.0",
    env: {}, cwd: function() { return "/"; },
    nextTick: function(fn) { __timers.push(fn); },
    on: function() {}, once: function() {}, off: function() {},
};

function pump(limit) {
    var n = 0;
    while (__timers.length && n < limit) {
        var fn = __timers.shift();
        try { fn(); } catch (e) { /* a broken timer must not stop the boot */ }
        n++;
    }
    return n;
}

/* WHERE THIS STANDS
 * This route is a dead end, and the reason is worth keeping: v86's
 * starter ALWAYS instantiates its WebAssembly core -- the emulator is
 * created inside a WebAssembly.instantiate() promise
 * (starter.js: "const emulator = this.v86 = new v86(...)"), and the
 * pure-JavaScript emulator it used to have is gone. QuickJS has no
 * WebAssembly, and a wasm module cannot be instantiated from inside
 * another wasm module, so v86 cannot run inside QuickJS-in-wasm.
 *
 * The working route is to run v86's WASM CORE DIRECTLY under wasmtime
 * and port the host side of its glue (the "env" imports the core
 * expects -- memory access, the call/return helpers and the
 * exception-handling calls) to Python. That is also far faster: the
 * JavaScript bundle takes ~16 s just to evaluate inside QuickJS.
 *
 * Until that is done the Linux backend refuses to run (client_linux.py
 * fails closed) rather than pretend. */

/* ---- load v86 --------------------------------------------------------- */
var v86src = __host_read_text("/v86.js");
console.log("HARNESS: v86 source " + v86src.length + " bytes");
console.log("HARNESS: typeof process=" + (typeof process) +
            " typeof require=" + (typeof require) +
            " typeof window=" + (typeof window));
try {
    /* the bundle is an IIFE: evaluated as an expression it yields its
     * exports (evaluated as a statement they are thrown away) */
    var clean = v86src.replace(/^\s*;+/, "").replace(/;\s*$/, "");
    var v86mod = (0, eval)("(" + clean + ")");
    /* the bundle assigns itself to window.V86 (or module.exports) */
    var api = globalThis.V86 || v86mod;
    if (typeof api === "function") {
        /* the bundle's export IS the starter */
        globalThis.V86Starter = api;
    } else if (api && api.V86Starter) {
        globalThis.V86Starter = api.V86Starter;
    }
} catch (e) {
    console.log("HARNESS: v86 load failed: " + e);
    console.log("HARNESS: stack: " + (e && e.stack ? e.stack : "(none)"));
}
console.log("HARNESS: after load: typeof V86=" + (typeof globalThis.V86) +
            " typeof module=" + (typeof globalThis.module) +
            " typeof importScripts=" + (typeof globalThis.importScripts));
if (typeof V86Starter === "undefined") {
    console.log("HARNESS: v86 did not load");
} else {
    console.log("HARNESS: v86 loaded");
}

/* ---- boot ------------------------------------------------------------- */
var output = "";
var started = false;

function onSerial(b) {
    var ch = String.fromCharCode(b);
    output += ch;
    /* echo it, so the host sees the guest console as it happens */
    console.log("<<<" + ch + ">>>");
}

function boot() {
    var image = __host_read_file("/bzimage.bin");
    console.log("HARNESS: kernel bytes " + image.byteLength);
    /* the BIOS has to be handed over: v86 normally fetches it, and
     * there is no network here */
    var bios = __host_read_file("/seabios.bin");
    var vgabios = __host_read_file("/vgabios.bin");
    var starter = new V86Starter({
        wasm: false,                 /* the pure JavaScript emulator */
        memory_size: 64 * 1024 * 1024,
        v86_memory_size: 64 * 1024 * 1024,
        autostart: true,
        bios: { buffer: bios },
        vgabios: { buffer: vgabios },
        bzimage: { buffer: image },
        filesystem: {},
        cmdline: "tsc=reliable mitigations=off random.trust_cpu=on " +
                 "console=ttyS0",
        mouse_disabled_default: true,
    });
    globalThis.__starter = starter;
    starter.add_listener("serial0-output-byte", onSerial);
    /* the starter does not run by itself -- the browser's main.js calls
     * run() after wiring the listeners */
    try {
        var pr = starter.run();
        if (pr && pr.then) {
            pr.then(function() { console.log("HARNESS: run resolved"); },
                    function(e) { console.log("HARNESS: run rejected: " + e); });
        }
    } catch (e) {
        console.log("HARNESS: run threw: " + e);
    }
    started = true;
    console.log("HARNESS: machine started");
}

try {
    boot();
} catch (e) {
    console.log("HARNESS: boot failed: " + e);
}

/* ---- run: step the emulator until the command is done ---------------- */
var deadline = __host_now() + 120000;
var sent = false;
var lastLen = 0;

var pumps = 0;
var timerWork = 0;
while (__host_now() < deadline) {
    pumps++;
    __host_pump_jobs();
    timerWork += pump(200);
    if (pumps % 50000 === 0) {
        console.log("HARNESS: pumps=" + pumps + " timerWork=" + timerWork +
                    " pending=" + __timers.length + " out=" + output.length);
    }
    if (!sent && output.indexOf("~ #") >= 0) {
        /* the login shell is up: send the command */
        var cmd = "";
        try { cmd = __host_read_text("/cmd.txt"); } catch (e) { cmd = ""; }
        cmd = cmd.replace(/\n+$/, "");
        console.log("HARNESS: sending command");
        console.log("<<<OUT");
        for (var i = 0; i < cmd.length; i++) {
            var starter = window.__starter;
            if (starter) starter.bus_send("serial0-input", cmd.charCodeAt(i) & 0xff);
        }
        if (starter) starter.bus_send("serial0-input", 13);
        sent = true;
        lastLen = output.length;
    }
    if (sent && output.length > lastLen) {
        /* keep going until the output settles */
        if (output.indexOf("<<<DONE") >= 0) break;
    }
}

/* print what the guest said */
console.log("<<<GUEST");
console.log(output);
console.log("GUEST>>>");
console.log("HARNESS: done");