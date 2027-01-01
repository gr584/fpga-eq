/* The storage partition at its fullest (docs/filter-sets.md section 6): LittleFS itself, as the firmware configures it,
 * on 832 KB of RAM. An import writes 8 sets of the largest size beside 8 others, again and again, then the old ones go;
 * with 8 stored, a set is replaced by way of another file. Prints the most blocks in use; exit status 1: no room. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lfs.h"

enum { BLOCK = 4096, BLOCKS = 208, SET = 42112 };
static uint8_t s_flash[BLOCKS][BLOCK];

static int rd(const struct lfs_config *c, lfs_block_t b, lfs_off_t o, void *p, lfs_size_t n) { memcpy(p, &s_flash[b][o], n); return 0; }
static int wr(const struct lfs_config *c, lfs_block_t b, lfs_off_t o, const void *p, lfs_size_t n) { memcpy(&s_flash[b][o], p, n); return 0; }
static int er(const struct lfs_config *c, lfs_block_t b) { memset(s_flash[b], 0xFF, BLOCK); return 0; }
static int sy(const struct lfs_config *c) { return 0; }

static lfs_t s_fs;
static int s_most;

static void must(int res, const char *what)
{
    if (res < 0) {
        printf("%s: error %d, %d blocks in use\n", what, res, (int)lfs_fs_size(&s_fs));
        exit(1);
    }
}

static void put(const char *path, size_t size)
{
    static uint8_t buf[1024];
    lfs_file_t f;
    must(lfs_file_open(&s_fs, &f, path, LFS_O_WRONLY | LFS_O_CREAT | LFS_O_TRUNC), path);
    for (size_t at = 0; at < size; at += sizeof buf) {
        for (size_t i = 0; i < sizeof buf; i++) {
            buf[i] = (uint8_t)rand();
        }
        must(lfs_file_write(&s_fs, &f, buf, size - at < sizeof buf ? size - at : sizeof buf), path);
    }
    must(lfs_file_close(&s_fs, &f), path);
    const int n = lfs_fs_size(&s_fs);
    s_most = n > s_most ? n : s_most;
}

int main(void)
{
    const struct lfs_config cfg = {.read = rd, .prog = wr, .erase = er, .sync = sy, .read_size = READ_SIZE, .prog_size = WRITE_SIZE,
                                   .block_size = BLOCK, .block_count = BLOCKS, .cache_size = CACHE_SIZE, .lookahead_size = LOOKAHEAD_SIZE,
                                   .block_cycles = BLOCK_CYCLES};
    must(lfs_format(&s_fs, &cfg), "format");
    must(lfs_mount(&s_fs, &cfg), "mount");
    char path[40], tmp[40];
    for (int round = 0; round < 40; round++) {
        const char *dir = round % 2 ? "b" : "a", *old = round % 2 ? "a" : "b";
        int res = lfs_mkdir(&s_fs, dir);
        must(res == LFS_ERR_EXIST ? 0 : res, "mkdir");
        for (int i = 1; i <= 8; i++) {
            snprintf(path, sizeof path, "%s/%d.set", dir, i);
            put(path, SET);
        }
        snprintf(path, sizeof path, "%s/saved.cfg", dir);
        put(path, 44);
        put("current.new", 1);
        must(lfs_rename(&s_fs, "current.new", "current"), "rename");
        for (int i = 1; i <= 8 && round; i++) {
            snprintf(path, sizeof path, "%s/%d.set", old, i);
            must(lfs_remove(&s_fs, path), path);
        }
        for (int i = 1; i <= 3; i++) {
            snprintf(path, sizeof path, "%s/%d.set", dir, i);
            snprintf(tmp, sizeof tmp, "%s/new", dir);
            put(tmp, SET);
            must(lfs_rename(&s_fs, tmp, path), "rename");
        }
    }
    printf("%d of %d blocks at most\n", s_most, BLOCKS);
    return 0;
}
