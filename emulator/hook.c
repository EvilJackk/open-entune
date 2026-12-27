/* Called by Unicorn before every block of instructions. Counts the instructions and stops the
   emulation at the end of a time slice. qnx.py loads it, build_hook.py compiles it. */

typedef unsigned long long u64;
typedef unsigned int u32;

/* The same structure is in qnx.py. */
struct slice {
    u64 instructions, limit, blocks;
    int (*stop)(void *engine);
    u32 stopped, unused;
};

__declspec(dllexport) void block(void *engine, u64 address, u32 size, struct slice *slice) {
    slice->instructions += (size + 3) / 4;
    slice->blocks++;
    if (slice->instructions >= slice->limit && !slice->stopped) {
        slice->stopped = 1;
        slice->stop(engine);
    }
}
