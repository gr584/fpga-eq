/* LittleFS as the firmware has it (esp_littlefs) renames and deletes no file that is open, unlike Linux. These
 * wrappers (ld's --wrap) refuse it in the tests, too. */
#pragma once

#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

FILE *__real_fopen(const char *path, const char *mode);
int __real_fclose(FILE *f);
int __real_rename(const char *a, const char *b);
int __real_unlink(const char *a);

static struct { FILE *f; char path[64]; } s_files[16];
static pthread_mutex_t s_files_lock = PTHREAD_MUTEX_INITIALIZER;

static FILE *files_open(const char *path, const char *mode)
{
    FILE *f = __real_fopen(path, mode);
    const int e = errno;
    pthread_mutex_lock(&s_files_lock);
    for (int i = 0; f && i < 16; i++) {
        if (!s_files[i].f) {
            s_files[i].f = f;
            snprintf(s_files[i].path, sizeof s_files[i].path, "%s", path);
            break;
        }
    }
    pthread_mutex_unlock(&s_files_lock);
    errno = e;
    return f;
}

static int files_close(FILE *f)
{
    pthread_mutex_lock(&s_files_lock);
    for (int i = 0; i < 16; i++) {
        if (s_files[i].f == f) {
            s_files[i].f = NULL;
        }
    }
    pthread_mutex_unlock(&s_files_lock);
    return __real_fclose(f);
}

static bool files_busy(const char *path)
{
    bool busy = false;
    pthread_mutex_lock(&s_files_lock);
    for (int i = 0; i < 16; i++) {
        busy |= s_files[i].f && !strcmp(s_files[i].path, path);
    }
    pthread_mutex_unlock(&s_files_lock);
    if (busy) {
        fprintf(stderr, "EBUSY: %s is open\n", path);
        errno = EBUSY;
    }
    return busy;
}

static int files_rename(const char *a, const char *b) { return files_busy(a) || files_busy(b) ? -1 : __real_rename(a, b); }
static int files_unlink(const char *a) { return files_busy(a) ? -1 : __real_unlink(a); }
