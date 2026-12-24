.syntax unified
.thumb
.cpu cortex-m7

#include "quad_phase.inc"

// quad_phase_carry(iq r0, fm r1, n r2, state r3, shift [sp]): the phase of n samples (a multiple of
// 4) at one scale for all of them, for rk_cp_phase (rk_cp_pipe.h). The table's row holds six
// bits of the cross product; what the shift drops goes into the next sample's product, so
// the rounding cancels over neighbours and does not stay as slow grain in dark parts:
//     y += remainder; row = y >> shift; remainder = (y & mask) - half
// Four samples a macro, in an order the M7 can pair (searched as in quad_phase.S: 8.1 cycles a
// sample in llvm-mca's model, there 7.3). fm may be iq, as in quad_phase.S.
.macro four o
    ldr.w r3, [r0, #\o + 0]
    ldr.w r4, [r0, #\o + 4]
    ldr.w r5, [r0, #\o + 8]
    smlsdx r6, r12, r3, r11
    smuad r7, r12, r3
    smuad r11, r3, r4
    and.w r12, r6, r8
    asr.w r6, r6, r9
    sub.w r12, r12, r10
    ssat r6, #6, r6
    smlsdx r3, r3, r4, r12
    asr.w r7, r7, r9
    ssat r7, #6, r7
    add.w r6, lr, r6, lsl #6
    and.w r12, r3, r8
    asr.w r3, r3, r9
    sub.w r12, r12, r10
    ssat r3, #6, r3
    smlsdx r12, r4, r5, r12
    asr.w r11, r11, r9
    ssat r11, #6, r11
    smuad r4, r4, r5
    add.w r3, lr, r3, lsl #6
    ldrb.w r6, [r6, r7]
    and.w r7, r12, r8
    asr.w r4, r4, r9
    sub.w r7, r7, r10
    strb.w r6, [r1, #\o / 4 + 0]
    ssat r6, #6, r4
    ldrb.w r4, [r3, r11]
    asr.w r3, r12, r9
    ldr.w r12, [r0, #\o + 12]
    ssat r3, #6, r3
    strb.w r4, [r1, #\o / 4 + 1]
    smuad r4, r5, r12
    smlsdx r5, r5, r12, r7
    add.w r7, lr, r3, lsl #6
    asr.w r3, r5, r9
    ssat r3, #6, r3
    asr.w r4, r4, r9
    ssat r4, #6, r4
    ldrb.w r7, [r7, r6]
    and.w r6, r5, r8
    add.w r5, lr, r3, lsl #6
    sub.w r11, r6, r10
    ldrb.w r3, [r5, r4]
    strb.w r7, [r1, #\o / 4 + 2]
    strb.w r3, [r1, #\o / 4 + 3]
.endm

.text
.p2align 3
.global quad_phase_carry
.type quad_phase_carry, %function
.thumb_func
quad_phase_carry:
    push.w {r3-r11, lr}
    ldr r9, [sp, #40]
    ldrd r12, r11, [r3]
    ldr lr, =quad_angle + QUAD_CENTRE
    movs r4, #1
    lsl.w r8, r4, r9
    lsr.w r10, r8, #1
    subs r8, r8, #1
    subs r2, r2, #8
    blo .Lhalf
.p2align 3
.Leight:
    pld [r0, #64]
    four 0
    four 16
    add.w r0, r0, #32
    add.w r1, r1, #8
    subs r2, r2, #8
    bhs .Leight
.Lhalf:
    adds r2, r2, #8
    beq .Ldone
    four 0
.Ldone:
    ldr r3, [sp]
    strd r12, r11, [r3]
    pop.w {r3-r11, pc}
.size quad_phase_carry, .-quad_phase_carry
.section .note.GNU-stack,"",%progbits
