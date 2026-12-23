"""Generate signed atan2 bytes indexed by jointly normalized y and x, each -32..31, from -32 up."""
import math

BITS = 6
SIZE = 1 << BITS

def coordinate(index):
    if index == 0:
        return 0
    return index + 0.5

print('#include "quad.h"')
print('const uint8_t quad_angle[1 << (2 * QUAD_LUT_BITS)] = {')
for y in range(-SIZE // 2, SIZE // 2):
    values = [
        round(math.atan2(coordinate(y), coordinate(x)) * 127 / math.pi) & 255
        for x in range(-SIZE // 2, SIZE // 2)
    ]
    for start in range(0, SIZE, 16):
        print('    ' + ', '.join(map(str, values[start:start + 16])) + ',')
print('};')
