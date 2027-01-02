/* The flight log against a card in a directory: argv[1] holds mounts, card/, status and dvr.rec. */
#define _GNU_SOURCE
#include "flight_log.h"

static char g_dir[200];
static const char *at(const char *name)
{
    static char p[4][300];
    static int i;
    i = (i + 1) % 4;
    snprintf(p[i], sizeof p[i], "%s/%s", g_dir, name);
    return p[i];
}

static void put(const char *name, const char *text)
{
    char tmp[300];
    snprintf(tmp, sizeof tmp, "%s", at("tmp"));
    FILE *f = fopen(tmp, "w");
    fputs(text, f);
    fclose(f);
    rename(tmp, at(name));
}

static void mounts(const char *line)
{
    char t[600];
    snprintf(t, sizeof t, "tmpfs /dev tmpfs rw 0 0\n/dev/block/by-name/dji %s vfat rw 0 0\n%s", at("internal"), line);
    put("mounts", t);
}

static const char *g_picture = "auto";

static void run(int fd, int ticks, struct fl_sample s)
{
    for (int i = 0; i < ticks; i++) {
        if (i % 10 == 0) {
            char t[500];
            snprintf(t, sizeof t, "mode=analog\nstandard=1\ngain_mode=auto\ngain_db=stock\npq_snr_cdb=2150\nst_clicks=340\n"
                     "st_fields=60\nst_drops=2\nst_req_err=0\nrx_to_publish_us=900\nbw_mhz=10\nbw_cfg_mhz=10\n"
                     "sampling_requested=0\ndecode_width=960\npicture=%s\n", g_picture);
            put("status", t);
        }
        flight_log_sample(fd, at("dvr.rec"), &s);
        usleep(100000);
    }
}

/* A card that held the log up: all samples of 30 s are read at once, after 0003 stopped and 0004 began. */
static void held_up(struct fl_sample s)
{
    static struct fl_log l;
    char t[64];
    int sv[2];
    const int64_t t0 = fl_ms(CLOCK_MONOTONIC) - 30000;
    snprintf(l.status_path, sizeof l.status_path, "%s", at("none"));
    snprintf(l.dvr_path, sizeof l.dvr_path, "%s", at("dvr.rec"));
    if (socketpair(AF_UNIX, SOCK_SEQPACKET, 0, sv)) exit(3);
    snprintf(t, sizeof t, "%lld\n", (long long)t0 + 20000);
    put("dvr.rec", t);
    for (int i = 0; i < 30; i++) {
        s.at_ms = t0 + i * 1000;
        s.rec_ms = i >= 20 ? t0 + 20000 : i >= 2 && i < 15 ? t0 + 2000 : 0;
        s.lock = i != 12 && i != 25;
        s.mhz = i < 17 ? 5806 : 5843;
        if (send(sv[0], &s, sizeof s, 0) != (ssize_t)sizeof s) exit(4);
    }
    close(sv[0]);
    fl_run(&l, sv[1]);
    close(sv[1]);
}

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    snprintf(g_dir, sizeof g_dir, "%s", argv[1]);
    if (chdir(g_dir)) return 2;
    char card[400], t[64];
    snprintf(card, sizeof card, "/dev/block/vold/public:179,1 %s vfat rw,dirsync 0 0\n", at("card"));
    struct fl_sample s = { .mhz = 5806, .dbm = -60, .lock = 1, .std = 1, .shown = 58, .phaselock = 1, .lost = { 0, 7 }, .ant = { 255, 10, 20, 30 }, .channel = "R5" };

    if (argc > 2 && !strcmp(argv[2], "late")) {     /* a card with 0007 goes in while analog runs, then 0008 is recorded */
        mounts("");
        const int late = flight_log_start(at("status"), at("dvr.rec"), "");
        run(late, 5, s);
        mounts(card);
        run(late, 55, s);
        snprintf(t, sizeof t, "%lld\n", (long long)fl_ms(CLOCK_MONOTONIC));
        put("dvr.rec", t);
        run(late, 3, s);
        put("card/DCIM/100MEDIA/DJI_0008.MOV", "x");
        run(late, 15, s);
        close(late);
        usleep(400000);
        return 0;
    }
    if (argc > 2) {
        mounts(card);
        held_up(s);
        return 0;
    }

    /* no card: nothing is written anywhere */
    mounts("");
    int fd = flight_log_start(at("status"), at("dvr.rec"), "raven=v1 smooth=1");
    run(fd, 5, s);
    close(fd);
    usleep(400000);

    mounts(card);
    fd = flight_log_start(at("status"), at("dvr.rec"), "raven=v1 smooth=1");
    run(fd, 12, s);
    snprintf(t, sizeof t, "%lld\n", (long long)fl_ms(CLOCK_MONOTONIC));
    put("dvr.rec", t);
    run(fd, 3, s);
    put("card/DCIM/100MEDIA/DJI_0002.MOV", "x");   /* appears a little later */
    run(fd, 14, s);
    s.lock = 0; s.dbm = -90; run(fd, 3, s);
    s.lock = 1; s.dbm = -60; s.lost[2] = 1; g_picture = "sharp"; run(fd, 12, s);
    unlink(at("dvr.rec"));
    run(fd, 3, s);
    s.mhz = 5843; memcpy(s.channel, "R6", 3);
    run(fd, 3, s);
    close(fd);
    usleep(400000);
    flight_log_sample(fd, at("dvr.rec"), &s);      /* a closed log does no harm */
    return 0;
}
