/* A tiny QuickJS host for the client-side Linux sandbox.
 *
 * v86 is JavaScript. The client runs that JavaScript inside QuickJS, which
 * is itself compiled to wasm32-wasi -- so the whole emulated Linux ends up
 * running inside the client's wasm runtime (the hub never runs any of it).
 *
 * This host gives the JavaScript three things it needs from the outside:
 *   __host_read_file(path)  -> an ArrayBuffer with the file's bytes
 *   __host_write_file(path, bytes) -> write bytes out
 *   __host_argv             -> the command line
 * and then evaluates the harness script (which loads v86 and boots it).
 *
 * Built WITHOUT quickjs-libc: that file wants termios.h, which WASI does
 * not have. The harness only needs stdio, which WASI's libc has.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "quickjs.h"

static JSValue js_read_file(JSContext *ctx, JSValueConst this_val,
                             int argc, JSValueConst *argv) {
    const char *path = JS_ToCString(ctx, argv[0]);
    if (!path) return JS_EXCEPTION;
    FILE *f = fopen(path, "rb");
    JS_FreeCString(ctx, path);
    if (!f) return JS_ThrowInternalError(ctx, "cannot open file");
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size < 0) { fclose(f); return JS_ThrowInternalError(ctx, "bad file"); }
    unsigned char *buf = (unsigned char *)malloc((size_t)size + 1);
    if (!buf) { fclose(f); return JS_ThrowInternalError(ctx, "out of memory"); }
    size_t got = fread(buf, 1, (size_t)size, f);
    fclose(f);
    JSValue v = JS_NewArrayBuffer(ctx, buf, got, NULL, NULL, 0);
    free(buf);
    return v;
}

static JSValue js_read_text(JSContext *ctx, JSValueConst this_val,
                            int argc, JSValueConst *argv) {
    const char *path = JS_ToCString(ctx, argv[0]);
    if (!path) return JS_EXCEPTION;
    FILE *f = fopen(path, "rb");
    JS_FreeCString(ctx, path);
    if (!f) return JS_ThrowInternalError(ctx, "cannot open file");
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (size < 0) { fclose(f); return JS_ThrowInternalError(ctx, "bad file"); }
    char *buf = (char *)malloc((size_t)size + 1);
    if (!buf) { fclose(f); return JS_ThrowInternalError(ctx, "out of memory"); }
    size_t got = fread(buf, 1, (size_t)size, f);
    buf[got] = 0;
    fclose(f);
    JSValue v = JS_NewStringLen(ctx, buf, got);
    free(buf);
    return v;
}

static JSValue js_now(JSContext *ctx, JSValueConst this_val,
                       int argc, JSValueConst *argv) {
    /* wasi-libc has no clock(); clock_gettime is the portable one */
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return JS_NewInt64(ctx, 0);
    }
    return JS_NewInt64(ctx, (int64_t)ts.tv_sec * 1000 +
                       (int64_t)(ts.tv_nsec / 1000000));
}

/* Drain the promise job queue: QuickJS does not run microtasks on its
 * own, and v86's async plumbing needs them. */
static JSValue js_pump_jobs(JSContext *ctx, JSValueConst this_val,
                            int argc, JSValueConst *argv) {
    JSRuntime *rt = JS_GetRuntime(ctx);
    int n = 0;
    while (JS_ExecutePendingJob(rt, &n) > 0) {
        /* keep going */
    }
    return JS_NewInt32(ctx, n);
}

static JSValue js_noop(JSContext *ctx, JSValueConst this_val,
                       int argc, JSValueConst *argv) {
    return JS_UNDEFINED;
}

static JSValue js_write_file(JSContext *ctx, JSValueConst this_val,
                              int argc, JSValueConst *argv) {
    const char *path = JS_ToCString(ctx, argv[0]);
    if (!path) return JS_EXCEPTION;
    size_t len = 0;
    uint8_t *data = JS_GetArrayBuffer(ctx, &len, argv[1]);
    FILE *f = fopen(path, "wb");
    if (f) {
        if (data && len) fwrite(data, 1, len, f);
        fclose(f);
    }
    JS_FreeCString(ctx, path);
    return JS_UNDEFINED;
}

static JSValue js_argv(JSContext *ctx, JSValueConst this_val,
                        int argc, JSValueConst *argv) {
    JSValue arr = JS_NewArray(ctx);
    JS_SetPropertyUint32(ctx, arr, 0, JS_NewString(ctx, "quickjs"));
    return arr;
}

static JSValue js_stdout(JSContext *ctx, JSValueConst this_val,
                          int argc, JSValueConst *argv) {
    const char *s = JS_ToCString(ctx, argv[0]);
    if (s) {
        fputs(s, stdout);
        fflush(stdout);
        JS_FreeCString(ctx, s);
    }
    return JS_UNDEFINED;
}

int main(int argc, char **argv) {
    const char *script = (argc > 1) ? argv[1] : "/harness.js";
    FILE *f = fopen(script, "rb");
    if (!f) {
        fprintf(stderr, "quickjs host: cannot open %s\n", script);
        return 1;
    }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    char *code = (char *)malloc((size_t)size + 1);
    size_t got = fread(code, 1, (size_t)size, f);
    code[got] = 0;
    fclose(f);

    JSRuntime *rt = JS_NewRuntime();
    /* QuickJS's parser recurses; the default 256 KB budget is more than
     * the wasm stack can take, so give the engine a matching limit. */
    JS_SetMaxStackSize(rt, (size_t)(1024 * 1024));
    printf("QJS: runtime\n"); fflush(stdout);
    JSContext *ctx = JS_NewContext(rt);
    printf("QJS: context\n"); fflush(stdout);
    JSValue global = JS_GetGlobalObject(ctx);
    JS_SetPropertyStr(ctx, global, "__host_read_file",
                      JS_NewCFunction(ctx, js_read_file, "read_file", 1));
    JS_SetPropertyStr(ctx, global, "__host_read_text",
                      JS_NewCFunction(ctx, js_read_text, "read_text", 1));
    JS_SetPropertyStr(ctx, global, "__host_write_file",
                      JS_NewCFunction(ctx, js_write_file, "write_file", 2));
    JS_SetPropertyStr(ctx, global, "__host_now",
                      JS_NewCFunction(ctx, js_now, "now", 0));
    JS_SetPropertyStr(ctx, global, "__host_pump_jobs",
                      JS_NewCFunction(ctx, js_pump_jobs, "pump_jobs", 0));
    JS_SetPropertyStr(ctx, global, "__host_argv",
                      JS_NewCFunction(ctx, js_argv, "argv", 0));
    JS_SetPropertyStr(ctx, global, "__host_stdout",
                      JS_NewCFunction(ctx, js_stdout, "stdout", 1));

    /* a minimal console: quickjs-libc normally provides it, but that file
     * wants termios.h, which WASI does not have */
    JSValue console = JS_NewObject(ctx);
    const char *methods[] = {"log", "print", "error", "warn", "info",
                             "debug", "trace", "dir"};
    for (size_t i = 0; i < sizeof(methods) / sizeof(methods[0]); i++) {
        JS_SetPropertyStr(ctx, console, methods[i],
                          JS_NewCFunction(ctx, js_stdout, methods[i], 1));
    }
    /* console.assert only logs in a browser; v86 uses it for sanity
     * checks, so keep it quiet */
    JS_SetPropertyStr(ctx, console, "assert",
                      JS_NewCFunction(ctx, js_noop, "assert", 2));
    JS_SetPropertyStr(ctx, global, "console", console);

    JSValue result = JS_Eval(ctx, code, got, script, JS_EVAL_TYPE_GLOBAL);
    int rc = 0;
    if (JS_IsException(result)) {
        JSValue err = JS_GetException(ctx);
        const char *msg = JS_ToCString(ctx, err);
        if (msg) {
            printf("quickjs host: %s\n", msg);
            fflush(stdout);
            JS_FreeCString(ctx, msg);
        }
        rc = 1;
    }
    JS_FreeValue(ctx, result);
    JS_FreeValue(ctx, global);
    fflush(stdout);
    /* QuickJS's teardown asserts that no objects are left; the emulated
     * machine and its listeners are still alive here, and the process is
     * about to exit anyway -- so the runtime is deliberately not freed. */
    free(code);
    return rc;
}