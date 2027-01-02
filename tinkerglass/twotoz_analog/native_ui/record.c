/*
 * record — DJI native recorder bridge & cadence/lifecycle handoff while analog is active
 * (Goggles 3, fw 01.00.1600). Adapted from Tinkerglass mods/analog/record.c (AGPL-3.0-or-later).
 *
 * DJI's muxer puts each frame on a grid of the recorder's frame rate by its gap to the one before. The
 * frames arrive with some jitter, the gaps round up more often than down, and the file runs 4 to 6 %
 * slow (measured by tinkerglass-mod-analog, whose cure this is). So once a recording of ours is
 * finished, its frames get the times they had: one every so many refreshes, as many as the time the
 * recording took says (retime_step, movtime.c). The card is looked at when analog starts and after a
 * recording, never during one.
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/system_properties.h>
#include <time.h>
#include <unistd.h>

#include "bgrec_cache.h"
#include "capture.h"
#include "dcim.h"
#include "dvr_timing.h"
#include "movtime.h"
#include "record.h"
#include "stock_ui.h"

enum { BY_QUICK_BAR = RECORD_BY_QUICK_BAR, BY_TOOL_BAR, BY_DEBUG_UI, BY_RC, BY_MOTOR_UP, BY_MOTOR_OFF };
enum { IDLE = 1, STARTING, RECORDING, STOPPING };

#define REC_PARAM_FPS    (1u << 6)
#define REC_SETTLE_MS    5000LL
#define REC_RATE_TRIES   3
#define REC_RATE_PAUSE   40   /* rounds (10 s) backoff after repeated failure */

#define REC_LOAD(x)    __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define REC_STORE(x,v) __atomic_store_n(&(x), (v), __ATOMIC_RELEASE)

typedef struct {
    uint32_t mask, id;
    uint8_t pad0[0x28];
    uint32_t fps_num, fps_den;   /* offset 0x30 */
    uint8_t pad1[BGREC_PARAM_SIZE - 0x38];
} rec_param_t;
_Static_assert(sizeof(rec_param_t) == BGREC_PARAM_SIZE, "rec_param_t must match 600 B ABI");

enum { RM_HANDLE = 0x18, RM_ID = 0x2c };   /* RecordManager fields for fw 01.00.1600 */

static const tg_host *H;
static struct {
    void *(*get)(void);
    int (*start)(void *), (*stop)(void *), (*state)(void *);
    void **instance;
} R;

static pthread_mutex_t g_rate = PTHREAD_MUTEX_INITIALIZER;
static struct {
    int (*get)(void *, void *), (*set)(void *, void *);
    uint32_t num, den, dji_num, dji_den;
    int known, lent, asked;
    int fails, pause;
} P;

static volatile int g_ours;
static struct bgrec_cache g_bgrec = { .lock = PTHREAD_MUTEX_INITIALIZER };
static volatile int g_bgrec_ready;
static char g_note[256];

static struct {
    int64_t pending;
    int standard;
    int panel_locked;
} F;

/* A recording of ours whose file is to get its frame times. A press writes t0 or t1, then `armed`; the
 * rest is the worker's. */
static struct {
    int armed, again;       /* again: the next one began before this one had its times */
    int64_t t0, t1;         /* monotonic start and stop in ns, t1 0: not stopped by us */
    int seen;               /* it was RECORDING */
    int locked, unlocked;   /* rounds with the panel at the camera's rate, and at DJI's 100 Hz */
    int standard;           /* the camera's, while it recorded */
    int look, wait;         /* find the last file before the next recording */
    char last[DCIM_NAME];   /* that file */
} T;
static const char *g_dcim = DCIM_CARD "/DCIM";

static int64_t rec_now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int64_t rec_now_ns(clockid_t clk)
{
    struct timespec ts;
    clock_gettime(clk, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static int is_verified_g3_1600(void)
{
#ifdef RK_N3
    return 0;
#else
    char build[PROP_VALUE_MAX] = {0};
    return __system_property_get("ro.build.version.incremental", build) > 0 &&
           strcmp(build, "38460") == 0;
#endif
}

static void *manager_existing(void) { return R.instance ? *R.instance : NULL; }
static int state_of(void *rm) { return rm && R.state ? R.state(rm) : IDLE; }
static int state(void) { return R.get ? R.state(R.get()) : IDLE; }
int record_rolling(void) { return state_of(manager_existing()) == RECORDING; }
int record_runs(void) { int s = state(); return s == STARTING || s == RECORDING; }

void record_invalidate_bg_cache(void)
{
    if (REC_LOAD(g_bgrec_ready))
        bgrec_cache_invalidate(&g_bgrec);
}

static int rate_io(void *rm, int set, uint32_t *num, uint32_t *den)
{
    void *handle = rm ? *(void **)((uint8_t *)rm + RM_HANDLE) : NULL;
    if (!handle || !P.get || !P.set) return -1;
    rec_param_t p;
    memset(&p, 0, sizeof p);
    p.mask = REC_PARAM_FPS;
    p.id = *(uint32_t *)((uint8_t *)rm + RM_ID);
    if (set) { p.fps_num = *num; p.fps_den = *den; }
    int r = set ? P.set(handle, &p) : P.get(handle, &p);
    if (!set && !r) { *num = p.fps_num; *den = p.fps_den; }
    return r;
}

static void boot_id(char *b, size_t n)
{
    FILE *f = fopen("/proc/sys/kernel/random/boot_id", "re");
    if (!f || !fgets(b, (int)n, f)) snprintf(b, n, "?");
    if (f) fclose(f);
    b[strcspn(b, "\r\n")] = 0;
}

static int note_write(uint32_t num, uint32_t den)
{
    if (!g_note[0]) return -1;
    char boot[64], line[96], tmp[280];
    boot_id(boot, sizeof boot);
    int n = snprintf(line, sizeof line, "%u %u %s\n", num, den, boot);
    if (n <= 0 || n >= (int)sizeof line) return -1;
    snprintf(tmp, sizeof tmp, "%s.tmp", g_note);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return -1;
    ssize_t w = write(fd, line, (size_t)n);
    close(fd);
    if (w != n || rename(tmp, g_note) < 0) { unlink(tmp); return -1; }
    return 0;
}

static int note_read(uint32_t *num, uint32_t *den)
{
    if (!g_note[0]) return 0;
    char boot[64], was[64];
    uint32_t n = 0, d = 0;
    FILE *f = fopen(g_note, "re");
    if (!f) return 0;
    int ok = fscanf(f, "%u %u %63s", &n, &d, was) == 3 && n && d;
    fclose(f);
    boot_id(boot, sizeof boot);
    if (!ok || boot[0] == '?' || strcmp(was, boot)) return 0;
    *num = n; *den = d;
    return 1;
}

/* Under g_rate: read DJI's active recorder frame rate if not cached yet. */
static int rate_known(void *rm)
{
    if (P.known) return 0;
    if (rate_io(rm, 0, &P.num, &P.den)) return -1;
    P.known = 1;
    if (!P.asked) { P.asked = 1; note_read(&P.dji_num, &P.dji_den); }
    P.lent = dvr_is_ours_rate(P.num, P.den);
    if (P.den && !P.lent) {
        P.dji_num = P.num;
        P.dji_den = P.den;
        if (g_note[0]) unlink(g_note);
    }
    return 0;
}

/* Under g_rate: set requested camera cadence on start (distinguishing requested vs readback),
 * or restore DJI's saved rate when idle and not starting. Returns 1 when a set call ran. */
static int rate_change(void *rm, int start, int standard, int idle, int pending)
{
    uint32_t req_n = 0, req_d = 0;
    if (!start && P.lent && idle && !pending) P.known = 0;
    if (rate_known(rm) ||
        !dvr_select_rate(start, standard, idle, pending, P.dji_num, P.dji_den, P.num, P.den, &req_n, &req_d))
        return 0;
    if (!start && P.dji_den) { req_n = P.dji_num; req_d = P.dji_den; }
    if (start && P.dji_den && note_write(P.dji_num, P.dji_den) < 0)
        TG_LOG(H, TG_WARN, "recording: could not persist DJI rate %u/%u", P.dji_num, P.dji_den);

    int r = rate_io(rm, 1, &req_n, &req_d);
    uint32_t app_n = 0, app_d = 0;
    int got_back = (r == 0 && rate_io(rm, 0, &app_n, &app_d) == 0);
    int applied = got_back && dvr_same_fps(app_n, app_d, req_n, req_d);
    if (!r && (start ? applied : !dvr_is_ours_rate(app_n, app_d)))
        P.lent = start;
    if (!P.lent && g_note[0]) unlink(g_note);
    if (r == 0 && got_back)
        TG_LOG(H, applied ? TG_INFO : TG_WARN,
               "recording: fps req %u/%u, applied %u/%u (was %u/%u)",
               req_n, req_d, app_n, app_d, P.num, P.den);
    else
        TG_LOG(H, TG_WARN, "recording: fps req %u/%u failed (%d, was %u/%u)",
               req_n, req_d, r, P.num, P.den);
    P.known = 0;
    return 1;
}

static void rate_step(void *rm)
{
    if (!P.get || !P.set) return;
    if (P.pause > 0) { P.pause--; return; }
    int64_t before = REC_LOAD(F.pending);
    int s = state_of(rm);
    pthread_mutex_lock(&g_rate);
    int64_t pending = REC_LOAD(F.pending);
    if (pending && pending == before &&
        (s != IDLE || rec_now_ns(CLOCK_MONOTONIC) - pending > REC_SETTLE_MS * 1000000LL))
        REC_STORE(F.pending, 0);
    if (!rate_change(rm, 0, 0, s == IDLE, REC_LOAD(F.pending) != 0)) P.fails = 0;
    else if (++P.fails >= REC_RATE_TRIES) {
        TG_LOG(H, TG_WARN, "recording: frame rate restore failed; retrying in %d s", REC_RATE_PAUSE / 4);
        P.fails = 0;
        P.pause = REC_RATE_PAUSE;
    }
    pthread_mutex_unlock(&g_rate);
}

/* Under g_rate: the capture may take every refresh. At first too: a session that ended while
 * recording left it so. */
static int g_full = 1;
static int g_full_pause;

/* Under g_rate, just before DJI's start: DJI's capture skips every second refresh without an aircraft
 * (capture.c). Take them all while the panel and the recorder run at the camera's rate. */
static void capture_start(void *rm, int standard)
{
    if (standard == DVR_STD_NONE || !REC_LOAD(F.panel_locked) || rate_known(rm) || !dvr_is_ours_rate(P.num, P.den)) return;
    int r = capture_full(1);
    g_full = 1;
    g_full_pause = 0;
    TG_LOG(H, r < 0 ? TG_WARN : TG_INFO, r < 0 ? "recording: every second refresh, DJI's capture is unchanged (%d)" :
           "recording: every refresh (%d)", r);
}

/* DJI's own code back: recorder idle, analog off, or the panel no longer at the camera's rate. */
static void capture_step(void *rm, int analog)
{
    if (!P.get || !P.set) return;
    int s = state_of(rm);
    pthread_mutex_lock(&g_rate);
    if (g_full_pause > 0) g_full_pause--;
    else if (g_full && (!analog || !REC_LOAD(F.panel_locked) || (s == IDLE && !REC_LOAD(F.pending)))) {
        int r = capture_full(0);
        if (r == CAPTURE_LATER) g_full_pause = REC_RATE_PAUSE;
        else g_full = 0;
        if (r == CAPTURE_CHANGED) TG_LOG(H, TG_INFO, "recording: DJI's capture as it was");
        if (r == CAPTURE_UNKNOWN) TG_LOG(H, TG_WARN, "recording: unknown capture library, the DVR takes every second refresh");
    }
    pthread_mutex_unlock(&g_rate);
}

void record_panel_locked(int locked) { REC_STORE(F.panel_locked, locked); }

static int record_wanted(int trigger, int long_press, int running)
{
    if (long_press) return -1;
    if (trigger == BY_MOTOR_UP || trigger == BY_MOTOR_OFF) return -1;
    return !running;
}

int record_press(int trigger, int long_press)
{
    if (!R.get || !stock_ui_analog()) return 0;
    record_invalidate_bg_cache();
    int s = state();
    int want = s == STOPPING ? -1 : record_wanted(trigger, long_press, s == STARTING || s == RECORDING);
    if (want < 0) return 1;
    void *rm = R.get();
    if (want && P.get && P.set) {
        pthread_mutex_lock(&g_rate);
        REC_STORE(F.pending, rec_now_ns(CLOCK_MONOTONIC));
        int std_now = REC_LOAD(F.standard);
        P.known = 0;
        rate_change(rm, 1, std_now, s == IDLE, 1);
        if (s == IDLE) capture_start(rm, std_now);
        pthread_mutex_unlock(&g_rate);
    }
    int r = want ? R.start(rm) : R.stop(rm);
    if (r && want) REC_STORE(F.pending, 0);
    record_invalidate_bg_cache();
    if (r == 0) g_ours = want;
    if (r == 0 && want) {
        /* a start that never began recording is replaced; one that waits for its times is not */
        if (REC_LOAD(T.armed) && (REC_LOAD(T.seen) || REC_LOAD(T.t1))) REC_STORE(T.again, 1);
        else {
            REC_STORE(T.armed, 0);
            T.seen = T.locked = T.unlocked = T.standard = 0;
            REC_STORE(T.again, 0);
            REC_STORE(T.t1, 0);
            REC_STORE(T.t0, rec_now_ns(CLOCK_MONOTONIC));
            REC_STORE(T.armed, 1);
        }
    } else if (r == 0) REC_STORE(T.t1, rec_now_ns(CLOCK_MONOTONIC));
    TG_LOG(H, r ? TG_WARN : TG_INFO, "recording: %s (trigger %d, was %d): %d",
           want ? "start" : "stop", trigger, s, r);
    return 1;
}

#define RETIME_FILES   8
#define RETIME_WAIT_NS 20000000000LL    /* DJI finishes the file within this */
#define RETIME_LEAST   2.5              /* s of picture: whole numbers of refreshes are told apart from here */
#define RETIME_SLACK   1.0              /* s: a recording begins a little after the press */

/* The time between two frames, or 0 to leave the file as it is. `unit`: one refresh of the panel. Measured
 * on a G3: 60 frames a second, 1 in 25 stamped twice as long, and with even times 0.24 % is left. In a long
 * recording that is more than the slack: up to 3 %, either way, the time between the presses decides. */
static double record_period(double wall, unsigned frames, double unit)
{
    if (unit <= 0 || wall <= 0 || frames < 150 || frames * unit < RETIME_LEAST) return 0;
    for (int k = 1; k <= 4; k++) {
        const double d = wall - frames * k * unit, off = d < 0 ? -d : d;
        if (off <= RETIME_SLACK) return k * unit;
        if (off <= wall * 0.03) return wall / frames;
    }
    return 0;
}

/* 1: done with it, 0: not finished by DJI yet */
static int retime(double wall)
{
    char names[RETIME_FILES][DCIM_NAME], path[RETIME_FILES][400];
    int fd[RETIME_FILES], ok = 1;
    unsigned frames = 0;
    double seconds = 0;
    const int n = dcim_list(g_dcim, T.last, names, RETIME_FILES, NULL);
    if (n <= 0) return 0;
    if (n > RETIME_FILES) {
        TG_LOG(H, TG_WARN, "recording: %d files, their times are left as they are", n);
        return 1;
    }
    for (int i = 0; i < n; i++) {       /* a long recording is several files */
        movtime_t m;
        snprintf(path[i], sizeof path[i], "%s/%s", g_dcim, names[i]);
        fd[i] = open(path[i], O_RDWR | O_CLOEXEC);
        if (fd[i] < 0 || movtime_read(fd[i], &m)) ok = 0;
        else { frames += m.frames; seconds += m.seconds; }
    }
    const double unit = T.unlocked > T.locked ? 1 / 100.0 : T.standard == DVR_STD_PAL ? 1 / 50.0 : 1001 / 60000.0;
    /* DJI is some 5 % long, in JIT up to a quarter. Much more: an older recording is among them (another card) */
    const double period = ok && seconds < 1.5 * wall ? record_period(wall, frames, unit) : 0;
    if (ok && period <= 0)
        TG_LOG(H, TG_INFO, "recording: %u frames in %.1f s, their times are left as they are", frames, wall);
    for (int i = 0; i < n; i++) {
        movtime_t was, is;
        if (period > 0) {
            if (movtime_read(fd[i], &was) || movtime_retime(fd[i], period, &is))
                TG_LOG(H, TG_WARN, "recording: %s keeps DJI's times", names[i]);
            else TG_LOG(H, TG_INFO, "recording: %s, %u frames: %.2f s, was %.2f", names[i], is.frames, is.seconds, was.seconds);
        }
        if (fd[i] >= 0) close(fd[i]);
    }
    return ok;
}

static void retime_step(void *rm)
{
    const int64_t t0 = REC_LOAD(T.t0), t1 = REC_LOAD(T.t1);     /* before the state: a stop may come in between */
    const int s = state_of(rm), std_now = REC_LOAD(F.standard);
    const int64_t now = rec_now_ns(CLOCK_MONOTONIC);
    int done = 0;
    if (s == RECORDING) {
        /* another one began first (ours, or DJI's own after analog): the files are mixed */
        if (REC_LOAD(T.again) || (t1 && now - t1 > 1000000000LL)) {
            TG_LOG(H, TG_INFO, "recording: a new one began, the times of the last are left as they are");
            done = 1;
        } else {
            REC_STORE(T.seen, 1);
            if (std_now) T.standard = std_now;
            if (REC_LOAD(F.panel_locked)) T.locked++;
            else T.unlocked++;
        }
    } else if (s == IDLE && !T.seen) {
        done = now - t0 > RETIME_WAIT_NS;       /* it never began */
    } else if (s == IDLE) {
        if (!t1) REC_STORE(T.t1, now);          /* DJI stopped it: a full card */
        const int64_t end = t1 ? t1 : now;
        done = retime((double)(end - t0) / 1e9);
        if (!done && now - end > RETIME_WAIT_NS) {
            TG_LOG(H, TG_WARN, "recording: no finished file, its times are left as they are");
            done = 1;
        }
    }
    if (!done) return;
    T.look = 1;
    T.wait = 0;
    REC_STORE(T.armed, 0);
}

/* The last file before the next recording, once when analog starts and once after each recording */
static void last_file_step(void *rm, int analog)
{
    if (!analog || !T.look || REC_LOAD(T.armed) || REC_LOAD(F.pending) || state_of(rm) != IDLE) return;
    if (T.wait-- > 0) return;
    char last[DCIM_NAME] = "";
    const int n = dcim_list(g_dcim, "", NULL, 0, last);
    if (REC_LOAD(T.armed) || REC_LOAD(F.pending)) return;       /* a press came meanwhile: its file may be in it */
    if (n < 0) { T.wait = 20; return; }                         /* no card yet: again in 5 s */
    memcpy(T.last, last, sizeof T.last);
    T.look = 0;
}

static bgrec_real_fn g_real_get_param;

static bgrec_real_fn resolve_real_get_param(void)
{
    bgrec_real_fn fn = REC_LOAD(g_real_get_param);
    if (!fn) {
        fn = (bgrec_real_fn)dlsym(RTLD_NEXT, "media_recorder_get_param");
        if (fn) REC_STORE(g_real_get_param, fn);
    }
    return fn;
}

__attribute__((visibility("default")))
int media_recorder_get_param(void *handle, void *param)
{
    bgrec_real_fn real = resolve_real_get_param();
    if (!real) return -1;
    if (!REC_LOAD(g_bgrec_ready))
        return real(handle, param);
    int analog = stock_ui_analog();
    int recording = g_ours != 0;
    return bgrec_cache_get_param(&g_bgrec, real, analog, recording, rec_now_ms(),
                                 handle, param);
}

__attribute__((visibility("default")))
void _ZN11GlassCoolie27handleRecordCaptureKeyEventEbh(void *self, _Bool long_press, unsigned char trigger)
{
    static void (*real)(void *, _Bool, unsigned char);
    if (!real) real = (void (*)(void *, _Bool, unsigned char))dlsym(RTLD_NEXT, "_ZN11GlassCoolie27handleRecordCaptureKeyEventEbh");
    if (!record_press(trigger, long_press) && real) real(self, long_press, trigger);
}

void record_step(int analog, const char *status)
{
    static int was_analog;
    if (!analog && was_analog) record_invalidate_bg_cache();
    if (analog && !was_analog) { T.look = 1; T.wait = 0; }
    was_analog = analog;

    int std_now = analog ? dvr_parse_standard(status) : DVR_STD_NONE;
    /* a recording that starts while the signal is away takes the last camera's rate */
    if (std_now != DVR_STD_NONE || !analog) REC_STORE(F.standard, std_now);

    void *rm = manager_existing();
    if (rm) rate_step(rm);
    capture_step(rm, analog);
    if (rm && REC_LOAD(T.armed)) retime_step(rm);
    if (rm) last_file_step(rm, analog);

    if (analog || !g_ours) return;
    g_ours = 0;
    if (record_runs()) {
        int sr = R.stop(R.get());
        if (sr == 0) REC_STORE(T.t1, rec_now_ns(CLOCK_MONOTONIC));
        TG_LOG(H, TG_INFO, "recording: stopped with analog: %d", sr);
    }
    record_invalidate_bg_cache();
}

void record_start(const tg_host *host)
{
    H = host;
    int g3_ok = is_verified_g3_1600();
    bgrec_cache_init(&g_bgrec, g3_ok);
    REC_STORE(g_bgrec_ready, 1);
    if (H && H->path) {
        char data[200] = "";
        if (H->path(TG_PATH_KIND_DATA, NULL, data, sizeof data) == 0 && data[0])
            snprintf(g_note, sizeof g_note, "%s/recorder.rate", data);
    }
    if (g3_ok)
        TG_LOG(H, TG_INFO, "bgrec: media_recorder_get_param(id=1, mask=0x10) cache enabled for G3 38460");
    void *get = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11getInstanceEv");
    *(void **)&R.start = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11startRecordEv");
    *(void **)&R.stop = dlsym(RTLD_DEFAULT, "_ZN13RecordManager10stopRecordEv");
    *(void **)&R.state = dlsym(RTLD_DEFAULT, "_ZN13RecordManager11getRecStateEv");
    R.instance = dlsym(RTLD_DEFAULT, "_ZN13RecordManager9mInstanceE");
    if (g3_ok) {
        P.get = resolve_real_get_param();
        *(void **)&P.set = dlsym(RTLD_DEFAULT, "media_recorder_set_param");
    }
    if (get && R.start && R.stop && R.state) *(void **)&R.get = get;
    else TG_LOG(H, TG_WARN, "no native recording while analog: missing symbols");
    if (g3_ok && (!R.instance || !P.get || !P.set)) {
        P.get = P.set = NULL;
        TG_LOG(H, TG_WARN, "recording: camera rate config unavailable (missing recorder param symbols)");
    }
}
