.syntax unified
.thumb
.cpu cortex-m7

#include "quad_phase.inc"

// quad_iq16_phase(iq r0, fm r1, n r2, previous r3). Eight samples a round: the phase macro's
// arithmetic, sample for sample, in an order the M7 can pair (searched as in quad_fm.S: 7.3 cycles a
// sample in llvm-mca's model, 8 in the one with early shift operands). fm may be iq: words 0 and 1
// are loaded before the round's stores reach them. The last n % 8 samples use the macro.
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
    ldr lr, =quad_angle + QUAD_CENTRE
    subs r2, r2, #8
    blo .Lrest
.p2align 3
.Leight:
    ldr.w r3, [r0, #0]
    ldr.w r4, [r0, #4]
    smuad r5, r12, r3
    ldr.w r6, [r0, #8]
    smusdx r7, r12, r3
    ldr.w r12, [r0, #28]
    smusdx r8, r3, r4
    eor.w r9, r5, r5, lsl #1
    smuad r10, r3, r4
    eor.w r11, r7, r7, lsl #1
    pld [r0, #64]
    eor.w r3, r8, r8, lsl #1
    orr.w r9, r11, r9
    clz r11, r9
    eor.w r9, r10, r10, lsl #1
    rsb.w r11, r11, #26
    orr.w r9, r3, r9
    clz r3, r9
    asr.w r9, r7, r11
    asr.w r7, r5, r11
    smuad r5, r4, r6
    rsb.w r11, r3, #26
    add.w r3, lr, r9, lsl #6
    asr.w r9, r8, r11
    ldr.w r8, [r0, #12]
    asr.w r11, r10, r11
    ldrb.w r10, [r3, r7]
    add.w r7, lr, r9, lsl #6
    smusdx r3, r4, r6
    eor.w r9, r5, r5, lsl #1
    smuad r4, r6, r8
    smusdx r6, r6, r8
    ldrb.w r11, [r7, r11]
    eor.w r7, r3, r3, lsl #1
    strb.w r10, [r1, #0]
    orr.w r10, r7, r9
    eor.w r7, r4, r4, lsl #1
    clz r9, r10
    eor.w r10, r6, r6, lsl #1
    orr.w r10, r10, r7
    rsb.w r7, r9, #26
    clz r9, r10
    asr.w r10, r3, r7
    rsb.w r3, r9, #26
    asr.w r9, r5, r7
    add.w r7, lr, r10, lsl #6
    asr.w r5, r6, r3
    ldr.w r10, [r0, #20]
    asr.w r6, r4, r3
    strb.w r11, [r1, #1]
    ldr.w r3, [r0, #16]
    ldrb.w r4, [r7, r9]
    add.w r11, lr, r5, lsl #6
    smuad r9, r3, r10
    smusdx r7, r3, r10
    ldrb.w r5, [r11, r6]
    smuad r11, r8, r3
    eor.w r6, r9, r9, lsl #1
    smusdx r8, r8, r3
    eor.w r3, r7, r7, lsl #1
    orr.w r6, r3, r6
    strb.w r4, [r1, #2]
    clz r3, r6
    strb.w r5, [r1, #3]
    eor.w r4, r11, r11, lsl #1
    rsb.w r6, r3, #26
    ldr.w r5, [r0, #24]
    eor.w r3, r8, r8, lsl #1
    orr.w r3, r3, r4
    smusdx r4, r10, r5
    asr.w r7, r7, r6
    smuad r10, r10, r5
    clz r3, r3
    asr.w r6, r9, r6
    rsb.w r9, r3, #26
    add.w r3, lr, r7, lsl #6
    asr.w r7, r11, r9
    asr.w r11, r8, r9
    smusdx r8, r5, r12
    eor.w r9, r10, r10, lsl #1
    ldrb.w r3, [r3, r6]
    eor.w r6, r4, r4, lsl #1
    smuad r5, r5, r12
    orr.w r6, r6, r9
    eor.w r9, r8, r8, lsl #1
    clz r6, r6
    strb.w r3, [r1, #5]
    rsb.w r3, r6, #26
    eor.w r6, r5, r5, lsl #1
    orr.w r6, r9, r6
    asr.w r9, r4, r3
    clz r4, r6
    add.w r6, lr, r11, lsl #6
    rsb.w r11, r4, #26
    asr.w r4, r10, r3
    asr.w r10, r8, r11
    asr.w r3, r5, r11
    add.w r8, lr, r9, lsl #6
    add.w r5, lr, r10, lsl #6
    ldrb.w r11, [r6, r7]
    ldrb.w r9, [r8, r4]
    strb.w r11, [r1, #4]
    ldrb.w r10, [r5, r3]
    strb.w r9, [r1, #6]
    add.w r0, r0, #32
    strb.w r10, [r1, #7]
    add.w r1, r1, #8
    subs r2, r2, #8
    bhs .Leight
.Lrest:
    adds r2, r2, #8
    beq .Ldone
.Lone:
    ldr.w r4, [r0], #4
    phase r4, r12
    mov r12, r4
    subs r2, r2, #1
    bne .Lone
.Ldone:
    ldr r3, [sp]
    str r12, [r3]
    pop.w {r3-r11, pc}
.Lempty:
    bx lr
.size quad_iq16_phase, .-quad_iq16_phase
.section .note.GNU-stack,"",%progbits
