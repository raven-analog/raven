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
// Exact for any |b| <= 16383; quad8_lanes makes at most |b| <= 128.
.macro sample8 cur, avg=0
    .if \avg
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
    .else
    ldrd r8, r9, [r0], #8
    sxtb16 r10, r8
    sxtb16 r8, r8, ror #8
    sxtb16 r11, r9
    sxtb16 r9, r9, ror #8
    smlad \cur, r10, r4, r12
    smlad r10, r10, r5, r2
    .endif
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
// 11 cycles a sample instead of 16 (avg 13 instead of 17.5, high 14 instead of 19.5) in that
// model. Loads and stores take offsets: a write-back holds the next access up. Read sample8 for
// the arithmetic; the ARM check compares both with the scalar model.
.macro four8
    ldr r3, [r0, #0]
    pld [r0, #96]
    sxtb16 r8, r3
    ldr r9, [r0, #4]
    sxtb16 r10, r3, ror #8
    smlad r11, r8, r5, r2
    sxtb16 r3, r9
    smlad r8, r8, r4, r12
    smlad r8, r3, r6, r8
    smlad r11, r10, r4, r11
    sxtb16 r9, r9, ror #8
    smlad r3, r3, r7, r11
    smuad r11, r10, r5
    smlad r10, r9, r7, r11
    ldr r11, [r0, #8]
    smlad r9, r9, r6, r3
    sxtb16 r3, r11, ror #8
    sub.w r8, r8, r10
    sxtb16 r10, r11
    lsl.w r11, r9, #10
    pkhtb r9, r11, r8, asr #6
    smlad r11, r10, r5, r2
    str.w r9, [r1, #0]
    smlad r8, r3, r4, r11
    ldr r9, [r0, #12]
    smuad r11, r3, r5
    sxtb16 r3, r9
    smlad r10, r10, r4, r12
    smlad r10, r3, r6, r10
    sxtb16 r9, r9, ror #8
    smlad r3, r3, r7, r8
    ldr r8, [r0, #16]
    smlad r11, r9, r7, r11
    smlad r3, r9, r6, r3
    sxtb16 r9, r8
    sub.w r11, r10, r11
    lsl.w r10, r3, #10
    ldr r3, [r0, #20]
    pkhtb r11, r10, r11, asr #6
    smlad r10, r9, r5, r2
    sxtb16 r8, r8, ror #8
    smlad r9, r9, r4, r12
    str.w r11, [r1, #4]
    smlad r11, r8, r4, r10
    sxtb16 r10, r3
    smuad r8, r8, r5
    sxtb16 r3, r3, ror #8
    smlad r9, r10, r6, r9
    smlad r11, r10, r7, r11
    smlad r10, r3, r7, r8
    ldr r8, [r0, #28]
    smlad r11, r3, r6, r11
    ldr r3, [r0, #24]
    sub.w r10, r9, r10
    sxtb16 r9, r3
    lsl.w r11, r11, #10
    pkhtb r11, r11, r10, asr #6
    smlad r10, r9, r5, r2
    sxtb16 r3, r3, ror #8
    smlad r9, r9, r4, r12
    str.w r11, [r1, #8]
    smlad r11, r3, r4, r10
    sxtb16 r10, r8, ror #8
    smuad r3, r3, r5
    sxtb16 r8, r8
    smlad r3, r10, r7, r3
    add.w r0, r0, #32
    smlad r11, r8, r7, r11
    smlad r9, r8, r6, r9
    smlad r8, r10, r6, r11
    sub.w r11, r9, r3
    lsl.w r10, r8, #10
    pkhtb r9, r10, r11, asr #6
    str.w r9, [r1, #12]
    add.w r1, r1, #16
.endm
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

// quad8_iq(rec r0, out r1, n r2, lanes r3, previous [sp]); n > 0 any count. Writes n combined
// samples (Im << 16 | Re, int16), 4 bytes each. 10 MHz (avg=0) reads one 32-byte line a round,
// 20 MHz (avg=1) two.
.macro kernel_iq name, avg
.p2align 3
.global \name
.type \name, %function
.thumb_func
\name:
    cmp r2, #0
    beq .Lempty\@
    push.w {r4-r11, lr}
    ldr r8, [r3, #16]
    ldm r3, {r4-r7}
    .if \avg == 0
    orrs r9, r4, r5
    beq .Lhi2_start\@
    .endif
    sub sp, #8
    str r2, [sp]                 // n, for the last n % 4 samples
    sxth r12, r8
    lsl.w r12, r12, #6           // bias Re << 6
    lsrs lr, r2, #2
    asr.w r2, r8, #16
    lsl.w r2, r2, #6             // bias Im << 6 (asr.w / lsl.w keep the flags)
    beq .Ltail\@
.p2align 3
.Lloop4\@:
    .if \avg
    four8_avg
    .else
    four8
    .endif
    subs lr, lr, #1
    bne .Lloop4\@
.Ltail\@:
    ldr lr, [sp]
    ands lr, lr, #3
    beq .Ldone\@
.Lone\@:
    sample8 r3, \avg
    subs lr, lr, #1
    bne .Lone\@
.Ldone\@:
    ldr r3, [r1, #-4]
    ldr r12, [sp, #44]
    str r3, [r12]
    add sp, #8
    pop.w {r4-r11, pc}
    .if \avg == 0
.Lhi2_start\@:
    // Chains 0/1 have zero weights (stock N3: RXDFE0/1 unclocked; loader patch enables all four
    // chains): skip low half and keep bias in r4.
    mov r4, r8
    ldr r12, [sp, #36]
    adds r0, r0, #4
.Lhi2\@:
    pld [r0, #96]
    ldr.w r9, [r0], #8
    sxtb16 r11, r9
    sxtb16 r9, r9, ror #8
    smuad r3, r11, r6
    smuad r10, r11, r7
    smuad r11, r9, r7
    smlad r10, r9, r6, r10
    subs r2, r2, #1
    sub.w r3, r3, r11
    lsl.w r10, r10, #10
    pkhtb r3, r10, r3, asr #6
    qadd16 r3, r3, r4
    str.w r3, [r1], #4
    bne .Lhi2\@
    str r3, [r12]
    pop.w {r4-r11, pc}
    .endif
.Lempty\@:
    bx lr
.size \name, .-\name
.endm
kernel_iq quad8_iq, 0
kernel_iq quad8_iq_avg, 1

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
