/* qemu-arm check (test_quad8_kernel_matches_on_arm), bit for bit:
 *   1. quad8_iq(_avg) (Thumb-2, quad_fm.S) == host/tests/data/quad8_ref.c, the scalar model the
 *      host suite runs, with and without a random bias correction (lanes[4]);
 *   2. quad_iq16_phase (quad_phase.S) == the model's phase, in one call, split in three, and in
 *      place (the AP writes the FM over the CP's combined words);
 *   3. quad8_iq_ring + quad_iq16_phase == the same chunks through the model;
 *   4. quad_phase_carry == the model's, for short lengths, split, in place, and samples far over
 *      the scale;
 *   5. quad8_iq at every short length and with the largest weights and samples, and the phase of
 *      samples too small to normalise. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "quad.h"
void quad8_iq_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
void quad8_iq_avg_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
uint8_t quad8_phase_ref(uint32_t,uint32_t);
static uint32_t iqa[4096], iqb[4096];
static uint8_t c3[4096];
static const uint32_t no_offset[4];
static uint32_t rng=12345; static int32_t rnd(int m){ rng=rng*1103515245u+12345u; return (int32_t)((rng>>8)%(2*m+1))-m; }
#define N 4096

static int split_phase_matches(const uint32_t *iq, unsigned count, uint32_t initial)
{
  static uint32_t in_place[N];
  static uint8_t expected[N], actual[N];
  uint32_t previous = initial;
  uint32_t reference_previous = initial;
  unsigned split = count / 3;

  for (unsigned k = 0; k < count; ++k) {
    expected[k] = quad8_phase_ref(iq[k], reference_previous);
    reference_previous = iq[k];
  }
  quad_iq16_phase(iq, actual, split, &previous);
  quad_iq16_phase(NULL, NULL, 0, &previous);
  quad_iq16_phase(iq + split, actual + split, count - split, &previous);
  if (previous != reference_previous || memcmp(actual, expected, count))
    return 0;

  memcpy(in_place, iq, count * sizeof(*iq));
  previous = initial;
  quad_iq16_phase(in_place, (uint8_t *)in_place, count, &previous);
  return previous == reference_previous && !memcmp(in_place, expected, count);
}

void quad_phase_carry_ref(const uint32_t *, uint8_t *, unsigned, uint32_t *, unsigned);
static int carry_matches(void)
{
  static uint32_t iq[1025], in_place[1025];
  static uint8_t want[1025], got[1025];
  for (unsigned trial = 0; trial < 400; ++trial) {
    unsigned n = trial < 64 ? 4u * (trial % 16u) : 1024u - 4u * (trial % 8u), shift = 1u + trial % 30u;
    unsigned cut = n / 3u & ~3u;
    int big = trial % 5 == 0 ? 32767 : 1 << (trial % 15);
    for (unsigned k = 0; k <= n; ++k) iq[k] = (uint32_t)(uint16_t)rnd(big) | (uint32_t)rnd(big) << 16;
    uint32_t a[2] = {iq[n], (uint32_t)rnd(1 << 14) & ((1u << shift) - 1u)}, b[2] = {a[0], a[1]}, c[2] = {a[0], a[1]};
    want[n] = got[n] = 0x5a;
    quad_phase_carry_ref(iq, want, n, a, shift);
    quad_phase_carry(iq, got, cut, b, shift);
    quad_phase_carry(iq + cut, got + cut, n - cut, b, shift);
    if (memcmp(want, got, n + 1u) || a[0] != b[0] || a[1] != b[1]) return 0;
    memcpy(in_place, iq, n * 4u);
    quad_phase_carry(in_place, (uint8_t *)in_place, n, c, shift);
    if (memcmp(want, in_place, n) || a[0] != c[0] || a[1] != c[1]) return 0;
  }
  return 1;
}

/* 1 when everything matches: quad8_iq over n = 1..40, guard word included, for weights at their
 * limit (one chain with all of it, 8191) and samples at -128 and 127; and tiny phases. */
static int corners_match(void)
{
  static uint32_t rec[2 * 40 + 32], small[64];
  static uint8_t fm[64];
  for (unsigned trial = 0; trial < 64; ++trial) {
    uint32_t w[4] = {0}, lanes[5];
    int32_t big = trial & 1 ? -8191 : 8191;
    w[(trial >> 2) & 3] = trial & 2 ? (uint32_t)big << 16 : (uint32_t)(uint16_t)big;
    if (trial >= 32) for (int c = 0; c < 4; ++c) w[c] = (uint32_t)(uint16_t)rnd(1023) | (uint32_t)rnd(1023) << 16;
    if (trial >= 48) w[0] = w[1] = 0;            /* the two-chain path */
    for (unsigned k = 0; k < sizeof rec; ++k) ((int8_t *)rec)[k] = trial % 3 ? (rnd(1) > 0 ? 127 : -128) : (int8_t)rnd(127);
    quad8_lanes(w, no_offset, lanes);
    for (unsigned n = 1; n <= 40; ++n) {
      uint32_t p = 5u, q = 5u;
      iqa[n] = 0xabcdef01u;
      quad8_iq(rec, iqa, n, lanes, &p);
      quad8_iq_ref(rec, iqb, n, lanes, &q);
      if (p != q || memcmp(iqa, iqb, n * 4) || iqa[n] != 0xabcdef01u) return 0;
    }
    for (unsigned k = 0; k < 64; ++k) small[k] = (uint32_t)(uint16_t)rnd(1 + (int)trial / 4) | (uint32_t)rnd(1 + (int)trial / 4) << 16;
    uint32_t prev = 0u, before = 0u;
    unsigned n = 1u + trial;
    quad_iq16_phase(small, fm, n, &prev);
    for (unsigned k = 0; k < n; ++k) { if (fm[k] != quad8_phase_ref(small[k], before)) return 0; before = small[k]; }
    if (prev != before) return 0;
  }
  return 1;
}

int main(void){
  static uint32_t rec[N*4]; static uint8_t a[N], b[N];
  int bad=0;
  quad8_bias_q8 = QUAD8_BIAS_Q8;
  for(int trial=0; trial<140; trial++){
    int avg = trial&1;
    for(int k=0;k<N*(avg?2:1);k++){ int8_t by[8]; for(int j=0;j<8;j++){ int m = trial%3==0?127: trial%3==1?128:20; int32_t v=rnd(m); if(v>127)v=127; if(v<-128)v=-128; by[j]=(int8_t)v; } memcpy(&rec[k*2],by,8); }
    uint32_t w[4], lanes[5];
    for(int c=0;c<4;c++){ int32_t wi=rnd(2048), wq=rnd(2048); w[c]=(uint32_t)(uint16_t)wi|((uint32_t)(uint16_t)wq<<16);}
    /* Exercise the 2-chain fast path in quad_fm.S where chains 0/1 have zero weight (chains
     * 0/1 zero weights; stock/fallback N3): both with real-world zeroed low words and with
     * non-zero random low words. */
    if(trial%5==0){
      w[0]=0u; w[1]=0u;
      if(trial%10==0) for(int k=0;k<N*(avg?2:1);k++) rec[k*2]=0u;
    }
    quad8_lanes(w,no_offset,lanes);
    /* A random bias correction. quad8_lanes makes at most +-128 per half; the kernel folds it into
     * the MACs (bias << 6), exact while |sum >> 6| + |b| stays in 16 bits; these weights are not
     * normalised (sum |w| up to 16384), so a margin: 16x the real range. */
    if(trial%4==3 || (trial>=120 && trial%4==2)) lanes[4]=(uint32_t)(uint16_t)rnd(2048)|((uint32_t)(uint16_t)rnd(2048)<<16);
    /* Include every short 20 MHz remainder, checking the first
     * untouched output word as well as the final previous sample. */
    if (avg && trial < 33) {
      unsigned len = (unsigned)trial / 2;
      uint32_t prev = 123u, ref = prev;
      iqa[len] = 0xabcdef01u;
      quad8_iq_avg(rec, iqa, len, lanes, &prev);
      if (len) quad8_iq_avg_ref(rec, iqb, len, lanes, &ref);
      if (prev != ref || memcmp(iqa, iqb, len * 4) || iqa[len] != 0xabcdef01u)
        return 1;
    }
    if (avg) {
      /* Compare high-rate packed SHADD8 against scalar interpolation
       * and the independent signed IQ reference, including short jobs. */
      static uint32_t resampled[2*1024];
      unsigned len = trial < 33 ? (trial + 1u) * 2u : 1024u;
      const int8_t *in = (const int8_t *)rec;
      int8_t *dst = (int8_t *)resampled;
      for (unsigned k = 0; k < len; ++k)
        for (unsigned j = 0; j < 8; ++j) {
          unsigned base = k/2 * 24 + j;
          dst[8*k+j] = (3 * in[base + (k%2)*16] + in[base+8]) >> 2;
        }
      uint32_t prev = 123u, ref = prev;
      iqa[len] = 0xabcdef01u;
      quad8_iq_high(rec, iqa, len, lanes, &prev);
      quad8_iq_ref(resampled, iqb, len, lanes, &ref);
      if (prev != ref || memcmp(iqa, iqb, len * 4) || iqa[len] != 0xabcdef01u)
        return 1;
    }
    unsigned n=N-(trial%5);
    uint32_t p1=0x11112222u, p2=p1;
    if(avg){ quad8_iq_avg(rec,iqa,n,lanes,&p1); quad8_iq_avg_ref(rec,iqb,n,lanes,&p2);} else { quad8_iq(rec,iqa,n,lanes,&p1); quad8_iq_ref(rec,iqb,n,lanes,&p2);}
    if(memcmp(iqa,iqb,n*4)||p1!=p2){ bad++; printf("iq mismatch trial %d avg %d\n",trial,avg);}
    if (!split_phase_matches(iqa, n, trial % 2 ? 0u : 0x11112222u)) {
      bad++;
      printf("split phase mismatch trial %d\n", trial);
    }
    { /* the serial path: the combine in chunks, then the phase, against the model */
      struct quad_state s1={0}; unsigned q1=96, stride=avg?4u:2u; uint32_t pv=0, pr=0;
      for(unsigned done=0; done<N; done+=1024u){
        uint64_t e=quad8_iq_ring(&s1,rec,N,&q1,iqa,1024u,stride); (void)e;
        uint32_t before=pr;
        quad_iq16_phase(iqa,a,1024u,&pv);
        for(unsigned k=0;k<1024u;k++){ b[k]=quad8_phase_ref(iqa[k],before); before=iqa[k]; }
        pr=before;
        if(memcmp(a,b,1024u)||pv!=pr){ bad++; printf("serial path mismatch trial %d\n",trial); break; }
      }
    }
  }
  if (!corners_match()) { bad++; printf("corner mismatch\n"); }
  if (!carry_matches()) { bad++; printf("carry mismatch\n"); }
  printf("bad=%d\n",bad); return bad!=0;
}
