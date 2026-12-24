"""The DVR's full capture rate (native_ui/dvr_full_rate.h) against a stand-in for DJI's service.

The library is a small aarch64 one with the same symbols and the same instructions; a child process
plays dji_media_server: it maps that library and keeps a capture object on its heap."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
NATIVE_UI = ROOT / "tinkerglass" / "twotoz_analog" / "native_ui"

LIB = """
.text
.globl _ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv
.type _ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv, %function
_ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv:
    ldr w8, [x2, #12]
    cmp w8, #3
    b.le 1f
    mov w0, #1
    ret
1:  str w8, [x19, #STORED]
    ret
.size _ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv, . - _ZN3dji12LcdcWBSource9setConfigE13OMX_INDEXTYPEPv
.globl _ZN3dji12LcdcWBSource17frameProducerLoopEv
.type _ZN3dji12LcdcWBSource17frameProducerLoopEv, %function
_ZN3dji12LcdcWBSource17frameProducerLoopEv:
    ldr w8, [x19, #0x254]
    ldr w8, [x19, #READ]
    cmp w8, #3
    b.eq 2f
    cmp w8, #1
    b.ne 2f
    nop
2:  ret
.size _ZN3dji12LcdcWBSource17frameProducerLoopEv, . - _ZN3dji12LcdcWBSource17frameProducerLoopEv
.data
.balign 16
.globl _ZTVN3dji12LcdcWBSourceE
.type _ZTVN3dji12LcdcWBSourceE, %object
_ZTVN3dji12LcdcWBSourceE:
    .fill 22, 8, 0
.size _ZTVN3dji12LcdcWBSourceE, 176
"""

MAIN = """
#undef NDEBUG
#include <assert.h>
#include <signal.h>
#include <sys/wait.h>
#include "dvr_full_rate.h"

int main(int argc, char **argv)
{
    uint64_t vt = 0; uint32_t off = 0;
    assert(argc == 3);
    if (dvr_wb_library(argv[1], &vt, &off)) return 3;
    assert(off == 0x270 && vt);

    int up[2], go[2];
    assert(!pipe(up) && !pipe(go));
    pid_t pid = fork();
    if (!pid) {
        close(go[1]); close(up[0]);
        int fd = open(argv[1], O_RDONLY);
        uint8_t *lib = mmap(NULL, 4096, PROT_READ, MAP_PRIVATE, fd, 0);
        uint8_t *o[2];
        for (int i = 0; i < 2; i++) {
            o[i] = calloc(1, 0x2a0);
            *(uint32_t *)(o[i] + 0x270) = 1;
        }
        *(uint64_t *)o[0] = (uint64_t)(uintptr_t)lib + vt + 16;
        for (char c = 0;;) {
            uint32_t v = *(volatile uint32_t *)(o[0] + 0x270);
            assert(write(up[1], &v, 4) == 4);
            if (read(go[0], &c, 1) != 1) _exit(0);
            if (c == 'd') *(volatile uint32_t *)(o[0] + 0x270) = 1;                       /* DJI again */
            if (c == '2') *(volatile uint64_t *)o[1] = *(uint64_t *)o[0];               /* a second one */
            if (c == 'x') *(volatile uint64_t *)o[0] = *(volatile uint64_t *)o[1] = 0;   /* destroyed */
        }
    }
    close(up[1]); close(go[0]);
    uint32_t v;
#define SEES(want) do { assert(read(up[0], &v, 4) == 4); assert(v == (want)); } while (0)
#define TELL(c) assert(write(go[1], c, 1) == 1)
    const char *lib = strrchr(argv[1], '/') + 1, *why = "";
    struct dvr_wb w = { .fd = -1 };
    SEES(1);
    assert(dvr_wb_find(&w, pid, "other.so", vt, off, &why) == -1 && w.fd == -1);
    assert(dvr_wb_find(&w, pid, lib, vt, off, &why) == 0);
    assert(dvr_wb_set(&w, 0) == 0);                       /* nothing lent, nothing written */
    TELL("."); SEES(1);
    assert(dvr_wb_set(&w, 1) == 1 && dvr_wb_set(&w, 1) == 0);
    TELL("."); SEES(0);
    TELL("d"); SEES(1);
    assert(dvr_wb_set(&w, 1) == 1);
    TELL("."); SEES(0);
    assert(dvr_wb_set(&w, 0) == 1 && dvr_wb_set(&w, 0) == 0);
    TELL("."); SEES(1);
    struct dvr_wb two = { .fd = -1 };
    TELL("2"); SEES(1);
    assert(dvr_wb_find(&two, pid, lib, vt, off, &why) == -1);   /* not sure which: leave both */
    TELL("x"); SEES(1);
    assert(dvr_wb_set(&w, 1) == -1 && w.fd == -1);        /* the object is gone: no write */
    TELL("."); SEES(1);
    assert(dvr_wb_find(&w, pid, lib, vt, off, &why) == -1);
    close(go[1]); waitpid(pid, NULL, 0);
    return 0;
}
"""


def _zig(*args):
    done = subprocess.run([sys.executable, "-m", "ziglang", "cc", *map(str, args)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="needs /proc/<pid>/mem")
def test_full_capture_rate_is_lent_and_given_back(tmp_path):
    exe = tmp_path / "full_rate"
    (tmp_path / "main.c").write_text(MAIN, encoding="utf-8")
    _zig("-O2", "-Wall", "-Wextra", "-Werror", f"-I{NATIVE_UI}", tmp_path / "main.c", "-o", exe)
    # the second library reads another word than it stores: not understood, so nothing is touched
    for read, code in (("0x270", 0), ("0x274", 3)):
        (tmp_path / "lib.S").write_text(LIB.replace("STORED", "0x270").replace("READ", read), encoding="utf-8")
        lib = tmp_path / "libOmxLcdcWBSource.so"
        _zig("-target", "aarch64-linux-gnu", "-shared", "-nostdlib", tmp_path / "lib.S", "-o", lib)
        run = subprocess.run([exe, lib, "x"], capture_output=True, text=True, timeout=30)
        assert run.returncode == code, run.stderr
