/* A small packer for the LZ4 block format. */
#pragma once
#include "unit.h"

typedef struct {
    u32 value;
} __attribute__((packed)) unaligned_u32;

#define UNALIGNED_U32(p) (((const unaligned_u32 *)(p))->value)
/* index into a table of 4,096 entries, from the four bytes at p */
#define LZ4_HASH(p) (UNALIGNED_U32(p) * 2654435761u >> 20)

/* Packs 64 to 65,536 bytes. Returns the packed size, or 0 when the result would not fit into
   capacity. */
static u32 lz4_pack(const u8 *source, u32 size, u8 *target, u32 capacity) {
    static u16 last_seen[4096]; /* position where the same hash was seen last */
    const u8 *in = source;
    const u8 *literals = source; /* start of the bytes that are not written yet */
    const u8 *const end = source + size;
    /* limits of the format: where the last match may start, and where it must end */
    const u8 *const last_start = end - 12;
    const u8 *const last_end = end - 5;
    u8 *out = target, *const out_end = target + capacity;
    u32 literal_count, length;
    if (size < 64 || size > 65536)
        return 0;
    memset(last_seen, 0, sizeof last_seen);
    in++;
    for (;;) {
        const u8 *match;
        u32 hash, tries = 1 << 6;
        u8 *token;
        /* look for four equal bytes, in larger steps the longer nothing is found */
        for (;;) {
            hash = LZ4_HASH(in);
            match = source + last_seen[hash];
            last_seen[hash] = (u16)(in - source);
            if (UNALIGNED_U32(match) == UNALIGNED_U32(in) && match < in)
                break;
            in += tries++ >> 6;
            if (in > last_start)
                goto last;
        }
        while (in > literals && match > source && in[-1] == match[-1]) {
            in--;
            match--;
        }

        literal_count = in - literals;
        if (out + literal_count + literal_count / 255 + 16 > out_end)
            return 0;
        token = out++;
        if (literal_count >= 15) {
            *token = 15 << 4;
            for (length = literal_count - 15; length >= 255; length -= 255)
                *out++ = 255;
            *out++ = length;
        } else {
            *token = literal_count << 4;
        }
        memcpy(out, literals, literal_count);
        out += literal_count;

        length = in - match; /* the distance */
        *out++ = length;
        *out++ = length >> 8;
        in += 4;
        match += 4;
        literals = in;
        while (in + 4 <= last_end && UNALIGNED_U32(in) == UNALIGNED_U32(match)) {
            in += 4;
            match += 4;
        }
        while (in < last_end && *in == *match) {
            in++;
            match++;
        }
        length = in - literals;
        if (out + length / 255 + 8 > out_end)
            return 0;
        if (length >= 15) {
            *token |= 15;
            for (length -= 15; length >= 255; length -= 255)
                *out++ = 255;
            *out++ = length;
        } else {
            *token |= length;
        }
        literals = in;
        if (in > last_start)
            break;
        last_seen[LZ4_HASH(in - 2)] = (u16)(in - 2 - source);
    }

last:
    literal_count = end - literals;
    if (out + literal_count + literal_count / 255 + 2 > out_end)
        return 0;
    if (literal_count >= 15) {
        *out++ = 15 << 4;
        for (length = literal_count - 15; length >= 255; length -= 255)
            *out++ = 255;
        *out++ = length;
    } else {
        *out++ = literal_count << 4;
    }
    memcpy(out, literals, literal_count);
    return out + literal_count - target;
}
