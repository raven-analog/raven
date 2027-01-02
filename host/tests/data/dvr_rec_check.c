/* entry.c with a stand-in recorder and viewer: argv[1] gets dvr.rec. */
#include <assert.h>

#include "entry.c"

static int g_rolling;
int record_rolling(void) { return g_rolling; }
void record_step(int analog, const char *status) { (void)analog; (void)status; }
void record_panel_locked(int locked) { (void)locked; }
void stock_ui_set(int analog, int connecting, const char *message) { (void)analog; (void)connecting; (void)message; }
int stock_ui_flying(void) { return 0; }
int stock_ui_analog(void) { return 0; }

static long long started(void)
{
    char t[32] = "";
    return read_file(g_dvr, t, sizeof t) > 0 ? atoll(t) : 0;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    snprintf(g_dvr, sizeof g_dvr, "%s/dvr.rec", argv[1]);
    snprintf(g_lock, sizeof g_lock, "%s/view.lock", argv[1]);
    close(open(g_dvr, O_WRONLY | O_CREAT, 0644));
    stock_ui_step();
    assert(access(g_dvr, F_OK));            /* what an earlier run left is gone */

    g_rolling = 1;                          /* DJI records, without analog */
    stock_ui_step();
    const long long at = started();
    assert(at > 0);
    usleep(50000);
    int fd = open(g_lock, O_RDWR | O_CREAT, 0644);
    assert(!flock(fd, LOCK_EX) && view_runs());
    stock_ui_step();
    assert(started() == at);                /* analog starts */
    close(fd);
    assert(!view_runs());
    stock_ui_step();
    assert(started() == at);                /* and ends */
    g_rolling = 0;
    stock_ui_step();
    assert(access(g_dvr, F_OK));

    usleep(20000);
    g_rolling = 1;
    stock_ui_step();
    assert(started() > at);                 /* the next one */
    return 0;
}
