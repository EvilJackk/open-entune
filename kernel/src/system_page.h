/* Layout of the QNX 6.5 system page for ARM: struct system_page, then the sections it points to.
   An address in these structures is a virtual address. The names are our own. */

struct section {
    u16 offset, size;
};

struct system_page {
    u16 size, total_size, type, cpu_count;
    struct section private, memory, unused1, hardware, cpus, caches, time, callouts, callins;
    struct section typed_strings, strings, interrupts, smp, power, minidrivers;
    u32 unused2[3];
    u32 arm_addresses[4];
    struct section arm;
};

/* Places in arm_addresses */
enum { L1_ADDRESS, L2_ADDRESS, STARTUP_ADDRESS, STARTUP_BYTES };

struct private {
    u32 user_cpu_page, user_system_page, kernel_cpu_page, kernel_system_page;
    u32 debugger[2];

    struct {
        u32 file, entry;
    } boot_programs[4];

    u32 boot_program, cpu_page_distance, dump, page_size, ram_size;
    u32 unused[5];
    u32 kernel_call[2];
};

/* Addresses of the call-outs, see callouts.S */
struct callouts {
    u32 reboot, power, timer_load, timer_reload, timer_value;

    struct {
        u32 display_char, poll_key, break_detect;
    } debug[2];
};

struct cpu {
    u32 kind, mhz, flags;
    u16 unused1, name;
    u8 unused2[14];
    u8 instruction_cache, data_cache;
};

struct cache {
    u32 next, line_size, line_count, flags, control;
    u32 unused[3];
};

struct arm {
    u32 page_flush, page_flush_deferred;
    u16 user_read, user_write, kernel_read, kernel_write, cache_mask, unused;
    u32 clock_cycles;
    u16 table_walk, table_page;
};

struct time {
    u32 cycles_per_second, cycles_per_second_high;
    u32 nanoseconds, nanoseconds_high;
    u32 unused1[2];
    u32 nanoseconds_per_tick, boot_time;
    u32 unused2[2];
    u32 timer_rate, timer_scale, timer_load, interrupt, first_year;
};

struct interrupts {
    u32 first, count, cascade, cpu_first, cpu_distance;

    struct {
        u16 flags, size;
        u32 code;
    } identify, finish;

    u32 mask, unmask, config;
};

struct smp {
    u32 send_signal, start_address, pending, cpu;
};

struct cpu_page {
    u32 unused[2], system_page, cpu;
};

struct memory_range {
    u64 start, end;
    u16 owner, name, attributes, priority;
    u32 checker, unused;
};

enum { READABLE = 1, WRITABLE = 2, CACHEABLE = 4 };

#define ROM (READABLE | CACHEABLE)
#define NORMAL (READABLE | WRITABLE | CACHEABLE)
#define NO_OWNER 0xffff
