/* sHades WASI toolbox -- the commands the AI harness can run in the
 * member's client-side sandbox.
 *
 * ONE wasm32-wasi binary that dispatches on argv[1], because WASI
 * preview1 has no fork/exec: a program cannot spawn another program, so
 * the toolbox carries the tools itself and the client invokes it as
 * `toolbox <command> [args...]`.
 *
 * The working directory is the sandbox's preopened root ("/" inside the
 * sandbox) -- that preopen is the whole filesystem the model can see.
 *
 * Commands: ls cat head tail wc grep sed find mkdir rm cp mv touch du
 *           df echo pwd env date uname whoami which true false sh
 *           usage.
 *
 * Build (see tools/build_wasm_toolbox.sh): clang --target wasm32-wasi
 *   -O2 -o toolbox.wasm toolbox.c
 */
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int g_status = 0;

/* ---- output sink -------------------------------------------------------
 * WASI has no dup/dup2, so a pipe stage cannot be captured by swapping fd
 * 1. Instead every printf goes through this sink: normally it writes
 * straight to stdout, and while a stage is running it collects the
 * output so the next stage can read it as stdin. */
/* The capture is a STACK: a command substitution inside a pipeline
 * captures its own output while the pipeline's stage still holds the
 * outer one. */
#define CAPTURE_MAX 8
typedef struct { char *buf; size_t len; size_t cap; } capture_t;
static capture_t g_caps[CAPTURE_MAX];
static int g_cap_depth = 0;

static void sink_write(const char *data, size_t len) {
    if (g_cap_depth <= 0) {
        fwrite(data, 1, len, stdout);
        return;
    }
    capture_t *c = &g_caps[g_cap_depth - 1];
    if (c->len + len + 1 > c->cap) {
        size_t cap = c->cap ? c->cap * 2 : 4096;
        while (cap < c->len + len + 1) cap *= 2;
        char *nb = (char *)realloc(c->buf, cap);
        if (!nb) return;
        c->buf = nb;
        c->cap = cap;
    }
    memcpy(c->buf + c->len, data, len);
    c->len += len;
    c->buf[c->len] = 0;
}

/* push a capture frame; returns NULL when the stack is full */
static capture_t *capture_push(void) {
    if (g_cap_depth >= CAPTURE_MAX) return NULL;
    capture_t *c = &g_caps[g_cap_depth++];
    c->buf = NULL;
    c->len = 0;
    c->cap = 0;
    return c;
}

/* pop the top frame and hand its buffer to the caller (who frees it) */
static char *capture_pop(capture_t *c, size_t *outlen) {
    if (outlen) *outlen = c->len;
    char *buf = c->buf ? c->buf : (char *)calloc(1, 1);
    c->buf = NULL;
    c->len = 0;
    c->cap = 0;
    g_cap_depth--;
    return buf;
}

static void sink_puts(const char *s) {
    sink_write(s, strlen(s));
}

static int sink_printf(const char *fmt, ...) {
    va_list ap;
    char stackbuf[1024];
    va_start(ap, fmt);
    int n = vsnprintf(stackbuf, sizeof(stackbuf), fmt, ap);
    va_end(ap);
    if (n < 0) return n;
    if ((size_t)n < sizeof(stackbuf)) {
        sink_write(stackbuf, (size_t)n);
        return n;
    }
    char *big = (char *)malloc((size_t)n + 1);
    if (!big) return n;
    va_start(ap, fmt);
    vsnprintf(big, (size_t)n + 1, fmt, ap);
    va_end(ap);
    sink_write(big, (size_t)n);
    free(big);
    return n;
}

#define printf sink_printf


static void fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    g_status = 1;
}

static int is_dir(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return 0;
    }
    return S_ISDIR(st.st_mode);
}

static long file_size(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) {
        return -1;
    }
    return (long)st.st_size;
}

static void print_mode(unsigned int m) {
    char buf[11];
    memset(buf, '-', 10);
    buf[10] = 0;
    if (S_ISDIR(m)) buf[0] = 'd';
    if (S_ISLNK(m)) buf[0] = 'l';
    if (m & S_IRUSR) buf[1] = 'r';
    if (m & S_IWUSR) buf[2] = 'w';
    if (m & S_IXUSR) buf[3] = 'x';
    if (m & S_IRGRP) buf[4] = 'r';
    if (m & S_IWGRP) buf[5] = 'w';
    if (m & S_IXGRP) buf[6] = 'x';
    if (m & S_IROTH) buf[7] = 'r';
    if (m & S_IWOTH) buf[8] = 'w';
    if (m & S_IXOTH) buf[9] = 'x';
    printf("%s", buf);
}

static int cmp_name(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}

static void list_dir(const char *path, int longfmt, int all) {
    DIR *d = opendir(path);
    if (!d) {
        fail("ls: %s: %s", path, strerror(errno));
        return;
    }
    /* sorted: readdir order is not stable, and the model reads this */
    char *names[1024];
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) != NULL && n < 1024) {
        if (!all && e->d_name[0] == '.') continue;
        names[n++] = strdup(e->d_name);
    }
    closedir(d);
    qsort(names, (size_t)n, sizeof(char *), cmp_name);
    for (int idx = 0; idx < n; idx++) {
        const char *name = names[idx];
        char full[4096];
        snprintf(full, sizeof(full), "%s/%s", path, name);
        if (longfmt) {
            struct stat st;
            if (stat(full, &st) == 0) {
                print_mode(st.st_mode);
                printf(" %8ld %s\n", (long)st.st_size, name);
            } else {
                printf(" ?        %s\n", name);
            }
        } else {
            printf("%s\n", name);
        }
        free(names[idx]);
    }
}

static int cmd_ls(int argc, char **argv) {
    int longfmt = 0, all = 0;
    int i = 1;
    for (; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] != '-') break;
        for (const char *p = a + 1; *p; p++) {
            if (*p == 'l') longfmt = 1;
            else if (*p == 'a') all = 1;
            else fail("ls: unknown option -%c", *p);
        }
    }
    int paths = argc - i;   /* count WITHOUT consuming the index */
    if (paths == 0) {
        list_dir(".", longfmt, all);
        return g_status;
    }
    for (; i < argc; i++) {
        const char *path = argv[i];
        if (paths > 1) printf("%s:\n", path);
        list_dir(path, longfmt, all);
    }
    return g_status;
}

static int cmd_cat(int argc, char **argv) {
    if (argc < 2) { fail("cat: missing operand"); return 1; }
    for (int i = 1; i < argc; i++) {
        FILE *f = fopen(argv[i], "rb");
        if (!f) { fail("cat: %s: %s", argv[i], strerror(errno)); continue; }
        char buf[8192];
        size_t n;
        while ((n = fread(buf, 1, sizeof(buf), f)) > 0) sink_write(buf, n);
        fclose(f);
    }
    return g_status;
}

static int cmd_head(int argc, char **argv) {
    long want = 10;
    int i = 1;
    if (argc > 2 && strcmp(argv[1], "-n") == 0) { want = strtol(argv[2], NULL, 10); i = 3; }
    for (; i < argc; i++) {
        FILE *f = fopen(argv[i], "r");
        if (!f) { fail("head: %s: %s", argv[i], strerror(errno)); continue; }
        char *line = NULL;
        size_t cap = 0;
        long count = 0;
        while (count < want && getline(&line, &cap, f) > 0) { sink_write(line, strlen(line)); count++; }
        free(line);
        fclose(f);
    }
    return g_status;
}

static int cmd_tail(int argc, char **argv) {
    long want = 10;
    int i = 1;
    if (argc > 2 && strcmp(argv[1], "-n") == 0) { want = strtol(argv[2], NULL, 10); i = 3; }
    for (; i < argc; i++) {
        FILE *f = fopen(argv[i], "r");
        if (!f) { fail("tail: %s: %s", argv[i], strerror(errno)); continue; }
        char *line = NULL;
        size_t cap = 0;
        long count = 0;
        while (getline(&line, &cap, f) > 0) count++;
        long skip = count > want ? count - want : 0;
        rewind(f);
        long idx = 0;
        while (getline(&line, &cap, f) > 0) {
            if (idx++ < skip) continue;
            sink_write(line, strlen(line));
        }
        free(line);
        fclose(f);
    }
    return g_status;
}

static int cmd_wc(int argc, char **argv) {
    int mode = 0; /* 0 = lines words bytes */
    int i = 1;
    if (argc > 1 && argv[1][0] == '-' && argv[1][1]) {
        for (const char *p = argv[1] + 1; *p; p++) {
            if (*p == 'l') mode = 1;
            else if (*p == 'w') mode = 2;
            else if (*p == 'c') mode = 3;
            else fail("wc: unknown option -%c", *p);
        }
        i = 2;
    }
    for (; i < argc; i++) {
        FILE *f = fopen(argv[i], "rb");
        if (!f) { fail("wc: %s: %s", argv[i], strerror(errno)); continue; }
        long lines = 0, words = 0, bytes = 0;
        int inword = 0, c;
        while ((c = fgetc(f)) != EOF) {
            bytes++;
            if (c == '\n') lines++;
            if (c == ' ' || c == '\n' || c == '\t') inword = 0;
            else if (!inword) { inword = 1; words++; }
        }
        fclose(f);
        if (mode == 1) printf("%ld\n", lines);
        else if (mode == 2) printf("%ld\n", words);
        else if (mode == 3) printf("%ld\n", bytes);
        else printf("%ld %ld %ld\n", lines, words, bytes);
    }
    return g_status;
}

static int cmd_grep(int argc, char **argv) {
    int icase = 0, number = 0, invert = 0;
    int i = 1;
    for (; i < argc; i++) {
        const char *a = argv[i];
        if (a[0] != '-') break;
        for (const char *p = a + 1; *p; p++) {
            if (*p == 'i') icase = 1;
            else if (*p == 'n') number = 1;
            else if (*p == 'v') invert = 1;
            else fail("grep: unknown option -%c", *p);
        }
    }
    if (i >= argc) { fail("grep: missing pattern"); return 1; }
    const char *pattern = argv[i++];
    for (; i < argc; i++) {
        FILE *f = fopen(argv[i], "r");
        if (!f) { fail("grep: %s: %s", argv[i], strerror(errno)); continue; }
        char *line = NULL;
        size_t cap = 0;
        long no = 0;
        while (getline(&line, &cap, f) > 0) {
            no++;
            const char *hay = line;
            char *copy = strdup(line);
            if (copy && icase) {
                for (char *q = copy; *q; q++) if (*q >= 'A' && *q <= 'Z') *q += 32;
            }
            const char *needle = pattern;
            char *patcopy = strdup(pattern);
            if (patcopy && icase) {
                for (char *q = patcopy; *q; q++) if (*q >= 'A' && *q <= 'Z') *q += 32;
                needle = patcopy;
            }
            int hit = strstr(copy ? copy : hay, needle) != NULL;
            if (hit && invert) hit = 0;
            else if (!hit && invert) hit = 1;
            if (hit) {
                if (number) printf("%ld:", no);
                sink_write(line, strlen(line));
            }
            free(copy);
            free(patcopy);
        }
        free(line);
        fclose(f);
    }
    return g_status;
}

static int cmd_sed(int argc, char **argv) {
    if (argc < 3) { fail("sed: usage: sed 's/a/b/g' file"); return 1; }
    const char *script = argv[1];
    if (script[0] != 's') { fail("sed: only s/// is supported"); return 1; }
    const char *p = script + 1;
    if (*p == '/') p++;
    const char *from = p;
    while (*p && *p != '/') p++;
    if (!*p) { fail("sed: bad script"); return 1; }
    char frombuf[256];
    size_t flen = (size_t)(p - from);
    if (flen >= sizeof(frombuf)) flen = sizeof(frombuf) - 1;
    memcpy(frombuf, from, flen);
    frombuf[flen] = 0;
    p++;
    const char *to = p;
    while (*p && *p != '/') p++;
    char tobuf[256];
    size_t tlen = (size_t)(p - to);
    if (tlen >= sizeof(tobuf)) tlen = sizeof(tobuf) - 1;
    memcpy(tobuf, to, tlen);
    tobuf[tlen] = 0;
    int global = (p && p[1] == 'g');
    for (int i = 2; i < argc; i++) {
        FILE *f = fopen(argv[i], "r");
        if (!f) { fail("sed: %s: %s", argv[i], strerror(errno)); continue; }
        char *line = NULL;
        size_t cap = 0;
        while (getline(&line, &cap, f) > 0) {
            char out[8192];
            size_t o = 0;
            const char *s = line;
            while (*s && o + 1 < sizeof(out)) {
                const char *hit = strstr(s, frombuf);
                if (!hit) { out[o++] = *s++; continue; }
                size_t n = (size_t)(hit - s);
                if (o + n >= sizeof(out)) n = sizeof(out) - o - 1;
                memcpy(out + o, s, n);
                o += n;
                s = hit + strlen(frombuf);
                size_t tl = strlen(tobuf);
                if (o + tl >= sizeof(out)) tl = sizeof(out) - o - 1;
                memcpy(out + o, tobuf, tl);
                o += tl;
                if (!global) break;
            }
            if (*s && o + 1 < sizeof(out)) out[o++] = *s;
            out[o] = 0;
            sink_write(out, o);
        }
        free(line);
        fclose(f);
    }
    return g_status;
}

static void walk(const char *path, int depth) {
    if (depth > 24) return;
    DIR *d = opendir(path);
    if (!d) return;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        char full[4096];
        snprintf(full, sizeof(full), "%s/%s", path, e->d_name);
        printf("%s\n", full);
        if (is_dir(full)) walk(full, depth + 1);
    }
    closedir(d);
}

static int cmd_find(int argc, char **argv) {
    const char *root = (argc > 1) ? argv[1] : ".";
    printf("%s\n", root);
    walk(root, 0);
    return g_status;
}

static int cmd_mkdir(int argc, char **argv) {
    int parents = 0;
    int i = 1;
    if (argc > 1 && !strcmp(argv[1], "-p")) { parents = 1; i = 2; }
    for (; i < argc; i++) {
        if (mkdir(argv[i], 0755) != 0 && !(parents && errno == EEXIST)) {
            fail("mkdir: %s: %s", argv[i], strerror(errno));
        }
    }
    return g_status;
}

static int cmd_rm(int argc, char **argv) {
    int recursive = 0;
    int i = 1;
    if (argc > 1 && !strcmp(argv[1], "-r")) { recursive = 1; i = 2; }
    for (; i < argc; i++) {
        struct stat st;
        if (stat(argv[i], &st) != 0) { fail("rm: %s: %s", argv[i], strerror(errno)); continue; }
        if (S_ISDIR(st.st_mode)) {
            if (!recursive) { fail("rm: %s: is a directory", argv[i]); continue; }
            DIR *d = opendir(argv[i]);
            if (d) {
                struct dirent *e;
                while ((e = readdir(d)) != NULL) {
                    if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
                    char full[4096];
                    snprintf(full, sizeof(full), "%s/%s", argv[i], e->d_name);
                    struct stat s2;
                    if (stat(full, &s2) == 0 && S_ISDIR(s2.st_mode)) {
                        DIR *d2 = opendir(full);
                        if (d2) {
                            struct dirent *e2;
                            while ((e2 = readdir(d2)) != NULL) {
                                if (!strcmp(e2->d_name, ".") || !strcmp(e2->d_name, "..")) continue;
                                char f2[4096];
                                snprintf(f2, sizeof(f2), "%s/%s", full, e2->d_name);
                                unlink(f2);
                            }
                            closedir(d2);
                        }
                        rmdir(full);
                    } else {
                        unlink(full);
                    }
                }
                closedir(d);
            }
            rmdir(argv[i]);
        } else {
            unlink(argv[i]);
        }
    }
    return g_status;
}

static int cmd_cp(int argc, char **argv) {
    if (argc < 3) { fail("cp: usage: cp src dst"); return 1; }
    FILE *in = fopen(argv[1], "rb");
    if (!in) { fail("cp: %s: %s", argv[1], strerror(errno)); return 1; }
    FILE *out = fopen(argv[2], "wb");
    if (!out) { fail("cp: %s: %s", argv[2], strerror(errno)); fclose(in); return 1; }
    char buf[8192];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), in)) > 0) fwrite(buf, 1, n, out);
    fclose(in);
    fclose(out);
    return g_status;
}

static int cmd_mv(int argc, char **argv) {
    if (argc < 3) { fail("mv: usage: mv src dst"); return 1; }
    if (rename(argv[1], argv[2]) != 0) {
        fail("mv: %s -> %s: %s", argv[1], argv[2], strerror(errno));
    }
    return g_status;
}

static int cmd_touch(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        FILE *f = fopen(argv[i], "ab");
        if (!f) { fail("touch: %s: %s", argv[i], strerror(errno)); continue; }
        fclose(f);
    }
    return g_status;
}

static int cmd_du(int argc, char **argv) {
    const char *path = (argc > 1) ? argv[1] : ".";
    long total = 0;
    DIR *d = opendir(path);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
            char full[4096];
            snprintf(full, sizeof(full), "%s/%s", path, e->d_name);
            long sz = file_size(full);
            if (sz > 0) total += sz;
        }
        closedir(d);
    }
    printf("%ld\t%s\n", total, path);
    return g_status;
}

static int cmd_df(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("Filesystem      Size  Used Avail Use%% Mounted on\n");
    printf("sandbox        16MiB     -  16MiB   0%% /\n");
    return 0;
}

static int cmd_echo(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        if (i > 1) sink_puts(" ");
        sink_puts(argv[i]);
    }
    sink_puts("\n");
    return 0;
}

static int cmd_pwd(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("/\n");
    return 0;
}

static int cmd_env(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("HOME=/\nPWD=/\nSANDBOX=wasi\n");
    return 0;
}

static int cmd_date(int argc, char **argv) {
    (void)argc; (void)argv;
    time_t now = time(NULL);
    struct tm tmv;
    gmtime_r(&now, &tmv);
    char buf[64];
    strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &tmv);
    printf("%s\n", buf);
    return 0;
}

static int cmd_uname(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("sHades sandbox wasm32-wasi\n");
    return 0;
}

static int cmd_whoami(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("member\n");
    return 0;
}

static int cmd_which(int argc, char **argv) {
    for (int i = 1; i < argc; i++) printf("/toolbox/%s\n", argv[i]);
    return 0;
}

static int cmd_usage(int argc, char **argv) {
    (void)argc; (void)argv;
    printf("toolbox: ls cat head tail wc grep sed find mkdir rm cp mv "
           "touch du df echo pwd env date uname whoami which true false "
           "write append run sh\n");
    printf("script lines may use ; && | > >> and quoted arguments\n");
    return 0;
}


/* ---- stdin: a pipeline stage's input ---------------------------------
 * The sandbox has no fork/exec, so a pipe is run in-process: the previous
 * stage's output is kept here and handed to the next stage. Commands that
 * take a file argument fall back to this data when given none. */
static char *g_stdin = NULL;
static size_t g_stdin_len = 0;
static int g_stdin_active = 0;

static void set_stdin(const char *data, size_t len) {
    free(g_stdin);
    g_stdin = NULL;
    g_stdin_len = 0;
    g_stdin_active = 1;
    if (data && len) {
        g_stdin = (char *)malloc(len + 1);
        if (g_stdin) {
            memcpy(g_stdin, data, len);
            g_stdin[len] = 0;
            g_stdin_len = len;
        }
    }
}

/* materialise the pending stdin into a file so the file-taking commands
 * can reuse their normal code path */
static const char *stdin_as_file(void) {
    static char path[64];
    if (!g_stdin_active) return NULL;
    snprintf(path, sizeof(path), ".stdin");
    FILE *f = fopen(path, "wb");
    if (!f) return NULL;
    if (g_stdin_len) fwrite(g_stdin, 1, g_stdin_len, f);
    fclose(f);
    return path;
}

static int write_file_cmd(int argc, char **argv, int append) {
    if (argc < 2) {
        fail("%s: usage: %s name content", append ? "append" : "write",
             append ? "append" : "write");
        return 1;
    }
    const char *name = argv[1];
    if (!name || !*name) { fail("write: a file needs a name"); return 1; }
    FILE *f = fopen(name, append ? "ab" : "wb");
    if (!f) { fail("write: %s: %s", name, strerror(errno)); return 1; }
    for (int i = 2; i < argc; i++) {
        if (i > 2) fputc(' ', f);
        fputs(argv[i], f);
    }
    fputc('\n', f);
    fclose(f);
    printf("%s %s\n", append ? "appended" : "wrote", name);
    return 0;
}

static int cmd_write(int argc, char **argv) {
    return write_file_cmd(argc, argv, 0);
}

static int cmd_append(int argc, char **argv) {
    return write_file_cmd(argc, argv, 1);
}
/* forward declarations: the shell runs the table's commands in-process */
static int cmd_run(int argc, char **argv);
static int cmd_sh(int argc, char **argv);

/* ---- test / [ ----------------------------------------------------------
 * The condition command: 'test a = b', '[ -f file ]'. The operators the
 * model writes most: -f -d -e -z -n -s, = !=, and the numeric
 * comparisons. */
static int cmd_test(int argc, char **argv) {
    int i = 1;
    int end = argc;
    if (end > i && !strcmp(argv[end - 1], "]")) end--;   /* the '[' form */
    int nargs = end - i;
    if (nargs <= 0) return 1;
    const char *a = argv[i];
    if (nargs == 1) {
        /* a lone string is true when it is not empty */
        return a[0] ? 0 : 1;
    }
    /* the file and string tests take one operand: '-f FILE' */
    if (!strcmp(a, "-f") || !strcmp(a, "-d") || !strcmp(a, "-e") ||
        !strcmp(a, "-s") || !strcmp(a, "-z") || !strcmp(a, "-n")) {
        const char *operand = argv[i + 1];
        if (!strcmp(a, "-z")) return operand[0] ? 1 : 0;
        if (!strcmp(a, "-n")) return operand[0] ? 0 : 1;
        struct stat st;
        if (!strcmp(a, "-f"))
            return (stat(operand, &st) == 0 && S_ISREG(st.st_mode)) ? 0 : 1;
        if (!strcmp(a, "-d"))
            return (stat(operand, &st) == 0 && S_ISDIR(st.st_mode)) ? 0 : 1;
        if (!strcmp(a, "-s"))
            return (stat(operand, &st) == 0 && st.st_size > 0) ? 0 : 1;
        return stat(operand, &st) == 0 ? 0 : 1;
    }
    /* the comparisons take two operands: 'a = b', '1 -lt 3' */
    const char *op = argv[i + 1];
    const char *b = argv[i + 2];
    if (!strcmp(op, "=")) return !strcmp(a, b) ? 0 : 1;
    if (!strcmp(op, "!=")) return !strcmp(a, b) ? 1 : 0;
    if (!strcmp(op, "-eq") || !strcmp(op, "-ne") || !strcmp(op, "-lt") ||
        !strcmp(op, "-le") || !strcmp(op, "-gt") || !strcmp(op, "-ge")) {
        long long x = strtoll(a, NULL, 10);
        long long y = strtoll(b, NULL, 10);
        if (!strcmp(op, "-eq")) return x == y ? 0 : 1;
        if (!strcmp(op, "-ne")) return x != y ? 0 : 1;
        if (!strcmp(op, "-lt")) return x < y ? 0 : 1;
        if (!strcmp(op, "-le")) return x <= y ? 0 : 1;
        if (!strcmp(op, "-gt")) return x > y ? 0 : 1;
        return x >= y ? 0 : 1;
    }
    return 1;
}

/* ---- seq --------------------------------------------------------------- */
static int cmd_seq(int argc, char **argv) {
    long long first = 1, inc = 1, last = 0;
    if (argc == 2) last = strtoll(argv[1], NULL, 10);
    else if (argc == 3) {
        first = strtoll(argv[1], NULL, 10);
        last = strtoll(argv[2], NULL, 10);
    } else if (argc >= 4) {
        first = strtoll(argv[1], NULL, 10);
        inc = strtoll(argv[2], NULL, 10);
        last = strtoll(argv[3], NULL, 10);
    } else {
        fail("seq: usage: seq [first [inc]] last");
        return 1;
    }
    if (!inc) inc = 1;
    for (long long v = first; (inc > 0) ? (v <= last) : (v >= last); v += inc)
        printf("%lld\n", v);
    return 0;
}

/* dispatch table: the tool set the model can invoke by name */
struct tool { const char *name; int (*fn)(int, char **); };
static const struct tool TOOLS[] = {
    {"ls", cmd_ls}, {"cat", cmd_cat}, {"head", cmd_head}, {"tail", cmd_tail},
    {"wc", cmd_wc}, {"grep", cmd_grep}, {"sed", cmd_sed}, {"find", cmd_find},
    {"mkdir", cmd_mkdir}, {"rm", cmd_rm}, {"cp", cmd_cp}, {"mv", cmd_mv},
    {"touch", cmd_touch}, {"du", cmd_du}, {"df", cmd_df}, {"echo", cmd_echo},
    {"pwd", cmd_pwd}, {"env", cmd_env}, {"date", cmd_date},
    {"uname", cmd_uname}, {"whoami", cmd_whoami}, {"which", cmd_which},
    {"true", NULL}, {"false", NULL}, {"usage", cmd_usage},
    {"write", cmd_write}, {"append", cmd_append}, {"run", cmd_run},
    {"sh", cmd_sh},
    {"test", cmd_test}, {"[", cmd_test}, {"seq", cmd_seq},
};

/* the shell needs the table, so it comes after it */

/* ---- the built-in shell ------------------------------------------------
 * WASI preview1 has no fork/exec, so there is no shell PROCESS: a script
 * line is interpreted here and every command runs in-process. Supported:
 * ';' '&&' '|' '>' '>>' and quoted arguments. No globbing, no variables,
 * no external programs -- each stage is one of the built-in commands. */

#define MAX_TOKS 128

/* commands that read a file: the index of the first file argument (grep
 * takes the pattern first, so its files start at 2) */
static int tool_file_arg_index(const char *name) {
    if (!strcmp(name, "grep")) return 2;
    if (!strcmp(name, "cat") || !strcmp(name, "head") ||
        !strcmp(name, "tail") || !strcmp(name, "wc") ||
        !strcmp(name, "sed")) return 1;
    return -1;
}

/* ---- tokens ------------------------------------------------------------
 * A word is a list of segments: literal text, a variable, a command
 * substitution or an arithmetic expression. Quoted text is literal
 * (single quotes) or expandable-but-not-split (double quotes). */
enum { SEG_LIT = 0, SEG_VAR, SEG_CMD, SEG_ARITH };

typedef struct {
    int kind;
    char *text;
    int quoted;      /* came from quotes: never split into words */
} Seg;

typedef struct {
    Seg *segs;
    int nsegs;
} Word;

enum { TK_WORD = 0, TK_OP };

typedef struct {
    int kind;
    char *op;        /* TK_OP: ";" "&&" "||" "|" ">" ">>" */
    Word word;       /* TK_WORD */
} Tok;

typedef struct {
    Tok *v;
    int n;
    int cap;
} Toks;

/* forward declarations for the shell helpers the function table uses */
static void sh_free_tokens(Toks *t);
static char *xstrdup(const char *s);
static int sh_exec_range(Toks *toks, int from, int to, int *status);

static char *g_positional[10];   /* $0 .. $9 */

/* ---- shell functions ---------------------------------------------------
 * 'name() { ... }' defines a function; a bare 'name' calls it. The body
 * is kept as its own token vector, so it is tokenized once and run on
 * every call. */
#define MAX_FUNCS 16
typedef struct {
    char *name;
    Toks *body;
} ShellFunc;
static ShellFunc g_funcs[MAX_FUNCS];
static int g_nfuncs;

static ShellFunc *func_find(const char *name) {
    for (int i = 0; i < g_nfuncs; i++)
        if (!strcmp(g_funcs[i].name, name)) return &g_funcs[i];
    return NULL;
}

static void func_define(const char *name, Toks *body) {
    ShellFunc *f = func_find(name);
    if (f) {
        sh_free_tokens(f->body);
        free(f->body);
        f->body = body;
        return;
    }
    if (g_nfuncs >= MAX_FUNCS) {
        sh_free_tokens(body);
        free(body);
        return;
    }
    g_funcs[g_nfuncs].name = xstrdup(name);
    g_funcs[g_nfuncs].body = body;
    g_nfuncs++;
}


/* run one command, optionally capturing its stdout (a pipe stage) */
static int run_stage(int (*fn)(int, char **), int argc, char **argv,
                     char **out, size_t *outlen) {
    capture_t *c = capture_push();
    if (!c) return fn(argc, argv);
    int rc = fn(argc, argv);
    char *buf = capture_pop(c, outlen);
    if (out) *out = buf; else free(buf);
    return rc;
}

static int run_command_tokens(char **tok, int ntok);

/* one command line: ';' sequences, '&&' chains, '|' pipes, '>' / '>>' */
static int run_command_tokens(char **tok, int ntok) {
    int redir = 0;                 /* 0 none, 1 truncate, 2 append */
    const char *redir_file = NULL;
    int end = ntok;
    for (int i = 0; i < ntok; i++) {
        if (!strcmp(tok[i], ">") || !strcmp(tok[i], ">>")) {
            redir = (tok[i][1] == '>') ? 2 : 1;
            redir_file = (i + 1 < ntok) ? tok[i + 1] : NULL;
            end = i;
            break;
        }
    }
    int starts[MAX_TOKS], ends[MAX_TOKS];
    int nstages = 0;
    int s = 0;
    for (int i = 0; i <= end; i++) {
        if (i == end || !strcmp(tok[i], "|")) {
            starts[nstages] = s;
            ends[nstages] = i;
            nstages++;
            s = i + 1;
        }
    }
    int rc = 0;
    for (int st = 0; st < nstages; st++) {
        int n = ends[st] - starts[st];
        if (n <= 0) continue;
        char *stage_argv[MAX_TOKS + 2];
        stage_argv[0] = tok[starts[st]];
        for (int k = 1; k < n; k++) stage_argv[k] = tok[starts[st] + k];
        stage_argv[n] = NULL;
        int idx = -1;
        for (size_t t = 0; t < sizeof(TOOLS) / sizeof(TOOLS[0]); t++) {
            if (!strcmp(TOOLS[t].name, stage_argv[0])) { idx = (int)t; break; }
        }
        /* a defined function can be a pipeline stage: its body runs with
         * the stage's input as its stdin */
        ShellFunc *stage_func = (idx < 0) ? func_find(stage_argv[0]) : NULL;
        if (idx < 0 && !stage_func) {
            fail("toolbox: %s: command not found (try 'usage')", stage_argv[0]);
            rc = 125;
            break;
        }
        if (stage_func) {
            char *saved[10];
            for (int q = 0; q < 10; q++) saved[q] = g_positional[q];
            g_positional[0] = xstrdup(stage_argv[0]);
            for (int q = 1; q < 9 && q < n; q++)
                g_positional[q] = xstrdup(stage_argv[q]);
            int fstatus = 0;
            sh_exec_range(stage_func->body, 0, stage_func->body->n, &fstatus);
            for (int q = 0; q < 10; q++) { free(saved[q]); g_positional[q] = saved[q]; }
            rc = fstatus;
            if (st < nstages - 1) {
                /* more stages follow: this one's output is their input */
                const char *sf = stdin_as_file();
                set_stdin(sf ? sf : "", sf ? strlen(sf) : 0);
            }
            continue;
        }
        /* a file-taking command with no file reads the pending stdin;
         * the file goes where its file arguments go (grep keeps its
         * pattern in argv[1]). FLAGS do not count: 'wc -w' has no file
         * even though it has an argument. */
        int fileidx = tool_file_arg_index(stage_argv[0]);
        if (g_stdin_active && fileidx >= 0) {
            int has_file = 0;
            for (int q = fileidx; q < n; q++) {
                if (stage_argv[q][0] == '-') continue;   /* a flag */
                has_file = 1;
                break;
            }
            if (!has_file) {
                const char *sf = stdin_as_file();
                if (sf) {
                    stage_argv[n] = (char *)sf;
                    stage_argv[n + 1] = NULL;
                    n++;
                }
            }
        }
        int last = (st == nstages - 1);
        if (last && !redir) {
            if (!TOOLS[idx].fn) rc = strcmp(stage_argv[0], "true") == 0 ? 0 : 1;
            else rc = TOOLS[idx].fn(n, stage_argv);
        } else {
            char *cap = NULL;
            size_t caplen = 0;
            if (!TOOLS[idx].fn) rc = strcmp(stage_argv[0], "true") == 0 ? 0 : 1;
            else rc = run_stage(TOOLS[idx].fn, n, stage_argv, &cap, &caplen);
            set_stdin(cap, caplen);
            free(cap);
        }
    }
    remove(".stdin");
    if (redir && redir_file) {
        FILE *f = fopen(redir_file, (redir == 2) ? "ab" : "wb");
        if (!f) {
            fail("write: %s: %s", redir_file, strerror(errno));
            return 1;
        }
        if (g_stdin_len) fwrite(g_stdin, 1, g_stdin_len, f);
        fclose(f);
        printf("wrote %s\n", redir_file);
    }
    return rc;
}

/* ---- the shell ---------------------------------------------------------
 * The shell language (variables, $(...), arithmetic, if/for/while) is
 * compiled into this file: one translation unit, so it can reach the
 * command table, the capture stack and the sink directly. A script and
 * a one-off command therefore behave the same way. */
/* sHades WASI toolbox -- the shell.
 *
 * A small POSIX-ish shell for the WASI box. WASI preview1 has no
 * fork/exec, so there is no shell PROCESS: a script is interpreted here
 * and every command runs in-process through the command table.
 *
 * Supported: comments, ';' '&&' '||' '|' '>' '>>' and quoted
 * arguments; variables (NAME=value, $NAME, ${NAME}); command
 * substitution ($(cmd)); arithmetic ($((expr))); if/elif/else/fi;
 * for/do/done; while/do/done; exit.
 *
 * The words are tokenized ONCE, raw, and expanded when they run: a
 * script that sets a variable and reads it later must see the value it
 * set, not the value at parse time.
 */
/* (the shell language is compiled into toolbox.c: one translation unit
 * so it can reach the command table, the capture stack and the sink) */


/* ---- shell state ------------------------------------------------------- */
#define MAX_VARS 64
static char *g_vname[MAX_VARS];
static char *g_vvalue[MAX_VARS];
static int g_nvars;
static int g_last_status;
static int g_exiting;
static int g_exit_status;

static const char *var_get(const char *name) {
    for (int i = 0; i < g_nvars; i++)
        if (!strcmp(g_vname[i], name)) return g_vvalue[i];
    return NULL;
}

static void var_set(const char *name, const char *value) {
    for (int i = 0; i < g_nvars; i++) {
        if (!strcmp(g_vname[i], name)) {
            free(g_vvalue[i]);
            g_vvalue[i] = strdup(value ? value : "");
            return;
        }
    }
    if (g_nvars >= MAX_VARS) return;
    g_vname[g_nvars] = strdup(name);
    g_vvalue[g_nvars] = strdup(value ? value : "");
    g_nvars++;
}

/* ---- small helpers ----------------------------------------------------- */
static char *xstrdup(const char *s) {
    char *p = strdup(s ? s : "");
    if (!p) {
        fprintf(stderr, "shell: out of memory\n");
        exit(1);
    }
    return p;
}

static void tok_push(Toks *t, Tok tok) {
    if (t->n >= t->cap) {
        t->cap = t->cap ? t->cap * 2 : 128;
        Tok *nv = realloc(t->v, sizeof(Tok) * (size_t)t->cap);
        if (!nv) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
        t->v = nv;
    }
    t->v[t->n++] = tok;
}

static void word_push(Word *w, int kind, const char *text, int quoted) {
    Seg *ns = realloc(w->segs, sizeof(Seg) * (size_t)(w->nsegs + 1));
    if (!ns) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
    w->segs = ns;
    w->segs[w->nsegs].kind = kind;
    w->segs[w->nsegs].text = xstrdup(text);
    w->segs[w->nsegs].quoted = quoted;
    w->nsegs++;
}

static void word_push_lit(Word *w, const char *text, size_t len) {
    if (!len) return;
    /* merge with the previous literal run: a word is a list of
     * SEGMENTS, and a keyword like "echo" must be ONE literal segment
     * (otherwise nothing can recognise it) */
    if (w->nsegs > 0) {
        Seg *last = &w->segs[w->nsegs - 1];
        if (last->kind == SEG_LIT && !last->quoted) {
            size_t oldlen = strlen(last->text);   /* before the realloc:
                                                     * the old pointer may
                                                     * move */
            char *merged = realloc(last->text, oldlen + len + 1);
            if (!merged) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
            memcpy(merged + oldlen, text, len);
            merged[oldlen + len] = 0;
            last->text = merged;
            return;
        }
    }
    char *tmp = malloc(len + 1);
    if (!tmp) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
    memcpy(tmp, text, len);
    tmp[len] = 0;
    word_push(w, SEG_LIT, tmp, 0);
    free(tmp);
}

/* Push a word token. A function definition's name and its '()' are
 * separate words: 'greet() { ... }' must read as greet, (), { -- and the
 * split has to happen for EVERY word, not just the last one. */
static void sh_push_word(Toks *toks, Word w) {
    Seg *last = w.nsegs ? &w.segs[w.nsegs - 1] : NULL;
    if (last && last->kind == SEG_LIT && !last->quoted) {
        size_t len = strlen(last->text);
        if (len > 2 && !strcmp(last->text + len - 2, "()")) {
            char *name = malloc(len - 1);
            if (name) {
                memcpy(name, last->text, len - 2);
                name[len - 2] = 0;
                last->text[len - 2] = 0;
                tok_push(toks, (Tok){TK_WORD, NULL, w});
                Word paren = {0};
                word_push(&paren, SEG_LIT, "()", 0);
                tok_push(toks, (Tok){TK_WORD, NULL, paren});
                return;
            }
        }
    }
    tok_push(toks, (Tok){TK_WORD, NULL, w});
}

/* ---- the tokenizer -----------------------------------------------------
 * Whole-script tokenization: words and operators. Expansion happens
 * later, so a variable set half way through a script is visible in the
 * rest of it. */
static void sh_tokenize(const char *text, Toks *toks);

/* find the ')' that closes a '$( ... )', respecting nesting and quotes.
 * 'p' points at the first character AFTER the opening paren. */
static const char *match_paren(const char *p) {
    int depth = 1;
    char quote = 0;
    for (; *p; p++) {
        if (quote) {
            if (*p == quote) quote = 0;
            continue;
        }
        if (*p == '\'' || *p == '"') { quote = *p; continue; }
        if (*p == '(') depth++;
        else if (*p == ')') { depth--; if (!depth) return p; }
    }
    return NULL;
}

static void sh_tokenize(const char *text, Toks *toks) {
    const char *p = text;
    Word w;
    int have_word = 0;

    while (*p) {
        /* whitespace ends the current word; a newline also ends the
         * command */
        if (isspace((unsigned char)*p)) {
            if (have_word) {
                sh_push_word(toks, w);
                have_word = 0;
                w = (Word){0};
            }
            if (*p == '\n') {
                Tok op = {TK_OP, xstrdup(";"), {0}};
                tok_push(toks, op);
            }
            p++;
            continue;
        }
        /* a comment runs to the end of the line */
        if (*p == '#' && !have_word) {
            while (*p && *p != '\n') p++;
            continue;
        }
        /* operators */
        if (*p == ';' || *p == '|' || *p == '>' || *p == '<' ||
            *p == '&') {
            if (have_word) { sh_push_word(toks, w); have_word = 0; w = (Word){0}; }
            const char *op = NULL;
            if (*p == '&' && p[1] == '&') op = "&&";
            else if (*p == '|' && p[1] == '|') op = "||";
            else if (*p == '>' && p[1] == '>') op = ">>";
            else if (*p == '>') op = ">";
            else if (*p == '<') op = "<";
            else if (*p == ';') op = ";";
            else if (*p == '|') op = "|";
            else if (*p == '&') op = "&";
            Tok t = {TK_OP, xstrdup(op), {0}};
            tok_push(toks, t);
            p += strlen(op);
            continue;
        }
        /* a word */
        if (!have_word) { w = (Word){0}; have_word = 1; }
        if (*p == '\'') {
            /* single quotes: literal until the closing quote */
            p++;
            while (*p && *p != '\'') { word_push_lit(&w, p, 1); p++; }
            if (*p) p++;
            continue;
        }
        if (*p == '"') {
            /* double quotes: expandable, but never split */
            p++;
            while (*p && *p != '"') {
                if (*p == '\\' && p[1]) {
                    word_push_lit(&w, p + 1, 1);
                    p += 2;
                    continue;
                }
                if (*p == '$') {
                    const char *q = p + 1;
                    if (*q == '(' && q[1] == '(') {
                        const char *end = strstr(q + 2, "))");
                        if (end) {
                            char *inner = malloc((size_t)(end - (q + 2)) + 1);
                            if (inner) {
                                memcpy(inner, q + 2, (size_t)(end - (q + 2)));
                                inner[end - (q + 2)] = 0;
                                word_push(&w, SEG_ARITH, inner, 1);
                                free(inner);
                                p = end + 2;
                                continue;
                            }
                        }
                    } else if (*q == '(') {
                        const char *end = match_paren(q + 1);
                        if (end) {
                            char *inner = malloc((size_t)(end - (q + 1)) + 1);
                            if (inner) {
                                memcpy(inner, q + 1, (size_t)(end - (q + 1)));
                                inner[end - (q + 1)] = 0;
                                word_push(&w, SEG_CMD, inner, 1);
                                free(inner);
                                p = end + 1;
                                continue;
                            }
                        }
                    } else if (*q == '{') {
                        const char *end = strchr(q, '}');
                        if (end) {
                            char *inner = malloc((size_t)(end - (q + 1)) + 1);
                            if (inner) {
                                memcpy(inner, q + 1, (size_t)(end - (q + 1)));
                                inner[end - (q + 1)] = 0;
                                word_push(&w, SEG_VAR, inner, 1);
                                free(inner);
                                p = end + 1;
                                continue;
                            }
                        }
                    } else if (isalpha((unsigned char)*q) || *q == '_') {
                        const char *s = q;
                        while (*q && (isalnum((unsigned char)*q) || *q == '_')) q++;
                        char *inner = malloc((size_t)(q - s) + 1);
                        if (inner) {
                            memcpy(inner, s, (size_t)(q - s));
                            inner[q - s] = 0;
                            word_push(&w, SEG_VAR, inner, 1);
                            free(inner);
                            p = q;
                            continue;
                        }
                    } else if (isdigit((unsigned char)*q)) {
                        /* the positional parameters: $1 .. $9 */
                        char *inner = malloc(2);
                        if (inner) {
                            inner[0] = *q;
                            inner[1] = 0;
                            word_push(&w, SEG_VAR, inner, 1);
                            free(inner);
                            p = q + 1;
                            continue;
                        }
                    }
                }
                word_push_lit(&w, p, 1);
                p++;
            }
            if (*p) p++;
            continue;
        }
        if (*p == '\\' && p[1]) {
            word_push_lit(&w, p + 1, 1);
            p += 2;
            continue;
        }
        if (*p == '$') {
            const char *q = p + 1;
            if (*q == '(' && q[1] == '(') {
                const char *end = strstr(q + 2, "))");
                if (end) {
                    char *inner = malloc((size_t)(end - (q + 2)) + 1);
                    if (inner) {
                        memcpy(inner, q + 2, (size_t)(end - (q + 2)));
                        inner[end - (q + 2)] = 0;
                        word_push(&w, SEG_ARITH, inner, 0);
                        free(inner);
                        p = end + 2;
                        continue;
                    }
                }
            } else if (*q == '(') {
                const char *end = match_paren(q + 1);
                if (end) {
                    char *inner = malloc((size_t)(end - (q + 1)) + 1);
                    if (inner) {
                        memcpy(inner, q + 1, (size_t)(end - (q + 1)));
                        inner[end - (q + 1)] = 0;
                        word_push(&w, SEG_CMD, inner, 0);
                        free(inner);
                        p = end + 1;
                        continue;
                    }
                }
            } else if (*q == '{') {
                const char *end = strchr(q, '}');
                if (end) {
                    char *inner = malloc((size_t)(end - (q + 1)) + 1);
                    if (inner) {
                        memcpy(inner, q + 1, (size_t)(end - (q + 1)));
                        inner[end - (q + 1)] = 0;
                        word_push(&w, SEG_VAR, inner, 0);
                        free(inner);
                        p = end + 1;
                        continue;
                    }
                }
            } else if (isdigit((unsigned char)*q)) {
                char name[2] = {*q, 0};
                word_push(&w, SEG_VAR, name, 0);
                p = q + 1;
                continue;
            } else if (isalpha((unsigned char)*q) || *q == '_') {
                const char *s = q;
                while (*q && (isalnum((unsigned char)*q) || *q == '_')) q++;
                char *inner = malloc((size_t)(q - s) + 1);
                if (inner) {
                    memcpy(inner, s, (size_t)(q - s));
                    inner[q - s] = 0;
                    word_push(&w, SEG_VAR, inner, 0);
                    free(inner);
                    p = q;
                    continue;
                }
            }
            word_push_lit(&w, p, 1);
            p++;
            continue;
        }
        word_push_lit(&w, p, 1);
        p++;
    }
    if (have_word) sh_push_word(toks, w);
}

/* ---- the shell ---------------------------------------------------------
 * The shell language (variables, $(...), arithmetic, if/for/while) is
 * compiled into this file: one translation unit, so it can reach the
 * command table, the capture stack and the sink directly. A script and
 * a one-off command therefore behave the same way. */
static int sh_exec_range(Toks *toks, int from, int to, int *status);
static void sh_free_tokens(Toks *t);
static void sh_free_tokens(Toks *t);
static int sh_run_script_file(const char *path);
static int sh_run_command_line(const char *line);
static int tb_run_tokens(char **tok, int ntok);

/* run one command vector (words and the operator tokens between them) */
static int tb_run_tokens(char **tok, int ntok) {
    if (ntok <= 0) return 0;
    return run_command_tokens(tok, ntok);
}

/* ---- the shell's capture bridge ----------------------------------------
 * A command substitution ($(cmd)) runs the inner command in-process and
 * takes its stdout. The capture stack makes that work even when the
 * substitution sits inside a pipeline. */
static char *sh_run_capture_tokens(Toks *toks, int n, size_t *outlen);

static char *sh_run_capture_tokens(Toks *toks, int n, size_t *outlen) {
    capture_t *c = capture_push();
    if (!c) {
        if (outlen) *outlen = 0;
        return calloc(1, 1);
    }
    int status = 0;
    sh_exec_range(toks, 0, n, &status);
    g_last_status = status;
    return capture_pop(c, outlen);
}

static int cmd_run(int argc, char **argv) {
    if (argc < 2) { fail("run: usage: run script.sh"); return 1; }
    int rc = sh_run_script_file(argv[1]);
    if (rc < 0) {
        fail("run: %s: %s", argv[1], strerror(errno));
        return 1;
    }
    return rc;
}

static int cmd_sh(int argc, char **argv) {
    if (argc < 2) { fail("sh: usage: sh script.sh | sh -c 'command'"); return 1; }
    if (!strcmp(argv[1], "-c")) {
        if (argc < 3) { fail("sh: usage: sh -c 'command'"); return 1; }
        return sh_run_command_line(argv[2]);
    }
    int rc = sh_run_script_file(argv[1]);
    if (rc < 0) {
        fail("sh: %s: %s", argv[1], strerror(errno));
        return 1;
    }
    return rc;
}

/* ---- expansion ---------------------------------------------------------
 * A word expands to zero or more words: an unquoted expansion that
 * contains whitespace splits into several words, a quoted one does not. */
typedef struct {
    char **v;
    int n;
    int cap;
} Strs;

static void strs_push(Strs *s, const char *text) {
    if (s->n >= s->cap) {
        s->cap = s->cap ? s->cap * 2 : 16;
        char **nv = realloc(s->v, sizeof(char *) * (size_t)s->cap);
        if (!nv) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
        s->v = nv;
    }
    s->v[s->n++] = xstrdup(text);
}

static void strs_push_split(Strs *s, const char *text) {
    const char *p = text;
    while (*p) {
        while (*p && isspace((unsigned char)*p)) p++;
        if (!*p) break;
        const char *start = p;
        while (*p && !isspace((unsigned char)*p)) p++;
        size_t len = (size_t)(p - start);
        char *tmp = malloc(len + 1);
        if (!tmp) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
        memcpy(tmp, start, len);
        tmp[len] = 0;
        strs_push(s, tmp);
        free(tmp);
    }
}

/* ---- arithmetic -------------------------------------------------------- */
static long long arith_expr(const char **pp);

static void arith_skip(const char **pp) {
    while (**pp && isspace((unsigned char)**pp)) (*pp)++;
}

static long long arith_primary(const char **pp) {
    arith_skip(pp);
    char c = **pp;
    if (c == '(') {
        (*pp)++;
        long long v = arith_expr(pp);
        arith_skip(pp);
        if (**pp == ')') (*pp)++;
        return v;
    }
    if (c == '-') { (*pp)++; return -arith_primary(pp); }
    if (c == '+') { (*pp)++; return arith_primary(pp); }
    if (isdigit((unsigned char)c)) {
        long long v = 0;
        while (isdigit((unsigned char)**pp)) { v = v * 10 + (**pp - '0'); (*pp)++; }
        return v;
    }
    if (isalpha((unsigned char)c) || c == '_') {
        char name[64];
        int n = 0;
        while ((isalnum((unsigned char)**pp) || **pp == '_') && n < 63) name[n++] = *(*pp)++;
        name[n] = 0;
        const char *v = var_get(name);
        return v ? strtoll(v, NULL, 10) : 0;
    }
    (*pp)++;
    return 0;
}

static long long arith_term(const char **pp) {
    long long v = arith_primary(pp);
    for (;;) {
        arith_skip(pp);
        char c = **pp;
        if (c != '*' && c != '/' && c != '%') return v;
        (*pp)++;
        long long r = arith_primary(pp);
        if (c == '*') v *= r;
        else if (c == '/') v = r ? v / r : 0;
        else v = r ? v % r : 0;
    }
}

static long long arith_expr(const char **pp) {
    long long v = arith_term(pp);
    for (;;) {
        arith_skip(pp);
        char c = **pp;
        if (c != '+' && c != '-') return v;
        (*pp)++;
        long long r = arith_term(pp);
        if (c == '+') v += r; else v -= r;
    }
}

/* ---- command substitution ---------------------------------------------- */

/* run an inner command and return its stdout */
static char *sh_substitute(const char *source, size_t *outlen) {
    Toks inner = {0};
    sh_tokenize(source, &inner);
    char *cap = NULL;
    size_t caplen = 0;
    int status = 0;
    /* the capture runs the command in-process and keeps its stdout */
    cap = sh_run_capture_tokens(&inner, inner.n, &caplen);
    (void)status;
    for (int i = 0; i < inner.n; i++) {
        if (inner.v[i].kind == TK_WORD) {
            for (int s = 0; s < inner.v[i].word.nsegs; s++)
                free(inner.v[i].word.segs[s].text);
            free(inner.v[i].word.segs);
        } else {
            free(inner.v[i].op);
        }
    }
    free(inner.v);
    if (outlen) *outlen = caplen;
    if (!cap) cap = xstrdup("");
    return cap;
}

/* expand one word into zero or more words */
static void sh_expand_word(Word *w, Strs *out) {
    if (w->nsegs == 0) { strs_push(out, ""); return; }
    if (w->nsegs == 1 && w->segs[0].kind == SEG_LIT) {
        strs_push(out, w->segs[0].text);
        return;
    }
    Strs cur = {0};
    strs_push(&cur, "");
    for (int i = 0; i < w->nsegs; i++) {
        Seg *sg = &w->segs[i];
        if (sg->kind == SEG_LIT) {
            char *last = cur.v[cur.n - 1];
            char *merged = malloc(strlen(last) + strlen(sg->text) + 1);
            if (!merged) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
            strcpy(merged, last);
            strcat(merged, sg->text);
            free(last);
            cur.v[cur.n - 1] = merged;
            continue;
        }
        char *val = NULL;
        if (sg->kind == SEG_VAR) {
            if (!strcmp(sg->text, "?")) {
                char buf[32];
                snprintf(buf, sizeof(buf), "%d", g_last_status);
                val = xstrdup(buf);
            } else if (sg->text[0] >= '0' && sg->text[0] <= '9' && !sg->text[1]) {
                val = xstrdup(g_positional[sg->text[0] - '0'] ? g_positional[sg->text[0] - '0'] : "");
            } else {
                const char *v = var_get(sg->text);
                val = xstrdup(v ? v : "");
            }
        } else if (sg->kind == SEG_CMD) {
            size_t len = 0;
            val = sh_substitute(sg->text, &len);
        } else {
            const char *pp = sg->text;
            long long v = arith_expr(&pp);
            char buf[32];
            snprintf(buf, sizeof(buf), "%lld", v);
            val = xstrdup(buf);
        }
        if (sg->quoted) {
            char *last = cur.v[cur.n - 1];
            char *merged = malloc(strlen(last) + strlen(val) + 1);
            if (!merged) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
            strcpy(merged, last);
            strcat(merged, val);
            free(last);
            cur.v[cur.n - 1] = merged;
            free(val);
        } else {
            /* an unquoted expansion may hold several words */
            char *last = cur.v[cur.n - 1];
            Strs parts = {0};
            strs_push_split(&parts, val);
            if (!parts.n) {
                free(last);
                cur.v[cur.n - 1] = xstrdup("");
            } else {
                free(last);
                cur.v[cur.n - 1] = xstrdup(parts.v[0]);
                for (int k = 1; k < parts.n; k++) strs_push(&cur, parts.v[k]);
            }
            for (int k = 0; k < parts.n; k++) free(parts.v[k]);
            free(parts.v);
            free(val);
        }
    }
    for (int i = 0; i < cur.n; i++) strs_push(out, cur.v[i]);
    for (int i = 0; i < cur.n; i++) free(cur.v[i]);
    free(cur.v);
}


/* ---- running commands --------------------------------------------------
 * The command table lives in toolbox.c; the shell hands it a token
 * vector of words (already expanded) and the operator tokens between
 * them, so the pipes and the redirections work exactly as before. */

/* does the word at index i spell this keyword? */
static int tok_is_word(Toks *t, int i, const char *kw) {
    if (i < 0 || i >= t->n || t->v[i].kind != TK_WORD) return 0;
    Word *w = &t->v[i].word;
    if (w->nsegs != 1) return 0;
    if (w->segs[0].kind != SEG_LIT) return 0;
    return !strcmp(w->segs[0].text, kw);
}

/* the literal text of a word token (keywords only) */
static const char *tok_word_text(Toks *t, int i) {
    if (i < 0 || i >= t->n || t->v[i].kind != TK_WORD) return NULL;
    Word *w = &t->v[i].word;
    if (w->nsegs != 1 || w->segs[0].kind != SEG_LIT) return NULL;
    return w->segs[0].text;
}

/* build the expanded token vector for one command */
static char **sh_build_argv(Toks *t, int from, int to, int *argc_out) {
    Strs parts = {0};
    for (int i = from; i < to; i++) {
        if (t->v[i].kind == TK_OP) {
            if (!strcmp(t->v[i].op, "&")) continue;   /* background: not supported */
            strs_push(&parts, t->v[i].op);
            continue;
        }
        Strs expanded = {0};
        sh_expand_word(&t->v[i].word, &expanded);
        for (int k = 0; k < expanded.n; k++) strs_push(&parts, expanded.v[k]);
        for (int k = 0; k < expanded.n; k++) free(expanded.v[k]);
        free(expanded.v);
    }
    int n = parts.n;
    char **argv = calloc((size_t)(n + 1), sizeof(char *));
    if (!argv) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
    for (int i = 0; i < n; i++) argv[i] = parts.v[i];
    argv[n] = NULL;
    free(parts.v);
    *argc_out = n;
    return argv;
}

/* a NAME=value prefix sets a variable; it is not a command */
static int sh_assignment(Toks *t, int from, int to, int *consumed) {
    (void)to;
    Word *w = &t->v[from].word;
    if (w->nsegs < 1) return 0;
    Seg *first = &w->segs[0];
    if (first->kind != SEG_LIT) return 0;
    const char *eq = strchr(first->text, '=');
    if (!eq || eq == first->text) return 0;
    for (const char *p = first->text; p < eq; p++) {
        if (!isalnum((unsigned char)*p) && *p != '_') return 0;
    }
    char *vname = malloc((size_t)(eq - first->text) + 1);
    if (!vname) { fprintf(stderr, "shell: out of memory\n"); exit(1); }
    memcpy(vname, first->text, (size_t)(eq - first->text));
    vname[eq - first->text] = 0;
    /* the value is the rest of the first segment plus every following
     * segment, expanded at run time ("COUNT=$((COUNT+1))") */
    Word val = {0};
    word_push_lit(&val, eq + 1, strlen(eq + 1));
    for (int s = 1; s < w->nsegs; s++) {
        Seg *sg = &w->segs[s];
        word_push(&val, sg->kind, sg->text, sg->quoted);
    }
    Strs out = {0};
    sh_expand_word(&val, &out);
    if (out.n) var_set(vname, out.v[0]);
    for (int s = 0; s < out.n; s++) free(out.v[s]);
    free(out.v);
    for (int s = 0; s < val.nsegs; s++) free(val.segs[s].text);
    free(val.segs);
    free(vname);
    *consumed = 1;
    return 1;
}

/* ---- control flow ------------------------------------------------------
 * The shell interprets the token vector: ';' separates commands, '&&'
 * and '||' chain them, and if/for/while introduce blocks. */

/* find the matching 'fi' or 'done' for a block, honouring nesting */
static int sh_find_block_end(Toks *t, int from, int to, const char *kw_open,
                             const char *kw_close) {
    int depth = 0;
    for (int i = from; i < to; i++) {
        if (tok_is_word(t, i, kw_open)) depth++;
        else if (tok_is_word(t, i, kw_close)) {
            if (!depth) return i;
            depth--;
        }
    }
    return -1;
}

static int sh_exec_range(Toks *t, int from, int to, int *status) {
    int i = from;
    int last = 0;
    while (i < to && !g_exiting) {
        /* skip separators */
        if (t->v[i].kind == TK_OP && !strcmp(t->v[i].op, ";")) { i++; continue; }
        /* if/elif/else/fi */
        if (tok_is_word(t, i, "if")) {
            int end = sh_find_block_end(t, i + 1, to, "if", "fi");
            if (end < 0) end = to;
            /* the condition runs up to 'then' */
            int then_at = -1;
            for (int k = i + 1; k < end; k++)
                if (tok_is_word(t, k, "then")) { then_at = k; break; }
            int cond_end = then_at > 0 ? then_at : end;
            int cond_status = 0;
            sh_exec_range(t, i + 1, cond_end, &cond_status);
            /* the 'then' branch runs to the next elif/else/fi */
            int branch_start = then_at > 0 ? then_at + 1 : end;
            int branch_end = end;
            int else_at = -1;
            for (int k = branch_start; k < end; k++)
                if (tok_is_word(t, k, "elif") || tok_is_word(t, k, "else")) {
                    else_at = k; branch_end = k; break;
                }
            int branch_status = 0;
            if (cond_status == 0)
                sh_exec_range(t, branch_start, branch_end, &branch_status);
            else {
                /* elif / else chain */
                int cur = else_at;
                int done = 0;
                while (cur > 0 && cur < end && !done) {
                    if (tok_is_word(t, cur, "elif")) {
                        int c_then = -1;
                        for (int k = cur + 1; k < end; k++)
                            if (tok_is_word(t, k, "then")) { c_then = k; break; }
                        int c_end = c_then > 0 ? c_then : end;
                        int c_status = 0;
                        sh_exec_range(t, cur + 1, c_end, &c_status);
                        int b_start = c_then > 0 ? c_then + 1 : end;
                        int b_end = end;
                        int nxt = -1;
                        for (int k = b_start; k < end; k++)
                            if (tok_is_word(t, k, "elif") || tok_is_word(t, k, "else")) {
                                nxt = k; b_end = k; break;
                            }
                        if (c_status == 0) {
                            sh_exec_range(t, b_start, b_end, &branch_status);
                            done = 1;
                        }
                        cur = nxt;
                    } else {
                        /* else branch: up to fi */
                        sh_exec_range(t, cur + 1, end, &branch_status);
                        done = 1;
                        cur = -1;
                    }
                }
            }
            last = branch_status;
            i = end + 1;
            continue;
        }
        /* for/do/done */
        if (tok_is_word(t, i, "for")) {
            int end = sh_find_block_end(t, i + 1, to, "for", "done");
            if (end < 0) end = to;
            /* for NAME in words ... do */
            int do_at = -1;
            for (int k = i + 1; k < end; k++)
                if (tok_is_word(t, k, "do")) { do_at = k; break; }
            int list_start = i + 3;   /* after 'for' NAME 'in' */
            if (list_start < to && tok_is_word(t, list_start, "in")) list_start++;
            int list_end = do_at > 0 ? do_at : end;
            const char *varname = tok_word_text(t, i + 1);
            char *var = xstrdup(varname ? varname : "");
            int body_start = do_at > 0 ? do_at + 1 : end;
            /* the word list expands once */
            Strs items = {0};
            for (int k = list_start; k < list_end; k++) {
                if (t->v[k].kind != TK_WORD) continue;
                Strs one = {0};
                sh_expand_word(&t->v[k].word, &one);
                for (int q = 0; q < one.n; q++) strs_push(&items, one.v[q]);
                for (int q = 0; q < one.n; q++) free(one.v[q]);
                free(one.v);
            }
            int loop_status = 0;
            for (int it = 0; it < items.n && !g_exiting; it++) {
                var_set(var, items.v[it]);
                sh_exec_range(t, body_start, end, &loop_status);
            }
            for (int q = 0; q < items.n; q++) free(items.v[q]);
            free(items.v);
            free(var);
            last = loop_status;
            i = end + 1;
            continue;
        }
        /* while/do/done */
        if (tok_is_word(t, i, "while")) {
            int end = sh_find_block_end(t, i + 1, to, "while", "done");
            if (end < 0) end = to;
            int do_at = -1;
            for (int k = i + 1; k < end; k++)
                if (tok_is_word(t, k, "do")) { do_at = k; break; }
            int cond_end = do_at > 0 ? do_at : end;
            int body_start = do_at > 0 ? do_at + 1 : end;
            int loop_status = 0;
            for (;;) {
                int cond_status = 0;
                sh_exec_range(t, i + 1, cond_end, &cond_status);
                if (cond_status != 0 || g_exiting) break;
                sh_exec_range(t, body_start, end, &loop_status);
            }
            last = loop_status;
            i = end + 1;
            continue;
        }
        /* a function definition: 'name() { ... }' */
        if (i + 2 < to && t->v[i].kind == TK_WORD && t->v[i + 1].kind == TK_WORD &&
            t->v[i + 2].kind == TK_WORD) {
            const char *nm = tok_word_text(t, i);
            const char *par = tok_word_text(t, i + 1);
            const char *brace = tok_word_text(t, i + 2);
            if (nm && par && brace && !strcmp(par, "()") && !strcmp(brace, "{")) {
                /* the body runs to the matching '}' */
                int depth = 1;
                int k = i + 3;
                while (k < to && depth) {
                    const char *w = tok_word_text(t, k);
                    if (w && !strcmp(w, "{")) depth++;
                    else if (w && !strcmp(w, "}")) {
                        depth--;
                        if (!depth) break;
                    }
                    k++;
                }
                Toks *body = calloc(1, sizeof(Toks));
                if (body) {
                    for (int q = i + 3; q < k; q++) {
                        Tok copy = t->v[q];
                        if (copy.kind == TK_WORD) {
                            /* the body owns its own copy of the segments */
                            Word w2 = {0};
                            for (int s = 0; s < copy.word.nsegs; s++)
                                word_push(&w2, copy.word.segs[s].kind,
                                          copy.word.segs[s].text,
                                          copy.word.segs[s].quoted);
                            copy.word = w2;
                        } else {
                            copy.op = xstrdup(copy.op);
                        }
                        tok_push(body, copy);
                    }
                    func_define(nm, body);
                }
                i = (k < to) ? k + 1 : to;
                continue;
            }
        }
        /* exit */
        if (tok_is_word(t, i, "exit")) {
            int code = 0;
            if (i + 1 < to && t->v[i + 1].kind == TK_WORD) {
                Strs one = {0};
                sh_expand_word(&t->v[i + 1].word, &one);
                if (one.n) code = atoi(one.v[0]);
                for (int q = 0; q < one.n; q++) free(one.v[q]);
                free(one.v);
                i += 2;
            } else {
                i++;
            }
            g_exiting = 1;
            g_exit_status = code;
            last = code;
            break;
        }
        /* a plain command: up to the next ';' '&&' '||' or block keyword */
        int j = i;
        int chain = 0;          /* 0 = first, 1 = after &&, 2 = after || */
        int skip = 0;
        while (j < to) {
            if (t->v[j].kind == TK_OP) {
                const char *op = t->v[j].op;
                if (!strcmp(op, ";")) break;
                if (!strcmp(op, "&&") || !strcmp(op, "||")) break;
            }
            if (j > i && (tok_is_word(t, j, "do") || tok_is_word(t, j, "then") ||
                          tok_is_word(t, j, "fi") || tok_is_word(t, j, "done") ||
                          tok_is_word(t, j, "elif") || tok_is_word(t, j, "else"))) break;
            j++;
        }
        /* a call to a defined function */
        if (i < to && t->v[i].kind == TK_WORD) {
            const char *nm = tok_word_text(t, i);
            ShellFunc *f = nm ? func_find(nm) : NULL;
            if (f) {
                /* the call's own arguments become $1..$9 */
                int argc = 0;
                char **argv = sh_build_argv(t, i + 1, j, &argc);
                char *saved[10];
                for (int q = 0; q < 10; q++) saved[q] = g_positional[q];
                g_positional[0] = xstrdup(nm);
                for (int q = 0; q < 9 && q < argc; q++)
                    g_positional[q + 1] = xstrdup(argv[q]);
                int fstatus = 0;
                sh_exec_range(f->body, 0, f->body->n, &fstatus);
                for (int q = 0; q < 10; q++) { free(saved[q]); g_positional[q] = saved[q]; }
                for (int q = 0; q < argc; q++) free(argv[q]);
                free(argv);
                last = fstatus;
                i = j;
                if (j < to && t->v[j].kind == TK_OP) {
                    const char *op = t->v[j].op;
                    if (!strcmp(op, "&&") || !strcmp(op, "||")) {
                        skip = (!strcmp(op, "&&")) ? (fstatus != 0) : (fstatus == 0);
                        j++;
                        i = j;
                        continue;
                    }
                }
                continue;
            }
        }
        /* leading NAME=value assignments */
        int cmd_start = i;
        int consumed = 0;
        while (cmd_start < j && sh_assignment(t, cmd_start, j, &consumed)) cmd_start++;
        int cmd_status = 0;
        if (cmd_start < j) {
            if (!skip) {
                int argc = 0;
                char **argv = sh_build_argv(t, cmd_start, j, &argc);
                cmd_status = tb_run_tokens(argv, argc);
                for (int q = 0; q < argc; q++) free(argv[q]);
                free(argv);
            }
        }
        last = cmd_status;
        /* the chain operator */
        if (j < to && t->v[j].kind == TK_OP) {
            const char *op = t->v[j].op;
            if (!strcmp(op, "&&")) {
                chain = (cmd_status == 0) ? 0 : 1;
                skip = (cmd_status != 0);
            } else if (!strcmp(op, "||")) {
                chain = (cmd_status != 0) ? 0 : 1;
                skip = (cmd_status == 0);
            }
            j++;
            i = j;
            if (skip) {
                /* skip the next command, but honour a '||' after it */
                int k = i;
                while (k < to) {
                    if (t->v[k].kind == TK_OP && !strcmp(t->v[k].op, "||")) {
                        skip = 0;
                        k++;
                        i = k;
                        break;
                    }
                    if (t->v[k].kind == TK_OP &&
                        (!strcmp(t->v[k].op, ";") || !strcmp(t->v[k].op, "&&"))) {
                        i = k + 1;
                        break;
                    }
                    k++;
                }
                if (k >= to) break;
            }
            continue;
        }
        i = j;
        (void)chain;
    }
    if (status) *status = last;
    return last;
}

/* ---- entry points ------------------------------------------------------ */
static void sh_free_tokens(Toks *t) {
    for (int i = 0; i < t->n; i++) {
        if (t->v[i].kind == TK_WORD) {
            for (int s = 0; s < t->v[i].word.nsegs; s++)
                free(t->v[i].word.segs[s].text);
            free(t->v[i].word.segs);
        } else {
            free(t->v[i].op);
        }
    }
    free(t->v);
    t->v = NULL;
    t->n = 0;
    t->cap = 0;
}

int sh_run_command_line(const char *line) {
    Toks toks = {0};
    sh_tokenize(line ? line : "", &toks);
    int status = 0;
    g_exiting = 0;
    sh_exec_range(&toks, 0, toks.n, &status);
    sh_free_tokens(&toks);
    return status;
}

int sh_run_script_file(const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    char *text = NULL;
    size_t len = 0, cap = 0;
    char chunk[4096];
    size_t got;
    while ((got = fread(chunk, 1, sizeof(chunk), f)) > 0) {
        if (len + got + 1 > cap) {
            while (len + got + 1 > cap) cap = cap ? cap * 2 : 8192;
            char *nt = realloc(text, cap);
            if (!nt) { fclose(f); free(text); return -1; }
            text = nt;
        }
        memcpy(text + len, chunk, got);
        len += got;
    }
    fclose(f);
    if (!text) { text = xstrdup(""); cap = 1; }
    text[len] = 0;
    Toks toks = {0};
    sh_tokenize(text, &toks);
    free(text);
    int status = 0;
    g_exiting = 0;
    sh_exec_range(&toks, 0, toks.n, &status);
    sh_free_tokens(&toks);
    if (g_exiting) return g_exit_status;
    return status;
}

int main(int argc, char **argv) {
    if (argc < 2) { cmd_usage(0, NULL); return 1; }
    /* One argument vector, built once. (An earlier version kept two
     * vectors and the compiler reused one stack slot for both -- the
     * command pointer was aliased and clobbered, so `sh -c` dispatched
     * on garbage.) */
    char cmdbuf[128];
    char *args[64];
    int nargs = 0;
    snprintf(cmdbuf, sizeof(cmdbuf), "%s", argv[1]);
    for (int i = 2; i < argc && nargs < 63; i++) args[nargs++] = argv[i];
    char *toolargv[66];
    toolargv[0] = (char *)"toolbox";
    for (int i = 0; i < nargs; i++) toolargv[i + 1] = args[i];
    toolargv[nargs + 1] = NULL;
    int toolargc = nargs + 1;
    const char *cmd = cmdbuf;
    for (size_t i = 0; i < sizeof(TOOLS) / sizeof(TOOLS[0]); i++) {
        if (!strcmp(TOOLS[i].name, cmd)) {
            if (!TOOLS[i].fn) return strcmp(cmd, "true") == 0 ? 0 : 1;
            return TOOLS[i].fn(toolargc, toolargv);
        }
    }
    fail("toolbox: %s: command not found (try 'usage')", cmd);
    return 125;   /* WASI only accepts exit statuses 0..126 */
}