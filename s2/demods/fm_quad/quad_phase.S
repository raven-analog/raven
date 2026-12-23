.syntax unified
.thumb
.cpu cortex-m7

#include "quad_phase.inc"

// quad_iq16_phase(iq r0, fm r1, n r2, previous r3). Four samples a round: the phase macro's
// arithmetic, sample for sample, in an order the M7 can pair (searched on LLVM's Cortex-M7 model,
// as in quad_fm.S: about 8.3 cycles a sample there, against 15 for two samples in step). The table
// address is lr + (y's six bits << 6) with x's six bits as the index: one shift less than building
// the index. fm may be iq: a round's four loads come before its stores reach them. The last n % 4
// samples use the macro.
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
    subs r2, r2, #4
    blo .Lrest
.p2align 3
.Lfour:
    ldr r3, [r0, #0]
    ldr r4, [r0, #8]
    smusdx r5, r12, r3
    ldr r6, [r0, #4]
    smuad r7, r12, r3
    smusdx r8, r3, r6
    ldr r12, [r0, #12]
    eor.w r9, r5, r5, lsl #1
    eor.w r10, r7, r7, lsl #1
    eor.w r11, r8, r8, lsl #1
    orr.w r9, r9, r10
    clz r10, r9
    smusdx r9, r6, r4
    lsl.w r5, r5, r10
    smuad r3, r3, r6
    lsl.w r7, r7, r10
    and r10, r5, #0xfc000000
    lsr.w r5, r7, #26
    pld [r0, #64]
    eor.w r7, r3, r3, lsl #1
    smuad r6, r6, r4
    add.w r10, lr, r10, lsr #20
    orr.w r11, r11, r7
    clz r7, r11
    eor.w r11, r9, r9, lsl #1
    lsl.w r3, r3, r7
    ldrb.w r5, [r10, r5]
    lsl.w r10, r8, r7
    smuad r8, r4, r12
    eor.w r7, r6, r6, lsl #1
    and r10, r10, #0xfc000000
    orr.w r11, r11, r7
    lsr.w r7, r3, #26
    add.w r3, lr, r10, lsr #20
    smusdx r10, r4, r12
    clz r4, r11
    eor.w r11, r8, r8, lsl #1
    lsl.w r9, r9, r4
    strb.w r5, [r1, #0]
    eor.w r5, r10, r10, lsl #1
    and r9, r9, #0xfc000000
    lsl.w r4, r6, r4
    orr.w r6, r5, r11
    lsr.w r11, r4, #26
    clz r5, r6
    add.w r4, lr, r9, lsr #20
    lsl.w r6, r10, r5
    ldrb.w r9, [r3, r7]
    lsl.w r10, r8, r5
    and r3, r6, #0xfc000000
    lsr.w r7, r10, #26
    ldrb.w r5, [r4, r11]
    add.w r8, lr, r3, lsr #20
    add.w r0, r0, #16
    strb.w r9, [r1, #1]
    strb.w r5, [r1, #2]
    ldrb.w r6, [r8, r7]
    strb.w r6, [r1, #3]
    add.w r1, r1, #4
    subs r2, r2, #4
    bhs .Lfour
.Lrest:
    adds r2, r2, #4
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
