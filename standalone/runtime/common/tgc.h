/*
 * tgc — shared helpers for tgd and the loader: paths, files, the ring log,
 * SHA-256, small JSON output. Plain libc (bionic on the device, glibc for the
 * host tests). SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef TGC_H
#define TGC_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/types.h>

#include "tg_contract.h"

#define TGC_PATH_MAX 512

/* Map an absolute device path to the real one. On the device this is the
 * identity; host test builds (-DTG_HOST) prefix $TG_ROOT so the whole tree
 * lives in a temp directory. Returns out. */
char *tgc_path(char *out, size_t n, const char *abs);
/* tgc_path of "<dir>/<name>" */
char *tgc_join(char *out, size_t n, const char *dir, const char *name);

int tgc_exists(const char *path);          /* real path */
int tgc_is_dir(const char *path);
long tgc_read(const char *path, char *buf, size_t n);   /* NUL-terminated; -1 on error */
int tgc_write_atomic(const char *path, const void *data, size_t len, mode_t mode);
int tgc_write_str(const char *path, const char *s);     /* atomic, 0644 */
long tgc_read_long(const char *path, long dflt);
int tgc_write_long(const char *path, long v);
int tgc_mkdirs(const char *path, mode_t mode);
int tgc_rm_rf(const char *path);
int tgc_fsync_dir(const char *dir);
int tgc_copy_file(const char *src, const char *dst, mode_t mode);

/* 1 if a session (tgd start/boot) currently holds the session lock. */
int tgc_session_running(void);

int64_t tgc_now_ms(void);        /* wall clock */
int64_t tgc_mono_ms(void);       /* monotonic, includes suspend */
void tgc_sleep_ms(int ms);
void tgc_iso_time(char *out, size_t n, int64_t ms);

/* Ring log: one line per call, rotated to .1 at TG_LIMIT_LOG_BYTES. Safe to
 * call from several processes (O_APPEND, single write per line). */
void tgc_log(char level, const char *comp, const char *fmt, ...)
    __attribute__((format(printf, 3, 4)));
void tgc_vlog(char level, const char *comp, const char *fmt, va_list ap);
/* Also echo log lines to stderr (tgd commands run from a shell). */
void tgc_log_echo(int on);

/* SHA-256 */
typedef struct { uint32_t s[8]; uint64_t n; uint8_t b[64]; size_t bl; } tgc_sha256;
void tgc_sha256_init(tgc_sha256 *c);
void tgc_sha256_update(tgc_sha256 *c, const void *data, size_t len);
void tgc_sha256_final(tgc_sha256 *c, uint8_t out[32]);
int tgc_sha256_file(const char *path, char hex[65], long long *size);

/* JSON output helpers (stdout) */
void tgc_json_str(FILE *f, const char *s);   /* quoted, escaped; NULL → null */

/* Validation */
int tgc_valid_relpath(const char *p);        /* [A-Za-z0-9._/-], no .., no leading / */
int tgc_valid_token(const char *s, size_t max);  /* [A-Za-z0-9._+-] */

/* ---- mod settings -------------------------------------------------------------------------
 * Read only, for the loader's cfg_get. The schema is the installed version's settings file (from each
 * mod.json's config: "<type>\t<mod>\t<key>\t<default>\t<label>[\t<options>]", a field's
 * "live\t<mod>\t<key>" right after it); the values live in config/<mod>.conf as key=value lines,
 * only those set. A value is checked against its field: an unknown enum option, or a bool or
 * number that is not one, becomes the default; numbers are clamped to their range. */
#define TGC_CFG_KEY 40
#define TGC_CFG_VALUE 96
typedef struct {
    char type[8];                        /* bool, int, enum, string */
    char key[TGC_CFG_KEY];
    char def[TGC_CFG_VALUE];
    char label[64];
    char opts[512];                      /* enum: "a|b|c"; int: "min|max|step[|unit]" */
    int live;
} tgc_cfg_field;

/* One field; 1 found, 0 not. */
int tgc_cfg_field_get(const char *mod, const char *key, tgc_cfg_field *f);
/* The checked form of value v; returns 1 if it was replaced by the default. */
int tgc_cfg_normalize(const tgc_cfg_field *f, const char *v, char *out, size_t n);
/* The effective value: the stored one (checked) or the default; a key that is not in the schema
 * but stored comes back as stored. Its length, or -1 if neither. */
int tgc_cfg_get(const char *mod, const char *key, char *out, size_t n);

#endif
