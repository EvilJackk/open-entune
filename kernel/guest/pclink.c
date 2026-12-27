/* pclink: runs in the emulated unit and serves a program on the PC (pclink.py) through a piece of
   shared memory. It takes files from the PC, sends files to the PC, and runs commands and returns
   what they print. Not for a real unit. */
#include "../../programs/src/unit.h"

// clang-format off
extern int ThreadCtl(int, void *);
extern int chmod(const char *, u32);
extern int system(const char *);
// clang-format on

/* 32 MB of the QEMU board that nothing else uses. The last 4 MB stand for the unit's flash chip. */
#define SHARED 0x14000000u
#define SHARED_SIZE (28u << 20)
#define DATA_OFFSET 4096
#define MAX_DATA (SHARED_SIZE - DATA_OFFSET)

#define MAGIC 0x4b4e494c

enum { FREE, REQUEST, DONE }; /* state */

enum { PUSH = 1, PULL = 2, RUN = 3 }; /* job */

#define _NTO_TCTL_IO 1 /* permission to touch hardware */

struct link {
    volatile u32 magic, state, job, size, result;
    char name[1024]; /* path of a file in the unit, or a command */
};

#define memory_barrier() __asm__ volatile("dmb")

int main(void) {
    ThreadCtl(_NTO_TCTL_IO, 0);
    u8 *shared = mmap_device_memory(0, SHARED_SIZE, PROT_READ | PROT_WRITE, 0, SHARED);
    struct link *link = (struct link *)shared;
    u8 *data = shared + DATA_OFFSET;
    if (shared == MAP_FAILED) {
        printf("pclink: no memory\n");
        return 1;
    }
    link->state = FREE;
    link->magic = MAGIC;
    printf("pclink: ready\n");
    fflush(0);
    for (;;) {
        if (link->state != REQUEST) {
            delay(5);
            continue;
        }
        memory_barrier();
        u32 result = ~0u;
        FILE *f;
        if (link->job == PUSH) {
            f = fopen(link->name, "w");
            if (f) {
                result = fwrite(data, 1, link->size, f);
                if (fclose(f))
                    result = ~0u;
                chmod(link->name, 0755);
            }
        } else if (link->job == PULL) {
            f = fopen(link->name, "r");
            if (f) {
                result = 0;
                link->size = fread(data, 1, MAX_DATA, f);
                fclose(f);
            } else {
                link->size = 0;
            }
        } else if (link->job == RUN) {
            result = system(link->name);
            link->size = 0;
            f = fopen("/dev/shmem/pclink.out", "r");
            if (f) {
                link->size = fread(data, 1, MAX_DATA, f);
                fclose(f);
            }
        }
        link->result = result;
        memory_barrier();
        link->state = DONE;
    }
}
