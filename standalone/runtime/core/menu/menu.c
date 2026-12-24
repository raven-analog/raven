/*
 * core.menu, launch-only — starts Raven's apps for the Analog entry, adds nothing to DJI's menus.
 *
 * Derived from tinkerglass' device/core/menu/menu.c (commit 8c953eb, AGPL-3.0-or-later,
 * Copyright Zuim and contributors; based on natartos' menu framework, Copyright grom-labs).
 * Raven's standalone runtime keeps only the app launcher: the `menu` file lists the apps by entry
 * id, and a line "<entry id or mod id> [extra args...]" in run/menu/launch.req starts that app
 * exactly as tinkerglass' menu tap does: fork/exec (no shell), in its own session, without our
 * LD_PRELOAD, with TG_MOD_ID / TG_RUN_DIR / TG_DATA_DIR / TG_CONFIG_FILE / TG_RUN_ROOT set, in the
 * UI's SELinux domain. The More-menu injection (MxBindableAbstractMenu_Reload) is gone: the only
 * thing Raven adds to DJI's menus is Analog in Select Aircraft (the mod's own preload).
 *
 *   menu file line: <id>\t<priority>\t<label>\t<subtitle>\t<icon>\t<run>\t<args>
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "tg.h"

TG_MOD("core.menu");

#define MAX_SLOTS 32
#define MAX_ARGS 16

static const tg_host *H;

typedef struct {
    char id[64], run[256], mod[64];
    char args[MAX_ARGS][64];
    int nargs;
} slot_t;

static slot_t g_slots[MAX_SLOTS];
static int g_nslots;
static char **g_app_env;
static char g_launch_req[300];

/* Parse the generated menu file. Malformed lines are skipped and logged. */
static void load_menu_file(void) {
    char path[300];
    snprintf(path, sizeof path, "%s/%s", TG_PATH_CURRENT, TG_FILE_MENU);
    FILE *f = fopen(path, "re");
    if (!f) return;
    char line[1024];
    while (fgets(line, sizeof line, f) && g_nslots < MAX_SLOTS) {
        line[strcspn(line, "\n")] = 0;
        char *field[7], *p = line;
        int nf = 0;
        /* strsep keeps empty fields (subtitle/icon may be empty) */
        while (nf < 7 && (field[nf] = strsep(&p, "\t"))) nf++;
        if (nf < 7 || !field[0][0] || !field[5][0] || strstr(field[5], "..")) {
            if (line[0]) TG_LOG(H, TG_WARN, "menu: bad line skipped");
            continue;
        }
        slot_t *s = &g_slots[g_nslots++];
        memset(s, 0, sizeof *s);
        snprintf(s->id, sizeof s->id, "%s", field[0]);
        snprintf(s->run, sizeof s->run, "%s/%s", TG_PATH_CURRENT, field[5]);
        /* mod id: the part of the entry id before the last '.' */
        snprintf(s->mod, sizeof s->mod, "%s", field[0]);
        char *dot = strrchr(s->mod, '.');
        if (dot) *dot = 0;
        char *as = NULL;
        for (char *a = strtok_r(field[6], " ", &as); a && s->nargs < MAX_ARGS; a = strtok_r(NULL, " ", &as))
            snprintf(s->args[s->nargs++], sizeof s->args[0], "%s", a);
    }
    fclose(f);
    TG_LOG(H, TG_INFO, "%d app%s to launch", g_nslots, g_nslots == 1 ? "" : "s");
}

/* Environment for apps: ours minus LD_PRELOAD and TG_*, built once. */
static void build_app_env(void) {
    extern char **environ;
    int n = 0;
    while (environ[n]) n++;
    g_app_env = calloc((size_t)n + 1, sizeof(char *));
    if (!g_app_env) return;
    int k = 0;
    for (int i = 0; i < n; i++)
        if (strncmp(environ[i], "LD_PRELOAD=", 11) && strncmp(environ[i], "TG_", 3)) g_app_env[k++] = environ[i];
}

static void launch(const slot_t *s) {
    char run_dir[256], data_dir[256], cfg[256];
    H->path(TG_PATH_KIND_RUN, s->mod, run_dir, sizeof run_dir);
    H->path(TG_PATH_KIND_DATA, s->mod, data_dir, sizeof data_dir);
    H->path(TG_PATH_KIND_CONFIG, s->mod, cfg, sizeof cfg);
    char e_mod[96], e_run[300], e_data[300], e_cfg[300], e_root[300];
    snprintf(e_mod, sizeof e_mod, "TG_MOD_ID=%s", s->mod);
    snprintf(e_run, sizeof e_run, "TG_RUN_DIR=%s", run_dir);
    snprintf(e_data, sizeof e_data, "TG_DATA_DIR=%s", data_dir);
    snprintf(e_cfg, sizeof e_cfg, "TG_CONFIG_FILE=%s", cfg);
    snprintf(e_root, sizeof e_root, "TG_RUN_ROOT=%s", TG_PATH_RUN);

    int nbase = 0;
    while (g_app_env && g_app_env[nbase]) nbase++;
    char **envp = calloc((size_t)nbase + 6, sizeof(char *));
    char *argv[MAX_ARGS + 2];
    if (!envp) return;
    for (int i = 0; i < nbase; i++) envp[i] = g_app_env[i];
    envp[nbase] = e_mod; envp[nbase + 1] = e_run; envp[nbase + 2] = e_data;
    envp[nbase + 3] = e_cfg; envp[nbase + 4] = e_root;
    argv[0] = (char *)s->run;
    for (int i = 0; i < s->nargs; i++) argv[i + 1] = (char *)s->args[i];
    argv[s->nargs + 1] = NULL;

    TG_LOG(H, TG_INFO, "starting %s", s->run);
    pid_t pid = fork();
    if (pid == 0) {
        /* child: double fork so the app is not our child; only exec-safe calls */
        if (fork() != 0) _exit(0);
        setsid();
        int nul = open("/dev/null", O_RDWR);
        if (nul >= 0) { dup2(nul, 0); dup2(nul, 1); dup2(nul, 2); }
        execve(s->run, argv, envp);
        _exit(127);
    }
    if (pid > 0) waitpid(pid, NULL, 0);
    else TG_LOG(H, TG_ERROR, "fork failed: %s", strerror(errno));
    free(envp);
}

static void launch_request(char *line) {
    line[strcspn(line, "\r\n")] = 0;
    char *save = NULL, *name = strtok_r(line, " ", &save);
    if (!name) return;
    slot_t *s = NULL;
    for (int i = 0; i < g_nslots && !s; i++) if (!strcmp(g_slots[i].id, name)) s = &g_slots[i];
    for (int i = 0; i < g_nslots && !s; i++) if (!strcmp(g_slots[i].mod, name)) s = &g_slots[i];
    if (!s) { TG_LOG(H, TG_WARN, "launch request: no app entry \"%s\"", name); return; }
    static slot_t c;                 /* only this thread launches */
    c = *s;
    for (char *a = strtok_r(NULL, " ", &save); a && c.nargs < MAX_ARGS; a = strtok_r(NULL, " ", &save))
        snprintf(c.args[c.nargs++], sizeof c.args[0], "%s", a);
    TG_LOG(H, TG_INFO, "launch request: %s (%d arg%s)", c.id, c.nargs, c.nargs == 1 ? "" : "s");
    launch(&c);
}

static void *launch_worker(void *arg) {
    (void)arg;
    for (;;) {
        usleep(100 * 1000);
        int fd = open(g_launch_req, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        char line[512];
        ssize_t n = read(fd, line, sizeof line - 1);
        close(fd);
        unlink(g_launch_req);
        if (n <= 0) continue;
        line[n] = 0;
        launch_request(line);
    }
    return NULL;
}

__attribute__((visibility("default")))
int tg_mod_init(const tg_host *host) {
    H = host;
    build_app_env();
    load_menu_file();
    char run[256];
    if (H->path(TG_PATH_KIND_RUN, NULL, run, sizeof run) < 0) { TG_LOG(H, TG_ERROR, "no run dir: apps cannot start"); return 0; }
    /* `run` is this module's run dir (run/menu/); the contract's name is relative to run/ and
     * starts with "menu/" */
    snprintf(g_launch_req, sizeof g_launch_req, "%s/%s", run, strchr(TG_FILE_LAUNCH_REQ, '/') + 1);
    unlink(g_launch_req);        /* a request from before this UI is stale */
    pthread_t t;
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    int r = pthread_create(&t, &a, launch_worker, NULL);
    pthread_attr_destroy(&a);
    if (r != 0) TG_LOG(H, TG_ERROR, "no launch thread");
    return 0;
}
