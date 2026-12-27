/* MD5, only to notice a damaged copy. About four times faster than SHA-256 on the unit.
   md5_init, then md5_add as often as needed, then md5_end for the 16 bytes of the result. */
#pragma once
#include "unit.h"

typedef struct {
    u32 hash[4], bytes_lo, bytes_hi, used; /* used: bytes waiting in buf */
    u8 buf[64];
} md5_t;

#define ROUND1(b, c, d) (((c ^ d) & b) ^ d)
#define ROUND2(b, c, d) (((b ^ c) & d) ^ c)
#define ROUND3(b, c, d) (b ^ c ^ d)
#define ROUND4(b, c, d) (c ^ (b | ~d))
#define STEP(round, a, b, c, d, word, shift, add)                                                  \
    a += round(b, c, d) + w[word] + add;                                                           \
    a = (a << shift | a >> (32 - shift)) + b

static void md5_blocks(md5_t *md5, const u8 *data, u32 size) {
    u32 a = md5->hash[0], b = md5->hash[1], c = md5->hash[2], d = md5->hash[3];
    u32 a0, b0, c0, d0, aligned[16];
    const u32 *w;
    for (; size >= 64; size -= 64, data += 64) {
        if ((u32)data & 3) {
            memcpy(aligned, data, 64);
            w = aligned;
        } else {
            w = (const u32 *)data;
        }
        a0 = a;
        b0 = b;
        c0 = c;
        d0 = d;
        // clang-format off
        STEP(ROUND1, a, b, c, d,  0,  7, 0xd76aa478); STEP(ROUND1, d, a, b, c,  1, 12, 0xe8c7b756);
        STEP(ROUND1, c, d, a, b,  2, 17, 0x242070db); STEP(ROUND1, b, c, d, a,  3, 22, 0xc1bdceee);
        STEP(ROUND1, a, b, c, d,  4,  7, 0xf57c0faf); STEP(ROUND1, d, a, b, c,  5, 12, 0x4787c62a);
        STEP(ROUND1, c, d, a, b,  6, 17, 0xa8304613); STEP(ROUND1, b, c, d, a,  7, 22, 0xfd469501);
        STEP(ROUND1, a, b, c, d,  8,  7, 0x698098d8); STEP(ROUND1, d, a, b, c,  9, 12, 0x8b44f7af);
        STEP(ROUND1, c, d, a, b, 10, 17, 0xffff5bb1); STEP(ROUND1, b, c, d, a, 11, 22, 0x895cd7be);
        STEP(ROUND1, a, b, c, d, 12,  7, 0x6b901122); STEP(ROUND1, d, a, b, c, 13, 12, 0xfd987193);
        STEP(ROUND1, c, d, a, b, 14, 17, 0xa679438e); STEP(ROUND1, b, c, d, a, 15, 22, 0x49b40821);

        STEP(ROUND2, a, b, c, d,  1,  5, 0xf61e2562); STEP(ROUND2, d, a, b, c,  6,  9, 0xc040b340);
        STEP(ROUND2, c, d, a, b, 11, 14, 0x265e5a51); STEP(ROUND2, b, c, d, a,  0, 20, 0xe9b6c7aa);
        STEP(ROUND2, a, b, c, d,  5,  5, 0xd62f105d); STEP(ROUND2, d, a, b, c, 10,  9, 0x02441453);
        STEP(ROUND2, c, d, a, b, 15, 14, 0xd8a1e681); STEP(ROUND2, b, c, d, a,  4, 20, 0xe7d3fbc8);
        STEP(ROUND2, a, b, c, d,  9,  5, 0x21e1cde6); STEP(ROUND2, d, a, b, c, 14,  9, 0xc33707d6);
        STEP(ROUND2, c, d, a, b,  3, 14, 0xf4d50d87); STEP(ROUND2, b, c, d, a,  8, 20, 0x455a14ed);
        STEP(ROUND2, a, b, c, d, 13,  5, 0xa9e3e905); STEP(ROUND2, d, a, b, c,  2,  9, 0xfcefa3f8);
        STEP(ROUND2, c, d, a, b,  7, 14, 0x676f02d9); STEP(ROUND2, b, c, d, a, 12, 20, 0x8d2a4c8a);

        STEP(ROUND3, a, b, c, d,  5,  4, 0xfffa3942); STEP(ROUND3, d, a, b, c,  8, 11, 0x8771f681);
        STEP(ROUND3, c, d, a, b, 11, 16, 0x6d9d6122); STEP(ROUND3, b, c, d, a, 14, 23, 0xfde5380c);
        STEP(ROUND3, a, b, c, d,  1,  4, 0xa4beea44); STEP(ROUND3, d, a, b, c,  4, 11, 0x4bdecfa9);
        STEP(ROUND3, c, d, a, b,  7, 16, 0xf6bb4b60); STEP(ROUND3, b, c, d, a, 10, 23, 0xbebfbc70);
        STEP(ROUND3, a, b, c, d, 13,  4, 0x289b7ec6); STEP(ROUND3, d, a, b, c,  0, 11, 0xeaa127fa);
        STEP(ROUND3, c, d, a, b,  3, 16, 0xd4ef3085); STEP(ROUND3, b, c, d, a,  6, 23, 0x04881d05);
        STEP(ROUND3, a, b, c, d,  9,  4, 0xd9d4d039); STEP(ROUND3, d, a, b, c, 12, 11, 0xe6db99e5);
        STEP(ROUND3, c, d, a, b, 15, 16, 0x1fa27cf8); STEP(ROUND3, b, c, d, a,  2, 23, 0xc4ac5665);

        STEP(ROUND4, a, b, c, d,  0,  6, 0xf4292244); STEP(ROUND4, d, a, b, c,  7, 10, 0x432aff97);
        STEP(ROUND4, c, d, a, b, 14, 15, 0xab9423a7); STEP(ROUND4, b, c, d, a,  5, 21, 0xfc93a039);
        STEP(ROUND4, a, b, c, d, 12,  6, 0x655b59c3); STEP(ROUND4, d, a, b, c,  3, 10, 0x8f0ccc92);
        STEP(ROUND4, c, d, a, b, 10, 15, 0xffeff47d); STEP(ROUND4, b, c, d, a,  1, 21, 0x85845dd1);
        STEP(ROUND4, a, b, c, d,  8,  6, 0x6fa87e4f); STEP(ROUND4, d, a, b, c, 15, 10, 0xfe2ce6e0);
        STEP(ROUND4, c, d, a, b,  6, 15, 0xa3014314); STEP(ROUND4, b, c, d, a, 13, 21, 0x4e0811a1);
        STEP(ROUND4, a, b, c, d,  4,  6, 0xf7537e82); STEP(ROUND4, d, a, b, c, 11, 10, 0xbd3af235);
        STEP(ROUND4, c, d, a, b,  2, 15, 0x2ad7d2bb); STEP(ROUND4, b, c, d, a,  9, 21, 0xeb86d391);
        // clang-format on
        a += a0;
        b += b0;
        c += c0;
        d += d0;
    }
    md5->hash[0] = a;
    md5->hash[1] = b;
    md5->hash[2] = c;
    md5->hash[3] = d;
}

static void md5_init(md5_t *md5) {
    md5->hash[0] = 0x67452301;
    md5->hash[1] = 0xefcdab89;
    md5->hash[2] = 0x98badcfe;
    md5->hash[3] = 0x10325476;
    md5->bytes_lo = md5->bytes_hi = md5->used = 0;
}

static void md5_add(md5_t *md5, const u8 *data, u32 size) {
    u32 before = md5->bytes_lo, part;
    md5->bytes_lo += size;
    if (md5->bytes_lo < before)
        md5->bytes_hi++;
    if (md5->used) {
        part = 64 - md5->used;
        if (part > size)
            part = size;
        memcpy(md5->buf + md5->used, data, part);
        md5->used += part;
        data += part;
        size -= part;
        if (md5->used < 64)
            return;
        md5_blocks(md5, md5->buf, 64);
        md5->used = 0;
    }
    md5_blocks(md5, data, size & ~63u);
    data += size & ~63u;
    size &= 63;
    if (size) {
        memcpy(md5->buf, data, size);
        md5->used = size;
    }
}

static void md5_end(md5_t *md5, u8 *out) {
    u32 bits[2];
    static const u8 padding[64] = {0x80};
    bits[0] = md5->bytes_lo << 3;
    bits[1] = md5->bytes_hi << 3 | md5->bytes_lo >> 29;
    md5_add(md5, padding, 1 + ((119 - md5->used) & 63));
    md5_add(md5, (u8 *)bits, 8);
    memcpy(out, md5->hash, 16);
}
