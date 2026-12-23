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
// quad8_iq(rec r0, out r1, n r2, lanes r3, previous [sp]); n > 0 any count. Writes n combined
// samples (Im << 16 | Re, int16), 4 bytes each. Both unroll 4 samples with one PLD per cache line
// and no loads but the records: 10 MHz (avg=0) one 32-byte line, 20 MHz (avg=1) two.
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
    str r2, [sp]                 // n, for the one-sample tail
    sxth r12, r8
    lsl.w r12, r12, #6           // bias Re << 6
    // C is bit 1 of n. Enter halfway for an extra pair (also handles n == 1).
    lsrs lr, r2, #2
    asr.w r2, r8, #16
    lsl.w r2, r2, #6             // bias Im << 6 (asr.w / lsl.w keep the flags)
    bcc .Lgroups\@
    add.w lr, lr, #1
    b .Lpair\@
.Lgroups\@:
    beq .Ltail\@
.Lloop4\@:
    .if \avg
    pld [r0, #192]
    .else
    pld [r0, #96]
    .endif
    sample8 r3, \avg
    sample8 r3, \avg
.Lpair\@:
    .if \avg
    pld [r0, #192]
    .endif
    sample8 r3, \avg
    sample8 r3, \avg
    subs lr, lr, #1
    bne .Lloop4\@
.Ltail\@:
    ldr lr, [sp]
    tst lr, #1
    beq .Ldone\@
    sample8 r3, \avg
.Ldone\@:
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

// High always receives a multiple of four outputs (rk_cp_serve).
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
.Lhigh:
    pld [r0, #144]
    sample8 r3, 2
    sample8 r3, 3
    subs lr, lr, #2
    bne .Lhigh
    ldr r12, [sp, #36]
    str r3, [r12]
    pop.w {r4-r11, pc}
.size quad8_iq_high, .-quad8_iq_high
.section .note.GNU-stack,"",%progbits
