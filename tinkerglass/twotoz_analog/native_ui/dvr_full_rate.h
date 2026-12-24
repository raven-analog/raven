/*
 * dvr_full_rate.h — let DJI's screen capture take every panel refresh while Raven records.
 *
 * dji_media_server takes its frame rate from the aircraft's stream. Without an aircraft it stays
 * at 100, and LiveviewWorkMode::updateRecordParam() then tells the capture (OMX component
 * dji::LcdcWBSource) to skip every second refresh, whatever the panel really runs at: 29.97
 * pictures a second on a 59.94 Hz panel. DJI takes every refresh itself for a 60 fps aircraft.
 * No request reaches that choice from outside, and a restart of the service would take the
 * aircraft's picture down with it, so the one word is changed in the running service and put
 * back after the recording.
 *
 * Nothing is assumed about the firmware build: the class's vtable and the word's offset come from
 * the library on the goggles, the offset from two functions that must agree. Anything unexpected
 * means no write, and the DVR stays at DJI's half rate.
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RK_DVR_FULL_RATE_H
#define RK_DVR_FULL_RATE_H

#include <dirent.h>
#include <elf.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define DVR_WB_SERVICE  "dji_media_server"
#define DVR_WB_LIB      "libOmxLcdcWBSource.so"
#define DVR_WB_PATH     "/system/lib64/" DVR_WB_LIB
#define DVR_WB_CHUNK    (256u * 1024u)
#define DVR_WB_SCAN_MAX (512ull << 20)
enum { DVR_WB_EVERY = 0, DVR_WB_HALF = 1 };   /* OMX_DROPFRAMETYPE */

struct dvr_wb {
    int fd;              /* /proc/<service>/mem: stays with that process, a reused pid cannot match */
    uint64_t vptr, obj;  /* the capture object and what its first word must be */
    uint32_t off;        /* its drop word */
    int lent;            /* we changed it and owe it back */
};

static inline uint32_t dvr_wb_word(const uint8_t *p) { uint32_t w; memcpy(&w, p, 4); return w; }

/* File bytes of [addr, addr + size), or NULL. */
static inline const uint8_t *dvr_wb_at(const uint8_t *e, size_t n, uint64_t addr, uint64_t size)
{
    Elf64_Ehdr h;
    memcpy(&h, e, sizeof h);
    for (unsigned i = 0; i < h.e_phnum; i++) {
        Elf64_Phdr p;
        if (h.e_phoff > n || (uint64_t)(i + 1) * sizeof p > n - h.e_phoff) return NULL;
        memcpy(&p, e + h.e_phoff + i * sizeof p, sizeof p);
        if (p.p_type != PT_LOAD || addr < p.p_vaddr || addr - p.p_vaddr > p.p_filesz ||
            size > p.p_filesz - (addr - p.p_vaddr)) continue;
        uint64_t at = p.p_offset + (addr - p.p_vaddr);
        return at <= n && size <= n - at ? e + at : NULL;
    }
    return NULL;
}

/* The drop word's offset as setConfig() stores it: ldr w8,[x2,#12]; cmp w8,#3; b.le L; L: str w8,[x19,#off] */
static inline uint32_t dvr_wb_stored(const uint8_t *f, size_t n)
{
    uint32_t off = 0;
    for (size_t i = 0; i + 12 <= n; i += 4) {
        uint32_t b = dvr_wb_word(f + i + 8);
        if (dvr_wb_word(f + i) != 0xb9400c48u || dvr_wb_word(f + i + 4) != 0x71000d1fu ||
            (b & 0xff80001fu) != 0x5400000du) continue;      /* forward b.le */
        size_t to = i + 8 + ((b >> 5) & 0x3ffffu) * 4u;
        if (to + 4 > n) return 0;
        uint32_t s = dvr_wb_word(f + to);
        if ((s & 0xffc003ffu) != 0xb9000268u || off) return 0;
        off = ((s >> 10) & 0xfffu) * 4u;
    }
    return off;
}

/* The same offset as frameProducerLoop() reads it: ldr w8,[x19,#off]; cmp w8,#3; b.eq; cmp w8,#1; b.ne */
static inline uint32_t dvr_wb_read(const uint8_t *f, size_t n)
{
    uint32_t off = 0;
    for (size_t i = 0; i + 20 <= n; i += 4) {
        uint32_t l = dvr_wb_word(f + i);
        if ((l & 0xffc003ffu) != 0xb9400268u || dvr_wb_word(f + i + 4) != 0x71000d1fu ||
            (dvr_wb_word(f + i + 8) & 0xff00001fu) != 0x54000000u ||
            dvr_wb_word(f + i + 12) != 0x7100051fu ||
            (dvr_wb_word(f + i + 16) & 0xff00001fu) != 0x54000001u) continue;
        if (off) return 0;
        off = ((l >> 10) & 0xfffu) * 4u;
    }
    return off;
}

/* Vtable address and drop word offset from the library file. 0 = both known. */
static inline int dvr_wb_parse(const uint8_t *e, size_t n, uint64_t *vtable, uint32_t *off)
{
    static const char *const want[3] = {
        "_ZTVN3dji12LcdcWBSourceE",
        "_ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv",
        "_ZN3dji12LcdcWBSource17frameProducerLoopEv",
    };
    Elf64_Sym got[3];
    memset(got, 0, sizeof got);
    Elf64_Ehdr h;
    if (n < sizeof h) return -1;
    memcpy(&h, e, sizeof h);
    if (memcmp(h.e_ident, ELFMAG, SELFMAG) || h.e_ident[EI_CLASS] != ELFCLASS64 ||
        h.e_machine != EM_AARCH64 || h.e_shentsize != sizeof(Elf64_Shdr) || h.e_phentsize != sizeof(Elf64_Phdr) ||
        h.e_shoff > n || (uint64_t)h.e_shnum * sizeof(Elf64_Shdr) > n - h.e_shoff) return -1;
    for (unsigned i = 0; i < h.e_shnum; i++) {
        Elf64_Shdr s, t;
        memcpy(&s, e + h.e_shoff + i * sizeof s, sizeof s);
        if (s.sh_type != SHT_DYNSYM || s.sh_link >= h.e_shnum) continue;
        memcpy(&t, e + h.e_shoff + s.sh_link * sizeof t, sizeof t);
        if (s.sh_offset > n || s.sh_size > n - s.sh_offset || t.sh_offset > n || t.sh_size > n - t.sh_offset) return -1;
        for (uint64_t k = 0; k + sizeof(Elf64_Sym) <= s.sh_size; k += sizeof(Elf64_Sym)) {
            Elf64_Sym y;
            memcpy(&y, e + s.sh_offset + k, sizeof y);
            for (int w = 0; w < 3; w++) {
                size_t len = strlen(want[w]) + 1;
                if (y.st_shndx != SHN_UNDEF && y.st_name < t.sh_size && len <= t.sh_size - y.st_name &&
                    !memcmp(e + t.sh_offset + y.st_name, want[w], len)) got[w] = y;
            }
        }
    }
    if (!got[0].st_value || !got[1].st_value || !got[2].st_value) return -1;
    const uint8_t *set = dvr_wb_at(e, n, got[1].st_value, got[1].st_size);
    const uint8_t *loop = dvr_wb_at(e, n, got[2].st_value, got[2].st_size);
    if (!set || !loop) return -1;
    uint32_t a = dvr_wb_stored(set, got[1].st_size), b = dvr_wb_read(loop, got[2].st_size);
    if (!a || a != b) return -1;
    *vtable = got[0].st_value;
    *off = a;
    return 0;
}

static inline int dvr_wb_library(const char *path, uint64_t *vtable, uint32_t *off)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC), r = -1;
    struct stat st;
    if (fd >= 0 && fstat(fd, &st) == 0 && st.st_size > 0) {
        void *m = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (m != MAP_FAILED) {
            r = dvr_wb_parse(m, (size_t)st.st_size, vtable, off);
            munmap(m, (size_t)st.st_size);
        }
    }
    if (fd >= 0) close(fd);
    return r;
}

static inline int dvr_wb_pid(const char *service)
{
    DIR *d = opendir("/proc");
    int pid = 0;
    for (struct dirent *e; d && !pid && (e = readdir(d));) {
        int p = atoi(e->d_name);
        char path[64], cmd[128];
        if (p <= 0) continue;
        snprintf(path, sizeof path, "/proc/%d/cmdline", p);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        ssize_t n = read(fd, cmd, sizeof cmd - 1);
        close(fd);
        if (n <= 0) continue;
        cmd[n] = 0;
        const char *base = strrchr(cmd, '/');
        if (!strcmp(base ? base + 1 : cmd, service)) pid = p;
    }
    if (d) closedir(d);
    return pid;
}

/* The object is still that object: *drop is its word. */
static inline int dvr_wb_peek(const struct dvr_wb *w, uint32_t *drop)
{
    uint64_t v = 0;
    return w->fd >= 0 && w->obj && pread(w->fd, &v, 8, (off_t)w->obj) == 8 && v == w->vptr &&
           pread(w->fd, drop, 4, (off_t)(w->obj + w->off)) == 4 ? 0 : -1;
}

static inline void dvr_wb_forget(struct dvr_wb *w)
{
    if (w->fd >= 0) close(w->fd);
    memset(w, 0, sizeof *w);
    w->fd = -1;
}

/* Find the one capture object of process pid. 0 = found; else why says what was missing. */
static inline int dvr_wb_find(struct dvr_wb *w, int pid, const char *lib, uint64_t vtable, uint32_t off,
                              const char **why)
{
    char path[64], line[512];
    dvr_wb_forget(w);
    snprintf(path, sizeof path, "/proc/%d/mem", pid);
    w->fd = open(path, O_RDWR | O_CLOEXEC);
    snprintf(path, sizeof path, "/proc/%d/maps", pid);
    FILE *maps = w->fd >= 0 ? fopen(path, "re") : NULL;
    uint8_t *buf = maps ? malloc(DVR_WB_CHUNK) : NULL;
    uint64_t base = 0, seen = 0;
    int found = 0;
    *why = "no access to the service";
    if (!buf) goto out;
    for (int pass = 0; pass < 2; pass++) {
        rewind(maps);
        while (fgets(line, sizeof line, maps)) {
            unsigned long long lo, hi, at;
            char perm[5];
            int name = 0;
            line[strcspn(line, "\n")] = 0;
            if (sscanf(line, "%llx-%llx %4s %llx %*s %*s %n", &lo, &hi, perm, &at, &name) < 4 || !name) continue;
            const char *what = line + name;
            if (!pass) {
                const char *file = strrchr(what, '/');
                if (!base && file && !strcmp(file + 1, lib) && !at) base = lo;
                continue;
            }
            /* the heap only: private, writable, no file behind it, no stack */
            if (strcmp(perm, "rw-p") || (*what && strcmp(what, "[heap]") && strncmp(what, "[anon:", 6)) ||
                strstr(what, "stack") || (seen += hi - lo) > DVR_WB_SCAN_MAX) continue;
            for (uint64_t p = lo; p < hi; p += DVR_WB_CHUNK) {
                size_t want = hi - p < DVR_WB_CHUNK ? (size_t)(hi - p) : DVR_WB_CHUNK;
                ssize_t n = pread(w->fd, buf, want, (off_t)p);
                for (ssize_t i = 0; i + 8 <= n; i += 8) {
                    uint64_t v;
                    memcpy(&v, buf + i, 8);
                    if (v != w->vptr) continue;
                    struct dvr_wb c = *w;
                    uint32_t drop;
                    c.obj = p + (uint64_t)i;
                    if (dvr_wb_peek(&c, &drop) || drop > DVR_WB_HALF) continue;
                    w->obj = c.obj;
                    found++;
                }
            }
        }
        if (!base) { *why = "the capture is not loaded"; goto out; }
        w->vptr = base + vtable + 16u;   /* past the offset-to-top and type words */
        w->off = off;
    }
    *why = found ? "more than one capture" : "no capture running";
out:
    free(buf);
    if (maps) fclose(maps);
    if (found == 1) return 0;
    dvr_wb_forget(w);
    return -1;
}

/* Take every refresh (on) or give DJI's choice back. 1 = changed, 0 = nothing to do, -1 = object gone. */
static inline int dvr_wb_set(struct dvr_wb *w, int on)
{
    uint32_t drop, to = on ? DVR_WB_EVERY : DVR_WB_HALF, back = ~0u;
    if (!on && !w->lent) return 0;
    if (dvr_wb_peek(w, &drop)) { dvr_wb_forget(w); return -1; }
    if (!on) w->lent = 0;
    if (drop != (on ? DVR_WB_HALF : DVR_WB_EVERY)) return 0;   /* DJI chose something else meanwhile */
    if (pwrite(w->fd, &to, 4, (off_t)(w->obj + w->off)) != 4 || dvr_wb_peek(w, &back) || back != to) {
        dvr_wb_forget(w);
        return -1;
    }
    w->lent = on;
    return 1;
}

#endif
