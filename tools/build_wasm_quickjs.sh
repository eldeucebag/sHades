#!/bin/sh
# Build the Linux backend's JavaScript runtime: QuickJS compiled to
# wasm32-wasi, plus v86's JavaScript build.
#
# WHY: the Linux backend runs a full emulated Linux (v86) inside the
# CLIENT's wasm runtime. v86 is JavaScript, so it needs a JavaScript
# engine -- and that engine has to be WebAssembly too, or the emulation
# would not be client-side. QuickJS (compiled to wasm32-wasi) is that
# engine.
#
# The pieces land in assets/wasi/ and are shipped with the client:
#   quickjs.wasm  the JS engine, with a small host (tools/wasi/qjs_host.c)
#                 that gives the JavaScript file and console access
#   v86.js        v86's JavaScript build (the npm package 'v86')
#
# Usage: tools/build_wasm_quickjs.sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)
work=${QUICKJS_WORK:-$repo/.build/quickjs}
out="$repo/assets/wasi/quickjs.wasm"

: "${WASI_SDK_PATH:?set WASI_SDK_PATH to the extracted wasi-sdk directory}"
clang="$WASI_SDK_PATH/bin/clang"
[ -x "$clang" ] || { echo "no clang at $clang" >&2; exit 1; }

mkdir -p "$work"
if [ ! -d "$work/.git" ]; then
    git clone --depth 1 https://github.com/bellard/quickjs "$work"
fi
cd "$work"

# QuickJS needs a bigger wasm stack than the default 64 KB: its parser
# recurses, and the engine's own 256 KB budget overruns the stack. The
# -mllvm flag turns on the setjmp/longjmp support the exception-handling
# proposal provides (wasmtime 50 implements the current proposal).
"$clang" -target wasm32-wasi -mllvm -wasm-enable-sjlj -O2 \
    -D_GNU_SOURCE -DVERSION='"quickjs"' -DCONFIG_VERSION='"quickjs-wasi"' \
    -include inttypes.h \
    -include "$here/wasi/wasi_compat.h" \
    -I. -Wl,-z,stack-size=4194304 \
    -o "$out" \
    quickjs.c libregexp.c libunicode.c cutils.c dtoa.c \
    "$here/wasi/qjs_host.c" -lm

mkdir -p "$repo/assets/wasi"
echo "built $out"
echo -n "size: "
wc -c < "$out"

# v86's JavaScript build (the emulator itself is in this file; its wasm
# core is not used here because a wasm module cannot be instantiated from
# inside another wasm module).
if command -v npm >/dev/null 2>&1; then
    tmp=$(mktemp -d)
    (cd "$tmp" && npm pack v86 --silent >/dev/null 2>&1 && tar xzf v86-*.tgz)
    cp "$tmp/package/build/libv86.js" "$repo/assets/wasi/v86.js"
    rm -rf "$tmp"
    echo "vendored $repo/assets/wasi/v86.js"
else
    echo "npm not found: fetch the v86 package and copy build/libv86.js" >&2
fi
