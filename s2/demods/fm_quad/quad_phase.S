.syntax unified
.thumb
.cpu cortex-m7

#include "quad_phase.inc"

// quad_iq16_phase(iq r0, fm r1, n r2, previous r3). Two samples a step, their phases
// interleaved: each is one dependent chain (multiply, magnitude, clz, shifts, table load), so
// one chain's latency is the other's issue slot. Same arithmetic as the phase macro, sample for
// sample; the odd last sample uses the macro.
.text
.p2align 3
.global quad_iq16_phase
.type quad_iq16_phase, %function
.thumb_func
quad_iq16_phase:
    cmp r2, #0
    beq .Lempty
    push.w {r3-r11, lr}
    ldr r12, [r3]
    ldr lr, =quad_angle
    subs r2, r2, #2
    blo .Lodd
.Lpair:
    pld [r0, #64]
    ldrd r4, r5, [r0], #8
    // A: previous r12 -> r4, B: r4 -> r5
    smusdx r9, r12, r4
    smusdx r6, r4, r5
    smuad r10, r12, r4
    smuad r7, r4, r5
    eor.w r8, r9, r9, asr #31
    eor.w r3, r6, r6, asr #31
    eor.w r11, r10, r10, asr #31
    orr.w r8, r8, r11
    eor.w r11, r7, r7, asr #31
    orr.w r3, r3, r11
    clz r8, r8
    clz r3, r3
    sub.w r8, r8, #1
    sub.w r3, r3, #1
    lsl.w r9, r9, r8
    lsl.w r10, r10, r8
    lsl.w r6, r6, r3
    lsl.w r7, r7, r3
    lsr.w r9, r9, #26
    lsr.w r10, r10, #26
    lsr.w r6, r6, #26
    lsr.w r7, r7, #26
    orr.w r9, r10, r9, lsl #6
    orr.w r6, r7, r6, lsl #6
    ldrb.w r9, [lr, r9]
    ldrb.w r6, [lr, r6]
    mov r12, r5
    strb.w r9, [r1], #1
    strb.w r6, [r1], #1
    subs r2, r2, #2
    bhs .Lpair
.Lodd:
    adds r2, r2, #2
    cbz r2, .Ldone
    ldr.w r4, [r0], #4
    phase r4, r12
    mov r12, r4
.Ldone:
    ldr r3, [sp]
    str r12, [r3]
    pop.w {r3-r11, pc}
.Lempty:
    bx lr
.size quad_iq16_phase, .-quad_iq16_phase
.section .note.GNU-stack,"",%progbits
