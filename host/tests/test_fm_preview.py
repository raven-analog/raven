"""Host tests for the pre-sync receiver preview and current lock status."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def test_fm_preview_and_lock_loss(tmp_path):
    src = tmp_path / "preview.c"
    src.write_text(r"""
#include <assert.h>
#include "rk_fm_preview.h"
#include "rk_cvbs_demod.c"
static struct rk_fm_preview p;
static struct rk_nv12_pixels px;
static uint8_t block[8192];

static void fill(unsigned epoch, unsigned t) {
    for (unsigned i = 0; i < 29; ++i)
        rk_preview_feed(&p, block, sizeof block, epoch, t + 500 * i, 0);
    assert(rk_preview_ready(&p));
}
int main(void) {
    block[0] = 128; block[1] = 0; block[2] = 127;
    rk_preview_feed(&p, block, 3, 1, 0, 0);
    assert(!rk_preview_take(&p, &px, 1, 5));
    fill(2, 1000);
    rk_preview_feed(&p, block + 1, 1, 2, 17000, 0);
    assert(rk_preview_take(&p, &px, 2, 18000));
    assert(px.y[0] == 16 && px.y[1] == 126 && px.y[2] == 235);
    assert(px.y[8192] == 16 && px.y[sizeof(p.y)-1] == 126);
    for (unsigned i = 0; i < sizeof(px.uv); ++i) assert(px.uv[i] == 128);
    assert(px.y[sizeof(p.y)] == 0); /* never expand the preview into the wide field tail */
    assert(!rk_preview_take(&p, &px, 2, 19000));
    fill(2, 20000);
    assert(!rk_preview_take(&p, &px, 3, 35000));
    fill(3, 40000);
    assert(!rk_preview_take(&p, &px, 3, 150000));
    rk_preview_feed(&p, block, 7, 3, 151000, 0);
    rk_preview_feed(&p, block, 2, 3, 152000, 1);
    assert(p.used == 2);
    g_st.on = 1; g_st.synced = 1; g_st.vs_miss = 2;
    assert(rk_cvbs_sync_current());
    g_st.vs_miss++;
    assert(!rk_cvbs_sync_current() && rk_cvbs_stream_synced());
    g_st.vs_miss = 0;
    assert(rk_cvbs_sync_current());
    return 0;
}
""", encoding="utf-8")
    exe = tmp_path / "preview.exe"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 's2'}", f"-I{ROOT / 'device'}",
                    f"-I{ROOT / 'third_party/opendji/sdr'}", str(src), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
