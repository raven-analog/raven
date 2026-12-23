// quad_angle's entry for y = x = 0: both indices are signed (gen_angle.py).
.equ QUAD_CENTRE, (32 << 6) + 32
.macro phase cur, prev
    smusdx r9, \prev, \cur
    smuad r10, \prev, \cur
    eor.w r8, r9, r9, lsl #1
    eor.w r11, r10, r10, lsl #1
    orr.w r8, r8, r11
    // x ^ (x << 1) is set first where the sign bits end, so its CLZ is the redundant sign bits
    // themselves. Shifting right by 26 less that many leaves the top six bits, signed: the index
    // into the table. Both products below 32 in size (CLZ over 26; next to no signal) shift out
    // to their signs, as ASR takes a negative count for 32 or more: the right quadrant, or 0.
    clz r8, r8
    rsb.w r8, r8, #26
    asr.w r9, r9, r8
    asr.w r10, r10, r8
    add.w r9, lr, r9, lsl #6
    ldrb.w r9, [r9, r10]
    strb.w r9, [r1], #1
.endm
