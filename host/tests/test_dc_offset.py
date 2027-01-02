# SPDX-License-Identifier: AGPL-3.0-or-later
"""A DC offset in the chains (docs/CP-FUSION.md, "Grey bands"): a gain step leaves one in all four
until the radio's own correction has followed it. It is coherent over the chains, so the weights took
it for the signal: flat grey where the picture was. Through the real weights and the scalar kernel,
against the FM that was sent. Synthetic carrier, host only."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
QUAD = TESTS.parents[1] / "s2" / "demods" / "fm_quad"

CODE = r"""
#include <complex.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "quad.c"
#include "angle.c"
#include "quad8_ref.c"

typedef double complex C;
static unsigned long long seed = 88172645463325252ULL;
static double uni(void)
{
    seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17;
    return (double)(seed >> 11) / 9007199254740992.0;
}
static C turn(double cycles) { return cexp(I * 2 * 3.14159265358979 * cycles); }
static C gauss(void) { double r = sqrt(-log(uni() + 1e-300)); return r * turn(uni()); }
static int8_t byte(double x) { int v = (int)floor(x); return (int8_t)(v > 127 ? 127 : v < -128 ? -128 : v); }

/* argv: signal amplitude and offset of the strongest chain in byte steps, CNR of that chain, 1 = the
 * same phase at every probe. Prints the rms error of the phase steps in codes, and the share of the
 * blocks an offset was taken out of. */
int main(int argc, char **argv)
{
    (void)argc;
    double amp = atof(argv[1]), dc = atof(argv[2]), noise = amp / pow(10, atof(argv[3]) / 20), sum = 0;
    int still = atoi(argv[4]);
    unsigned found = 0, blocks = 0, count = 0;
    static uint32_t rec[2048], iq[1024];
    for (unsigned run = 0; run < 60; ++run) {
        struct quad_state st = {0};
        C h[4], d[4];
        double phase = uni(), step = 0;
        uint32_t last = 0;
        for (unsigned a = 0; a < 4; ++a) {
            h[a] = amp * (a ? 0.15 + 0.8 * uni() : 1) * turn(uni());
            d[a] = dc * (0.5 + 0.5 * uni()) * turn(uni());
        }
        for (unsigned t = 0; t < 24; ++t) {
            static double sent[1024];
            for (unsigned k = 0; k < 1024; ++k) {
                if (!(k & 31)) step = still ? 3 / 32.0 : 0.2 * uni() - 0.05;
                sent[k] = step;
                phase += step;
                int8_t *b = (int8_t *)(rec + 2 * k);
                for (unsigned a = 0; a < 4; ++a) {
                    C y = h[a] * turn(phase) + noise * gauss() + (t >= 8 ? d[a] : 0);
                    b[2 * a] = byte(creal(y)); b[2 * a + 1] = byte(cimag(y));
                }
            }
            unsigned at = 0;
            quad8_iq_ring(&st, rec, 1024, &at, iq, 1024, 2);
            for (unsigned k = 0; k < 1024; ++k) {
                int8_t got = (int8_t)quad8_phase_ref(iq[k], last);
                double e = remainder(got / 254.0 - sent[k], 1) * 254;
                if (t >= 8 && k) { sum += e * e; ++count; }
                last = iq[k];
            }
            if (t >= 8) { ++blocks; found += (st.offset[0] | st.offset[1] | st.offset[2] | st.offset[3]) != 0; }
        }
    }
    printf("%.3f %.4f", sqrt(sum / count), (double)found / blocks);
    return 0;
}
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("offset")
    (tmp / "offset.c").write_text(CODE, encoding="utf-8")
    with (tmp / "angle.c").open("w") as f:
        subprocess.run([sys.executable, str(QUAD / "gen_angle.py")], stdout=f, check=True)
    exe = tmp / "offset.exe"
    # The fixed-point ranges are part of the test: a signed overflow traps.
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-fsanitize=signed-integer-overflow", "-fsanitize-trap=all",
                    f"-I{QUAD}", f"-I{TESTS / 'data'}", str(tmp / "offset.c"), "-o", str(exe), "-lm"], check=True)

    def go(amp, dc, cnr, still=0):
        r = subprocess.run([str(exe), str(amp), str(dc), str(cnr), str(still)], check=True,
                           capture_output=True, text=True)
        return [float(x) for x in r.stdout.split()]
    return go


@pytest.mark.parametrize("amp,dc,cnr", [(28, 14, 20), (28, 28, 20), (28, 56, 20), (28, 40, 14), (60, 50, 25)])
def test_an_offset_costs_no_picture(run, amp, dc, cnr):
    """12 dB down leaves the signal near 28 steps; the offset is 0.5 to 2 times that."""
    clean, _ = run(amp, 0, cnr)
    error, found = run(amp, dc, cnr)
    print(amp, dc, cnr, clean, error, found)
    assert found > 0.95
    assert error < 1.35 * clean + 0.3      # left in: 9 to 21 codes of error


@pytest.mark.parametrize("cnr", [3, 6, 10, 15, 30])
def test_noise_is_no_offset(run, cnr):
    assert run(50, 0, cnr)[1] < 0.003


@pytest.mark.parametrize("cnr", [6, 10, 15, 30])
def test_a_phase_that_stands_still_at_the_probes_is_no_offset(run, cnr):
    """A flat field whose frequency repeats at the probes' distance: a point, not a circle."""
    assert run(50, 0, cnr, 1)[1] < 0.003
