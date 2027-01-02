/* record.c with a stand-in recorder: one recording from press to press, then its file gets its times.
 * argv: folder with DCIM and new.mov, standard, panel locked, seconds between the presses,
 * and anything more: the card was changed after the last look */
#include <assert.h>
#include <stdarg.h>
#include <stdlib.h>
#include <unistd.h>

#include "record.c"
#include "movtime.c"

int stock_ui_analog(void) { return 1; }
int capture_full(int on) { (void)on; return CAPTURE_OK; }
static int __system_property_get(const char *k, char *v) { (void)k; v[0] = 0; return 0; }

static int g_state = IDLE;
static uint8_t g_mgr[64];
static void *g_instance = g_mgr;
static void *get(void) { return g_mgr; }
static int start(void *rm) { (void)rm; g_state = STARTING; return 0; }
static int stop(void *rm) { (void)rm; g_state = STOPPING; return 0; }
static int now_state(void *rm) { (void)rm; return g_state; }
static void log_line(char level, const char *comp, const char *fmt, ...)
{
    va_list ap;
    (void)level; (void)comp;
    va_start(ap, fmt); vprintf(fmt, ap); va_end(ap);
    putchar('\n');
}

int main(int argc, char **argv)
{
    char dcim[300], from[300], to[400], status[32];
    if (argc < 5) return 2;
    const tg_host host = { .mod_id = "twotoz_analog", .log = log_line };
    H = &host;
    snprintf(dcim, sizeof dcim, "%s/DCIM", argv[1]);
    snprintf(from, sizeof from, "%s/new.mov", argv[1]);
    snprintf(to, sizeof to, "%s/100MEDIA/DJI_0002.MOV", dcim);
    snprintf(status, sizeof status, "mode=analog\nstandard=%s\n", argv[2]);
    g_dcim = dcim;
    R.get = get; R.start = start; R.stop = stop; R.state = now_state; R.instance = &g_instance;

    record_panel_locked(atoi(argv[3]));
    record_step(1, status);
    assert(!strcmp(T.last, "100MEDIA/DJI_0001.MOV"));
    if (argc > 5) T.last[0] = 0;
    assert(record_press(BY_RC, 0) == 1 && T.armed);
    record_step(1, status);
    g_state = RECORDING;
    for (int i = 0; i < 4; i++) record_step(1, status);
    assert(record_press(BY_RC, 0) == 1 && T.t1);
    T.t0 = T.t1 - (int64_t)(atof(argv[4]) * 1e9);
    record_step(0, "");                         /* STOPPING, and analog left at once */

    g_state = IDLE;
    FILE *f = fopen(to, "w");                   /* not finished by DJI: no moov yet */
    fwrite("\0\0\0\x10mdat01234567", 1, 16, f);
    fclose(f);
    record_step(0, "");
    assert(T.armed);
    char cmd[800];
    snprintf(cmd, sizeof cmd, "cp %s %s", from, to);
    assert(system(cmd) == 0);
    record_step(0, "");
    assert(!T.armed);
    record_step(1, status);                     /* analog again: this one is not the next recording's */
    assert(!strcmp(T.last, "100MEDIA/DJI_0002.MOV"));
    return 0;
}
