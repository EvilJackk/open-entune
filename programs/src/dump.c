/* dump: copies the whole head unit to the USB drive. On the unit it only opens things for reading,
   it writes only to the USB drive. unpack/unpack_dump.py checks and unpacks the copy on the PC.

   The copy is made of many files, each with 16 MB of the unit and its own check values, and each
   one is flushed and closed before the next one starts. So the drive may be pulled or the truck
   switched off at any moment: the next run keeps every complete file and goes on from there.

   Usage: dump <report file> <list file> <folder on the USB drive>

   The list says what to copy, in this order:
     start                                      show the message at the start
     dev <item> <device> <sectors> <first part> <last part> <used %>
                                                copy these 16 MB parts of a storage device
     again <item> <device> <sectors>            read all of it once more, copy the parts that
                                                have changed
     box <item> [<tries, normally 2>]           many small things in one item, up to "end":
       phys <hex address> <hex size>              memory by its address
       shm <name>                                 shared memory by its name
       nor <hex address> <hex size>               the start-up chip
     end
     check [<item>]                             read the copy back from the drive and compare */
#include "screen.h"
#include "lz4.h"
#include "md5.h"

/* FromDrv_ReadAdr_2(address, size, buffer) in libacua.so: the unit's own way to read the start-up
   chip. peripheral.exe does the reading. */
extern int _Z17FromDrv_ReadAdr_2jiPh(u32, int, u8 *);

#define PART (16u << 20) /* bytes of the unit per file */
#define PART_SECTORS (PART / 512)
#define BLOCK 65536u       /* one read */
#define PIECE 4096u        /* after a read error: the smallest piece that is tried alone */
#define FILLER 0xdeadbeefu /* stands for what could not be read */
#define MAX_PASS 9         /* each new copy of a changed part gets the next pass number */
#define BAD_LIMIT 512      /* so many unreadable pieces in one part: give up on the device */

/* why a file could not be written */
enum { DRIVE_GONE = 1, DRIVE_FULL = 2 };

static const char *copy_folder, *list_path;
static u8 *part_buffer;
static char path[256], list_line[256], message[96];
static u8 packed_block[BLOCK + 16];

/* counters of this run */
static u32 kb_read, ms_read, kb_packed, ms_packing, kb_written, ms_written;
static u32 unreadable_pieces, parts_written, items_skipped, bad_files, copy_again, items_not_opened;
/* for the estimate: what is still to do, and what is on the drive */
static u32 left_kb, left_used_kb, left_again_kb, stored_kb;
static int estimate_on_screen, estimate_shown;
static u32 copy_start, last_poll, last_progress;

static int same(const void *a, const void *b, u32 n) {
    const u8 *x = a, *y = b;
    while (n--)
        if (*x++ != *y++)
            return 0;
    return 1;
}

/* Writes the report to the drive. When the drive was pulled: stop without another word. */
static void save_report(int flush_drive) {
    if (fflush(report) || ferror(report))
        quit(5);
    if (flush_drive && fsync(fileno(report)))
        quit(5);
}

/* Called at least once per block. Looks at the camera and the messages every quarter second. */
static void breathe(void) {
    u32 time = now();
    if (time - last_poll < 250)
        return;
    poll();
    if (estimate_on_screen && (answer_in_history || slot_answer >= 0)) {
        estimate_on_screen = 0;
        asked_at = 0;
    }
    last_poll = now();
}

/* Writing one file, in blocks */
static int out_fd;
static u8 out_buffer[BLOCK];
static u32 out_used, out_size;
static int out_error;
static md5_t out_md5;

static int write_error(void) {
    return errno == ENOSPC ? DRIVE_FULL : DRIVE_GONE;
}

static void flush_out(void) {
    u32 done = 0, start = now();
    int n;
    while (done < out_used && !out_error) {
        n = write(out_fd, out_buffer + done, out_used - done);
        if (n <= 0)
            out_error = write_error();
        else
            done += n;
    }
    ms_written += now() - start;
    kb_written += out_used >> 10;
    out_used = 0;
    breathe();
}

static void out(const void *data, u32 size) {
    const u8 *p = data;
    u32 n;
    md5_add(&out_md5, p, size);
    out_size += size;
    while (size && !out_error) {
        n = BLOCK - out_used;
        if (n > size)
            n = size;
        memcpy(out_buffer + out_used, p, n);
        out_used += n;
        p += n;
        size -= n;
        if (out_used == BLOCK)
            flush_out();
    }
}

static int is_one_value(const u8 *data, u32 size) {
    const u32 *word = (const u32 *)data, *end = (const u32 *)(data + size);
    u32 value = *word;
    if (size & 3)
        return 0;
    while (word < end)
        if (*word++ != value)
            return 0;
    return 1;
}

/* A file starts with this. Then come the blocks, each after a word with its size and kind. */
typedef struct {
    char magic[8];
    char item[16];
    u32 number, pass, size, blocks, offset_lo, offset_hi, time, is_last, bad, zero;
} header_t;

#define BLOCK_PACKED (1u << 24)
#define BLOCK_ONE_VALUE (2u << 24)

/* A file ends with this. */
typedef struct {
    char magic[8];
    u32 file_size, bad; /* the size does not include this trailer */
    u8 data_md5[16], file_md5[16];
} trailer_t;

static void set_part_path(const char *item, u32 number, u32 pass) {
    sprintf(path, "%s/%s_%04u_%u.prt", copy_folder, item, number, pass);
}

/* Writes the first size bytes of the part buffer as one file. Only a file that was written
   completely, flushed and closed ends with a valid trailer. Returns 0 or what went wrong. */
static int write_part(const char *item, u32 number, u32 pass, u32 is_last, u32 bad, u32 size) {
    header_t header;
    trailer_t trailer;
    md5_t md5;
    u32 at, n, word, start, packed = 0, written_before;
    int packed_word;
    /* When the report cannot be written, the drive was pulled, even if another one is there now. */
    save_report(0);
    memset(&header, 0, sizeof header);
    memset(&trailer, 0, sizeof trailer);
    memcpy(header.magic, "ENTDUMP1", 8);
    for (at = 0; at < 15 && item[at]; at++)
        header.item[at] = item[at];
    header.number = number;
    header.pass = pass;
    header.size = size;
    header.blocks = (size + BLOCK - 1) / BLOCK;
    header.offset_lo = number << 24;
    header.offset_hi = number >> 8;
    header.time = now();
    header.is_last = is_last;
    header.bad = bad;
    set_part_path(item, number, pass);
    start = now();
    written_before = ms_written;
    /* The folder is not created: it exists only on the USB drive. */
    out_fd = open64(path, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (out_fd < 0)
        return write_error();
    out_used = out_size = out_error = 0;
    md5_init(&out_md5);
    md5_init(&md5);
    out(&header, sizeof header);
    for (at = 0; at < size && !out_error; at += n) {
        n = size - at < BLOCK ? size - at : BLOCK;
        md5_add(&md5, part_buffer + at, n);
        if (is_one_value(part_buffer + at, n)) { /* empty space */
            word = BLOCK_ONE_VALUE | 4;
            out(&word, 4);
            out(part_buffer + at, 4);
        } else {
            packed += n;
            word = lz4_pack(part_buffer + at, n, packed_block, n - n / 16);
            if (word) {
                packed_word = BLOCK_PACKED | word;
                out(&packed_word, 4);
                out(packed_block, word);
            } else {
                word = n;
                out(&word, 4);
                out(part_buffer + at, n);
            }
        }
        if (!(at & 0xfffff))
            delay(1);
        breathe();
    }
    memcpy(trailer.magic, "ENTDEND1", 8);
    trailer.file_size = out_size;
    trailer.bad = bad;
    md5_end(&md5, trailer.data_md5);
    md5_end(&out_md5, trailer.file_md5);
    md5_init(&out_md5);
    out(&trailer, sizeof trailer);
    if (!out_error)
        flush_out();
    at = now();
    if (!out_error && fsync(out_fd))
        out_error = DRIVE_GONE;
    if (close(out_fd) && !out_error)
        out_error = DRIVE_GONE;
    ms_written += now() - at;
    if (out_error)
        return out_error;
    parts_written++;
    kb_packed += packed >> 10;
    ms_packing += now() - start;
    stored_kb += out_size >> 10;
    fprintf(report,
            "%s part %u pass %u: %u KB, stored %u KB, wrote for %u of %u ms, "
            "md5 %08x%08x%08x%08x%s\n",
            item, number, pass, size >> 10, out_size >> 10, ms_written - written_before,
            now() - start, __builtin_bswap32(((u32 *)trailer.data_md5)[0]),
            __builtin_bswap32(((u32 *)trailer.data_md5)[1]),
            __builtin_bswap32(((u32 *)trailer.data_md5)[2]),
            __builtin_bswap32(((u32 *)trailer.data_md5)[3]), bad ? "  WITH UNREADABLE PLACES" : "");
    return 0;
}

/* Reads header and trailer of a file in the copy. Returns 1 if it is complete, 0 if not, -1 if
   there is none. */
static int is_complete(const char *item, u32 number, u32 pass, header_t *header,
                       trailer_t *trailer) {
    int fd, size, ok;
    set_part_path(item, number, pass);
    fd = open64(path, O_RDONLY);
    if (fd < 0)
        return -1;
    size = lseek(fd, 0, SEEK_END);
    ok = size >= (int)(sizeof *header + sizeof *trailer) && lseek(fd, 0, SEEK_SET) == 0 &&
         read(fd, header, sizeof *header) == sizeof *header &&
         lseek(fd, size - (int)sizeof *trailer, SEEK_SET) == size - (int)sizeof *trailer &&
         read(fd, trailer, sizeof *trailer) == sizeof *trailer;
    close(fd);
    return ok && same(header->magic, "ENTDUMP1", 8) && same(trailer->magic, "ENTDEND1", 8) &&
           trailer->file_size == size - sizeof *trailer && header->number == number &&
           header->pass == pass;
}

/* The highest pass of a part with a complete file, 0 = none */
static u32 newest_pass(const char *item, u32 number, header_t *header, trailer_t *trailer) {
    u32 pass, newest = 0;
    int complete;
    header_t this_header;
    trailer_t this_trailer;
    for (pass = 1; pass <= MAX_PASS; pass++) {
        complete = is_complete(item, number, pass, &this_header, &this_trailer);
        if (complete < 0)
            break;
        if (complete) {
            newest = pass;
            *header = this_header;
            *trailer = this_trailer;
        }
    }
    return newest;
}

/* Ends the program after a failed write. */
static void check_write(int error) {
    if (!error)
        return;
    if (error == DRIVE_FULL) {
        unlink(path);
        fprintf(report, "RESULT: THE USB DRIVE IS FULL (30)\nEND\n");
        fclose(report);
        alarm(60);
        printf("exit 30\n");
        fflush((FILE *)0);
        if (wait_camera_off(CAMERA_WAIT)) {
            send(CID_BEEP, 2);
            show(1, "The USB drive is full. Press OK, then unplug it.");
        }
        _exit(30);
    }
    printf("cannot write to the drive, stopping\n");
    quit(5);
}

/* Reads one part of a device into the part buffer. Returns the number of unreadable pieces. */
static u32 read_part(int fd, u32 number, u32 size, const char *item) {
    u32 at = 0, bad = 0, n, k, start = now();
    int result;
    const long long part_offset = (long long)number << 24;
    lseek64(fd, part_offset, SEEK_SET);
    while (at < size) {
        n = size - at < BLOCK ? size - at : BLOCK;
        result = read(fd, part_buffer + at, n);
        if (result > 0) {
            at += result;
            breathe();
            continue;
        }
        /* An error, or the end of the device: try this block again in small pieces. */
        for (k = 0; k < n; k += PIECE) {
            u32 piece = n - k < PIECE ? n - k : PIECE, i;
            breathe();
            if (bad < BAD_LIMIT &&
                lseek64(fd, part_offset + at + k, SEEK_SET) == part_offset + at + k &&
                read(fd, part_buffer + at + k, piece) == (int)piece)
                continue;
            for (i = 0; i < piece / 4; i++)
                ((u32 *)(part_buffer + at + k))[i] = FILLER;
            if (bad++ < 20)
                fprintf(report, "UNREADABLE: %s sector %u: %s\n", item,
                        number * PART_SECTORS + (at + k) / 512, strerror(errno));
        }
        at += n;
        lseek64(fd, part_offset + at, SEEK_SET);
    }
    kb_read += size >> 10;
    ms_read += now() - start;
    unreadable_pieces += bad;
    return bad;
}

/* Small empty files in the copy folder remember what is finished. */
static int note(const char *what, const char *suffix, int make) {
    int fd;
    sprintf(path, "%s/%s%s", copy_folder, what, suffix);
    fd = open64(path, make ? O_WRONLY | O_CREAT | O_TRUNC : O_RDONLY, 0666);
    if (fd < 0) {
        if (make)
            check_write(write_error());
        return 0;
    }
    if (make && fsync(fd))
        check_write(DRIVE_GONE);
    if (close(fd) && make)
        check_write(DRIVE_GONE);
    return 1;
}

#define has_note(what, suffix) note(what, suffix, 0)
#define make_note(what, suffix) note(what, suffix, 1)

/* Takes the next number from a line of the list. */
static u32 next_number(char **line, u32 base) {
    u32 value = 0, digit;
    while (**line == ' ')
        ++*line;
    for (;; ++*line) {
        char c = **line;
        digit = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : 99;
        if (digit >= base)
            return value;
        value = value * base + digit;
    }
}

/* Takes the next word from a line of the list. */
static char *next_word(char **line) {
    char *start;
    while (**line == ' ')
        ++*line;
    start = *line;
    while (**line && **line != ' ')
        ++*line;
    if (**line)
        *(*line)++ = 0;
    return start;
}

/* The next line that is not empty and not a comment, 0 at the end of the list */
static char *next_line(FILE *list) {
    u32 length;
    do {
        if (!fgets(list_line, sizeof list_line, list))
            return 0;
        length = strlen(list_line);
        while (length && (u8)list_line[length - 1] <= ' ')
            list_line[--length] = 0;
    } while (!length || list_line[0] == '#');
    return list_line;
}

/* Bytes in one part of a device, 0 behind its end */
static u32 part_size(u32 sectors, u32 number) {
    u32 parts = (sectors + PART_SECTORS - 1) / PART_SECTORS;
    return number >= parts      ? 0
           : number + 1 < parts ? PART
                                : (sectors - number * PART_SECTORS) * 512;
}

/* Adds up what is still missing. Only for the estimate. */
static void plan(void) {
    FILE *list = fopen(list_path, "r");
    char *line, *command, *item;
    u32 sectors, number, first, last, used_percent;
    header_t header;
    trailer_t trailer;
    if (!list)
        return;
    left_kb = left_used_kb = left_again_kb = 0;
    while ((line = next_line(list))) {
        command = next_word(&line);
        if (same(command, "again", 6)) {
            item = next_word(&line);
            next_word(&line);
            if (!has_note(item, ".looked"))
                left_again_kb += next_number(&line, 10) / 2;
            continue;
        }
        if (!same(command, "dev", 4))
            continue;
        item = next_word(&line);
        next_word(&line);
        sectors = next_number(&line, 10);
        first = next_number(&line, 10);
        last = next_number(&line, 10);
        used_percent = next_number(&line, 10);
        for (number = first; number <= last && part_size(sectors, number); number++) {
            breathe();
            if (newest_pass(item, number, &header, &trailer)) {
                stored_kb += trailer.file_size >> 10;
                continue;
            }
            left_kb += part_size(sectors, number) >> 10;
            left_used_kb += (part_size(sectors, number) >> 10) * used_percent / 100;
        }
    }
    fclose(list);
}

/* Time in ms for this many KB at the speed measured so far */
static u32 time_for(u32 kb, u32 measured_ms, u32 measured_kb) {
    return measured_kb < 1024 ? 0 : (kb >> 10) * measured_ms / (measured_kb >> 10);
}

/* Reading, packing and writing at the speed measured so far, then the second look, then reading the
   copy back at an assumed 15 MB/s. */
static u32 minutes_left(void) {
    u32 packing = kb_packed >> 10 ? time_for(left_used_kb, ms_packing, kb_packed) : 0;
    return (time_for(left_kb, ms_read, kb_read) + packing +
            time_for(left_again_kb, ms_read, kb_read) + (stored_kb + left_used_kb * 2 / 3) / 15 +
            59999) /
           60000;
}

/* After each part: a progress line in the report, and once a message with the estimate */
static void report_progress(u32 kb, u32 used_percent) {
    u32 time = now();
    left_kb -= left_kb < kb ? left_kb : kb;
    kb = kb * used_percent / 100;
    left_used_kb -= left_used_kb < kb ? left_used_kb : kb;
    if (time - last_progress >= 10000) {
        last_progress = time;
        fprintf(report, "PROGRESS at %u: %u MB to go, about %u minutes\n", time, left_kb >> 10,
                minutes_left());
        save_report(1);
    }
    if (!estimate_shown && time - copy_start > 45000 && wait_camera_off(3000)) {
        estimate_shown = 1;
        sprintf(message, "Copying: about %u minutes. Press OK and wait for the beep.",
                minutes_left());
        answer_in_history = 0;
        slot_answer = NO_ANSWER;
        asked_at = time ? time : 1;
        estimate_on_screen = !show(1, message);
        if (!estimate_on_screen)
            asked_at = 0;
        fprintf(report, "MESSAGE at %u: %s%s\n", time, message,
                estimate_on_screen ? "" : " (not sent)");
    }
}

static int open_device(const char *device) {
    int fd = open64(device, O_RDONLY);
    if (fd < 0) {
        fprintf(report, "CANNOT OPEN %s: %s\n", device, strerror(errno));
        items_not_opened++;
    }
    return fd;
}

/* dev <item> <device> <sectors> <first part> <last part> <used %> */
static void copy_device(char *line) {
    char *item = next_word(&line), *device = next_word(&line);
    u32 sectors = next_number(&line, 10), first = next_number(&line, 10);
    u32 last = next_number(&line, 10), used_percent = next_number(&line, 10);
    u32 number, size, bad, on_drive = 0;
    int fd = -1;
    header_t header;
    trailer_t trailer;
    for (number = first; number <= last && (size = part_size(sectors, number)); number++) {
        breathe();
        if (newest_pass(item, number, &header, &trailer)) {
            on_drive++;
            continue;
        }
        if (fd < 0) {
            fd = open_device(device);
            if (fd < 0)
                return;
        }
        bad = read_part(fd, number, size, item);
        check_write(write_part(item, number, 1, 0, bad, size));
        report_progress(size >> 10, used_percent);
        if (bad >= BAD_LIMIT) {
            fprintf(report, "%s: too many read errors, going on with the next line of the list\n",
                    item);
            items_not_opened++;
            break;
        }
    }
    if (fd >= 0)
        close(fd);
    if (on_drive)
        fprintf(report, "%s parts %u to %u: %u were on the drive already\n", item, first, last,
                on_drive);
}

/* again <item> <device> <sectors>
   The unit keeps working while it is copied. Copies the parts that have changed since, and looks at
   those again until they stay the same. */
static void copy_changed_parts(char *line) {
    static u8 look_at[1024];
    char *item = next_word(&line), *device = next_word(&line);
    u32 sectors = next_number(&line, 10), number, k, size, bad, changed;
    u32 parts = (sectors + PART_SECTORS - 1) / PART_SECTORS, look;
    md5_t md5;
    u8 digest[16];
    int fd;
    header_t header;
    trailer_t trailer;
    if (parts > sizeof look_at)
        return;
    if (has_note(item, ".looked")) {
        fprintf(report, "%s: second look was done before\n", item);
        return;
    }
    fd = open_device(device);
    if (fd < 0)
        return;
    for (number = 0; number < parts; number++)
        look_at[number] = 1;
    for (look = 0; look < 4; look++) {
        for (changed = number = 0; number < parts; number++)
            if (look_at[number]) {
                size = part_size(sectors, number);
                bad = read_part(fd, number, size, item);
                if (!look)
                    left_again_kb -= left_again_kb < size >> 10 ? left_again_kb : size >> 10;
                md5_init(&md5);
                for (k = 0; k < size; k += BLOCK) {
                    md5_add(&md5, part_buffer + k, size - k < BLOCK ? size - k : BLOCK);
                    breathe();
                }
                md5_end(&md5, digest);
                if (now() - last_progress >= 10000) {
                    last_progress = now();
                    fprintf(report, "PROGRESS at %u: looking again at part %u of %u\n",
                            last_progress, number, parts);
                    save_report(1);
                }
                k = newest_pass(item, number, &header, &trailer);
                if ((k && same(digest, trailer.data_md5, 16)) || k == MAX_PASS || bad) {
                    look_at[number] = 0;
                    continue;
                }
                changed++;
                check_write(write_part(item, number, k + 1, 0, bad, size));
                report_progress(0, 0);
            }
        fprintf(report, "%s look %u: %u parts had changed\n", item, look + 2, changed);
        save_report(1);
        if (!changed)
            break;
    }
    close(fd);
    make_note(item, ".looked");
}

/* A box: many small things one after the other in one item, each with its own header */
static const char *box_item;
static u32 box_part, box_used, box_bad;

static void box_put(const void *data, u32 size) {
    const u8 *p = data;
    u32 n;
    while (size) {
        n = PART - box_used;
        if (n > size)
            n = size;
        memcpy(part_buffer + box_used, p, n);
        box_used += n;
        p += n;
        size -= n;
        if (box_used == PART) {
            check_write(write_part(box_item, box_part++, 1, 0, box_bad, PART));
            box_used = box_bad = 0;
        }
    }
}

static void box_header(char kind, const char *name, u32 address, u32 size, int error) {
    struct {
        char magic[8];
        u32 kind, address, size, error;
        char name[40];
    } header;

    u32 i;
    memset(&header, 0, sizeof header);
    memcpy(header.magic, "ENTBOX01", 8);
    header.kind = kind;
    header.address = address;
    header.size = size;
    header.error = error;
    for (i = 0; i < 39 && name[i]; i++)
        header.name[i] = name[i];
    box_put(&header, sizeof header);
    if (error)
        fprintf(report, "  %s %s %x: not there or not readable (%d)\n", box_item, name, address,
                error);
}

static u64 box_buffer[BLOCK / 8];

static void box_copy(const volatile u64 *source, u32 size) {
    u32 at, i, n;
    for (at = 0; at < size; at += n) {
        n = size - at < BLOCK ? size - at : BLOCK;
        for (i = 0; i < n / 8; i++)
            box_buffer[i] = source[at / 8 + i];
        box_put(box_buffer, n);
        breathe();
    }
}

/* Maps memory the way the unit does it: only the log and the message history are cached. */
static u8 *map_window(u32 address, u32 size) {
    int uncached = address - 0x9fe20000u < 0x197000u ? 0 : PROT_NOCACHE;
    u8 *p = mmap_device_memory(0, size, PROT_READ | uncached, 0, address);
    return p == MAP_FAILED ? 0 : p;
}

/* phys <hex address> <hex size>
   Only the memory chips from 0x80000000 to 0xbfffffff, never a device: reading some devices changes
   them. */
static void box_memory(u32 address, u32 size) {
    u32 at, n;
    u8 *window;
    if ((address | size) & 0xfff || address < 0x80000000u || address >= 0xc0000000u ||
        size > 0xc0000000u - address || !size) {
        box_header('P', "refused", address, 0, -1);
        return;
    }
    window = map_window(address, 4096);
    if (!window) {
        box_header('P', "phys", address, 0, errno);
        return;
    }
    munmap(window, 4096);
    box_header('P', "phys", address, size, 0);
    for (at = 0; at < size; at += n) {
        n = size - at < 0x100000 ? size - at : 0x100000;
        window = map_window(address + at, n);
        if (window) {
            box_copy((u64 *)window, n);
            munmap(window, n);
        } else {
            u32 i;
            for (i = 0; i < BLOCK / 8; i++)
                box_buffer[i] = (u64)FILLER << 32 | FILLER;
            for (i = 0; i < n; i += BLOCK)
                box_put(box_buffer, n - i < BLOCK ? n - i : BLOCK);
            unreadable_pieces++;
            box_bad++;
        }
    }
}

/* shm <name>
   A name without a slash is tried in the folders that the unit uses. */
static void box_shared_memory(const char *name) {
    static const char *const folders[] = {"/tmp/SHM/", "/", "/tmp/", "/SHM/"};
    char full_name[120];
    u32 i, status[64], size;
    int fd = -1;
    u8 *memory;
    if (strlen(name) > 80)
        return;
    if (name[0] == '/') {
        sprintf(full_name, "%s", name);
        fd = shm_open(full_name, 0, 0);
    } else {
        for (i = 0; i < 4 && fd < 0; i++) {
            sprintf(full_name, "%s%s", folders[i], name);
            fd = shm_open(full_name, 0, 0);
        }
    }
    if (fd < 0) {
        box_header('S', name, 0, 0, errno);
        return;
    }
    /* status[2] and [3] are the size */
    memset(status, 0, sizeof status);
    if (fstat64(fd, status) || status[3] || !status[2] || status[2] > 0x2000000) {
        close(fd);
        box_header('S', name, 0, 0, -2);
        return;
    }
    size = (status[2] + 7) & ~7u;
    memory = mmap(0, size, PROT_READ, MAP_SHARED, fd, 0, 0);
    close(fd);
    if (memory == MAP_FAILED) {
        box_header('S', name, 0, 0, errno);
        return;
    }
    box_header('S', full_name, status[2], size, 0);
    box_copy((u64 *)memory, size);
    munmap(memory, size);
}

/* nor <hex address> <hex size>
   The start-up chip, through the unit's own library: it checks the range, takes the unit's own lock
   and asks peripheral.exe to read. */
static void box_start_up_chip(u32 address, u32 size) {
    u32 at, i;
    int error = 0;
    if (address < 0x5c000000u || address >= 0x5c400000u || size > 0x5c400000u - address ||
        (address | size) & (BLOCK - 1)) {
        box_header('N', "refused", address, 0, -1);
        return;
    }
    fprintf(report, "start-up chip: reading\n");
    save_report(1);
    box_header('N', "nor", address, size, 0);
    for (at = 0; at < size; at += BLOCK) {
        if (!error) {
            alarm(60);
            setprio(0, PRIORITY_SENDING);
            error = _Z17FromDrv_ReadAdr_2jiPh(address + at, BLOCK, (u8 *)box_buffer);
            setprio(0, PRIORITY_LOW);
            if (error)
                fprintf(report, "start-up chip: reading stopped at %x (%d)\n", address + at, error);
        }
        if (error) {
            for (i = 0; i < BLOCK / 8; i++)
                box_buffer[i] = (u64)FILLER << 32 | FILLER;
            unreadable_pieces++;
            box_bad++;
        }
        box_put(box_buffer, BLOCK);
        breathe();
    }
}

static int box_is_complete(const char *item) {
    header_t header;
    trailer_t trailer;
    u32 number;
    for (number = 0; number < 1024; number++) {
        if (is_complete(item, number, 1, &header, &trailer) != 1)
            return 0;
        if (header.is_last)
            return 1;
    }
    return 0;
}

/* box <item> [<tries>], and the lines after it up to "end" */
static void copy_box(char *line, FILE *list) {
    static char item[16];
    char *word;
    int skip = 0;
    u32 i, tries;
    word = next_word(&line);
    for (i = 0; i < 15 && word[i]; i++)
        item[i] = word[i];
    item[i] = 0;
    tries = next_number(&line, 10);
    box_item = item;
    box_part = box_used = box_bad = 0;
    if (box_is_complete(item)) {
        fprintf(report, "%s: on the drive already\n", item);
        skip = 1;
    } else {
        /* Each try is noted on the drive first. When the tries before never came to an end, this
           box may be what stopped us, so it is left out. */
        if (!has_note(item, ".try1")) {
            make_note(item, ".try1");
        } else if (tries != 1 && !has_note(item, ".try2")) {
            make_note(item, ".try2");
        } else {
            skip = 1;
            items_skipped++;
            fprintf(report, "%s: SKIPPED, the tries before did not come to an end\n", item);
        }
    }
    while ((line = next_line(list))) {
        word = next_word(&line);
        if (same(word, "end", 4))
            break;
        if (skip)
            continue;
        if (same(word, "phys", 5)) {
            u32 address = next_number(&line, 16);
            box_memory(address, next_number(&line, 16));
        } else if (same(word, "nor", 4)) {
            u32 address = next_number(&line, 16);
            box_start_up_chip(address, next_number(&line, 16));
        } else if (same(word, "shm", 4)) {
            box_shared_memory(next_word(&line));
        }
    }
    if (skip)
        return;
    check_write(write_part(item, box_part, 1, 1, box_bad, box_used));
    save_report(1);
}

/* Reads a file of the copy and compares its MD5. Returns 1 if it is good, 0 if not, -1 if there is
   none. */
static int check_file(const char *item, u32 number, u32 pass) {
    header_t header;
    trailer_t trailer;
    md5_t md5;
    u8 digest[16];
    u32 at, n;
    int fd, complete = is_complete(item, number, pass, &header, &trailer);
    if (complete < 1)
        return complete;
    fd = open64(path, O_RDONLY);
    if (fd < 0)
        return 0;
    md5_init(&md5);
    for (at = 0; at < trailer.file_size; at += n) {
        n = trailer.file_size - at < BLOCK ? trailer.file_size - at : BLOCK;
        if (read(fd, part_buffer, n) != (int)n) {
            close(fd);
            return 0;
        }
        md5_add(&md5, part_buffer, n);
        breathe();
    }
    close(fd);
    md5_end(&md5, digest);
    return same(digest, trailer.file_md5, 16);
}

/* Deletes bad files, unless there is a newer pass. The next round copies them again. */
static void check_item(const char *item, u32 first, u32 last, int is_box) {
    u32 number, pass;
    int good, newer;
    header_t header;
    trailer_t trailer;
    char bad_path[256];
    for (number = first; number <= last; number++)
        for (pass = 1; pass <= MAX_PASS; pass++) {
            good = check_file(item, number, pass);
            if (good < 0) {
                if (is_box && pass == 1)
                    return;
                break;
            }
            if (good)
                continue;
            bad_files++;
            fprintf(report, "BAD COPY: %s part %u pass %u\n", item, number, pass);
            memcpy(bad_path, path, sizeof bad_path);
            newer = pass < MAX_PASS && is_complete(item, number, pass + 1, &header, &trailer) == 1;
            if (!newer) {
                unlink(bad_path);
                copy_again = 1;
                if (is_box) {
                    sprintf(path, "%s/%s.try%u", copy_folder, item, 1);
                    unlink(path);
                    return;
                }
            }
        }
}

/* check [<item>] */
static void check_copy(char *line) {
    u32 items = 0, i, start = now(), bad_before = bad_files;
    char only[16], *word, *item;
    FILE *list;
    word = next_word(&line);
    for (i = 0; i < 15 && word[i]; i++)
        only[i] = word[i];
    only[i] = 0;
    list = fopen(list_path, "r");
    if (!list)
        return;
    if (!only[0] && !parts_written && has_note("all", ".checked")) {
        fclose(list);
        fprintf(report, "CHECK: done before, nothing new since\n");
        return;
    }
    fprintf(report, "CHECK at %u: reading the copy back\n", start);
    save_report(1);
    while ((line = next_line(list))) {
        int is_box;
        word = next_word(&line);
        is_box = same(word, "box", 4);
        if (!is_box && !same(word, "dev", 4))
            continue;
        item = next_word(&line);
        if (only[0] && !same(only, item, strlen(only) + 1))
            continue;
        if (is_box) {
            check_item(item, 0, 1023, 1);
        } else {
            u32 first, last, sectors;
            next_word(&line);
            sectors = next_number(&line, 10);
            first = next_number(&line, 10);
            last = next_number(&line, 10);
            i = (sectors + PART_SECTORS - 1) / PART_SECTORS;
            if (last >= i)
                last = i - 1;
            check_item(item, first, last, 0);
        }
        items++;
        save_report(0);
    }
    fclose(list);
    fprintf(report, "CHECK: %u items in %u s, %u bad files\n", items, (now() - start) / 1000,
            bad_files - bad_before);
    save_report(1);
    if (!only[0] && bad_files == bad_before)
        make_note("all", ".checked");
}

int main(int argc, char **argv) {
    FILE *list;
    char *line, *command;
    int continuing, code, result;
    u32 length, time, round;
    header_t header;
    trailer_t trailer;
    if (argc != 4) {
        printf("usage: dump report list folder\n");
        quit(2);
    }
    list_path = argv[2];
    copy_folder = argv[3];
    length = strlen(copy_folder);
    if (length < 8 || length > 100 || !same(copy_folder, "/fs/U", 5)) {
        printf("the folder must be on the USB drive\n");
        quit(2);
    }
    list = fopen(list_path, "r");
    if (!list) {
        printf("cannot open list\n");
        quit(3);
    }
    fclose(list);
    start_report(argv[1], "dump 1.0");
    connect();
    /* a running unit has more than 200 MB free */
    part_buffer = mmap(0, PART, PROT_READ | PROT_WRITE, MAP_PRIVATE_ANON, -1, 0, 0);
    if (part_buffer == MAP_FAILED) {
        fprintf(report, "no memory for the buffer\n");
        stop(31);
    }
    sprintf(path, "%s/disk_0046_1.prt", copy_folder);
    continuing = is_complete("disk", 46, 1, &header, &trailer) == 1;
    plan();
    copy_start = now();
    fprintf(report, "PLAN: %u MB of storage to copy, %u MB on the drive already\n", left_kb >> 10,
            stored_kb >> 10);
    save_report(1);

    /* A second round is only needed when the check at the end finds bad files. */
    for (round = 1; round <= 2; round++) {
        copy_again = 0;
        list = fopen(list_path, "r");
        if (!list)
            quit(5);
        while ((line = next_line(list))) {
            command = next_word(&line);
            breathe();
            if (same(command, "start", 6)) {
                if (round > 1)
                    continue;
                if (!wait_camera_off(CAMERA_WAIT))
                    stop(21);
                send(CID_BEEP, 2);
                wait_ms(1000);
                /* the copy starts after a minute even when nobody presses OK */
                result =
                    ask(1,
                        continuing ? "Going on with the copy. Stay parked, leave the truck on. "
                                     "Press OK."
                                   : "Full copy to USB. Stay parked, leave the truck on. Press OK.",
                        60000);
                copy_start = now();
                fprintf(report, "    result %d\n", result);
                save_report(1);
            } else if (same(command, "dev", 4)) {
                copy_device(line);
            } else if (same(command, "again", 6)) {
                if (round == 1)
                    copy_changed_parts(line);
            } else if (same(command, "box", 4)) {
                copy_box(line, list);
            } else if (same(command, "check", 6)) {
                check_copy(line);
            } else {
                fprintf(report, "unknown line in the list: %s\n", command);
            }
            save_report(1);
        }
        result = ferror(list);
        fclose(list);
        if (result)
            quit(5);
        if (!copy_again)
            break;
    }

    /* Unreadable pieces are reported but do not count here, because another run could not do
       better. */
    code = copy_again ? 32 : items_not_opened || items_skipped ? 33 : 0;
    time = now();
    fprintf(report,
            "TOTAL: %u files written, read %u MB in %u s, wrote %u MB in %u s, packing and writing "
            "%u s, %u unreadable pieces, %u bad copies, %u items skipped, %u not opened\n",
            parts_written, kb_read >> 10, ms_read / 1000, kb_written >> 10, ms_written / 1000,
            ms_packing / 1000, unreadable_pieces, bad_files, items_skipped, items_not_opened);
    fprintf(report, "AFTER: %d free message slots, %u s in all\nRESULT: %s (%d)\nEND\n",
            R16(message_area + FREE_SLOTS), (time - start_time) / 1000,
            code ? "ENDED WITH GAPS" : "DONE", code);
    /* start.sh looks for this note and does not start again */
    if (!code)
        make_note("all", "_done");
    save_report(1);
    alarm(0);
    if (fclose(report))
        quit(5);
    alarm(60);
    printf("exit %d\n", code);
    fflush((FILE *)0);

    /* From here on nothing is written, because the last message says that the drive may be
       unplugged. The camera is checked right before the beep and the message. */
    if (!wait_camera_off(CAMERA_WAIT))
        _exit(26);
    send(CID_BEEP, 2);
    result = show(1, code ? "Copy ended with gaps, see report. Press OK, then unplug."
                          : "Copy finished. Press OK, then unplug the USB drive.");
    delay(500);
    _exit(result ? 19 : code);
    return 0;
}
