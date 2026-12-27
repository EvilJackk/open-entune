/* Start-up program for the QEMU machine "vexpress-a15": prepares memory, the page tables and the
   QNX 6.5 system page, and enters the unit's own kernel. Own code. The layouts come from the public
   QNX 6.5 manual "Building Embedded Systems", from the Apache-licensed QNX startup library and from
   what the kernel itself reads. */

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
#include "system_page.h"

#ifndef RAM_MB
#define RAM_MB 1024
#endif
#ifndef CPUS
#define CPUS 1
#endif

#define PAGE 4096
#define ROUND_UP(number, step) (((number) + (step) - 1) & ~((step) - 1))

/* ---- Physical addresses ---- */

/* Memory starts at the same place as in the unit. */
#define RAM 0x80000000u
#define RAM_LAST (RAM + (RAM_MB << 20) - 1)
/* QEMU puts the image file system here. */
#define IMAGE 0x80010000u
/* This program, see startup.ld */
#define STARTUP 0x2e000000
#define STARTUP_SIZE 0x100000
/* The unit keeps its message log here, outside normal memory. */
#define UNIT_LOG 0x9fe00000u
#define UNIT_LOG_END 0xa0000000u

#define UART 0x1c090000u
#define BOARD_REGISTERS 0x1c010000u
#define CLOCK 0x1c170000u
#define INTERRUPTS 0x2c001000u     /* interrupt controller, the part all processors share */
#define CPU_INTERRUPTS 0x2c002000u /* interrupt controller, the part of each processor */

/* ---- Virtual addresses ---- */

#define DIRECT_MAP 0xe0000000u
#define DIRECT_MAP_MB (RAM_MB < 256u ? RAM_MB : 256u)
/* System page, processor pages, page tables */
#define START_AREA 0xfc400000u
/* callouts.S uses the same addresses. */
#define DEVICES 0xfc7f0000u
/* Window onto all second-level tables */
#define TABLE_WINDOW 0xff800000u
#define TRAP_PAGE 0xffff0000u
#define CPU_PAGE (TRAP_PAGE + PAGE)

/* ---- Device registers ---- */

#define REGISTER(address) (*(volatile u32 *)(address))

enum { UART_FLAGS = 0x18, UART_CONTROL = 0x30, UART_FULL = 0x20, UART_ON = 0x301 };

enum {
    IRQ_SWITCH = 0,
    IRQ_ENABLE = 0x100,
    IRQ_DISABLE = 0x180,
    IRQ_CLEAR_PENDING = 0x280,
    IRQ_PRIORITY = 0x400,
    IRQ_TARGET = 0x800,
    IRQ_TRIGGER = 0xc00,
    CPU_IRQ_SWITCH = 0,
    CPU_IRQ_LOWEST_PRIORITY = 4,
};

#define IRQ_COUNT 288
/* Interrupts below this number belong to one processor. */
#define CPU_IRQ_COUNT 32
#define FOUR_PRIORITIES 0xa0a0a0a0
#define TIMER_IRQ 27 /* the virtual timer */

/* Bits of the system control register: alignment checks, MMU and caches on, and so on. */
#define SCTLR_BITS ((1 << 13) | 0x7f | (1 << 12) | (1 << 11) | (1 << 10) | (1 << 23))
/* How the processor reads the page tables: shared, cached */
#define TABLE_WALK 0x4a

/* In start.S: switches the MMU on and calls entry(system_page, cpu). */
extern void vstart(u32 system_page, u32 entry, u32 cpu, u32 tables, u32 sctlr)
    __attribute__((noreturn));

/* The parts of startup_main are always inlined. That gives the same machine code as one long
   function. */
#define INLINED static inline __attribute__((always_inline))

/* ---- Messages on the serial line ---- */

static void print_char(int c) {
    while (REGISTER(UART + UART_FLAGS) & UART_FULL) {
    }
    REGISTER(UART) = c;
}

static void print(const char *text) {
    for (; *text; text++) {
        if (*text == '\n')
            print_char('\r');
        print_char(*text);
    }
}

static void print_hex(u32 number) {
    for (int shift = 28; shift >= 0; shift -= 4)
        print_char("0123456789abcdef"[(number >> shift) & 15]);
}

static void print_number(const char *text, u32 number) {
    print(text);
    print_hex(number);
    print("\n");
}

/* ---- Library functions, also called by code that the compiler makes ---- */

void *memset(void *target, int value, unsigned size) {
    u8 *to = target;
    while (size--)
        *to++ = value;
    return target;
}

void *memcpy(void *target, const void *source, unsigned size) {
    u8 *to = target;
    const u8 *from = source;
    while (size--)
        *to++ = *from++;
    return target;
}

static int text_length(const char *text) {
    int length = 0;
    while (text[length])
        length++;
    return length;
}

/* ---- Memory and page tables ---- */

/* l1_tables and l2_directories: one table for each processor, physical addresses. The directory is
   a second-level table that maps all second-level tables into TABLE_WINDOW. */
static u32 next_memory, next_address = START_AREA, l1_tables, l2_directories;
static int cpu_count;

#define L1_SIZE 16384

static u32 allocate(u32 size, u32 step) {
    next_memory = ROUND_UP(next_memory, step);
    u32 memory = next_memory;
    next_memory += size;
    memset((void *)memory, 0, size);
    return memory;
}

/* Bits of an entry for a page of 4 KB */
enum {
    SMALL_PAGE = 2,
    NO_EXECUTE = 1,
    CACHED = 0xc,
    WRITE_ALLOCATE = 0x40,
    SHARED = 0x400,
    NOT_GLOBAL = 0x800,
    KERNEL_WRITES = 0x10,
    KERNEL_READS = 0x210,
    USER_WRITES = 0x30,
    USER_READS = 0x220,
    USER_READS_KERNEL_WRITES = 0x20,
    /* all bits that have to do with the cache */
    CACHE_MASK = 0x1cc,
};

#define NORMAL_PAGE (SMALL_PAGE | CACHED | WRITE_ALLOCATE | SHARED)
#define USER_READ (NORMAL_PAGE | USER_READS | NOT_GLOBAL)
#define USER_WRITE (NORMAL_PAGE | USER_WRITES | NOT_GLOBAL)
#define KERNEL_READ (NORMAL_PAGE | KERNEL_READS)
#define KERNEL_WRITE (NORMAL_PAGE | KERNEL_WRITES)
#define SYSTEM_PAGE (NORMAL_PAGE | USER_READS_KERNEL_WRITES)
#define TABLE_PAGE ((KERNEL_WRITE & ~CACHE_MASK) | NO_EXECUTE | CACHED | WRITE_ALLOCATE)
#define DEVICE_PAGE (SMALL_PAGE | KERNEL_WRITES | NO_EXECUTE | 4)

/* Entry of a first-level table for 1 MB: kernel reads and writes, cached, shared */
#define SECTION (2 | 0xc | (1 << 10) | (1 << 12) | (1 << 16))

/* Puts a second-level table for the 4 MB around address into the tables of one processor. */
static void add_table(int cpu, u32 table, u32 address) {
    ((u32 *)(l2_directories + cpu * PAGE))[address >> 22] = (table | KERNEL_WRITE) & ~CACHE_MASK;
    u32 *l1 = (u32 *)(l1_tables + cpu * L1_SIZE) + ((address >> 20) & ~3);
    for (int i = 0; i < 4; i++)
        l1[i] = (table + i * 1024) | 1;
}

/* Maps one page. for_all: a new second-level table is used by all processors. */
static void map_page(int cpu, u32 address, u32 entry, int for_all) {
    u32 *l1 = (u32 *)(l1_tables + cpu * L1_SIZE) + ((address >> 20) & ~3);
    if (!(*l1 & 3)) {
        u32 table = allocate(PAGE, PAGE);
        if (for_all)
            for (int other = 0; other < cpu_count; other++)
                add_table(other, table, address);
        else
            add_table(cpu, table, address);
    }
    ((u32 *)(*l1 & ~0xfffu))[(address >> 12) & 1023] = entry;
}

static void map(u32 address, u32 memory, u32 size, u32 bits) {
    size = ((memory & 4095) + size + 4095) & ~4095u;
    address &= ~4095u;
    memory &= ~4095u;
    for (; size; size -= PAGE, address += PAGE, memory += PAGE)
        for (int cpu = 0; cpu < cpu_count; cpu++)
            map_page(cpu, address, memory | bits, 1);
}

/* Maps memory at the next free address of the start area. Returns the address. */
static u32 map_next(u32 memory, u32 size, u32 bits) {
    u32 address = next_address;
    map(address, memory, size, bits);
    next_address += (size + 4095) & ~4095u;
    return address;
}

static void map_section(u32 address, u32 memory) {
    for (int cpu = 0; cpu < cpu_count; cpu++)
        ((u32 *)(l1_tables + cpu * L1_SIZE))[address >> 20] = memory | SECTION;
}

/* ---- System page ---- */

#define SYSTEM_PAGE_SIZE 8192
#define HEADER_SIZE 0x100

/* The system page: physical address, virtual address and used bytes */
static struct system_page *system_page;
static u32 system_page_address, system_page_used;

static void *add_section(u32 entry, u32 size) {
    system_page_used = (system_page_used + 7) & ~7u;
    struct section *section = (struct section *)((u8 *)system_page + entry);
    section->offset = system_page_used;
    section->size = size;
    void *start = (u8 *)system_page + system_page_used;
    system_page_used += size;
    return start;
}

#define ADD_SECTION(name, size) add_section(__builtin_offsetof(struct system_page, name), size)

/* Copies a call-out into the system page. Returns its virtual address. */
static u32 add_callout(const u8 *start, const u8 *end) {
    system_page_used = (system_page_used + 7) & ~7u;
    u32 address = system_page_address + system_page_used;
    memcpy((u8 *)system_page + system_page_used, start, end - start);
    system_page_used += end - start;
    return address;
}

#define CALLOUT(name)                                                                              \
    ({                                                                                             \
        extern const u8 callout_##name[], callout_##name##_end[];                                  \
        add_callout(callout_##name, callout_##name##_end);                                         \
    })
#define CALLOUT_SIZE(name)                                                                         \
    ({                                                                                             \
        extern const u8 callout_##name[], callout_##name##_end[];                                  \
        (u32)(callout_##name##_end - callout_##name);                                              \
    })

static char *strings;
static u32 strings_size;

/* Position of a text in the strings section. Adds the text if it is new. */
static u32 string(const char *text) {
    u32 position = 0;
    while (position < strings_size) {
        const char *a = strings + position, *b = text;
        while (*a && *a == *b)
            a++, b++;
        if (!*a && !*b)
            return position;
        position += text_length(strings + position) + 1;
    }
    memcpy(strings + strings_size, text, text_length(text) + 1);
    position = strings_size;
    strings_size += text_length(text) + 1;
    return position;
}

static struct memory_range *ranges;
static int range_count;

/* Adds an entry to the memory list. Returns its position, which other entries use as owner. */
static u32 add_range(u64 start, u64 end, int attributes, const char *name, u32 owner) {
    struct memory_range *range = &ranges[range_count];
    range->start = start;
    range->end = end;
    range->owner = owner;
    range->name = string(name);
    range->attributes = attributes;
    range->priority = 100;
    return 32 * range_count++;
}

/* ---- Processors ---- */

static volatile u32 cpu_to_start, waiting_entry;

/* What every processor sets for itself */
static void prepare_this_cpu(void) {
    /* allow the floating-point unit */
    u32 value;
    __asm__ volatile("mrc p15,0,%0,c1,c0,2" : "=r"(value));
    value |= 0xf << 20;
    __asm__ volatile("mcr p15,0,%0,c1,c0,2\nisb" ::"r"(value));
    if (CPUS > 1) {
        /* keep the caches of the processors equal */
        __asm__ volatile("mrc p15,0,%0,c1,c0,1" : "=r"(value));
        value |= 0x40;
        __asm__ volatile("mcr p15,0,%0,c1,c0,1" ::"r"(value));
    }
    REGISTER(INTERRUPTS + IRQ_DISABLE) = ~0u;
    REGISTER(INTERRUPTS + IRQ_CLEAR_PENDING) = ~0u;
    for (int i = 0; i < CPU_IRQ_COUNT; i += 4)
        REGISTER(INTERRUPTS + IRQ_PRIORITY + i) = FOUR_PRIORITIES;
    /* the signals between processors */
    REGISTER(INTERRUPTS + IRQ_ENABLE) = 0xffff;
    REGISTER(CPU_INTERRUPTS + CPU_IRQ_LOWEST_PRIORITY) = 0xf0;
    REGISTER(CPU_INTERRUPTS + CPU_IRQ_SWITCH) = 1;
}

/* start.S calls this on the second processor. */
void startup_ap(u32 cpu) {
    prepare_this_cpu();
    while (cpu_to_start != cpu)
        __asm__ volatile("dmb");
    __asm__ volatile("dmb");
    vstart(system_page_address, waiting_entry, cpu, (l1_tables + cpu * L1_SIZE) | TABLE_WALK,
           SCTLR_BITS);
}

INLINED void start_other_cpus(struct smp *smp) {
    for (int cpu = 1; cpu < cpu_count; cpu++) {
        smp->pending = 1;
        __asm__ volatile("dmb");
        cpu_to_start = cpu;
        /* the call-out smp_spin clears it */
        while (((volatile struct smp *)smp)->pending)
            __asm__ volatile("dmb");
    }
}

/* ---- Memory maps ---- */

INLINED void map_devices(void) {
    map(DEVICES, INTERRUPTS, PAGE, DEVICE_PAGE);
    map(DEVICES + 0x1000, CPU_INTERRUPTS, PAGE, DEVICE_PAGE);
    map(DEVICES + 0x2000, UART, PAGE, DEVICE_PAGE);
    map(DEVICES + 0x3000, BOARD_REGISTERS, PAGE, DEVICE_PAGE);
}

/* Positions of fields in an ELF file and in the description of one of its parts */
enum { ELF_ENTRY = 0x18, ELF_PARTS = 0x1c, ELF_PART_COUNT = 0x2c };

enum {
    PART_TYPE = 0,
    PART_OFFSET = 4,
    PART_ADDRESS = 8,
    PART_FILE_SIZE = 16,
    PART_MEMORY_SIZE = 20,
    PART_FLAGS = 24,
    PART_HEADER_SIZE = 32,
};

enum { ELF_LOAD = 1, ELF_WRITABLE = 2 };

/* Maps the parts of the kernel where they are in the image. Returns the entry address. */
INLINED u32 map_kernel(u32 kernel) {
    u32 entry = REGISTER(kernel + ELF_ENTRY);
    u16 count = *(u16 *)(kernel + ELF_PART_COUNT);
    u32 part = kernel + REGISTER(kernel + ELF_PARTS);
    for (int i = 0; i < count; i++, part += PART_HEADER_SIZE) {
        if (REGISTER(part + PART_TYPE) != ELF_LOAD)
            continue;
        u32 address = REGISTER(part + PART_ADDRESS);
        /* not used: both parts have the same size in the file and in memory */
        (void)REGISTER(part + PART_FILE_SIZE);
        u32 size = REGISTER(part + PART_MEMORY_SIZE);
        u32 flags = REGISTER(part + PART_FLAGS);
        u32 memory = kernel + REGISTER(part + PART_OFFSET);
        map(address, memory, size, (flags & ELF_WRITABLE) ? KERNEL_WRITE : KERNEL_READ);
        print_number("kernel segment at ", address);
    }
    return entry;
}

/* Every exception vector jumps through the word 0x18 behind it. The kernel fills these words. */
INLINED void map_trap_page(void) {
    u32 page = allocate(PAGE, PAGE);
    for (int i = 0; i < 8; i++)
        ((u32 *)page)[i] = 0xe59ff018;
    for (int cpu = 0; cpu < cpu_count; cpu++)
        map_page(cpu, TRAP_PAGE, page | KERNEL_WRITE, 0);
}

/* ---- Contents of the system page ---- */

INLINED void fill_callouts(struct callouts *callouts) {
    callouts->reboot = CALLOUT(reboot);
    callouts->power = CALLOUT(power);
    callouts->timer_load = CALLOUT(timer_load);
    callouts->timer_reload = CALLOUT(timer_reload);
    callouts->timer_value = CALLOUT(timer_value);
    callouts->debug[0].display_char = callouts->debug[1].display_char = CALLOUT(display_char);
    callouts->debug[0].poll_key = callouts->debug[1].poll_key = CALLOUT(poll_key);
    callouts->debug[0].break_detect = callouts->debug[1].break_detect = CALLOUT(break_detect);
}

INLINED void fill_cpu(struct cpu *cpu) {
    cpu->kind = 0x412fc0f2;
    cpu->mhz = 1000;
    /* floating point, MMU, ARMv7, NEON; 8: more than one processor */
    cpu->flags = 0xc0000076u | (cpu_count > 1 ? 8 : 0);
    cpu->instruction_cache = 1;
    cpu->data_cache = 0;
    cpu->name = string("Cortex A15");
}

enum { LAST_CACHE = 0xff };

enum { INSTRUCTIONS = 1, DATA = 2, SNOOPED = 8, PHYSICAL_ADDRESS = 0x40 };

INLINED void fill_caches(struct cache *caches) {
    u32 control = CALLOUT(cache_control);
    caches[0].next = LAST_CACHE;
    caches[0].line_size = 64;
    caches[0].line_count = 512;
    caches[0].flags = DATA | PHYSICAL_ADDRESS | SNOOPED;
    caches[0].control = control;
    caches[1].next = LAST_CACHE;
    caches[1].line_size = 64;
    caches[1].line_count = 512;
    caches[1].flags = INSTRUCTIONS | SNOOPED;
    caches[1].control = control;
}

INLINED void fill_arm(struct arm *arm) {
    arm->page_flush = CALLOUT(page_flush);
    arm->page_flush_deferred = CALLOUT(page_flush_deferred);
    arm->user_read = USER_READ;
    arm->user_write = USER_WRITE;
    arm->kernel_read = KERNEL_READ;
    arm->kernel_write = KERNEL_WRITE;
    arm->cache_mask = CACHE_MASK;
    arm->clock_cycles = CALLOUT(clock_cycles);
    arm->table_walk = TABLE_WALK;
    arm->table_page = NO_EXECUTE | WRITE_ALLOCATE | CACHED | SHARED;
}

INLINED void fill_time(struct time *time) {
    u32 hz;
    __asm__("mrc p15,0,%0,c14,c0,0" : "=r"(hz));
    print_number("timer Hz ", hz);
    time->cycles_per_second = hz;
    time->cycles_per_second_high = 0;
    /* length of a timer cycle, in units of 10^-15 seconds */
    time->timer_rate = 4000000000u / (hz / 1000) * 250;
    time->timer_scale = -15;
    /* one tick is a millisecond */
    time->nanoseconds_per_tick = 1000000;
    time->timer_load = hz / 1000;
    time->interrupt = TIMER_IRQ;
    time->first_year = 1970;
    u32 now = REGISTER(CLOCK);
    time->boot_time = now;
    u64 nanoseconds = now * 1000000000ull;
    time->nanoseconds = (u32)nanoseconds;
    time->nanoseconds_high = nanoseconds >> 32;
}

enum { LOAD_SYSTEM_PAGE = 0x8000, LOAD_MASK_COUNT = 0x1000 };

INLINED void fill_interrupts(struct interrupts *interrupts) {
    interrupts->first = 0;
    interrupts->count = IRQ_COUNT;
    /* not behind another interrupt controller */
    interrupts->cascade = 0x7fffffff;
    interrupts->cpu_first = 0;
    interrupts->cpu_distance = 0;
    interrupts->identify.flags = LOAD_SYSTEM_PAGE;
    interrupts->identify.size = CALLOUT_SIZE(interrupt_identify);
    interrupts->identify.code = CALLOUT(interrupt_identify);
    interrupts->finish.flags = LOAD_SYSTEM_PAGE | LOAD_MASK_COUNT;
    interrupts->finish.size = CALLOUT_SIZE(interrupt_finish);
    interrupts->finish.code = CALLOUT(interrupt_finish);
    interrupts->mask = CALLOUT(interrupt_mask);
    interrupts->unmask = CALLOUT(interrupt_unmask);
    interrupts->config = CALLOUT(interrupt_config);
}

/* The memory list without the free memory. Returns the entry for the whole RAM. */
INLINED u32 fill_ranges(u32 image_size) {
    /* The empty text gets position 0. */
    string("");
    u32 all = add_range(0, 0xffffffffu, NORMAL, "memory", NO_OWNER);
    u32 ram = add_range(RAM, RAM_LAST, NORMAL, "ram", all);
    add_range(IMAGE, IMAGE + image_size - 1, ROM, "imagefs", all);
    add_range(RAM, RAM + (DIRECT_MAP_MB << 20) - 1, NORMAL, "1to1", all);
    return ram;
}

/* Returns the start of the free memory. */
INLINED u32 add_free_memory(u32 ram) {
    u32 free = (next_memory + 4095) & ~4095u;
    if (RAM_LAST > UNIT_LOG) {
        add_range(free, UNIT_LOG - 1, NORMAL, "sysram", ram);
        if (RAM_LAST > UNIT_LOG_END)
            add_range(UNIT_LOG_END, RAM_LAST, NORMAL, "sysram", ram);
    } else {
        add_range(free, RAM_LAST, NORMAL, "sysram", ram);
    }
    return free;
}

/* Names that the programs ask for. The machine name is the one of the unit. */
enum { HOST_NAME = 2, MACHINE = 5, ARCHITECTURE = 6 };

INLINED void fill_typed_strings(u8 *section) {
    static const struct {
        u32 type;
        const char *text;
    } names[] = {
        {HOST_NAME, "localhost"}, {MACHINE, "TI-DRA74X-EVM"}, {ARCHITECTURE, "armle"}, {0, 0}};

    u32 position = 0;
    for (int i = 0; names[i].type; i++) {
        const char *text = names[i].text;
        *(u32 *)(section + position) = names[i].type;
        memcpy(section + position + 4, text, text_length(text) + 1);
        position += (4 + text_length(text) + 1 + 3) & ~3;
    }
    *(u32 *)(section + position) = 0;
}

INLINED void fill_private(struct private *private, u32 kernel, u32 entry, u32 cpu_pages_address) {
    private->user_cpu_page = CPU_PAGE;
    private->user_system_page = system_page_address;
    private->kernel_cpu_page = cpu_pages_address;
    private->kernel_system_page = system_page_address;
    private->boot_programs[0].file = kernel;
    private->boot_programs[0].entry = entry;
    private->cpu_page_distance = PAGE;
    private->page_size = PAGE;
    private->ram_size = RAM_MB << 20;
    /* the instructions that programs use for a kernel call: svc 0, and an undefined one */
    private->kernel_call[0] = 0xef000000;
    private->kernel_call[1] = 0xe7ffffef;
}

INLINED void fill_header(u32 l1_address, u32 l2_address) {
    system_page->size = HEADER_SIZE;
    system_page->total_size = system_page_used;
    system_page->type = 4; /* ARM */
    system_page->cpu_count = cpu_count;
    system_page->arm_addresses[L1_ADDRESS] = l1_address;
    system_page->arm_addresses[L2_ADDRESS] = l2_address;
    system_page->arm_addresses[STARTUP_ADDRESS] = STARTUP;
    system_page->arm_addresses[STARTUP_BYTES] = STARTUP_SIZE;
}

/* ---- Main program ---- */

INLINED void check_image(const u32 *image) {
    if (image[0] != 0x67616d69) { /* "imag" */
        print("no image\n");
        for (;;)
            ;
    }
}

INLINED void print_result(u32 free) {
    if (system_page_used > SYSTEM_PAGE_SIZE)
        print("system page too big\n");
    print_number("system page at ", system_page_address);
    print_number("system page bytes ", system_page_used);
    print_number("free memory from ", free);
}

/* start.S calls this on the first processor. */
void startup_main(void) {
    REGISTER(UART + UART_CONTROL) = UART_ON;
    print("\nstart-up: own program on QEMU vexpress-a15\n");
    cpu_count = CPUS;
    const u32 *image = (const u32 *)IMAGE;
    check_image(image);
    u32 image_size = image[2];
    next_memory = IMAGE + image_size;
    print_number("image bytes ", image_size);
    /* mkimage.py leaves the position of the kernel in the first spare word. */
    u32 kernel = IMAGE + image[11];

    /* first page tables */
    l1_tables = allocate(cpu_count * L1_SIZE, L1_SIZE);
    l2_directories = allocate(cpu_count * PAGE, PAGE);
    for (int cpu = 0; cpu < cpu_count; cpu++)
        add_table(cpu, l2_directories + cpu * PAGE, TABLE_WINDOW);
    u32 l1_address = map_next(l1_tables, cpu_count * L1_SIZE, TABLE_PAGE);

    /* this program, until the kernel removes it */
    map_section(STARTUP, STARTUP);
    for (u32 i = 0; i < DIRECT_MAP_MB; i++)
        map_section(DIRECT_MAP + (i << 20), RAM + (i << 20));
    map_devices();
    u32 entry = map_kernel(kernel);
    map_trap_page();

    /* system page and processor pages */
    u32 memory = allocate(SYSTEM_PAGE_SIZE, PAGE);
    u32 cpu_pages = allocate(cpu_count * PAGE, PAGE);
    system_page = (struct system_page *)memory;
    system_page_address = map_next(memory, SYSTEM_PAGE_SIZE, SYSTEM_PAGE);
    u32 cpu_pages_address = map_next(cpu_pages, cpu_count * PAGE, SYSTEM_PAGE);
    u32 l2_address = map_next(l2_directories, cpu_count * PAGE, TABLE_PAGE);
    for (int cpu = 0; cpu < cpu_count; cpu++) {
        map_page(cpu, CPU_PAGE, (cpu_pages + cpu * PAGE) | SYSTEM_PAGE, 0);
        struct cpu_page *page = (struct cpu_page *)(cpu_pages + cpu * PAGE);
        page->system_page = system_page_address;
        page->cpu = cpu;
    }

    /* room for the sections */
    system_page_used = HEADER_SIZE;
    struct callouts *callouts = ADD_SECTION(callouts, 0x60);
    ADD_SECTION(callins, 0x40);
    struct private *private = ADD_SECTION(private, sizeof *private);
    struct arm *arm = ADD_SECTION(arm, 0x20);
    struct time *time = ADD_SECTION(time, 0x60);
    struct cpu *cpus = ADD_SECTION(cpus, cpu_count * sizeof *cpus);
    struct cache *caches = ADD_SECTION(caches, 2 * sizeof *caches);
    struct interrupts *interrupts = ADD_SECTION(interrupts, 0x40);
    struct smp *smp = ADD_SECTION(smp, 0x20);
    ADD_SECTION(power, 0x20);
    ADD_SECTION(hardware, 8);
    ranges = ADD_SECTION(memory, 12 * sizeof *ranges);
    strings = ADD_SECTION(strings, 0x100);
    u8 *typed_strings = ADD_SECTION(typed_strings, 0x60);

    fill_callouts(callouts);
    for (int i = 0; i < cpu_count; i++)
        fill_cpu(&cpus[i]);
    fill_caches(caches);
    fill_arm(arm);
    fill_time(time);

    /* interrupt controller: everything off, all interrupts go to the first processor */
    REGISTER(INTERRUPTS + IRQ_SWITCH) = 0;
    for (int i = 0; i < IRQ_COUNT / 32; i++) {
        REGISTER(INTERRUPTS + IRQ_DISABLE + 4 * i) = ~0u;
        REGISTER(INTERRUPTS + IRQ_CLEAR_PENDING + 4 * i) = ~0u;
    }
    for (int i = 0; i < IRQ_COUNT; i += 4)
        REGISTER(INTERRUPTS + IRQ_PRIORITY + i) = FOUR_PRIORITIES;
    for (int i = CPU_IRQ_COUNT; i < IRQ_COUNT; i += 4)
        REGISTER(INTERRUPTS + IRQ_TARGET + i) = 0x01010101;
    for (int i = CPU_IRQ_COUNT; i < IRQ_COUNT; i += 16)
        REGISTER(INTERRUPTS + IRQ_TRIGGER + i / 4) = 0;
    REGISTER(INTERRUPTS + IRQ_SWITCH) = 1;
    prepare_this_cpu();
    fill_interrupts(interrupts);

    smp->send_signal = CALLOUT(send_signal);
    waiting_entry = CALLOUT(smp_spin);
    u32 ram = fill_ranges(image_size);
    u32 free = add_free_memory(ram);
    system_page->memory.size = range_count * sizeof *ranges;
    fill_typed_strings(typed_strings);
    fill_private(private, kernel, entry, cpu_pages_address);
    fill_header(l1_address, l2_address);

    print_result(free);
    print_number("kernel entry ", entry);
    start_other_cpus(smp);
    vstart(system_page_address, entry, 0, l1_tables | TABLE_WALK, SCTLR_BITS);
}
