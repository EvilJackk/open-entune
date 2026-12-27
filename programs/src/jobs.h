/* jobs.h: what menu and toolbox both do on the unit. Everything here only reads from the unit.
   Include it after screen.h. */
#pragma once

static u8 block[65536];

/* Free storage in KB, for the report and as a sum. Returns how many could not be read. */
static u32 read_storage(u32 *free_sum, u32 *total_sum) {
    /* one folder of each partition; the first one is on the partition mounted at / */
    static const char *const partitions[] = {"/prog1",     "/fs/sd0/p3", "/fs/sd0/p4",
                                             "/fs/sd0/p5", "/fs/sd0/p6", "/fs/sd0/p7"};
    u32 i, kb, total, unreadable = 0;
    *free_sum = *total_sum = 0;
    for (i = 0; i < COUNT(partitions); i++) {
        total = 0;
        kb = free_kb(partitions[i], &total);
        *free_sum += kb;
        *total_sum += total;
        if (!total)
            unreadable++;
        fprintf(report,
                total ? "  storage %s: %u KB free of %u KB\n" : "  storage %s: not readable\n",
                i ? partitions[i] : "/", kb, total);
    }
    return unreadable;
}

/* Free memory in MB, 0 if it cannot be read. The size of /proc is the free memory. */
static u32 read_memory(void) {
    u32 status[64], mb = 0;
    int fd = open("/proc", O_RDONLY);
    if (fd >= 0) {
        memset(status, 0, sizeof status);
        if (!fstat64(fd, status) && !status[3])
            mb = status[2] >> 20;
        close(fd);
    }
    fprintf(report, "  memory: %u MB free\n", mb);
    return mb;
}

/* Copies the unit's log to a file on the drive. Returns 0 if the drive is full or was pulled. Then
   there is no file: half a copy is no use, and the report may need the space. */
static int copy_log(const char *path) {
    FILE *f = fopen(path, "w");
    u32 at, i, *words = (u32 *)block;
    const u32 log_size = LOG_SIZE + 0x1000;
    int good = 1;
    for (at = 0; f && good && at < log_size; at += sizeof block) {
        u32 n = log_size - at < sizeof block ? log_size - at : sizeof block;
        for (i = 0; i < n / 4; i++)
            words[i] = R32(log_memory - 0x20 + at + 4 * i);
        good = fwrite(block, 1, n, f) == n;
        poll();
    }
    /* without fsync() the end could still be on its way when the drive is unplugged */
    if (good && f && (fflush(f) || fsync(fileno(f))))
        good = 0;
    if (!f || fclose(f))
        good = 0;
    if (!good)
        unlink(path);
    fprintf(report, "  %s\n", good ? "done" : "FAILED");
    return good;
}

/* From now on poll() notes taps and screens. */
static void start_recording(void) {
    timeline_length = tap_count = screen_count = 0;
    taps_read = taps_used();
    recording_start = now();
    recording = 1;
    fprintf(report, "RECORDING at %u\n", recording_start);
}

/* Writes what was recorded, to the report or to another file. */
static void end_recording(FILE *f) {
    recording = 0;
    fwrite(timeline, 1, timeline_length, f);
    fprintf(f, "  %u taps, %u screens opened\n", tap_count, screen_count);
}
