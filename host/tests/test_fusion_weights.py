# SPDX-License-Identifier: AGPL-3.0-or-later
"""QuadFusion's weights: all four chains together are the phase reference, not one master.

Each case compares the SNR of the combined signal with that of ideal combining (true channel and
noise known), block by block. The limits sit between the estimator with one master antenna and
this one; the old numbers are next to them. Synthetic FM carrier, host only."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

QUAD = Path(__file__).resolve().parents[2] / "s2" / "demods" / "fm_quad"

CODE = r"""
#include <complex.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "quad.c"
void quad8_iq(const uint32_t *r, uint32_t *o, unsigned n, const uint32_t l[5], uint32_t *p)
{ (void)r; (void)o; (void)n; (void)l; (void)p; }
void quad8_iq_avg(const uint32_t *r, uint32_t *o, unsigned n, const uint32_t l[5], uint32_t *p)
{ (void)r; (void)o; (void)n; (void)l; (void)p; }

typedef double complex C;
static unsigned long long seed = 88172645463325252ULL;
static double uni(void)
{
    seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17;
    return (double)(seed >> 11) / 9007199254740992.0;
}
static C turn(double cycles) { return cexp(I * 2 * 3.14159265358979 * cycles); }
static C gauss(void) { double r = sqrt(-log(uni() + 1e-300)); return r * turn(uni()); }
static int byte(double x) { int v = (int)floor(x); return v > 127 ? 127 : v < -128 ? -128 : v; }
static double db(double x) { return 10 * log10(x + 1e-9); }

/* One block of 1024 records; only the probed ones matter. */
static void block(uint32_t *rec, const C h[4], const double n[4])
{
    for (unsigned k = 0; k < 2048; ++k) rec[k] = 0x01010101u;
    for (unsigned k = 0; k < 32; ++k) {
        C tone = turn(uni());
        int8_t b[8];
        for (unsigned a = 0; a < 4; ++a) {
            C y = h[a] * tone + sqrt(n[a]) * gauss();
            b[2 * a] = (int8_t)byte(creal(y)); b[2 * a + 1] = (int8_t)byte(cimag(y));
            if (h[a] == 0 && n[a] == 0) b[2 * a] = b[2 * a + 1] = 0;
        }
        memcpy(rec + 2 * (32 * k + 16), b, 8);
    }
}
/* dB below ideal combining; 1/6 = the bytes' rounding noise */
static double loss(const struct quad_state *st, const C h[4], const double n[4])
{
    C sum = 0; double noise = 0, ideal = 0;
    for (unsigned a = 0; a < 4; ++a) {
        C w = (int16_t)st->weights[a] + I * (int16_t)(st->weights[a] >> 16);
        double na = n[a] + 1 / 6.0;
        sum += w * h[a]; noise += creal(w * conj(w)) * na; ideal += creal(h[a] * conj(h[a])) / na;
    }
    return noise > 0 ? db(ideal) - db(creal(sum * conj(sum)) / noise) : 99;
}

/* argv: event, SNR of a 0 dB chain, its byte amplitude, relative dB of the four chains.
 * Event at block 40. Prints the mean loss before it, in blocks 40..43 and in 44..103. */
int main(int argc, char **argv)
{
    (void)argc;
    const char *event = argv[1];
    double snr = atof(argv[2]), amp = atof(argv[3]), out[3] = {0};
    unsigned count[3] = {0};
    static uint32_t rec[2048];
    for (unsigned run = 0; run < 100; ++run) {
        struct quad_state st = {0};
        C h[4]; double n[4], drift[4];
        for (unsigned a = 0; a < 4; ++a) {
            h[a] = amp * pow(10, atof(argv[4 + a]) / 20) * turn(uni());
            n[a] = amp * amp / pow(10, snr / 10);
            drift[a] = (2 * uni() - 1) * 100 * 66.7e-6;
        }
        for (unsigned t = 0; t < 104; ++t) {
            C now[4]; double nn[4];
            for (unsigned a = 0; a < 4; ++a) {
                double g = 1;
                h[a] *= turn(drift[a]);
                now[a] = h[a]; nn[a] = n[a];
                if (!strcmp(event, "blocked") && t >= 40 && a == 0) now[a] *= 0.01;
                if (!strcmp(event, "gain_down") && t >= 40) g = 0.25;
                if (!strcmp(event, "gain_up") && t < 40) g = 0.25;
                if (!strcmp(event, "two_chains") && a < 2) g = 0;
                if (!strcmp(event, "one_chain") && a > 0) g = 0;
                now[a] *= g; nn[a] *= g * g;
            }
            block(rec, now, nn);
            quad8_weights(&st, rec, 1024, 2);
            unsigned total = 0;
            for (unsigned a = 0; a < 4; ++a)
                total += abs32(i_part(st.weights[a])) + abs32(q_part(st.weights[a]));
            if (total > 8192u) { printf("weights over 8192\n"); return 1; }
            for (unsigned a = 0; a < 4; ++a)        /* quad8_iq takes them times four in 16 bits */
                if (abs32(i_part(st.weights[a])) > 8191u || abs32(q_part(st.weights[a])) > 8191u) return 3;
            if (!strcmp(event, "two_chains") && (st.weights[0] | st.weights[1])) return 2;
            if (t < 16) continue;
            unsigned w = t < 40 ? 0 : t < 44 ? 1 : 2;
            out[w] += loss(&st, now, nn); ++count[w];
        }
    }
    for (unsigned w = 0; w < 3; ++w) printf("%.3f ", out[w] / count[w]);
    return 0;
}
"""

EQUAL, SPREAD = ("0", "0", "0", "0"), ("0", "-3", "-6", "-10")
TWO, ONE = ("0", "0", "-20", "-20"), ("0", "-10", "-15", "-20")

CASES = [                     # one master antenna lost:
    (EQUAL, 0, 0.5),          # 1.3 dB
    (SPREAD, 0, 1.5),         # 3.0 dB
    (TWO, 0, 2.0),            # 4.5 dB
    (ONE, 0, 4.0),            # 6.2 dB
    (EQUAL, 6, 0.15),         # 0.25 dB
    (SPREAD, 6, 0.3),         # 0.56 dB
]


@pytest.fixture(scope="module")
def losses(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fusion")
    src, exe = tmp / "fusion.c", tmp / "fusion.exe"
    src.write_text(CODE, encoding="utf-8")
    # The fixed-point ranges are part of the test: a signed overflow traps.
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-fsanitize=signed-integer-overflow", "-fsanitize-trap=all",
                    f"-I{QUAD}", str(src), "-o", str(exe), "-lm"], check=True)

    def run(event, snr, amp, rel):
        r = subprocess.run([str(exe), event, str(snr), str(amp), *rel], check=True,
                           capture_output=True, text=True)
        return [float(x) for x in r.stdout.split()]
    return run


@pytest.mark.parametrize("rel,snr,limit", CASES)
def test_steady_loss_against_ideal_combining(losses, rel, snr, limit):
    got = losses("steady", snr, 20, rel)
    print(rel, snr, got)
    assert max(got) < limit


def test_blocked_antenna_leaves_the_mix_at_once(losses):
    """Antenna 0 is 8 dB the strongest and drops 40 dB: no dip in the next four blocks."""
    before, at, after = losses("blocked", 6, 20, ("8", "0", "0", "0"))
    print(before, at, after)
    assert before < 0.4 and max(at, after) < 0.2


@pytest.mark.parametrize("event", ["gain_down", "gain_up"])
def test_gain_step_does_not_upset_the_weights(losses, event):
    got = losses(event, 4, 24, EQUAL)
    print(event, got)
    assert max(got) < 0.3


def test_two_live_chains(losses):
    """Stock N3: chains 0/1 are a zero half. They keep zero weights (exit code), 2/3 combine."""
    got = losses("two_chains", 6, 20, EQUAL)
    print(got)
    assert max(got) < 0.12


def test_one_live_chain(losses):
    """One chain takes all the weight: at most 8191 (exit code)."""
    assert max(losses("one_chain", 6, 20, EQUAL)) < 0.12


@pytest.mark.parametrize("amp", [2, 100])
def test_smallest_and_largest_bytes(losses, amp):
    got = losses("steady", 6, amp, EQUAL)
    print(amp, got)
    assert max(got) < 0.15
