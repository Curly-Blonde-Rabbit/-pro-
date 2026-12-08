#include <stdint.h>
#include <stddef.h>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

unsigned int dlt_blend_abi(void) { return 1; }

/* Caller owns validated equal-sized buffers; no kernel, I/O or allocation. */
int dlt_blend(uint8_t *dst, const uint8_t *a, const uint8_t *b,
              size_t n, unsigned int alpha)
{
    size_t i=0;
    if (!dst || !a || !b || !n || n>32U*1024U*1024U || alpha>256) return -22;
    if (alpha==0 || alpha==256) {
        const uint8_t *src=alpha==0?a:b;
        for (;i<n;i++) dst[i]=src[i];
        return 0;
    }
#if defined(__aarch64__)
    uint8x8_t wa=vdup_n_u8((uint8_t)(256-alpha));
    uint8x8_t wb=vdup_n_u8((uint8_t)alpha);
    for (;i+16<=n;i+=16) {
        uint8x16_t aa=vld1q_u8(a+i), bb=vld1q_u8(b+i);
        uint16x8_t lo=vmlal_u8(vmull_u8(vget_low_u8(aa),wa),vget_low_u8(bb),wb);
        uint16x8_t hi=vmlal_u8(vmull_u8(vget_high_u8(aa),wa),vget_high_u8(bb),wb);
        vst1q_u8(dst+i,vcombine_u8(vrshrn_n_u16(lo,8),vrshrn_n_u16(hi,8)));
    }
#endif
    for (;i<n;i++) dst[i]=(uint8_t)((a[i]*(256-alpha)+b[i]*alpha+128)>>8);
    return 0;
}
