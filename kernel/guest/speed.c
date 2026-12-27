/* speed: measures how fast the emulated unit is. The same program can run on a real unit for
   comparison: it only computes and writes nothing. */
#include "../../programs/src/sha256.h"

// clang-format off
extern void *malloc(u32);
extern int clock_gettime(int, void *);
extern int sched_yield(void);
extern int getppid(void);
// clang-format on

#define SIZE (16 << 20)

static u32 now_ms(void) {
    u32 time[2]; /* s, ns */
    clock_gettime(0, time);
    return time[0] * 1000u + time[1] / 1000000u;
}

int main(void) {
    u32 start;
    volatile u32 result = 1;
    u8 *a = malloc(SIZE), *b = malloc(SIZE);
    sha_t sha;
    char digest[65];
    memset(a, 7, SIZE);
    memset(b, 1, SIZE);

    start = now_ms();
    {
        u32 x = 1;
        for (u32 i = 0; i < 200000000u; i++) {
            x = x * 1664525u + i;
            /* keeps the compiler from shortening the loop */
            __asm__ volatile("" : "+r"(x));
        }
        result = x;
    }
    printf("simple loop, 200 million rounds: %u ms\n", now_ms() - start);

    start = now_ms();
    for (int i = 0; i < 32; i++)
        memcpy(b, a, SIZE);
    printf("copy 512 MB of memory: %u ms\n", now_ms() - start);

    start = now_ms();
    sha_init(&sha);
    for (int i = 0; i < 4; i++)
        sha_add(&sha, a, SIZE);
    sha_hex(&sha, digest);
    printf("SHA-256 of 64 MB: %u ms\n", now_ms() - start);

    start = now_ms();
    for (int i = 0; i < 200000; i++)
        sched_yield();
    printf("200000 short kernel calls: %u ms\n", now_ms() - start);

    start = now_ms();
    for (int i = 0; i < 20000; i++)
        getppid(); /* a message to the process manager */
    printf("20000 kernel questions: %u ms\n", now_ms() - start);

    start = now_ms();
    for (int i = 0; i < 100; i++)
        delay(1);
    printf("100 waits of 1 ms: %u ms\n", now_ms() - start);
    fflush(0);
    (void)result;
    return 0;
}
