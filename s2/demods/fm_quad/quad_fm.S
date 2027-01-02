.syntax unified
.thumb
.cpu cortex-m7

// QuadFusion's combining kernel, run on the Sparrow2 CP (rk_cp_fusion.c via quad8_iq_ring).
// IQ8X4 (Phase D): one 8-byte record per sample, chain a = I byte 2a, Q byte 2a + 1.
// SXTB16 splits each word into int16 lane pairs, so the packed MAC stays two-lane:
//   r10 = I0|I1, r8 = Q0|Q1, r11 = I2|I3, r9 = Q2|Q3
// against lanes r4 = wI0|wI1, r5 = wQ0|wQ1, r6 = wI2|wI3, r7 = wQ2|wQ3 (quad8_lanes).
//   Re = sum I*wI - sum Q*wQ, Im = sum I*wQ + sum Q*wI  (x * w)
// |x| <= 128 and sum |w| <= 8192 bound both parts by 2^20; >> 6 gives the int16 IQ16 scale.
// The dump engine's >> 4 rounds down, so every byte sits ~0.47 LSB low (upstream tinkerglass,
// measured on recordings 2026-12-10). quad8_lanes folds that into one packed term per block,
// lanes[4]. The kernel starts the two first MACs of a sample from it (bias << 6, r12 for Re and
// r2 for Im): (sum + b * 64) >> 6 = (sum >> 6) + b exactly, and |sum >> 6| <= 2^14 with |b| < 2^7,
// so it is the same as adding it after with QADD16 (which never saturates there), one instruction less.
// Exact for any |b| <= 16383; quad8_lanes makes at most |b| <= 128, and while it takes out a chain's
// DC offset that offset times the weights, which the samples' own sum carries with the other sign.
// sample8 is the arithmetic for 20 MHz and High (avg 1, 2, 3). quad8_iq has its own form (sample8_iq).
.macro sample8 cur, avg
    .if \avg == 2
    // High left phase. A + (A+B)/2, halved. Keep B for the next load.
    ldrd r10, r11, [r0, #8]
    ldrd r8, r9, [r0], #8
    shadd8 r10, r10, r8
    shadd8 r11, r11, r9
    .elseif \avg == 3
    // High right phase. C + (B+C)/2, halved. Advance to next triple.
    ldrd r8, r9, [r0, #8]
    ldrd r10, r11, [r0], #16
    shadd8 r10, r10, r8
    shadd8 r11, r11, r9
    .else
    // 20 MHz: the byte-wise mean of the two 8-byte records of a 16-byte step (as quad8_copy)
    ldrd r10, r11, [r0, #8]
    ldrd r8, r9, [r0], #16
    .endif
    shadd8 r8, r8, r10
    shadd8 r9, r9, r11
    // Start the low pair's MACs around the independent high pair extracts.
    sxtb16 r10, r8
    sxtb16 r8, r8, ror #8
    smlad \cur, r10, r4, r12
    sxtb16 r11, r9
    smlad r10, r10, r5, r2
    sxtb16 r9, r9, ror #8
    smlad \cur, r11, r6, \cur
    smlad r10, r11, r7, r10
    smuad r11, r8, r5
    smlad r10, r8, r4, r10
    smlad r11, r9, r7, r11
    smlad r10, r9, r6, r10
    sub.w \cur, \cur, r11
    lsl.w r10, r10, #10
    pkhtb \cur, r10, \cur, asr #6
    // the combined sample itself; the AP takes its phase (quad_phase.S)
    str.w \cur, [r1], #4
.endm

.text
// Four samples a round in the order the M7 can pair: it issues one MAC with one load, store,
// extract or shift a cycle, but only when neither waits for the other, and written sample by
// sample nearly everything waits. The orders below are sample8's operations on four samples, moved
// and given registers by a search on LLVM's Cortex-M7 model (llvm-mca): the same integers, about
// 13 cycles a sample instead of 17.5 (20 MHz) and 14 instead of 19.5 (High) in that model. Loads and stores take offsets: a write-back holds the next access up. Read sample8 for
// the arithmetic; the ARM check compares both with the scalar model.
.macro four8_avg
    ldr r3, [r0, #0]
    ldr r8, [r0, #8]
    shadd8 r9, r3, r8
    pld [r0, #224]
    sxtb16 r10, r9
    ldr r11, [r0, #4]
    ldr r8, [r0, #12]
    smlad r3, r10, r5, r2
    sxtb16 r9, r9, ror #8
    smlad r10, r10, r4, r12
    shadd8 r8, r11, r8
    smlad r11, r9, r4, r3
    sxtb16 r3, r8
    smuad r9, r9, r5
    pld [r0, #192]
    smlad r10, r3, r6, r10
    sxtb16 r8, r8, ror #8
    smlad r3, r3, r7, r11
    smlad r11, r8, r7, r9
    ldr r9, [r0, #16]
    smlad r8, r8, r6, r3
    ldr r3, [r0, #24]
    sub.w r11, r10, r11
    shadd8 r10, r9, r3
    lsl.w r3, r8, #10
    pkhtb r9, r3, r11, asr #6
    ldr r8, [r0, #28]
    sxtb16 r11, r10
    str.w r9, [r1, #0]
    sxtb16 r3, r10, ror #8
    smlad r9, r11, r5, r2
    ldr r10, [r0, #20]
    smlad r9, r3, r4, r9
    shadd8 r8, r10, r8
    smuad r10, r3, r5
    sxtb16 r3, r8
    smlad r11, r11, r4, r12
    smlad r11, r3, r6, r11
    sxtb16 r8, r8, ror #8
    smlad r3, r3, r7, r9
    ldr r9, [r0, #40]
    smlad r10, r8, r7, r10
    smlad r3, r8, r6, r3
    sub.w r8, r11, r10
    ldr r10, [r0, #32]
    shadd8 r11, r10, r9
    lsl.w r9, r3, #10
    pkhtb r10, r9, r8, asr #6
    str.w r10, [r1, #4]
    sxtb16 r3, r11
    ldr r8, [r0, #44]
    ldr r9, [r0, #36]
    smlad r10, r3, r4, r12
    sxtb16 r11, r11, ror #8
    smlad r3, r3, r5, r2
    shadd8 r8, r9, r8
    smlad r9, r11, r4, r3
    sxtb16 r3, r8
    smuad r11, r11, r5
    smlad r10, r3, r6, r10
    sxtb16 r8, r8, ror #8
    smlad r9, r3, r7, r9
    smlad r3, r8, r7, r11
    ldr r11, [r0, #52]
    sub.w r3, r10, r3
    smlad r10, r8, r6, r9
    ldr r9, [r0, #48]
    ldr r8, [r0, #56]
    shadd8 r9, r9, r8
    lsl.w r8, r10, #10
    sxtb16 r10, r9
    pkhtb r3, r8, r3, asr #6
    smlad r8, r10, r4, r12
    sxtb16 r9, r9, ror #8
    str.w r3, [r1, #8]
    ldr r3, [r0, #60]
    smlad r10, r10, r5, r2
    shadd8 r11, r11, r3
    smlad r3, r9, r4, r10
    sxtb16 r10, r11
    smuad r9, r9, r5
    sxtb16 r11, r11, ror #8
    smlad r3, r10, r7, r3
    smlad r9, r11, r7, r9
    smlad r8, r10, r6, r8
    smlad r10, r11, r6, r3
    add.w r0, r0, #64
    sub.w r3, r8, r9
    lsl.w r11, r10, #10
    pkhtb r9, r11, r3, asr #6
    str.w r9, [r1, #12]
    add.w r1, r1, #16
.endm
// two triples: four outputs from six records (sample8 2, 3, 2, 3)
.macro four8_high
    ldr r3, [r0, #0]
    ldr r8, [r0, #8]
    shadd8 r9, r3, r8
    pld [r0, #176]
    shadd8 r10, r3, r9
    sxtb16 r11, r10
    ldr r8, [r0, #12]
    sxtb16 r3, r10, ror #8
    smlad r9, r11, r5, r2
    ldr r10, [r0, #4]
    smlad r9, r3, r4, r9
    shadd8 r8, r10, r8
    smuad r3, r3, r5
    shadd8 r8, r10, r8
    pld [r0, #144]
    sxtb16 r10, r8, ror #8
    smlad r11, r11, r4, r12
    sxtb16 r8, r8
    smlad r3, r10, r7, r3
    smlad r11, r8, r6, r11
    smlad r8, r8, r7, r9
    sub.w r9, r11, r3
    smlad r11, r10, r6, r8
    ldr r3, [r0, #8]
    ldr r10, [r0, #16]
    shadd8 r8, r10, r3
    lsl.w r3, r11, #10
    pkhtb r11, r3, r9, asr #6
    str.w r11, [r1, #0]
    shadd8 r3, r10, r8
    ldr r9, [r0, #20]
    sxtb16 r11, r3
    ldr r8, [r0, #12]
    sxtb16 r10, r3, ror #8
    smlad r3, r11, r5, r2
    shadd8 r8, r9, r8
    smlad r3, r10, r4, r3
    shadd8 r8, r9, r8
    smuad r9, r10, r5
    sxtb16 r10, r8
    smlad r11, r11, r4, r12
    sxtb16 r8, r8, ror #8
    smlad r11, r10, r6, r11
    smlad r10, r10, r7, r3
    ldr r3, [r0, #24]
    smlad r9, r8, r7, r9
    smlad r10, r8, r6, r10
    sub.w r8, r11, r9
    ldr r9, [r0, #32]
    shadd8 r11, r3, r9
    ldr r9, [r0, #28]
    shadd8 r11, r3, r11
    lsl.w r3, r10, #10
    pkhtb r10, r3, r8, asr #6
    str.w r10, [r1, #4]
    sxtb16 r8, r11
    ldr r3, [r0, #36]
    sxtb16 r10, r11, ror #8
    smlad r11, r8, r5, r2
    shadd8 r3, r9, r3
    smlad r8, r8, r4, r12
    shadd8 r3, r9, r3
    smlad r9, r10, r4, r11
    sxtb16 r11, r3
    smuad r10, r10, r5
    smlad r9, r11, r7, r9
    sxtb16 r3, r3, ror #8
    smlad r8, r11, r6, r8
    ldr r11, [r0, #40]
    smlad r10, r3, r7, r10
    smlad r9, r3, r6, r9
    sub.w r3, r8, r10
    ldr r10, [r0, #32]
    shadd8 r8, r11, r10
    ldr r10, [r0, #44]
    shadd8 r8, r11, r8
    lsl.w r11, r9, #10
    pkhtb r9, r11, r3, asr #6
    str.w r9, [r1, #8]
    sxtb16 r11, r8
    ldr r3, [r0, #36]
    sxtb16 r9, r8, ror #8
    smlad r8, r11, r5, r2
    shadd8 r3, r10, r3
    smlad r8, r9, r4, r8
    shadd8 r3, r10, r3
    smuad r10, r9, r5
    sxtb16 r9, r3
    smlad r11, r11, r4, r12
    smlad r8, r9, r7, r8
    sxtb16 r3, r3, ror #8
    smlad r11, r9, r6, r11
    smlad r9, r3, r7, r10
    smlad r10, r3, r6, r8
    add.w r0, r0, #48
    sub.w r8, r11, r9
    lsl.w r3, r10, #10
    pkhtb r11, r3, r8, asr #6
    str.w r11, [r1, #12]
    add.w r1, r1, #16
.endm

// quad8_iq(rec r0, out r1, n r2, lanes r3, previous [sp]): one record a sample (Full, 10 MHz).
// The same integers as sample8 from 16 instructions a sample instead of 18:
//   the bytes stay in the high half of their halfword (AND with r12 = 0xff00ff00: x << 8) and the
//   weights are times four, so each sum is the 6-bit one << 10 and its high half is the result:
//   no shift before the PKHTB. |sum| <= 2^30.
//   Q is taken swapped, {Q1, Q0}, and the second weight of r5 and r7 is negated. SMLSDX then
//   subtracts both products (Q1 * -wQ1 - Q0 * wQ0) and SMLSD adds both (I0 * wQ0 - I1 * -wQ1):
//   Re needs no sum of its own to subtract.
// r4 = {wI0, wI1}, r5 = {wQ0, -wQ1}, r6 = {wI2, wI3}, r7 = {wQ2, -wQ3}, all * 4 (|w| <= 8191,
// quad_weights_probes); r2, r3 = bias Re, Im << 16.
.macro sample8_iq
    ldrd r8, r9, [r0], #8
    and.w r10, r12, r8, lsl #8           // {I0, I1}
    and.w r11, r12, r8, ror #16          // {Q1, Q0}
    smlad r8, r10, r4, r2
    smlsd lr, r10, r5, r3
    smlsdx r8, r11, r5, r8
    smladx lr, r11, r4, lr
    and.w r10, r12, r9, lsl #8
    and.w r11, r12, r9, ror #16
    smlad r8, r10, r6, r8
    smlsd lr, r10, r7, lr
    smlsdx r8, r11, r7, r8
    smladx lr, r11, r6, lr
    pkhtb lr, lr, r8, asr #16
    str.w lr, [r1], #4
.endm
// sample8_iq on eight samples (two cache lines), ordered by the same kind of search, for two models:
// llvm-mca's, and one where a shifted operand is needed a cycle early. Under 10 cycles a sample in
// both, against 11 and 12.8 for sample8 in fours; the eight MACs alone are 8.
.macro eight8_iq
    ldr.w r8, [r0, #4]
    ldr.w r9, [r0, #0]
    and.w r10, r12, r9, lsl #8
    and.w r11, r12, r9, ror #16
    smlad lr, r10, r4, r2
    and.w r9, r12, r8, ror #16
    smlsd r10, r10, r5, r3
    smlsdx lr, r11, r5, lr
    and.w r8, r12, r8, lsl #8
    smladx r10, r11, r4, r10
    smlad r11, r8, r6, lr
    ldr.w lr, [r0, #8]
    smlsd r10, r8, r7, r10
    smlsdx r8, r9, r7, r11
    pld [r0, #128]
    and.w r11, r12, lr, lsl #8
    smladx r9, r9, r6, r10
    and.w r10, r12, lr, ror #16
    ldr.w lr, [r0, #12]
    pkhtb r8, r9, r8, asr #16
    smlad r9, r11, r4, r2
    str.w r8, [r1, #0]
    smlsd r8, r11, r5, r3
    and.w r11, r12, lr, ror #16
    smladx r8, r10, r4, r8
    and.w lr, r12, lr, lsl #8
    smlsdx r10, r10, r5, r9
    smlad r9, lr, r6, r10
    ldr.w r10, [r0, #16]
    smlsdx r9, r11, r7, r9
    smlsd lr, lr, r7, r8
    and.w r8, r12, r10, lsl #8
    smladx r11, r11, r6, lr
    and.w lr, r12, r10, ror #16
    ldr.w r10, [r0, #20]
    pkhtb r9, r11, r9, asr #16
    smlad r11, r8, r4, r2
    smlsdx r11, lr, r5, r11
    str.w r9, [r1, #4]
    smlsd r9, r8, r5, r3
    and.w r8, r12, r10, lsl #8
    smladx r9, lr, r4, r9
    ldr.w lr, [r0, #24]
    smlad r11, r8, r6, r11
    and.w r10, r12, r10, ror #16
    smlsd r9, r8, r7, r9
    smlsdx r8, r10, r7, r11
    and.w r11, r12, lr, ror #16
    smladx r10, r10, r6, r9
    and.w r9, r12, lr, lsl #8
    ldr.w lr, [r0, #28]
    pkhtb r10, r10, r8, asr #16
    smlsd r8, r9, r5, r3
    str.w r10, [r1, #8]
    smlad r10, r9, r4, r2
    and.w r9, r12, lr, lsl #8
    smlsdx r10, r11, r5, r10
    smladx r11, r11, r4, r8
    and.w r8, r12, lr, ror #16
    smlad lr, r9, r6, r10
    ldr.w r10, [r0, #32]
    smlsdx lr, r8, r7, lr
    smlsd r11, r9, r7, r11
    and.w r9, r12, r10, ror #16
    smladx r11, r8, r6, r11
    and.w r8, r12, r10, lsl #8
    ldr.w r10, [r0, #36]
    pkhtb lr, r11, lr, asr #16
    smlsd r11, r8, r5, r3
    smlad r8, r8, r4, r2
    str.w lr, [r1, #12]
    and.w lr, r12, r10, lsl #8
    smlsdx r8, r9, r5, r8
    smladx r11, r9, r4, r11
    ldr.w r9, [r0, #40]
    smlad r8, lr, r6, r8
    and.w r10, r12, r10, ror #16
    smlsd r11, lr, r7, r11
    and.w lr, r12, r9, lsl #8
    smlsdx r8, r10, r7, r8
    smladx r10, r10, r6, r11
    ldr.w r11, [r0, #44]
    and.w r9, r12, r9, ror #16
    pkhtb r8, r10, r8, asr #16
    smlad r10, lr, r4, r2
    str.w r8, [r1, #16]
    smlsdx r8, r9, r5, r10
    and.w r10, r12, r11, lsl #8
    smlsd lr, lr, r5, r3
    smladx r9, r9, r4, lr
    ldr.w lr, [r0, #48]
    smlsd r9, r10, r7, r9
    and.w r11, r12, r11, ror #16
    smlad r10, r10, r6, r8
    and.w r8, r12, lr, lsl #8
    smlsdx r10, r11, r7, r10
    smladx r11, r11, r6, r9
    ldr.w r9, [r0, #52]
    and.w lr, r12, lr, ror #16
    pkhtb r10, r11, r10, asr #16
    smlad r11, r8, r4, r2
    smlsdx r11, lr, r5, r11
    str.w r10, [r1, #20]
    smlsd r10, r8, r5, r3
    and.w r8, r12, r9, lsl #8
    smladx lr, lr, r4, r10
    ldr.w r10, [r0, #56]
    smlsd lr, r8, r7, lr
    and.w r9, r12, r9, ror #16
    smlad r11, r8, r6, r11
    and.w r8, r12, r10, lsl #8
    smlsdx r11, r9, r7, r11
    smladx r9, r9, r6, lr
    ldr.w lr, [r0, #60]
    and.w r10, r12, r10, ror #16
    pkhtb r9, r9, r11, asr #16
    smlsd r11, r8, r5, r3
    smlad r8, r8, r4, r2
    str.w r9, [r1, #24]
    and.w r9, r12, lr, lsl #8
    smlsdx r8, r10, r5, r8
    smladx r10, r10, r4, r11
    smlsd r11, r9, r7, r10
    and.w r10, r12, lr, ror #16
    smlad lr, r9, r6, r8
    ldr.w r8, [sp]
    smlsdx r9, r10, r7, lr
    smladx lr, r10, r6, r11
    pld [r0, #96]
    add.w r0, r0, #64
    pkhtb r11, lr, r9, asr #16
    str.w r11, [r1, #28]
    add.w r1, r1, #32
    cmp r1, r8
.endm
.p2align 3
.global quad8_iq
.type quad8_iq, %function
.thumb_func
quad8_iq:
    cmp r2, #0
    beq .Liq_empty
    push.w {r4-r11, lr}
    sub sp, #8
    ldr r9, [r3, #16]
    ldm r3, {r4-r7}
    mov r8, r2                           // n
    movs r2, #0
    ror.w r10, r5, #16
    ror.w r11, r7, #16
    ssax r5, r2, r10                     // {wQ0, -wQ1}
    ssax r7, r2, r11
    qadd16 r4, r4, r4                    // * 4
    qadd16 r5, r5, r5
    qadd16 r6, r6, r6
    qadd16 r7, r7, r7
    qadd16 r4, r4, r4
    qadd16 r5, r5, r5
    qadd16 r6, r6, r6
    qadd16 r7, r7, r7
    lsl.w r2, r9, #16                    // bias Re << 16
    mov r3, r9
    bfc r3, #0, #16                      // bias Im << 16
    mov.w r12, #0xff00ff00
    add.w r10, r1, r8, lsl #2
    str.w r10, [sp, #4]                  // out's end
    orrs.w r11, r4, r5
    beq .Liq_hi2
    bics r8, r8, #7
    beq .Liq_tail
    add.w r10, r1, r8, lsl #2
    str.w r10, [sp]                      // the end of the eights
.p2align 3
.Liq8:
    eight8_iq
    bne .Liq8
    ldr r10, [sp, #4]
    cmp r1, r10
    beq .Liq_done
.Liq_tail:
    sample8_iq
    ldr r10, [sp, #4]
    cmp r1, r10
    bne .Liq_tail
.Liq_done:
    ldr r3, [r1, #-4]
    ldr r12, [sp, #44]
    str r3, [r12]
    add sp, #8
    pop.w {r4-r11, pc}
.Liq_hi2:
    // Chains 0/1 have zero weights (stock N3: RXDFE0/1 unclocked; loader patch enables all four
    // chains): skip the low half.
    ldr r5, [sp, #4]
.Liq_hi2_loop:
    pld [r0, #96]
    ldr.w r9, [r0, #4]
    adds r0, #8
    and.w r10, r12, r9, lsl #8
    and.w r11, r12, r9, ror #16
    smlad r8, r10, r6, r2
    smlsd lr, r10, r7, r3
    smlsdx r8, r11, r7, r8
    smladx lr, r11, r6, lr
    pkhtb lr, lr, r8, asr #16
    str.w lr, [r1], #4
    cmp r1, r5
    bne .Liq_hi2_loop
    b .Liq_done
.Liq_empty:
    bx lr
.size quad8_iq, .-quad8_iq

// quad8_iq_avg: the same call at 20 MHz, two records a sample; reads two 32-byte lines a round.
.p2align 3
.global quad8_iq_avg
.type quad8_iq_avg, %function
.thumb_func
quad8_iq_avg:
    cmp r2, #0
    beq .Lavg_empty
    push.w {r4-r11, lr}
    ldr r8, [r3, #16]
    ldm r3, {r4-r7}
    sub sp, #8
    str r2, [sp]                 // n, for the last n % 4 samples
    sxth r12, r8
    lsl.w r12, r12, #6           // bias Re << 6
    lsrs lr, r2, #2
    asr.w r2, r8, #16
    lsl.w r2, r2, #6             // bias Im << 6 (asr.w / lsl.w keep the flags)
    beq .Lavg_tail
.p2align 3
.Lavg4:
    four8_avg
    subs lr, lr, #1
    bne .Lavg4
.Lavg_tail:
    ldr lr, [sp]
    ands lr, lr, #3
    beq .Lavg_done
.Lavg_one:
    sample8 r3, 1
    subs lr, lr, #1
    bne .Lavg_one
.Lavg_done:
    ldr r3, [r1, #-4]
    ldr r12, [sp, #44]
    str r3, [r12]
    add sp, #8
    pop.w {r4-r11, pc}
.Lavg_empty:
    bx lr
.size quad8_iq_avg, .-quad8_iq_avg

// quad8_iq_high: n even (rk_cp_serve: a multiple of four).
.p2align 3
.global quad8_iq_high
.type quad8_iq_high, %function
.thumb_func
quad8_iq_high:
    push.w {r4-r11, lr}
    mov lr, r2
    ldr r8, [r3, #16]
    ldm r3, {r4-r7}
    sxth r12, r8
    lsl.w r12, r12, #6
    asr.w r2, r8, #16
    lsl.w r2, r2, #6
    subs lr, lr, #4
    blo .Lhigh2
.p2align 3
.Lhigh4:
    four8_high
    subs lr, lr, #4
    bhs .Lhigh4
.Lhigh2:
    adds lr, lr, #4
    beq .Lhigh_done
    sample8 r3, 2
    sample8 r3, 3
.Lhigh_done:
    ldr r3, [r1, #-4]
    ldr r12, [sp, #36]
    str r3, [r12]
    pop.w {r4-r11, pc}
.size quad8_iq_high, .-quad8_iq_high
.section .note.GNU-stack,"",%progbits
