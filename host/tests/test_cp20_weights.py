# SPDX-License-Identifier: AGPL-3.0-or-later
from pathlib import Path

from test_v0108_pipeline import _compile_and_run


def test_cp20_weights(tmp_path: Path) -> None:
    _compile_and_run(tmp_path, "cp20", r"""
#include <assert.h>
#include <string.h>
#include "quad.c"

int main(void) {
    for (unsigned x = 0; x < 65536; ++x) {
        uint32_t peak = 0;
        int i = (int8_t)x * 256 + quad8_bias_q8;
        int q = (int8_t)(x >> 8) * 256 + quad8_bias_q8;
        assert(probe20(x | 0xabcd0000u, &peak) == pack(i, q));
        assert(((peak & 65535) | (peak >> 16)) ==
               (uint32_t)((i ^ (i >> 31)) | (q ^ (q >> 31))));
    }
    uint32_t narrow[2048], wide[4096], seed = 1;
    struct quad_state a = {0}, b = {0};
    for (unsigned t = 0; t < 4096; ++t) {
        unsigned n = 1 + t % 1024;
        for (unsigned j = 0; j < n * 2; ++j) {
            seed = seed * 1664525u + 1013904223u;
            wide[4*(j/2) + j%2] = narrow[j] =
                t % 5 == 0 && !(j & 1) ? 0 : seed;
            wide[4*(j/2) + j%2 + 2] = ~seed;
        }
        assert(quad8_weights(&a, narrow, n, 2) == quad8_weights(&b, wide, n, 4));
        assert(!memcmp(a.weights, b.weights, sizeof a.weights));
    }
    return 0;
}
""", extra_flags=["-ffunction-sections", "-Wl,--gc-sections"])
