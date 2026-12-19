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
// lanes[4], which the kernel keeps at [sp] and adds with QADD16 (2 instructions a sample).
.macro sample8 cur, avg=0, bias_r12=0
    .if \avg
    // 20 MHz: the byte-wise mean of the two 8-byte records of a 16-byte step (as quad8_copy)
    ldrd r10, r11, [r0, #8]
    ldrd r8, r9, [r0], #16
    shadd8 r8, r8, r10
    shadd8 r9, r9, r11
    // Start the low pair's MACs around the independent high pair extracts.
    sxtb16 r10, r8
    sxtb16 r8, r8, ror #8
    smuad \cur, r10, r4
    sxtb16 r11, r9
    smuad r10, r10, r5
    sxtb16 r9, r9, ror #8
    .else
    ldrd r8, r9, [r0], #8
    sxtb16 r10, r8
    sxtb16 r8, r8, ror #8
    sxtb16 r11, r9
    sxtb16 r9, r9, ror #8
    smuad \cur, r10, r4
    smuad r10, r10, r5
    .endif
    smlad \cur, r11, r6, \cur
    smlad r10, r11, r7, r10
    smuad r11, r8, r5
    smlad r10, r8, r4, r10
    smlad r11, r9, r7, r11
    smlad r10, r9, r6, r10
    .if \bias_r12 == 0
    subs r2, r2, #1
    sub.w \cur, \cur, r11
    ldr r11, [sp]
    lsl.w r10, r10, #10
    pkhtb \cur, r10, \cur, asr #6
    qadd16 \cur, \cur, r11
    .else
    sub.w \cur, \cur, r11
    lsl.w r10, r10, #10
    pkhtb \cur, r10, \cur, asr #6
    qadd16 \cur, \cur, r12
    .endif
    // the combined sample itself; the AP takes its phase (quad_phase.S)
    str.w \cur, [r1], #4
.endm

.text
// quad8_iq(rec r0, out r1, n r2, lanes r3, previous [sp]); n > 0 any count. Writes n combined
// samples (Im << 16 | Re, int16), 4 bytes each. 10 MHz (avg=0) stays untouched; 20 MHz (avg=1)
// unrolls 4 samples across two 32-byte cache lines with bias in r12 (1 PLD per cache line, no stack loads).
.macro kernel_iq name, avg
.p2align 3
.global \name
.type \name, %function
.thumb_func
\name:
    cmp r2, #0
    beq .Lempty\@
    push.w {r4-r11, lr}
    .if \avg == 0
    ldr r8, [r3, #16]
    sub sp, #8
    str r8, [sp]
    ldr r12, [sp, #44]
    ldm r3, {r4-r7}
    orrs r9, r4, r5
    beq .Lhi2_start\@
.Lloop\@:
    pld [r0, #96]
    sample8 r3, 0, 0
    bne .Lloop\@
    str r3, [r12]
    add sp, #8
    pop.w {r4-r11, pc}
    .else
    ldr r12, [r3, #16]
    ldm r3, {r4-r7}
    // C is bit 1 of n. Enter halfway for an extra pair, leaving bit 0
    // in r2 for the existing one-sample tail (also handles n == 1).
    lsrs lr, r2, #2
    bcc .Lgroups\@
    add.w lr, lr, #1
    b .Lpair\@
.Lgroups\@:
    beq .Ltail\@
.Lloop4\@:
    pld [r0, #192]
    sample8 r3, 1, 1
    sample8 r3, 1, 1
.Lpair\@:
    pld [r0, #192]
    sample8 r3, 1, 1
    sample8 r3, 1, 1
    subs lr, lr, #1
    bne .Lloop4\@
.Ltail\@:
    tst r2, #1
    beq .Ldone\@
    sample8 r3, 1, 1
.Ldone\@:
    ldr r12, [sp, #36]
    str r3, [r12]
    pop.w {r4-r11, pc}
    .endif
    .if \avg == 0
.Lhi2_start\@:
    // Chains 0/1 have zero weights (stock N3: RXDFE0/1 unclocked; loader patch enables all four
    // chains): skip low half and keep bias in r4.
    mov r4, r8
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
    add sp, #8
    pop.w {r4-r11, pc}
    .endif
.Lempty\@:
    bx lr
.size \name, .-\name
.endm
kernel_iq quad8_iq, 0
kernel_iq quad8_iq_avg, 1
.section .note.GNU-stack,"",%progbits
