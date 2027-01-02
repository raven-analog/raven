/*
 * flight_log.h — the flight log on the goggles' SD card: <card>/RAVEN/RAVEN_<date>_<time>.CSV, one per
 * analog session, only while a card is in.
 *
 * A row a second, plus a row at the moment something happens (`event`): start, end, channel, lock_lost,
 * lock_back, rec_start, rec_stop, settings (also when one changes) and phaselock_lost, the last two with
 * the details in `info`. While DJI's DVR records, every row carries the name of the recording and
 * the time in it, so log and video match even when the goggles' clock is wrong.
 *
 * It is a process of its own: a slow card must not hold up the picture, and Android ends a process
 * that has a file open on a card being taken out. The viewer sends what it reads of the receiver ten times a
 * second and never waits; the log ends when the viewer does. Each sample says when it was taken and in which
 * recording, so a row is right however long the card held the log up. The card is looked up again at every
 * write, and the file is open only during that write. A power cut costs the last FL_FLUSH_MS at most.
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef FLIGHT_LOG_H
#define FLIGHT_LOG_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "native_ui/dcim.h"

#ifndef FL_MOUNTS
#define FL_MOUNTS "/proc/mounts"
#endif
#ifndef FL_THERMAL
#define FL_THERMAL "/sys/class/thermal"
#endif
#define FL_ROW_MS 1500         /* a row without the receiver's status, when that stays away this long */
#define FL_FLUSH_MS 5000
#define FL_NAME_TRIES 10       /* seconds to look for the DVR's file after it starts */
#define FL_FREE_MIN (64ull << 20)   /* the last of the card is for the DVR */
#define FL_HEADER "time,session_s,event,dvr_file,dvr_s,channel,mhz,standard,lock_pct,signal_dbm,signal_min_dbm," \
                  "ant1,ant2,ant3,ant4,gain_db,snr_db,clicks,fields,shown,dropped_blocks,usb_errors,decode_us,bw_mhz," \
                  "temp_c,info\n"
#define FL_LOST 5              /* RK_BEAM_LOST_N, in that order */

struct fl_sample {
    int64_t at_ms, rec_ms;           /* CLOCK_MONOTONIC, and fl_rec() then */
    int32_t mhz, dbm;
    uint32_t lost[FL_LOST];          /* PhaseLock given up, by reason, since the viewer started */
    uint8_t lock, std, ant[4], shown, phaselock;   /* shown: fields on the panel in the last second */
    char channel[4];
};

struct fl_log {
    char status_path[256], dvr_path[256];
    char name[64];                   /* RAVEN_20261226_203500.CSV */
    char setup[160], settings[200];  /* info of the start row, and of the last settings row */
    char buf[16384];
    size_t len;
    int64_t start_ms, row_ms, flush_ms;
    int64_t at_ms;                   /* the moment the next row is about */
    struct fl_sample s;              /* the last one */
    int have, n, locked, min_dbm;    /* have: any sample yet; the rest since the last row */
    int64_t rec_ms;                  /* CLOCK_MONOTONIC when the DVR started, 0: not recording */
    int64_t name_ms;
    int name_tries;
    char dvr[DCIM_NAME], last_dvr[DCIM_NAME];   /* being written, and the last one before it */
    struct timespec status_mtime;
};

static int64_t fl_ms(clockid_t clk)
{
    struct timespec ts;
    clock_gettime(clk, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* <run>/dvr.rec: the CLOCK_MONOTONIC at which DJI's recorder started (native_ui/entry.c), 0: not recording */
static int64_t fl_rec(const char *dvr_path)
{
    char t[32] = "";
    const int fd = open(dvr_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    if (read(fd, t, sizeof t - 1) < 0) t[0] = 0;
    close(fd);
    const int64_t at = strtoll(t, NULL, 10);
    return at > fl_ms(CLOCK_MONOTONIC) ? 0 : at;    /* from before a restart of the goggles */
}

/* The SD card's mount point. 0 when there is none that can be written. */
static int fl_card(char *out, size_t n)
{
    static const char *const types[] = { "vfat", "exfat", "sdfat", "texfat", "fuseblk", "ntfs" };
    char line[1024], dev[256], dir[256], type[32], opt[8], dcim[300];
    int found = 0;
    FILE *f = fopen(FL_MOUNTS, "re");
    while (f && !found && fgets(line, sizeof line, f)) {
        if (sscanf(line, "%255s %255s %31s %7s", dev, dir, type, opt) != 4 || strncmp(opt, "rw", 2)) continue;
        int fat = !strcmp(dir, DCIM_CARD);      /* where the Goggles 3 have it, whatever the type */
        for (size_t i = 0; i < sizeof types / sizeof types[0]; i++) fat |= !strcmp(type, types[i]);
        if (!fat) continue;
        /* DJI has FAT partitions of its own: a card is what vold mounted, or what holds a DCIM */
        struct stat st;
        snprintf(dcim, sizeof dcim, "%s/DCIM", dir);
        if (strcmp(dir, DCIM_CARD) && strncmp(dev, "/dev/block/vold/", 16) && (stat(dcim, &st) < 0 || !S_ISDIR(st.st_mode))) continue;
        snprintf(out, n, "%s", dir);
        found = 1;
    }
    if (f) fclose(f);
    return found;
}

/* The recording that is being written: the last file by name, when it was not there before (native_ui/dcim.h) */
static void fl_find_dvr(struct fl_log *l)
{
    char card[256], dcim[300], last[DCIM_NAME] = "";
    const int64_t rec = fl_rec(l->dvr_path);
    if (rec && rec != l->rec_ms) return;        /* the last file is a later recording's */
    if (!fl_card(card, sizeof card)) return;
    snprintf(dcim, sizeof dcim, "%s/DCIM", card);
    if (dcim_list(dcim, l->last_dvr, NULL, 0, last) > 0) memcpy(l->dvr, last, sizeof l->dvr);
}

/* What is there while nothing records, so the next one is told apart. At every flush: the card can be changed */
static void fl_before_dvr(struct fl_log *l)
{
    char card[256], dcim[300];
    if (fl_rec(l->dvr_path)) return;            /* one records already: the last file is its own */
    if (!fl_card(card, sizeof card)) return;
    snprintf(dcim, sizeof dcim, "%s/DCIM", card);
    (void)dcim_list(dcim, "", NULL, 0, l->last_dvr);
}

static void fl_flush(struct fl_log *l)
{
    char card[256], path[400];
    struct statvfs vfs;
    const size_t len = l->len;
    l->flush_ms = fl_ms(CLOCK_MONOTONIC);
    l->len = 0;                     /* without a card, or with a full one, these rows are gone */
    if (!l->rec_ms) fl_before_dvr(l);
    if (!len || !fl_card(card, sizeof card)) return;
    if (statvfs(card, &vfs) < 0 || (uint64_t)vfs.f_bavail * vfs.f_frsize < FL_FREE_MIN) return;
    snprintf(path, sizeof path, "%s/RAVEN", card);
    mkdir(path, 0775);
    snprintf(path, sizeof path, "%s/RAVEN/%s", card, l->name);
    const int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0664);
    if (fd < 0) return;
    struct stat st;
    int ok = 1;                     /* a card put in later gets a file with a header too */
    if (fstat(fd, &st) == 0 && st.st_size == 0)
        ok = write(fd, FL_HEADER, sizeof FL_HEADER - 1) == (ssize_t)sizeof FL_HEADER - 1;
    if (ok && write(fd, l->buf, len) == (ssize_t)len) (void)fsync(fd);
    close(fd);
}

__attribute__((format(printf, 2, 3)))
static void fl_put(struct fl_log *l, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    const int n = vsnprintf(l->buf + l->len, sizeof l->buf - l->len, fmt, ap);
    va_end(ap);
    if (n > 0) l->len += (size_t)n < sizeof l->buf - l->len ? (size_t)n : sizeof l->buf - l->len - 1;
}

/* ",<number>" from the status text, or an empty column. div 100: centi-units */
static void fl_put_status(struct fl_log *l, const char *status, const char *key, int div)
{
    char want[48], *end;
    snprintf(want, sizeof want, "\n%s=", key);
    const char *p = strstr(status, want);
    const long v = p ? strtol(p + strlen(want), &end, 10) : 0;
    if (!p || end == p + strlen(want)) fl_put(l, ",");
    else if (div == 1) fl_put(l, ",%ld", v);
    else fl_put(l, ",%.1f", (double)v / div);
}

/* The warmest sensor in degrees, 0 when none can be read */
static int fl_temp(void)
{
    int most = 0;
    for (int i = 0; i < 32; i++) {
        char p[128], t[24] = "";
        snprintf(p, sizeof p, FL_THERMAL "/thermal_zone%d/temp", i);
        const int fd = open(p, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        if (read(fd, t, sizeof t - 1) > 0) {
            int v = atoi(t);
            if (v >= 1000) v /= 1000;
            if (v > most && v < 150) most = v;
        }
        close(fd);
    }
    return most;
}

/* event "": the row of this second, with the receiver's status and what the samples since the last one said */
static void fl_row(struct fl_log *l, const char *event, const char *status, const char *info)
{
    if (l->len > sizeof l->buf - 1024) fl_flush(l);
    const int64_t now = l->at_ms, wall = fl_ms(CLOCK_REALTIME) - (fl_ms(CLOCK_MONOTONIC) - now);
    const time_t sec = (time_t)(wall / 1000);
    struct tm tm;
    char when[32] = "";
    if (localtime_r(&sec, &tm)) strftime(when, sizeof when, "%Y-%m-%d %H:%M:%S", &tm);
    fl_put(l, "%s.%03d,%.1f,%s,%s,", when, (int)(wall % 1000), (double)(now - l->start_ms) / 1000.0, event, l->dvr);
    if (l->rec_ms) fl_put(l, "%.1f", (double)(now - l->rec_ms) / 1000.0);
    const struct fl_sample *s = &l->s;
    if (!l->have) fl_put(l, ",,,,,,,,,,");
    else {
        fl_put(l, ",%.4s,%d,%s,", s->channel, s->mhz, s->std == 1 ? "NTSC" : s->std == 2 ? "PAL" : "");
        if (*event) fl_put(l, "%d,%d,", s->lock ? 100 : 0, s->dbm);
        else if (l->n) fl_put(l, "%d,%d,%d", 100 * l->locked / l->n, s->dbm, l->min_dbm);
        else fl_put(l, ",,");      /* the viewer is paused (Album) */
        for (int i = 0; i < 4; i++) fl_put(l, ",%d", s->ant[i]);
    }
    static const struct { const char *key; int div; } cols[] = {
        { "gain_db", 1 }, { "pq_snr_cdb", 100 }, { "st_clicks", 1 }, { "st_fields", 1 }, { NULL, 0 }, { "st_drops", 1 }, { "st_req_err", 1 },
        { "rx_to_publish_us", 1 }, { "bw_mhz", 1 },
    };
    for (size_t i = 0; i < sizeof cols / sizeof cols[0]; i++) {
        if (cols[i].key) fl_put_status(l, status, cols[i].key, cols[i].div);
        else if (*event || !l->n) fl_put(l, ",");
        else fl_put(l, ",%d", s->shown);
    }
    const int temp = *event ? 0 : fl_temp();
    if (temp) fl_put(l, ",%d,%s\n", temp, info);
    else fl_put(l, ",,%s\n", info);
    if (!*event) { l->n = l->locked = 0; l->row_ms = now; }
}

static void fl_add(struct fl_log *l, const struct fl_sample *s)
{
    const struct fl_sample was = l->s;
    const int had = l->have;
    l->s = *s;
    l->have = 1;
    if (!l->n || s->dbm < l->min_dbm) l->min_dbm = s->dbm;
    l->n++;
    l->locked += s->lock != 0;
    if (had && was.mhz != s->mhz) fl_row(l, "channel", "", "");
    if (had && !was.lock != !s->lock) fl_row(l, s->lock ? "lock_back" : "lock_lost", "", "");
    static const char *const why[FL_LOST] = { "phase", "signal", "clock", "covered", "stall" };
    char info[80] = "";
    for (int i = 0; had && i < FL_LOST; i++)
        if (s->lost[i] != was.lost[i])
            snprintf(info + strlen(info), sizeof info - strlen(info), "%sreason=%s", *info ? " " : "", why[i]);
    if (*info) fl_row(l, "phaselock_lost", "", info);
}

/* rec: fl_rec() at l->at_ms */
static void fl_dvr_step(struct fl_log *l, int64_t rec)
{
    if (rec != l->rec_ms) {
        if (l->rec_ms) {
            if (!l->dvr[0]) fl_find_dvr(l);
            fl_row(l, "rec_stop", "", "");
            memcpy(l->last_dvr, l->dvr, sizeof l->last_dvr);
            l->dvr[0] = 0;
            l->rec_ms = 0;
            fl_flush(l);
        }
        if (rec) {
            l->rec_ms = rec;
            l->name_tries = 0;
            l->name_ms = 0;
            fl_find_dvr(l);
            fl_row(l, "rec_start", "", "");
        }
    }
    if (l->rec_ms && !l->dvr[0] && l->name_tries < FL_NAME_TRIES && l->at_ms - l->name_ms >= 1000) {
        l->name_ms = l->at_ms;
        l->name_tries++;
        fl_find_dvr(l);
    }
}

/* The receiver writes a new status every second. 1 with the text when this one is new. */
static int fl_status(struct fl_log *l, char *buf, size_t n)
{
    struct stat st;
    buf[0] = 0;
    const int fd = open(l->status_path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    const int fresh = fstat(fd, &st) == 0 &&
        (st.st_mtim.tv_sec != l->status_mtime.tv_sec || st.st_mtim.tv_nsec != l->status_mtime.tv_nsec) &&
        llabs(fl_ms(CLOCK_REALTIME) / 1000 - (long long)st.st_mtime) < 3;   /* not an earlier session's */
    const ssize_t r = fresh ? read(fd, buf, n - 1) : 0;
    close(fd);
    if (r <= 0) return 0;
    buf[r] = 0;
    l->status_mtime = st.st_mtim;
    return 1;
}

/* The settings the menu can change while analog runs: a row at the first status, and one at each change */
static void fl_settings(struct fl_log *l, const char *status)
{
    static const struct { const char *key, *name; } keys[] = {
        { "picture", "picture" }, { "gain_mode", "gain" }, { "bw_cfg_mhz", "bw" },
        { "sampling_requested", "sampling" }, { "decode_width", "width" },
    };
    char now[sizeof l->settings], want[48];
    if (!l->have) return;           /* the latency mode comes with the samples */
    size_t n = (size_t)snprintf(now, sizeof now, "latency=%s", l->s.phaselock ? "phaselock" : "jit");
    for (size_t i = 0; i < sizeof keys / sizeof keys[0]; i++) {
        snprintf(want, sizeof want, "\n%s=", keys[i].key);
        const char *p = strstr(status, want);
        if (!p) continue;
        p += strlen(want);
        const size_t len = strcspn(p, "\n,");
        n += (size_t)snprintf(now + n, sizeof now - n, " %s=%.*s", keys[i].name, (int)(len < 16 ? len : 16), p);
    }
    if (!strcmp(now, l->settings)) return;
    snprintf(l->settings, sizeof l->settings, "%s", now);
    fl_row(l, "settings", "", now);
}

static void fl_run(struct fl_log *l, int fd)
{
    static char status[16384];
    const time_t sec = time(NULL);
    struct tm tm = {0};
    localtime_r(&sec, &tm);
    strftime(l->name, sizeof l->name, "RAVEN_%Y%m%d_%H%M%S.CSV", &tm);
    l->start_ms = l->row_ms = l->flush_ms = l->at_ms = fl_ms(CLOCK_MONOTONIC);
    fl_before_dvr(l);
    fl_row(l, "start", "", l->setup);
    for (;;) {
        struct pollfd p = { .fd = fd, .events = POLLIN };
        struct fl_sample s;
        ssize_t n;
        const int idle = poll(&p, 1, 250) == 0;     /* the viewer is paused (Album) */
        while ((n = recv(fd, &s, sizeof s, MSG_DONTWAIT)) == (ssize_t)sizeof s) {
            l->at_ms = s.at_ms;
            fl_dvr_step(l, s.rec_ms);
            fl_add(l, &s);
        }
        if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) break;   /* the viewer is gone */
        l->at_ms = fl_ms(CLOCK_MONOTONIC);
        if (idle) fl_dvr_step(l, fl_rec(l->dvr_path));
        const int fresh = fl_status(l, status, sizeof status);
        if (fresh) fl_settings(l, status);
        if (fresh || l->at_ms - l->row_ms >= FL_ROW_MS) fl_row(l, "", status, "");
        if (l->at_ms - l->flush_ms >= FL_FLUSH_MS) fl_flush(l);
    }
    fl_row(l, "end", "", "");
    fl_flush(l);
}

/* The viewer's end, or -1. Call before the viewer has threads. setup: what stays the same all session. */
static int flight_log_start(const char *status_path, const char *dvr_path, const char *setup)
{
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, sv) < 0) return -1;
    const pid_t pid = fork();
    if (pid == 0) {
        if (fork() != 0) _exit(0);
        /* the view lock among them: held here, analog would seem to run on */
        for (int fd = 3; fd < 1024; fd++) if (fd != sv[1]) close(fd);
        signal(SIGTERM, SIG_IGN);   /* the end follows from the viewer's */
        signal(SIGINT, SIG_IGN);
        prctl(PR_SET_NAME, "raven-log");
        (void)setpriority(PRIO_PROCESS, 0, 19);
        static struct fl_log l;
        snprintf(l.status_path, sizeof l.status_path, "%s", status_path);
        snprintf(l.dvr_path, sizeof l.dvr_path, "%s", dvr_path);
        snprintf(l.setup, sizeof l.setup, "%s", setup);
        fl_run(&l, sv[1]);
        _exit(0);
    }
    close(sv[1]);
    if (pid > 0) while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    else { close(sv[0]); return -1; }
    return sv[0];
}

/* Never waits: a sample that does not fit is lost. Fills in its time and recording. */
static void flight_log_sample(int fd, const char *dvr_path, struct fl_sample *s)
{
    if (fd < 0) return;
    s->rec_ms = fl_rec(dvr_path);
    s->at_ms = fl_ms(CLOCK_MONOTONIC);
    (void)send(fd, s, sizeof *s, MSG_DONTWAIT | MSG_NOSIGNAL);
}

#endif
