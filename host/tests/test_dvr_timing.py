"""Host regression tests for Raven DVR native cadence selection and lifecycle (issue #63).

Verifies:
1. `dvr_parse_standard` handles numeric (`standard=1/2/0`) and string (`NTSC`/`PAL`) analog status.
2. `dvr_select_rate` selects 60000/1001 (NTSC) and 50/1 (PAL) on recording start, leaves unknown
   standard alone, and restores DJI's original rate when idle without overwriting an O4 rate.
3. Mocked `record.c` lifecycle tests: NTSC & PAL config/restore, readback verification and failed
   `set_param` fallback, unknown standard, delayed start, rapid restart, `STOPPING` guard, analog
   exit stop + rate handoff, external auto-stop, O4 digital rate change preservation, and
   preservation of `bgrec_cache` invalidation.
"""

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
NATIVE_UI = ROOT / "tinkerglass" / "twotoz_analog" / "native_ui"
SDK_DIR = ROOT / "standalone" / "runtime" / "sdk"


def _write_stubs(stubs: Path):
    sp_dir = stubs / "sys"
    sp_dir.mkdir(parents=True, exist_ok=True)
    (sp_dir / "system_properties.h").write_text(
        "#ifndef TEST_SYSPROPS_H\n#define TEST_SYSPROPS_H\n#define PROP_VALUE_MAX 92\nstatic int __system_property_get(const char *k, char *v);\n#endif\n",
        encoding="utf-8",
    )
    (stubs / "dlfcn.h").write_text(
        "#ifndef TEST_DLFCN_H\n#define TEST_DLFCN_H\n#define RTLD_DEFAULT ((void *)0)\n#define RTLD_NEXT ((void *)-1)\nstatic inline void *dlsym(void *h, const char *s) { (void)h; (void)s; return (void *)0; }\n#endif\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        (stubs / "pthread.h").write_text(
            """
#ifndef TEST_PTHREAD_H
#define TEST_PTHREAD_H
typedef int pthread_mutex_t;
#define PTHREAD_MUTEX_INITIALIZER 0
static inline int pthread_mutex_lock(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_unlock(pthread_mutex_t *m) { (void)m; return 0; }
#endif
""",
            encoding="utf-8",
        )
        (stubs / "dirent.h").write_text(
            """
#ifndef TEST_DIRENT_H
#define TEST_DIRENT_H
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
struct dirent { char d_name[260]; };
typedef struct {
    intptr_t handle;
    int first;
    struct _finddata_t fd;
    struct dirent ent;
} DIR;
static inline DIR *opendir(const char *p) {
    char pat[300];
    snprintf(pat, sizeof pat, "%s/*", p);
    DIR *d = (DIR *)calloc(1, sizeof *d);
    if (!d) return (DIR *)0;
    d->handle = _findfirst(pat, &d->fd);
    if (d->handle == -1) { free(d); return (DIR *)0; }
    d->first = 1;
    return d;
}
static inline struct dirent *readdir(DIR *d) {
    if (!d) return (struct dirent *)0;
    if (d->first) { d->first = 0; }
    else if (_findnext(d->handle, &d->fd) != 0) return (struct dirent *)0;
    snprintf(d->ent.d_name, sizeof d->ent.d_name, "%s", d->fd.name);
    return &d->ent;
}
static inline int closedir(DIR *d) {
    if (!d) return 0;
    _findclose(d->handle);
    free(d);
    return 0;
}
#endif
""",
            encoding="utf-8",
        )


def _compile_and_run(src_c: Path, exe: Path, include_dirs: list[Path], extra_flags=None):
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra",
        *[f"-I{d}" for d in include_dirs],
        str(src_c),
        "-o", str(exe),
    ]
    if extra_flags:
        cmd.extend(extra_flags)
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"binary failed ({run.returncode}):\n{run.stdout}\n{run.stderr}"


def test_dvr_standard_and_rate(tmp_path):
    src = tmp_path / "test_dvr_rate.c"
    exe = tmp_path / ("test_dvr_rate.exe" if sys.platform == "win32" else "test_dvr_rate")

    src.write_text(
        f"""
#include <assert.h>
#include "dvr_timing.h"

int main(void) {{
    /* 1. Standard parsing */
    assert(dvr_parse_standard("state=viewing\\nstandard=1\\n") == DVR_STD_NTSC);
    assert(dvr_parse_standard("state=viewing\\nstandard=2\\n") == DVR_STD_PAL);
    assert(dvr_parse_standard("standard=NTSC\\n") == DVR_STD_NTSC);
    assert(dvr_parse_standard("standard=PAL") == DVR_STD_PAL);
    assert(dvr_parse_standard("state=paused\\nstandard=0\\n") == DVR_STD_NONE);
    assert(dvr_parse_standard(NULL) == DVR_STD_NONE);

    /* 2. Rational FPS selection & idle restoration */
    uint32_t tn = 0, td = 0;
    const uint32_t DJI60 = 60u * 65536u, DJI_DEN = 65536u;
    assert(dvr_select_rate(1, DVR_STD_NTSC, 1, 1, DJI60, DJI_DEN, DJI60, DJI_DEN, &tn, &td) == 1);
    assert(tn == 60000u && td == 1001u);
    assert(dvr_select_rate(1, DVR_STD_NTSC, 1, 1, DJI60, DJI_DEN, 60000u, 1001u, &tn, &td) == 0);
    assert(dvr_select_rate(1, DVR_STD_PAL, 1, 1, DJI60, DJI_DEN, DJI60, DJI_DEN, &tn, &td) == 1);
    assert(tn == 50u && td == 1u);
    assert(dvr_select_rate(1, DVR_STD_PAL, 1, 1, 50u * DJI_DEN, DJI_DEN, 50u * DJI_DEN, DJI_DEN, &tn, &td) == 0);
    assert(dvr_select_rate(1, DVR_STD_NONE, 1, 1, DJI60, DJI_DEN, DJI60, DJI_DEN, &tn, &td) == 0);
    assert(dvr_select_rate(0, 0, 1, 0, DJI60, DJI_DEN, 60000u, 1001u, &tn, &td) == 1 && tn == DJI60 && td == DJI_DEN);
    assert(dvr_select_rate(0, 0, 1, 1, DJI60, DJI_DEN, 60000u, 1001u, &tn, &td) == 0);
    assert(dvr_select_rate(0, 0, 0, 0, DJI60, DJI_DEN, 60000u, 1001u, &tn, &td) == 0);
    /* DJI O4 fixed rate untouched when idle */
    assert(dvr_select_rate(0, 0, 1, 0, DJI60, DJI_DEN, 50u * DJI_DEN, DJI_DEN, &tn, &td) == 0);
    assert(dvr_select_rate(1, DVR_STD_NTSC, 1, 1, 0, 0, 1, 0, &tn, &td) == 0);
    return 0;
}}
""",
        encoding="utf-8",
    )

    _compile_and_run(src, exe, [NATIVE_UI], extra_flags=["-lm"])


def test_dvr_record_lifecycle_and_rate_handoff(tmp_path):
    stubs = tmp_path / "stubs"
    _write_stubs(stubs)

    src = tmp_path / "test_record_lifecycle.c"
    exe = tmp_path / ("test_record_lifecycle.exe" if sys.platform == "win32" else "test_record_lifecycle")

    src.write_text(
        f"""
#include <assert.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <io.h>
#include <BaseTsd.h>
typedef SSIZE_T ssize_t;
static inline ssize_t pread(int fd, void *buf, size_t n, off_t off) {{
    if (_lseeki64(fd, (long long)off, 0) < 0) return -1;
    return _read(fd, buf, (unsigned)n);
}}
static inline ssize_t pwrite(int fd, const void *buf, size_t n, off_t off) {{
    if (_lseeki64(fd, (long long)off, 0) < 0) return -1;
    return _write(fd, buf, (unsigned)n);
}}
#define fsync _commit
#define O_CLOEXEC _O_BINARY
#else
#include <unistd.h>
#endif

static int g_analog_flag = 1;
int stock_ui_analog(void) {{ return g_analog_flag; }}

static int __system_property_get(const char *k, char *v) {{
    if (!strcmp(k, "ro.build.version.incremental")) {{ strcpy(v, "38460"); return 5; }}
    v[0] = 0; return 0;
}}

#include "record.c"
#include "movtime.c"

/* Mock capture.c: 1 while DJI's capture takes every refresh */
static int g_every = 1, g_gives;
int capture_full(int on) {{
    int was = g_every;
    g_every = on; g_gives += !on;
    return was == on ? CAPTURE_OK : CAPTURE_CHANGED;
}}

/* Mock RecordManager & libMediaRecorderClient.so param functions */
static struct {{
    int state, start_fails, set_fails, start_slow;
    uint32_t num, den;
    uint8_t mgr[64];
    void *instance;
    int starts, stops, set_calls, logs;
}} M;

#define DJI60 (60u * 65536u)
#define DJI_DEN 65536u

static void *mock_get(void) {{ return M.mgr; }}
static int mock_start(void *rm) {{ (void)rm; M.starts++; if (M.start_fails) return M.start_fails; if (!M.start_slow) M.state = STARTING; return 0; }}
static int mock_stop(void *rm) {{ (void)rm; M.stops++; M.state = STOPPING; return 0; }}
static int mock_state(void *rm) {{ (void)rm; return M.state; }}
static int mock_get_param(void *h, void *p) {{
    (void)h; rec_param_t *rp = (rec_param_t *)p;
    rp->fps_num = M.num; rp->fps_den = M.den;
    return 0;
}}
static int mock_set_param(void *h, void *p) {{
    (void)h; rec_param_t *rp = (rec_param_t *)p;
    M.set_calls++;
    if (!M.set_fails) {{ M.num = rp->fps_num; M.den = rp->fps_den; }}
    return M.set_fails;
}}
static void mock_log(char level, const char *comp, const char *fmt, ...) {{
    (void)level; (void)comp; (void)fmt; M.logs++;
}}
static int mock_path(int kind, const char *rel, char *out, int cap) {{
    (void)rel;
    if (kind == TG_PATH_KIND_DATA) {{
        return snprintf(out, (size_t)cap, "%s", "{tmp_path.as_posix()}");
    }}
    return -1;
}}

int main(void) {{
    const tg_host host = {{ .mod_id = "twotoz_analog", .log = mock_log, .path = mock_path }};
    H = &host;
    bgrec_cache_init(&g_bgrec, 1);
    REC_STORE(g_bgrec_ready, 1);
    snprintf(g_note, sizeof g_note, "%s/recorder.rate", "{tmp_path.as_posix()}");
    R.get = mock_get; R.start = mock_start; R.stop = mock_stop; R.state = mock_state; R.instance = &M.instance;
    P.get = mock_get_param; P.set = mock_set_param;
    *(void **)(M.mgr + RM_HANDLE) = M.mgr;
    M.instance = M.mgr;
    M.state = IDLE; M.num = DJI60; M.den = DJI_DEN;

    /* Populate bgrec cache entry to prove record_press invalidates it */
    g_bgrec.valid = 1;
    uint8_t dummy[BGREC_PARAM_SIZE];
    memset(dummy, 0, sizeof dummy);

    /* 1. Unknown standard: starts without mutating DJI rate */
    record_step(1, "state=viewing\\nstandard=0\\n");
    assert(record_press(BY_QUICK_BAR, 0) == 1);
    assert(M.starts == 1 && M.state == STARTING && M.num == DJI60 && !g_bgrec.valid);
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=0\\n");
    assert(M.num == DJI60);

    /* 2. NTSC start sets 60000/1001; long press & motor events ignored */
    assert(record_press(BY_QUICK_BAR, 1) == 1 && M.starts == 1);
    assert(record_press(BY_MOTOR_UP, 0) == 1 && M.starts == 1);
    record_step(1, "state=viewing\\nstandard=1\\n");
    assert(record_press(BY_RC, 0) == 1);
    assert(M.starts == 2 && M.num == 60000u && M.den == 1001u && P.lent == 1);
    M.state = RECORDING; record_step(1, "state=viewing\\nstandard=1\\n");
    assert(M.num == 60000u && M.den == 1001u);

    /* Stopping -> STOPPING prevents duplicate stop/start toggle */
    assert(record_press(BY_RC, 0) == 1 && M.stops == 1 && M.state == STOPPING);
    assert(record_press(BY_RC, 0) == 1 && M.stops == 1 && M.starts == 2);
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=1\\n");
    assert(M.num == DJI60 && M.den == DJI_DEN && !P.lent);

    /* 3. PAL start sets 50/1 and leaving analog stops + restores DJI rate */
    record_step(1, "state=viewing\\nstandard=2\\n");
    assert(record_press(BY_QUICK_BAR, 0) == 1);
    assert(M.num == 50u && M.den == 1u && M.state == STARTING);
    M.state = RECORDING; record_step(1, "state=viewing\\nstandard=2\\n");
    g_analog_flag = 0;
    record_step(0, "");
    assert(M.stops == 2 && M.state == STOPPING);
    M.state = IDLE; record_step(0, "");
    assert(M.num == DJI60 && M.den == DJI_DEN && !P.lent);

    /* 4. Delayed start + failed set_param fallback retains safe start */
    g_analog_flag = 1;
    record_step(1, "state=viewing\\nstandard=1\\n");
    M.start_slow = 1;
    assert(record_press(BY_RC, 0) == 1);
    record_step(1, "state=viewing\\nstandard=1\\n");
    assert(M.num == 60000u && M.den == 1001u); /* kept while start pending */
    M.start_slow = 0; M.state = RECORDING; record_step(1, "state=viewing\\nstandard=1\\n");
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=1\\n");
    assert(M.num == DJI60);

    M.set_fails = -1;
    assert(record_press(BY_RC, 0) == 1);
    assert(M.state == STARTING && M.num == DJI60 && !P.lent);
    M.set_fails = 0; M.state = IDLE; record_step(1, "state=viewing\\nstandard=1\\n");

    /* The signal drops out just before the start: the last camera's rate */
    record_step(1, "state=viewing\\nstandard=2\\n");
    record_step(1, "state=viewing\\nstandard=0\\n");
    assert(record_press(BY_RC, 0) == 1 && M.num == 50u && M.den == 1u);
    M.state = RECORDING; record_step(1, "state=viewing\\nstandard=0\\n");
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=0\\n");
    assert(M.num == DJI60);
    record_step(0, ""); record_step(1, "state=viewing\\nstandard=0\\n");       /* a new analog session */
    assert(record_press(BY_RC, 0) == 1 && M.num == DJI60);
    M.state = RECORDING; record_step(1, "state=viewing\\nstandard=0\\n");
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=0\\n");

    /* 5. O4 rate set while idle is never overwritten by analog restore */
    uint32_t dji50 = 50u * DJI_DEN;
    M.num = dji50; M.den = DJI_DEN;
    record_step(1, "state=viewing\\nstandard=1\\n");
    assert(M.num == dji50 && M.den == DJI_DEN);

    /* 6. Never every refresh so far: the panel was not at the camera's rate. What an earlier session
     * left on was given back once, and nothing is asked again while idle. */
    assert(!g_every && g_gives == 1);
    record_panel_locked(1);
    record_step(1, "state=viewing\\nstandard=1\\n");
    assert(!g_every && record_press(BY_RC, 0) == 1 && g_every);     /* on before DJI starts */
    record_step(1, "state=viewing\\nstandard=1\\n");
    M.state = RECORDING; record_step(1, "state=viewing\\nstandard=1\\n");
    assert(g_every && record_press(BY_RC, 0) == 1 && M.state == STOPPING);
    record_step(1, "state=viewing\\nstandard=1\\n");
    assert(g_every);
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=1\\n");
    assert(!g_every && g_gives == 2);
    /* the panel leaves the camera's rate while recording: back at once */
    assert(record_press(BY_RC, 0) == 1 && g_every);
    M.state = RECORDING; record_panel_locked(0); record_step(1, "state=viewing\\nstandard=1\\n");
    assert(!g_every);
    M.state = IDLE; record_step(1, "state=viewing\\nstandard=1\\n");
    /* analog off, also while DJI still records */
    record_panel_locked(1);
    assert(record_press(BY_RC, 0) == 1 && g_every);
    M.state = RECORDING; record_step(0, "");
    assert(!g_every);
    /* the recorder refuses the camera's rate: DJI's capture stays as it is */
    M.state = IDLE; record_step(0, ""); record_step(1, "state=viewing\\nstandard=1\\n");
    M.set_fails = -1;
    assert(record_press(BY_RC, 0) == 1 && !g_every);
    return 0;
}}
""",
        encoding="utf-8",
    )

    _compile_and_run(src, exe, [stubs, NATIVE_UI, SDK_DIR], extra_flags=["-lm"])


def test_the_recorder_sees_the_standard_in_the_status_file(tmp_path):
    """entry.c reads the head of analog.status only. The standard stood kilobytes further on, so
    the camera's rate was never set and DJI's own (about 30 fps) stayed."""
    entry = (NATIVE_UI / "entry.c").read_text(encoding="utf-8")
    size = int(re.search(r"std_status\[(\d+)\]", entry)[1])
    daemon = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    body = daemon[daemon.index("static void write_status(void)\n{"):]
    body = body[:body.index("\n}\n")]
    assert body.count('"\\nstandard="') == 1
    head = body[body.index('p_str(p, "mode=")'):body.index('"\\nstandard="')]
    # all that can stand before it, every alternative added up
    longest = sum(len(text.replace("\\n", "\n")) for text in re.findall(r'"([^"]*)"', head))
    assert "p_u64" not in head and "p_hex" not in head and "for (" not in head
    assert longest + len("\nstandard=1\n") < size - 1, longest
