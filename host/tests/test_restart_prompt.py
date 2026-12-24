"""The restart question of Receiver > Experimental, and the viewer's restart of itself."""

from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "tinkerglass" / "twotoz_analog"
RUNTIME = ROOT / "standalone" / "runtime"


def _run(tmp_path, source, *extra):
    src, exe = tmp_path / "t.c", tmp_path / "t.exe"
    src.write_text(source, encoding="utf-8")
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O1", "-UNDEBUG", "-D_GNU_SOURCE", f"-I{MOD}", f"-I{MOD / 'ui'}",
           f"-I{ROOT / 's2'}", f"-I{RUNTIME / 'lib' / 'ui'}", f"-I{RUNTIME / 'sdk'}",
           str(src), *map(str, extra), "-o", str(exe)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    res = subprocess.run([str(exe)], capture_output=True, text=True, cwd=tmp_path, timeout=30)
    assert res.returncode == 0, res.stdout + res.stderr


def test_session_comparison(tmp_path):
    _run(tmp_path, r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "analog_conf.h"
int main(void) {
    rk_conf_t a, b;
    rk_conf_parse(&a, "rf_bw=20\n"); a.rf_bw = 1; a.decode_width = 640; b = a;
    assert(rk_session_same(&a, &b));
    assert(!a.smooth_scaling);
    b.smooth_scaling = 1; b.decode_width = 960;
    assert(!rk_session_same(&a, &b));
#ifdef _WIN32
    _putenv_s("TG_DATA_DIR", ".");
#else
    setenv("TG_DATA_DIR", ".", 1);
#endif
    assert(!rk_conf_save(&b) && !rk_conf_load(&b) && b.smooth_scaling && b.decode_width == 960);
    b = a;
    /* these work at once */
    b.usb_kib = 8; b.margin_us = 800; b.lock_ppm = 300; b.std = 2; b.channel = 4;
    assert(rk_session_same(&a, &b));
    b = a; b.decode_width = 800; assert(!rk_session_same(&a, &b));
    b = a; b.deinterlace = 1; assert(!rk_session_same(&a, &b));
    b = a; b.sampling = 2; assert(!rk_session_same(&a, &b));
    /* High and Full don't run at 10 MHz */
    a.rf_bw = b.rf_bw = 0; assert(rk_session_same(&a, &b));
    /* the saver only counts where it changes something */
    a.rf_bw = 1; a.sampling = 2; a.decode_width = 1024; b = a;
    b.hires_saver = RK_HIRES_BOTH; assert(rk_session_same(&a, &b));
    a.decode_width = b.decode_width = 1280; b.hires_saver = RK_HIRES_CAP; assert(rk_session_same(&a, &b));
    b.hires_saver = RK_HIRES_COLOUR; assert(!rk_session_same(&a, &b));
    a.decode_width = b.decode_width = 1600; b.hires_saver = RK_HIRES_CAP; assert(!rk_session_same(&a, &b));
    return 0;
}
""")


def _function(text, start):
    begin = text.index(start)
    return text[begin:text.index("\n}\n", begin) + 3]


def test_menu_asks_and_restarts(tmp_path):
    menu = (MOD / "raven_menu.h").read_text(encoding="utf-8")
    struct = _function(menu, "struct view_menu {").replace("\n}\n", "\n")
    screens = re.search(r"^enum \{ VM_SCR_MENU.*$", menu, re.M)[0]
    keys = re.search(r"^enum vm_key .*$", menu, re.M)[0]
    exp = _function(menu, "static void vm_exp_key(")
    leave = _function(menu, "static void vm_key(").split("    if (vm->screen >= VM_SCR_RX)")[0] + "}\n"
    fields = ("int screen, exp_sel, open, dirty, confirm_exit, want_exit, can_restart, want_restart;"
              " rk_conf_t conf, running; raven_model m;")
    for name in ("can_restart", "want_restart", "running"):
        assert name in struct
    _run(tmp_path, r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "analog_conf.h"
#include "tg_ui.h"
#include "raven_ui.h"
""" + keys + "\n" + screens + "\nstruct view_menu { " + fields + r""" };
#define rk_conf_save(c) ((void)(c), 0)
static void vm_log(const char *s) { (void)s; }
static void vm_rx_send(const char *s) { (void)s; }
static void vm_open(struct view_menu *vm) { vm->open = 1; }
static void vm_close(struct view_menu *vm) { vm->open = 0; vm->screen = VM_SCR_MENU; }
""" + exp + leave + r"""
static struct view_menu fresh(void) {
    struct view_menu vm; memset(&vm, 0, sizeof vm);
    rk_conf_parse(&vm.conf, ""); vm.conf.decode_width = 640;   /* not the Detail preset */
    vm.running = vm.conf; vm.can_restart = 1;
    vm.m.decode_width = vm.conf.decode_width; vm.open = 1; vm.screen = VM_SCR_EXP;
    return vm;
}
int main(void) {
    struct view_menu vm = fresh();
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RX);                 /* nothing changed */

    vm = fresh(); vm.exp_sel = RAVEN_EXP_SMOOTH; vm_exp_key(&vm, VM_OK);
    assert(vm.m.smooth_scaling && vm.conf.smooth_scaling && !vm.conf.deinterlace);
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RESTART);

    vm = fresh(); vm.exp_sel = RAVEN_EXP_RESOLUTION;
    vm.m.decode_width = vm.conf.decode_width = 800;
    vm_exp_key(&vm, VM_RIGHT);
    assert(vm.m.decode_width == 960 && rk_session_width(&vm.conf) == 960 && !vm.conf.sampling);
    vm.exp_sel = RAVEN_EXP_SMOOTH; vm_exp_key(&vm, VM_OK);
    vm.exp_sel = RAVEN_EXP_DEINTERLACE; vm_exp_key(&vm, VM_RIGHT);
    assert(!vm.conf.smooth_scaling && !vm.conf.deinterlace); /* preset preserves both preferences */
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RESTART);
    vm.screen = VM_SCR_EXP; vm.exp_sel = RAVEN_EXP_RESOLUTION;
    vm_exp_key(&vm, VM_LEFT); assert(vm.m.decode_width == 800);
    vm_exp_key(&vm, VM_RIGHT); vm.exp_sel = RAVEN_EXP_SAMPLING; vm_exp_key(&vm, VM_RIGHT);
    vm.exp_sel = RAVEN_EXP_SMOOTH; vm_exp_key(&vm, VM_OK);
    assert(vm.m.decode_width == 960 && vm.conf.sampling == 1 && vm.conf.smooth_scaling);

    /* 960 at High or Full is not a choice for Detail: Standard and 10 MHz then run 800 */
    for (int full = 0; full <= 1; ++full) {
        vm = fresh(); vm.exp_sel = RAVEN_EXP_SAMPLING;
        vm.m.sampling = vm.conf.sampling = 1 + full;
        vm.m.decode_width = vm.conf.decode_width = 960;
        assert(rk_session_width(&vm.conf) == 960);
        vm.conf.rf_bw = 0; assert(rk_session_width(&vm.conf) == 800); vm.conf.rf_bw = 1;
        vm_exp_key(&vm, full ? VM_RIGHT : VM_LEFT);
        assert(!vm.conf.sampling && vm.m.decode_width == 800 && vm.conf.decode_width == 800);
    }
    /* but at 10 MHz it can be chosen, whatever sampling is saved for 20 MHz */
    vm = fresh(); vm.exp_sel = RAVEN_EXP_RESOLUTION;
    vm.conf.rf_bw = vm.m.rf_bw = 0; vm.conf.sampling = 1; vm.m.sampling = 0;
    vm.m.decode_width = vm.conf.decode_width = 800;
    vm_exp_key(&vm, VM_RIGHT);
    assert(vm.m.decode_width == 960 && rk_session_width(&vm.conf) == 960);

    vm = fresh(); vm.exp_sel = RAVEN_EXP_USB_KIB; vm_exp_key(&vm, VM_RIGHT);
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RX);                 /* works at once */

    vm = fresh(); vm.exp_sel = RAVEN_EXP_RESOLUTION; vm_exp_key(&vm, VM_RIGHT);
    assert(vm.screen == VM_SCR_EXP);                                          /* not at every step */
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RESTART && !vm.confirm_exit);
    vm_key(&vm, VM_OK); assert(vm.screen == VM_SCR_RX && vm.open && !vm.want_restart);   /* Later */

    vm.screen = VM_SCR_EXP; vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RESTART);
    vm_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RX && !vm.want_restart);

    vm.screen = VM_SCR_EXP; vm_exp_key(&vm, VM_BACK);
    vm_key(&vm, VM_DOWN); vm_key(&vm, VM_OK);
    assert(vm.want_restart && !vm.want_exit && !vm.open);

    vm = fresh(); vm.exp_sel = RAVEN_EXP_DEINTERLACE;                         /* there and back */
    vm_exp_key(&vm, VM_RIGHT); vm_exp_key(&vm, VM_LEFT);
    vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RX);

    vm = fresh(); vm.can_restart = 0; vm.exp_sel = RAVEN_EXP_DEINTERLACE;     /* the channels app */
    vm_exp_key(&vm, VM_RIGHT); vm_exp_key(&vm, VM_BACK); assert(vm.screen == VM_SCR_RX);

    vm = fresh(); vm.screen = VM_SCR_LEAVE; vm.confirm_exit = 1;
    vm_key(&vm, VM_OK); assert(vm.want_exit && !vm.want_restart);
    return 0;
}
""")


@pytest.mark.skipif(sys.platform != "linux", reason="exec and flock as on the goggles")
def test_restart_keeps_the_view_lock(tmp_path):
    view = (MOD / "analog_view.c").read_text(encoding="utf-8")
    _run(tmp_path, r"""
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>
""" + _function(view, "static void restart_view(") + r"""
int main(int argc, char **argv) {
    if (argc == 1) {
        int lock = open("view.lock", O_RDWR | O_CREAT | O_CLOEXEC, 0644);
        assert(lock >= 3 && flock(lock, LOCK_EX | LOCK_NB) == 0);
        assert(dup2(lock, 40) == 40);      /* any other file: must not stay open */
        restart_view(lock, 5800);
        return 2;
    }
    assert(argc == 6 && !strcmp(argv[1], "--video0") && !strcmp(argv[2], "--lock-fd"));
    assert(!strcmp(argv[4], "--freq") && !strcmp(argv[5], "5800"));
    int lock = atoi(argv[3]);
    assert(fcntl(lock, F_GETFD) == 0 && fcntl(40, F_GETFD) < 0);
    int other = open("view.lock", O_RDWR);
    assert(flock(other, LOCK_SH | LOCK_NB) < 0);
    assert(close(lock) == 0 && flock(other, LOCK_SH | LOCK_NB) == 0);
    return 0;
}
""")


def test_viewer_restart_path():
    view = (MOD / "analog_view.c").read_text(encoding="utf-8")
    end = view.index("    stop_jit_mode(&jit);\n    stop_beam_mode(&beam);\n#ifndef RK_NO_RAVEN_MENU\n    vm_close_all")
    tail = view[end:]
    # the radio and the display are back to stock before the restart; a stop request wins
    order = ["v0_close_plane();", "stop_menu_receiver(start)", "int stop = stop_requested();",
             "if (restart && !stop && !*failure)", "restart_view(lock_fd, freq);", "close(lock_fd);"]
    at = [tail.index(s) for s in order]
    assert at == sorted(at)
    assert "if (!restarted) (void)stop_requested();" in view
