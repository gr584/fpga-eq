/* Tests of main/sets.c: a power cut, or a flash that can't be written, at every step of every change.
 *
 *   sets_test DIR old.eqb new.eqb a.set b.set       (esp32/test/test_sim.py makes the files and runs it)
 *
 * old.eqb: a backup with a set 1 and others; new.eqb: another one; a.set: a set of a new name; b.set: other
 * contents for set 1. After each cut a new start must find all that was there before the change, or all that
 * should be there after it, and every set whole. */
#include <errno.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "open_files.h"
#include "sets.h"

/* ---- the flash, with a step at which it ends ---------------------------------------------- */

static long s_step, s_end;              /* steps so far; the one that is not done (0: none) */
static bool s_fails;                    /* it fails, and all after it; else the power goes */
static long s_writes;

static bool step(void)
{
    s_step++;
    if (s_end && s_step >= s_end) {
        if (!s_fails) {
            _exit(99);
        }
        errno = ENOSPC;
        return false;
    }
    return true;
}

size_t __real_fwrite(const void *p, size_t size, size_t n, FILE *f);
int __real_mkdir(const char *a, mode_t m);
static FILE *s_open;                    /* the file being written; there is one at a time */
FILE *__wrap_fopen(const char *path, const char *mode)
{
    if (mode[0] != 'w') {
        return files_open(path, mode);
    }
    return step() ? (s_open = files_open(path, mode)) : NULL;
}
size_t __wrap_fwrite(const void *p, size_t size, size_t n, FILE *f)
{
    return s_writes++ % 1999 || step() ? __real_fwrite(p, size, n, f) : 0;
}
int __wrap_fclose(FILE *f)
{
    if (f != s_open) {
        return files_close(f);
    }
    s_open = NULL;
    const bool ok = step();
    return files_close(f) || !ok ? EOF : 0;
}
int __wrap_rename(const char *a, const char *b) { return step() ? files_rename(a, b) : -1; }
int __wrap_unlink(const char *a) { return step() ? files_unlink(a) : -1; }
int __wrap_mkdir(const char *a, mode_t m) { return step() ? __real_mkdir(a, m) : -1; }

/* ---- */

static void die(const char *format, ...)
{
    va_list ap;
    va_start(ap, format);
    vprintf(format, ap);
    va_end(ap);
    printf("\n");
    fflush(stdout);
    _exit(1);
}

typedef struct { uint8_t *data; size_t n; } blob_t;
static blob_t s_old, s_new, s_a, s_b;

static blob_t read_all(const char *path)
{
    blob_t b = {malloc(1 << 20), 0};
    FILE *f = fopen(path, "rb");
    if (!f) die("no %s", path);
    b.n = fread(b.data, 1, 1 << 20, f);
    fclose(f);
    return b;
}

static bool take_in(const blob_t *b, char *why)
{
    static set_import_t m;
    bool ok = sets_import_begin(&m, why);
    for (size_t i = 0; ok && i < b->n; i += 1001) {         /* pieces that split words */
        ok = sets_import_add(&m, &b->data[i], b->n - i < 1001 ? b->n - i : 1001, why);
    }
    ok = ok && sets_import_finish(&m, why) && sets_import_use(why);
    sets_import_drop(&m);
    return ok;
}

static bool store(const blob_t *b, char *why)
{
    static set_writer_t w;
    bool ok = sets_begin(&w, why);
    for (size_t i = 0; ok && i < b->n; i += 777) {
        ok = sets_add(&w, &b->data[i], b->n - i < 777 ? b->n - i : 777, why);
    }
    ok = ok && sets_finish(&w, why) && sets_keep(&w, sets_place(&w.check.info), why);
    if (!ok) {
        sets_drop(&w);
    }
    return ok;
}

static bool do_import(char *why) { return take_in(&s_new, why); }
static bool do_add(char *why) { return store(&s_a, why); }
static bool do_replace(char *why) { return store(&s_b, why); }
static bool do_rename(char *why) { return sets_rename(1, "renamed", why); }
static bool do_delete(char *why) { return sets_delete(1, why); }
static bool do_save(char *why) { return sets_save(&(saved_t){.input = 2, .set = 0, .bypass = true, .auto_idle = true}, why); }
static bool do_start(char *why) { return sets_start(why); }

static const struct { const char *name; bool (*fn)(char *why); } CHANGES[] = {
    {"import", do_import}, {"add", do_add}, {"replace", do_replace}, {"rename", do_rename},
    {"delete", do_delete}, {"save", do_save}, {"start", do_start}};

/* All that counts, in one line. */
static void snapshot(char out[1024], bool whole)
{
    char why[SETS_WHY] = "";
    const set_info_t *all[SETS_MAX + 1];
    saved_t s = {0};
    const bool saved = sets_saved(&s, why);
    if (!saved && why[0]) die("what is saved can't be read: %s", why);
    size_t n = (size_t)sprintf(out, "saved %d: %d %d %d %d;", saved, s.input, s.set, s.bypass, s.auto_idle);
    const int k = sets_list(all);
    for (int i = 0; i < k; i++) {
        n += (size_t)sprintf(&out[n], " %d %s %08x", all[i]->id, all[i]->name, (unsigned)all[i]->crc);
    }
    if (whole && !sets_verify(why)) die("%s", why);
}

/* A new start, in a process of its own. */
static void after_restart(char out[1024])
{
    int p[2];
    if (pipe(p)) die("pipe");
    fflush(stdout);
    const pid_t id = fork();
    if (!id) {
        char why[SETS_WHY], text[1024] = "";
        s_end = 0;
        if (!sets_start(why)) die("no start: %s", why);
        snapshot(text, true);
        struct stat st;
        for (int i = 0; i < 2; i++) {           /* nothing half done stays behind */
            if (!stat(i ? "store/a/new.tmp" : "store/b/new.tmp", &st)) die("a new.tmp is left");
        }
        if (write(p[1], text, sizeof text) != sizeof text) die("write");
        _exit(0);
    }
    int status;
    close(p[1]);
    if (read(p[0], out, 1024) != 1024) die("a start after it fails");
    close(p[0]);
    waitpid(id, &status, 0);
}

static void fresh(void)
{
    char why[SETS_WHY];
    s_end = 0;
    if (system("rm -rf store && mkdir store")) die("rm");
    if (!sets_start(why) || !take_in(&s_old, why)) die("set-up: %s", why);
}

int main(int argc, char **argv)
{
    char why[SETS_WHY], before[1024], after[1024], now[1024], ram[1024];
    if (argc != 6) die("usage");
    s_old = read_all(argv[2]);
    s_new = read_all(argv[3]);
    s_a = read_all(argv[4]);
    s_b = read_all(argv[5]);
    if (chdir(argv[1])) die("no directory");
    for (size_t c = 0; c < sizeof CHANGES / sizeof CHANGES[0]; c++) {
        fresh();
        snapshot(before, true);
        if (!CHANGES[c].fn(why)) die("%s: %s", CHANGES[c].name, why);
        snapshot(after, true);
        after_restart(now);
        if (strcmp(after, now)) die("%s: after a restart\n  %s\nnot\n  %s", CHANGES[c].name, now, after);
        for (int fails = 0; fails < 2; fails++) {
            long n = 1;
            int kept = 0, done = 0;
            for (;; n++) {
                fresh();
                fflush(stdout);
                const pid_t id = fork();
                if (!id) {
                    s_step = s_writes = 0;
                    s_end = n;
                    s_fails = fails;
                    const bool ok = CHANGES[c].fn(why);
                    if (!fails) {
                        _exit(0);
                    }
                    const bool reached = s_step >= s_end;
                    s_end = 0;                          /* the flash works again */
                    if (!ok && !why[0]) die("%s, step %ld fails: no reason given", CHANGES[c].name, n);
                    if (c + 1 < sizeof CHANGES / sizeof CHANGES[0]) {
                        snapshot(ram, true);            /* what the running firmware believes */
                        after_restart(now);
                        if (strcmp(ram, now)) die("%s, step %ld fails: the XIAO has\n  %s\nthe flash\n  %s", CHANGES[c].name, n, ram, now);
                        if (strcmp(now, ok ? after : before)) die("%s, step %ld fails, answer %d:\n  %s", CHANGES[c].name, n, ok, now);
                    }
                    _exit(reached ? 99 : 0);
                }
                int status;
                waitpid(id, &status, 0);
                if (!WIFEXITED(status) || (WEXITSTATUS(status) != 99 && WEXITSTATUS(status) != 0)) {
                    die("%s: %s at step %ld ended badly", CHANGES[c].name, fails ? "failure" : "cut", n);
                }
                after_restart(now);
                const bool old = !strcmp(now, before);
                if (!old && strcmp(now, after)) die("%s, cut at step %ld: half a change\n  %s", CHANGES[c].name, n, now);
                kept += old;
                done += !old;
                if (WEXITSTATUS(status) == 0) {
                    break;
                }
            }
            printf("%s: %s at each of %ld steps: %d times as before, %d times done\n", CHANGES[c].name,
                   fails ? "a write error" : "a power cut", n - 1, kept, done);
        }
    }
    printf("ok\n");
    return 0;
}
