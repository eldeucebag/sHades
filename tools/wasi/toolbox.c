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
static char *g_capture = NULL;
static size_t g_capture_len = 0;
static size_t g_capture_cap = 0;
static int g_capturing = 0;

static void sink_write(const char *data, size_t len) {
    if (!g_capturing) {
        fwrite(data, 1, len, stdout);
        return;
    }
    if (g_capture_len + len + 1 > g_capture_cap) {
        size_t cap = g_capture_cap ? g_capture_cap * 2 : 4096;
        while (cap < g_capture_len + len + 1) cap *= 2;
        char *nb = (char *)realloc(g_capture, cap);
        if (!nb) return;
        g_capture = nb;
        g_capture_cap = cap;
    }
    memcpy(g_capture + g_capture_len, data, len);
    g_capture_len += len;
    g_capture[g_capture_len] = 0;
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
};

/* the shell needs the table, so it comes after it */

/* ---- the built-in shell ------------------------------------------------
 * WASI preview1 has no fork/exec, so there is no shell PROCESS: a script
 * line is interpreted here and every command runs in-process. Supported:
 * ';' '&&' '|' '>' '>>' and quoted arguments. No globbing, no variables,
 * no external programs -- each stage is one of the built-in commands. */

#define MAX_TOKS 128

static char g_pool[MAX_TOKS * 64];
static size_t g_pool_used = 0;

static char *pool_take(const char *s, size_t n) {
    if (g_pool_used + n + 1 >= sizeof(g_pool)) return NULL;
    char *p = g_pool + g_pool_used;
    memcpy(p, s, n);
    p[n] = 0;
    g_pool_used += n + 1;
    return p;
}

static int tokenize(const char *line, char **out, int max) {
    int n = 0;
    g_pool_used = 0;
    const char *p = line;
    while (*p && n < max - 1) {
        while (*p == ' ' || *p == '\t') p++;
        if (!*p || *p == '\n') break;
        if (*p == ';' || *p == '|') {
            char one[2];
            one[0] = *p;
            one[1] = 0;
            out[n++] = pool_take(one, 1);
            p++;
            continue;
        }
        if (*p == '>') {
            if (p[1] == '>') { out[n++] = pool_take(">>", 2); p += 2; }
            else { out[n++] = pool_take(">", 1); p++; }
            continue;
        }
        if (*p == '&' && p[1] == '&') {
            out[n++] = pool_take("&&", 2);
            p += 2;
            continue;
        }
        char buf[512];
        size_t bl = 0;
        while (*p && bl + 1 < sizeof(buf)) {
            char c = *p;
            if (c == '"' || c == '\'') {
                char q = c;
                p++;
                while (*p && *p != q && bl + 1 < sizeof(buf)) buf[bl++] = *p++;
                if (*p == q) p++;
                continue;
            }
            if (c == ' ' || c == '\t' || c == '\n' || c == ';' || c == '|' ||
                c == '>' || (c == '&' && p[1] == '&')) break;
            buf[bl++] = c;
            p++;
        }
        if (bl == 0) { p++; continue; }
        buf[bl] = 0;
        out[n++] = pool_take(buf, bl);
    }
    out[n] = NULL;
    return n;
}

/* commands that read a file: the index of the first file argument (grep
 * takes the pattern first, so its files start at 2) */
static int tool_file_arg_index(const char *name) {
    if (!strcmp(name, "grep")) return 2;
    if (!strcmp(name, "cat") || !strcmp(name, "head") ||
        !strcmp(name, "tail") || !strcmp(name, "wc") ||
        !strcmp(name, "sed")) return 1;
    return -1;
}

/* run one command, optionally capturing its stdout (a pipe stage) */
static int run_stage(int (*fn)(int, char **), int argc, char **argv,
                     char **out, size_t *outlen) {
    g_capturing = 1;
    g_capture_len = 0;
    if (g_capture) g_capture[0] = 0;
    int rc = fn(argc, argv);
    g_capturing = 0;
    if (out) {
        *out = g_capture;
        if (outlen) *outlen = g_capture_len;
        g_capture = NULL;
        g_capture_cap = 0;
        g_capture_len = 0;
    } else {
        free(g_capture);
        g_capture = NULL;
        g_capture_cap = 0;
        g_capture_len = 0;
    }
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
        if (idx < 0) {
            fail("toolbox: %s: command not found (try 'usage')", stage_argv[0]);
            rc = 125;
            break;
        }
        /* a file-taking command with no file reads the pending stdin;
         * the file goes where its file arguments go (grep keeps its
         * pattern in argv[1]) */
        if (g_stdin_active && n == tool_file_arg_index(stage_argv[0])) {
            const char *sf = stdin_as_file();
            if (sf) {
                stage_argv[n] = (char *)sf;
                stage_argv[n + 1] = NULL;
                n++;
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

/* a whole script line */
static int run_line(char *line) {
    char *tok[MAX_TOKS];
    int n = tokenize(line, tok, MAX_TOKS);
    int rc = 0;
    int seg_start = 0;
    for (int i = 0; i <= n; i++) {
        if (i < n && strcmp(tok[i], ";") != 0) continue;
        int cmd_start = seg_start;
        int ok = 1;
        for (int k = seg_start; k <= i; k++) {
            if (k < i && strcmp(tok[k], "&&") != 0) continue;
            int cmd_n = k - cmd_start;
            if (cmd_n > 0) {
                if (ok) {
                    rc = run_command_tokens(tok + cmd_start, cmd_n);
                    ok = (rc == 0);
                }
            }
            cmd_start = k + 1;
        }
        seg_start = i + 1;
        if (i == n) break;
    }
    return rc;
}

/* a script file: one command line per line */
static int run_script_file(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) {
        fail("run: %s: %s", path, strerror(errno));
        return 1;
    }
    char line[4096];
    int rc = 0;
    while (fgets(line, sizeof(line), f)) {
        size_t l = strlen(line);
        while (l && (line[l - 1] == '\n' || line[l - 1] == '\r')) line[--l] = 0;
        const char *p = line;
        while (*p == ' ' || *p == '\t') p++;
        if (!*p || *p == '#') continue;
        rc = run_line((char *)p);
    }
    fclose(f);
    return rc;
}

static int cmd_run(int argc, char **argv) {
    if (argc < 2) { fail("run: usage: run script.sh"); return 1; }
    return run_script_file(argv[1]);
}

static int cmd_sh(int argc, char **argv) {
    if (argc < 2) { fail("sh: usage: sh script.sh | sh -c 'command'"); return 1; }
    if (!strcmp(argv[1], "-c")) {
        if (argc < 3) { fail("sh: usage: sh -c 'command'"); return 1; }
        return run_line(argv[2]);
    }
    return run_script_file(argv[1]);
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