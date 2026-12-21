/* Existing software: wrapping i32 scale-then-clamp.
 *
 * Signed overflow is undefined in ISO C, so this source uses uint32_t
 * wrapping (defined) and then reinterprets the bits as signed i32.
 * That choice IS the behavioral spec. A version written with
 *   int32_t r = 3 * a + b;
 * would not have a unique behavior to extract.
 *
 * Requires lo <= hi. No aliasing, no I/O, no loops.
 */

#include <stdint.h>

int32_t scale_then_clamp(int32_t a, int32_t b, int32_t lo, int32_t hi) {
    uint32_t t = (uint32_t)a * 3u + (uint32_t)b;
    int32_t r = (int32_t)t;
    if (r < lo) {
        return lo;
    }
    if (r > hi) {
        return hi;
    }
    return r;
}
