/* qemu-arm check (test_quad8_kernel_matches_on_arm), bit for bit:
 *   1. quad8_iq(_avg) (Thumb-2, quad_fm.S) == host/tests/data/quad8_ref.c, the scalar model the
 *      host suite runs, with and without a random bias correction (lanes[4]);
 *   2. quad_iq16_phase (quad_phase.S) == the model's phase, in one call, split in three, and in
 *      place (the AP writes the FM over the CP's combined words);
 *   3. quad8_iq_ring + quad_iq16_phase == the same chunks through the model. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "quad.h"
void quad8_iq_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
void quad8_iq_avg_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
void quad8_iq2_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
void quad8_iq2_avg_ref(const uint32_t*,uint32_t*,unsigned,const uint32_t*,uint32_t*);
uint8_t quad8_phase_ref(uint32_t,uint32_t);
static uint32_t iqa[4096], iqb[4096];
static uint8_t c3[4096];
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

int main(void){
  static uint32_t rec[N*4]; static uint8_t a[N], b[N];
  int bad=0;
  quad8_bias_q8 = QUAD8_BIAS_Q8;
  for(int trial=0; trial<120; trial++){
    int avg = trial&1;
    for(int k=0;k<N*(avg?2:1);k++){ int8_t by[8]; for(int j=0;j<8;j++){ int m = trial%3==0?127: trial%3==1?128:20; int32_t v=rnd(m); if(v>127)v=127; if(v<-128)v=-128; by[j]=(int8_t)v; } memcpy(&rec[k*2],by,8); }
    uint32_t w[4], lanes[5];
    for(int c=0;c<4;c++){ int32_t wi=rnd(2048), wq=rnd(2048); w[c]=(uint32_t)(uint16_t)wi|((uint32_t)(uint16_t)wq<<16);}
    quad8_lanes(w,lanes);
    if(trial%4==3) lanes[4]=(uint32_t)(uint16_t)rnd(32767)|((uint32_t)(uint16_t)rnd(32767)<<16);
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
    { /* RK_QUAD_LANES == 2: chains 2/3 only, `lanes + 2` as the kernel argument.
         Must equal the scalar model, and the four-lane kernel with the low pair at zero. */
      w[0] = w[1] = 0;
      quad8_lanes(w, lanes);
      uint32_t p3 = 0x11112222u, p4 = p3, p5 = 0x11112222u;
      if(avg){ quad8_iq2_avg(rec,iqa,n,lanes+2,&p3); quad8_iq2_avg_ref(rec,iqb,n,lanes+2,&p4); }
      else   { quad8_iq2(rec,iqa,n,lanes+2,&p3); quad8_iq2_ref(rec,iqb,n,lanes+2,&p4); }
      if(memcmp(iqa,iqb,n*4)||p3!=p4){ bad++; printf("iq2 mismatch trial %d avg %d\n",trial,avg); }
      if(avg) quad8_iq_avg(rec,iqb,n,lanes,&p5); else quad8_iq(rec,iqb,n,lanes,&p5);
      if(memcmp(iqa,iqb,n*4)||p3!=p5){ bad++; printf("iq2 != iq with lanes 0/1 off, trial %d\n",trial); }
    }
  }
  printf("bad=%d\n",bad); return bad!=0;
}
