.macro phase cur, prev, store=1
    smusdx r9, \prev, \cur
    smuad r10, \prev, \cur
    eor.w r8, r9, r9, lsl #1
    eor.w r11, r10, r10, lsl #1
    orr.w r8, r8, r11
    // x ^ (x << 1) is set first where the sign bits end, so its CLZ is the redundant sign bits
    // themselves. For 0 that is 32: LSL by 32 leaves the 0; -1 has 31.
    clz r8, r8
    lsl.w r9, r9, r8
    lsl.w r10, r10, r8
    lsr.w r9, r9, #26
    lsr.w r10, r10, #26
    orr.w r9, r10, r9, lsl #6
    ldrb.w r9, [lr, r9]
    .if \store
    strb.w r9, [r1], #1
    .endif
.endm
