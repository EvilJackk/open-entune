/* guide: leads the owner through a test with messages on the unit's own screen, reads which button
   was pressed, then watches what the unit does while reverse is selected. It sends at most 13
   messages (5 when all goes well) and 2 beeps, the same ones as notify. It never switches the
   camera itself and stores nothing on the unit.

   It reads the shared message area, the message history, the unit's log, its tap recorder, and the
   last message that UIEPMng.exe received. Each one may be missing, then the others are used.

   Usage: guide <report file> <message list file>

   screen.h grew out of this program. The common parts are repeated here with small differences and
   stay that way, because both were tested on a real unit exactly as they are built. */
#include "unit.h"

/* What ask() returns besides the unit's own answers */
enum {
    OK = 0,
    YES = 2,
    NO = 3,
    NOT_SHOWN = 4,
    NO_ANSWER = -1,
    UNREAD = -2, /* answered, but the button is not known */
    NOT_SENT = -3,
    REVERSED = -4 /* reverse was selected before any button was pressed */
};

/* How the reverse test ended */
enum { REVERSE_NOT_SEEN, REVERSE_OVER, REVERSE_NOT_OVER };

#define ANSWER_TIME 90000 /* ms */

static FILE *report;
static void *text_lock;
static volatile int lock_held;
static volatile u32 *text_area;
static u32 start_time;
static u8 *message_area, *history, *log_memory, *tap_memory;
/* memory of UIEPMng.exe, and its thread that gets the answers */
static int receiver_fd = -1;
static u32 receiver_thread;

/* The unit's clock in ms */
static u32 now(void) {
    return _sys_GetTickCount();
}

static void leave(int code) {
    if (lock_held) {
        lock_held = 0;
        ArtStd_InterProcessMutexRelease(&text_lock);
    }
    _exit(code);
}

static void on_fault(int signal_number) {
    (void)signal_number;
    leave(90);
}

/* the time limit is over */
static void on_alarm(int signal_number) {
    (void)signal_number;
    leave(91);
}

/* Ends with _exit(), because exit() would run the clean-up code of the unit's library. */
static int finish(int code) {
    setprio(0, PRIORITY_LOW);
    fprintf(report, "RESULT: STOPPED (%d)\nEND\n", code);
    printf("guide exit %d\n", code);
    fflush((FILE *)0);
    fclose(report);
    _exit(code);
    return code;
}

/* Everything that the library opens, as made by the unit's own start-up code. If something is
   missing, the unit is not fully started and the library would create it itself, wrongly.
   The PC tests read this list from the source, so keep the form M "...". */
#define M "/tmp/SHM/"
static const char *const needed_areas[] = {
    "/ARTMSG_MSGAREA",
    M "System_Mutex",
    M "System_Interlocked",
    M "MM21_SEMAPHORE_TABLE",
    M "MM21_SEMAPHORE_MUTEX_mtx",
    M "MM21_MEM_MUTEX_mtx",
    M "MM21_EVENT_TABLE",
    M "MM21_SEMAPHORE_SEMAPHORE00000_mtx",
    M "MM21_SEMAPHORE_MUTEX00000_mtx",
    M "TTBL",
    M "MM21_SEMAPHORE_SEMAPHORE00001_mtx",
    M "MM21_SEMAPHORE_MUTEX00001_mtx",
    M "MM21MSGLOG_ENABLE_FLAG",
    M "ENT_SHDATA_MISC",
};

/* Sends a message to kingdom.exe in the name of UIEPMng.exe. There is no time limit during the
   call: being stopped halfway could leave a lock of the unit closed. */
static int send(u16 cid, u32 size) {
    static u32 message[8];
    u16 *header = (u16 *)message;
    int result;
    memset(message, 0, sizeof message);
    header[2] = UIEPMNG;
    header[3] = UIEPMNG;
    header[4] = cid;
    header[5] = size;
    alarm(0);
    setprio(0, PRIORITY_SENDING);
    result = _sys_SndMsg(KINGDOM, size + MESSAGE_DATA, message, 0);
    setprio(0, PRIORITY_LOW);
    alarm(60);
    return result;
}

static int show(u32 type, const char *text) {
    u32 i, length = strlen(text);
    int result = ArtStd_InterProcessMutexGet(&text_lock, 500);
    if (result)
        return result;
    lock_held = 1;
    setprio(0, PRIORITY_SENDING);
    text_area[TEXT_TYPE] = type;
    for (i = 0; i < length; i++)
        text_area[i] = (u8)text[i];
    text_area[length] = 0;
    text_area[TEXT_LENGTH] = length;
    result = ArtStd_InterProcessMutexRelease(&text_lock);
    lock_held = 0;
    setprio(0, PRIORITY_LOW);
    return result ? result : send(CID_SHOW, 0);
}

/* 1. The message history. It holds headers only, no contents. All of them go into the trace, which
   is written to the message list file at the end. */
struct header {
    u32 sent, received;
    u16 from, to, cid, size;
};

/* 2 MB. A unit in use sends about 1,150 messages a second. */
#define TRACE_SIZE 131072
static struct header trace[TRACE_SIZE], last_header[HISTORY_THREADS];
static u32 trace_count;
static u8 last_index[HISTORY_THREADS]; /* plus 1, so that 0 means none yet */

static u32 asked_at; /* 0 = not waiting for an answer */
static int answer_in_history;
static u32 history_answered_at;

static struct header history_entry(u8 *record, u32 i) {
    struct header h;
    record += 8 + 16 * i;
    h.sent = R32(record);
    h.received = R32(record + 4);
    h.from = R16(record + 8);
    h.to = R16(record + 10);
    h.cid = R16(record + 12);
    h.size = R16(record + 14);
    return h;
}

static int same(const struct header *a, const struct header *b) {
    return a->sent == b->sent && a->received == b->received && a->from == b->from &&
           a->to == b->to && a->cid == b->cid;
}

static void poll_history(int first_time) {
    struct header entries[HISTORY_ENTRIES];
    u32 i, k, n, count;
    if (!history)
        return;
    for (i = 0; i < HISTORY_THREADS; i++) {
        u8 *record = history + HISTORY_FIRST + i * HISTORY_RECORD;
        u32 newest = R8(record + 3), oldest = R8(record + 2);
        if (newest > 19 || oldest > 19)
            continue; /* unused */
        entries[0] = history_entry(record, newest);
        if (!first_time && last_index[i] == newest + 1 && same(&entries[0], &last_header[i]))
            continue;
        count = newest >= oldest ? newest - oldest + 1 : 21 - oldest + newest;
        /* the oldest one may be being replaced right now */
        if (count > 19)
            count = 19;
        /* back in time until the entry that was the newest at the last look */
        for (n = 1, k = newest; n < count; n++) {
            k = k ? k - 1 : 19;
            entries[n] = history_entry(record, k);
            if (!first_time && last_index[i] == k + 1 && same(&entries[n], &last_header[i]))
                break;
        }
        while (n--) {
            trace[trace_count++ % TRACE_SIZE] = entries[n];
            if (!first_time && asked_at && entries[n].to == UIEPMNG && entries[n].cid == CID_SHOW &&
                (int)(entries[n].sent - asked_at) >= 0) {
                answer_in_history = 1;
                history_answered_at = entries[n].sent;
            }
        }
        last_index[i] = newest + 1;
        last_header[i] = entries[0];
    }
}

/* 2. The message area. Keeps only answers to our messages, camera messages and the reverse
   signal. */
struct kept_message {
    u32 time, to, from, cid;
    u8 data[0x20]; /* the message with its header */
};

/* Camera messages go between the functions 0x5c and 0x25 of the unit. In message 0xf010 the two
   function numbers are at 0x14, followed by a code (0xfb = camera) and a value (1 = on, 0 = off).
   In message 0x32 the function numbers are at 0x11. */
#define CID_FUNCTION 0xf010
#define CID_FUNCTION_SHORT 0x32
/* number of the reverse signal in the messages of vehicle.exe */
#define REVERSE_SIGNAL 0x80000017

static struct kept_message kept[96];
static u32 kept_count;
static int slot_answer;
static u32 slot_answered_at;

/* camera: was it ever on, was it ever off again, is it on right now */
static int camera_was_on, camera_was_off, camera_on;
/* reverse signal: number of changes, last value */
static int reverse_changes, reverse_value;
static u32 last_change_at; /* of camera or reverse signal */

static void note_camera(int on, int off) {
    if (on) {
        camera_was_on = camera_on = 1;
        last_change_at = now();
    }
    if (off && camera_was_on) {
        camera_was_off = 1;
        camera_on = 0;
        last_change_at = now();
    }
}

static void poll_slots(void) {
    u32 i, k;
    u8 data[0x20];
    struct kept_message *m;
    for (i = 0; i < SLOTS; i++) {
        u8 *slot = message_area + i * SLOT_SIZE, *message = slot + SLOT_MESSAGE;
        u32 cid = R16(message + MESSAGE_CID), to = R32(slot + SLOT_RECEIVER), time = R32(message);
        u32 value;
        int is_camera;
        if (cid == CID_SHOW && to == UIEPMNG && R32(slot + SLOT_BYTES) == MESSAGE_DATA + 4 &&
            asked_at && (int)(time - asked_at) >= 0) {
            value = R32(message + MESSAGE_DATA);
            /* still the same message? */
            if (R32(message) == time && R16(message + MESSAGE_CID) == CID_SHOW && value <= 4) {
                slot_answer = value;
                slot_answered_at = time;
            }
            continue;
        }
        is_camera =
            (cid == CID_FUNCTION &&
             (R16(message + 0x14) == 0x255c || R16(message + 0x14) == 0x5c25)) ||
            (cid == CID_FUNCTION_SHORT && ((message[0x11] == 0x5c && message[0x12] == 0x25) ||
                                           (message[0x11] == 0x25 && message[0x12] == 0x5c)));
        if (!is_camera && R32(message + 0x10) != REVERSE_SIGNAL &&
            R32(message + 0x14) != REVERSE_SIGNAL)
            continue;
        if ((int)(time - start_time) < 0)
            continue; /* left over from before we started */
        /* Never past the end of the message: what follows is older and not ours to keep. */
        value = R32(slot + SLOT_BYTES);
        for (k = 0; k < 0x20; k++)
            data[k] = k < value ? R8(message + k) : 0;
        if (R32(message) != time)
            continue; /* replaced while we looked */
        for (k = 0; k < kept_count; k++)
            if (kept[k].time == time && kept[k].to == to && kept[k].cid == cid)
                break;
        if (k < kept_count || kept_count == COUNT(kept))
            continue;
        m = &kept[kept_count++];
        m->time = time;
        m->to = to;
        m->from = R32(slot + SLOT_SENDER);
        m->cid = cid;
        memcpy(m->data, data, 0x20);
        if (cid == CID_FUNCTION && data[0x16] == 0xfb)
            note_camera(data[0x17] == 1, data[0x17] == 0);
    }
}

/* 3. The unit's log. Keeps only lines about the display, the camera, reverse and names of screens;
   everything else is skipped. */
enum { RING_SCREENS, RING_SENSORS, RING_DISPLAY, RINGS };

// clang-format off
static const struct {
    u32 number, start, size;
    const char *keep[6];
} rings[RINGS] = {
    {9, 0x6c400, 0xe000,
     {"amera", "DISPLAY_MNG", "ShowForm", "HideForm", "HMI_SHOW_ONS", "HMIShowOns"}},
    {13, 0xa4400, 0xe000, {"LineSensDrv", "amera"}},
    {15, 0xba400, 0x10000, {"Disp", "amera"}},
};
// clang-format on

/* where the next entry of a ring will be written */
#define LOG_END(ring) R32(log_memory + LOG_POSITIONS + 8 * rings[ring].number)

/* We have read up to read_position. seen_end is where the ring ended at the last look. */
static u32 read_position[RINGS], seen_end[RINGS];
static u32 line_count, kept_lines_length;
static char kept_lines[300 * 1024];

static u8 ring_byte(int ring, u32 at) {
    return R8(log_memory + rings[ring].start +
              (at >= rings[ring].size ? at - rings[ring].size : at));
}

static u32 ring_u16(int ring, u32 at) {
    return ring_byte(ring, at) | ring_byte(ring, at + 1) << 8;
}

static void log_line(int ring, u32 time, char *line) {
    char *p;
    int k, on = 0, off = 0;
    for (k = 0; k < 6 && rings[ring].keep[k]; k++)
        if (strstr(line, rings[ring].keep[k]))
            break;
    if (k == 6 || !rings[ring].keep[k])
        return;
    /* the camera screen opens or closes: the only sign of the camera seen on a real unit */
    if (ring == RING_SCREENS && strstr(line, "[BM001_FRM]") && !strstr(line, "Pending")) {
        on = !!strstr(line, "ShowForm");
        off = !!strstr(line, "HideForm");
    }
    if (ring == RING_DISPLAY && (p = strstr(line, "Dispmng_Set_Display(")) &&
        (p = strstr(p, "0x"))) {
        on = p[2] == '0';
        off = p[2] == '3';
    }
    if (ring == RING_DISPLAY && strstr(line, "HWSys_SetDisplay(") && (p = strstr(line, "0xac  "))) {
        on = p[6] == '0';
        off = p[6] == '3';
    }
    if (ring == RING_SENSORS && (p = strstr(line, "RevSndMsg :"))) {
        k = p[11] << 8 | p[12];
        if (k != reverse_value) {
            reverse_value = k;
            reverse_changes++;
            last_change_at = now();
        }
    }
    note_camera(on, off);
    if (kept_lines_length + 300 < sizeof kept_lines) {
        line_count++;
        kept_lines_length += sprintf(kept_lines + kept_lines_length, "  %u ring %u %s\n", time,
                                     rings[ring].number, line);
    }
}

static void poll_log(void) {
    static char line[256];
    int ring;
    u32 end, length, at, i, left, size;
    if (!log_memory)
        return;
    for (ring = 0; ring < RINGS; ring++) {
        size = rings[ring].size;
        /* Read only up to where the end was last time: the newest line may still be being
           written. */
        end = seen_end[ring];
        at = LOG_END(ring);
        if (at < size)
            seen_end[ring] = at;
        while (read_position[ring] != end) {
            at = read_position[ring];
            left = end > at ? end - at : end + size - at;
            if (left < LOG_ENTRY_HEADER) {
                read_position[ring] = end;
                break;
            }
            length = ring_u16(ring, at);
            if (ring_u16(ring, at + 2) != LOG_ENTRY_MARK || length > 0x400 ||
                LOG_ENTRY_HEADER + length > left) {
                /* not the start of an entry: look for the next one */
                at += 4;
                read_position[ring] = left < 4 ? end : at >= size ? at - size : at;
                continue;
            }
            for (i = 0; i < length && i < 240; i++) {
                u8 c = ring_byte(ring, at + LOG_ENTRY_HEADER + i);
                if (!c)
                    break;
                line[i] = c < 32 || c > 126 ? ' ' : c;
            }
            line[i] = 0;
            log_line(ring, ring_u16(ring, at + 8) | ring_u16(ring, at + 10) << 16, line);
            at += LOG_ENTRY_HEADER + length;
            read_position[ring] = at >= size ? at - size : at;
        }
    }
}

/* 4. The unit's own tap recorder: position and number of each touched button. */
struct tap {
    u32 button;
    int x, y;
};

static u32 taps_used(void) {
    u32 used = tap_memory ? R32(tap_memory) : 0;
    return used <= TAPS_SIZE && !(used & 15) ? used : 0;
}

/* Reports the taps since the recorder was at this position and returns their number. The last one
   on a button goes to last, or the first one if none was on a button. */
static int report_taps(u32 from, struct tap *last) {
    u32 used = taps_used(), at;
    int count = 0;
    if (!tap_memory)
        return 0;
    if (used < from)
        from = 0;
    for (at = from; at < used; at += TAP_RECORD) {
        u8 *tap = tap_memory + 16 + at;
        u32 button = TAP_BUTTON(tap);
        if (tap[3] != 1 || (button >> 31 && button != NO_BUTTON))
            continue;
        fprintf(report, "    tap x=%d y=%d button=%x flag=%u\n", TAP_X(tap), TAP_Y(tap), button,
                tap[13]);
        if (!count || button != NO_BUTTON) {
            last->button = button;
            last->x = TAP_X(tap);
            last->y = TAP_Y(tap);
        }
        count++;
    }
    return count;
}

/* 5. The receiver's own copy: UIEPMng.exe keeps its last message in a buffer on the stack of the
   thread that receives. It is read through /proc, as pidin does. */
static u32 thread_status[THREAD_STATUS_SIZE / 4], stack[0x4000 / 4];

/* Finds that thread. Returns 0, or what went wrong. */
static const char *open_receiver(void) {
    u32 i, pid = 0;
    char name[40];
    u8 *table;
    int fd = shm_open(M "TTBL", 0, 0);
    if (fd < 0)
        return "no thread table";
    table = mmap(0, THREAD_TABLE_ENTRIES * THREAD_TABLE_ENTRY, PROT_READ, MAP_SHARED, fd, 0, 0);
    close(fd);
    if (table == MAP_FAILED)
        return "thread table not readable";
    for (i = 0; i < THREAD_TABLE_ENTRIES; i++)
        if (R16(table + i * THREAD_TABLE_ENTRY) == UIEPMNG) {
            pid = R32(table + i * THREAD_TABLE_ENTRY + 4);
            receiver_thread = R32(table + i * THREAD_TABLE_ENTRY + 8);
            break;
        }
    if (!pid || !receiver_thread)
        return "receiver not in the thread table";
    sprintf(name, "/proc/%u/as", pid);
    receiver_fd = open(name, O_RDONLY);
    return receiver_fd < 0 ? "receiver's memory not readable" : 0;
}

static int receiver_answer(void) {
    u32 sp, top, size, i;
    if (receiver_fd < 0)
        return NO_ANSWER;
    memset(thread_status, 0, sizeof thread_status);
    thread_status[STATUS_THREAD] = receiver_thread;
    if (devctl(receiver_fd, (int)DCMD_PROC_TIDSTATUS, thread_status, sizeof thread_status, 0))
        return NO_ANSWER;
    sp = thread_status[STATUS_SP] & ~3u;
    top = thread_status[STATUS_STACK] + thread_status[STATUS_STACK_SIZE];
    /* addresses are 64 bits long, the upper halves must be 0 */
    if (thread_status[STATUS_THREAD] != receiver_thread || thread_status[STATUS_SP + 1] ||
        thread_status[STATUS_STACK + 1] || thread_status[STATUS_STACK_SIZE] > 0x100000 ||
        sp < thread_status[STATUS_STACK] || sp >= top)
        return NO_ANSWER;
    size = (top - sp) & ~3u;
    if (size > sizeof stack) {
        sp = top - sizeof stack;
        size = sizeof stack;
    }
    if (lseek(receiver_fd, sp, SEEK_SET) == -1 || read(receiver_fd, stack, size) != (int)size)
        return NO_ANSWER;
    /* from the top: the main buffer comes first */
    for (i = size / 4; i-- > 0;)
        if (i + 4 < size / 4 && stack[i] == 0 && stack[i + 2] == (4u << 16 | CID_SHOW) &&
            stack[i + 4] <= 4)
            return stack[i + 4];
    return NO_ANSWER;
}

/* Looks at everything once. Must be called at least once a minute, or the alarm ends us. */
static void poll(void) {
    static u32 alarm_set_at;
    u32 time = now();
    if (time - alarm_set_at > 3000) {
        alarm_set_at = time;
        alarm(60);
    }
    poll_history(0);
    poll_slots();
    poll_log();
    delay(3);
}

static void wait_ms(u32 ms) {
    u32 start = now();
    while (now() - start < ms)
        poll();
}

/* The tap of the button test, in which the owner was asked for No. If the answer itself cannot be
   read later, a tap close to it means No. */
static struct tap no_tap, last_tap;
static int have_no_tap, tapped;

/* Shows a message and waits for the answer. type: 1 = OK, 3 = Yes and No. limit: ms */
static int ask(u32 type, const char *text, u32 limit, int until_reverse) {
    static int count;
    int answer, tries, copy = NO_ANSWER;
    u32 taps_before, start;
    for (tries = 0; tries < 3; tries++) {
        taps_before = taps_used();
        answer_in_history = 0;
        slot_answer = NO_ANSWER;
        start = now();
        asked_at = start ? start : 1;
        tapped = 0;
        answer = show(type, text);
        fprintf(report, "MESSAGE %d at %u: %s\n", ++count, start, text);
        if (answer) {
            asked_at = 0;
            fprintf(report, "    not sent (%d)\n", answer);
            return NOT_SENT;
        }
        while (!answer_in_history && slot_answer < 0 && now() - start < limit &&
               !(until_reverse && (camera_was_on || reverse_changes)))
            poll();
        if (!answer_in_history && slot_answer < 0) {
            asked_at = 0;
            answer = until_reverse && (camera_was_on || reverse_changes) ? REVERSED : NO_ANSWER;
            fprintf(report, "    %s\n",
                    answer == REVERSED ? "reverse was seen before any button" : "no answer seen");
            report_taps(taps_before, &last_tap);
            fflush(report);
            return answer;
        }
        wait_ms(20);
        copy = receiver_answer();
        wait_ms(250);
        asked_at = 0;
        fprintf(report, "    answer after %u ms: history %s, receiver's copy %d, message slot %d\n",
                (answer_in_history ? history_answered_at : slot_answered_at) - start,
                answer_in_history ? "yes" : "no", copy, slot_answer);
        tapped = report_taps(taps_before, &last_tap);
        answer = copy >= 0 ? copy : slot_answer;
        fflush(report);
        if (answer != NOT_SHOWN)
            break;
        fprintf(report, "    the unit could not show it\n");
        wait_ms(5000);
    }
    if (answer >= 0)
        return answer;
    if (type == 1)
        return OK; /* only one button there */
    if (have_no_tap && tapped)
        return no_tap.button != NO_BUTTON && last_tap.button != NO_BUTTON
                   ? (last_tap.button == no_tap.button ? NO : YES)
                   : (last_tap.x - no_tap.x > -40 && last_tap.x - no_tap.x < 40 ? NO : YES);
    return UNREAD;
}

/* Watches until reverse is over. limit: ms to wait for reverse */
static int watch_reverse(u32 limit) {
    u32 start = now();
    int seen, over;
    for (;;) {
        poll();
        seen = camera_was_on || reverse_changes;
        over = seen && (camera_was_on ? !camera_on : !(reverse_changes & 1));
        if (over && now() - last_change_at > 6000)
            return REVERSE_OVER;
        if (!seen && now() - start > limit)
            return REVERSE_NOT_SEEN;
        if (seen && now() - start > 240000)
            return REVERSE_NOT_OVER;
    }
}

static u8 *map_physical(u32 address, u32 size) {
    u32 offset = address & 0xfff;
    u8 *p = mmap_device_memory(0, size + offset, PROT_READ, 0, address - offset);
    return p == MAP_FAILED ? 0 : p + offset;
}

int main(int argc, char **argv) {
    static char buffer[64 * 1024], text[120];
    static const char *const was_read[] = {"You pressed No.", "You pressed Yes.",
                                           "Button not read."};
    u32 i, k, size = 0;
    int start_priority, result, fd, answer;
    int blind = 0; /* answers cannot be seen */
    int skip = 0;  /* the owner does not want the reverse test */
    int reverse = REVERSE_NOT_SEEN;
    FILE *f;
    const char *receiver_error;
    catch_signals(on_fault, on_alarm);
    alarm(60);
    start_priority = getprio(0);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        fflush((FILE *)0);
        _exit(6);
    }
    if (argc != 3) {
        printf("usage: guide report list\n");
        fflush((FILE *)0);
        _exit(2);
    }
    report = fopen(argv[1], "w");
    if (!report) {
        printf("cannot open report\n");
        fflush((FILE *)0);
        _exit(4);
    }
    /* The report stays in memory between steps, so that writing to the drive never delays
       polling. */
    setvbuf(report, buffer, 0, sizeof buffer);
    fprintf(report, "guide 1.1\nstarted at priority %d, running at %d\n", start_priority,
            getprio(0));
    fflush(report);

    /* Is the unit fully started? Only looks. */
    for (i = 0; i < COUNT(needed_areas); i++) {
        fd = shm_open(needed_areas[i], 0, 0);
        if (fd < 0) {
            fprintf(report, "READY: no, %s: %s\n", needed_areas[i], strerror(errno));
            return finish(10);
        }
        if (!i)
            message_area = mmap(0, MESSAGE_AREA_SIZE, PROT_READ, MAP_SHARED, fd, 0, 0);
        close(fd);
    }
    if (message_area == MAP_FAILED) {
        fprintf(report, "READY: no, message area not readable\n");
        return finish(12);
    }
    if (R16(message_area + FREE_SLOTS) < FREE_SLOTS_NEEDED) {
        fprintf(report, "READY: no, only %d free message slots\n", R16(message_area + FREE_SLOTS));
        return finish(11);
    }
    fprintf(report, "READY: ok, %d free message slots\nCONNECT: starting\n",
            R16(message_area + FREE_SLOTS));
    fflush(report);

    /* Connect. No time limit here either, for the same reason as in send(). */
    alarm(0);
    setprio(0, PRIORITY_SENDING);
    result = _sys_SetupMM21API(0);
    if (!result)
        result = _sys_LinkShareData("ENT_SHDATA_MISC", &text_area, &size);
    if (!result)
        result = ArtStd_InterProcessMutexCreate(&text_lock, "ENT_MISC_LOCK", 0);
    setprio(0, PRIORITY_LOW);
    alarm(60);
    if (result || !text_area || size < TEXT_AREA_SIZE) {
        fprintf(report, "CONNECT: failed (%d), text area %u bytes\n", result, size);
        return finish(12);
    }
    if (MsgLog_SndRcv_GetEnabled() != MESSAGES_ENABLED) {
        fprintf(report, "CONNECT: messages are switched off on this unit\n");
        return finish(13);
    }

    /* Open the things that are only read. */
    history = map_physical(HISTORY_ADDRESS, HISTORY_FIRST + HISTORY_THREADS * HISTORY_RECORD);
    tap_memory = map_physical(TAPS_ADDRESS, 16 + TAPS_SIZE);
    log_memory = map_physical(LOG_ADDRESS, LOG_SIZE);
    if (log_memory && R32(log_memory + LOG_MARKER) != LOG_MARKER_VALUE) {
        fprintf(report, "log marker is %x, log not used\n", R32(log_memory + LOG_MARKER));
        log_memory = 0;
    }
    if (log_memory)
        for (i = 0; i < RINGS; i++) {
            k = LOG_END(i);
            if (k >= rings[i].size) {
                fprintf(report, "log position %x out of range, log not used\n", k);
                log_memory = 0;
                break;
            }
            read_position[i] = seen_end[i] = k;
        }
    receiver_error = open_receiver();
    start_time = now();
    poll_history(1);
    fprintf(report,
            "CONNECT: ok at %u. history %s (%u headers), log %s (switches %x), tap recorder %s (%u "
            "bytes used), receiver's copy: %s\n",
            start_time, history ? "ok" : "no", trace_count, log_memory ? "ok" : "no",
            log_memory ? R32(log_memory + LOG_SWITCHES) : 0, tap_memory ? "ok" : "no", taps_used(),
            receiver_error ? receiver_error : "ok");
    fflush(report);

    /* The guided part: a beep, three messages about the buttons, the reverse test. */
    result = send(CID_BEEP, 2);
    if (result) {
        fprintf(report, "BEEP: not sent (%d)\n", result);
        return finish(14);
    }
    wait_ms(1500);
    answer = ask(1, "Test started. Stay parked. Press OK.", ANSWER_TIME, 0);
    if (answer == NOT_SENT)
        return finish(15);
    if (answer == NOT_SHOWN)
        return finish(20);
    if (answer == NO_ANSWER)
        blind = 1;
    if (!blind) {
        wait_ms(1500);
        answer = ask(3, "Button test. Please press No.", ANSWER_TIME, 0);
        if (answer == NOT_SENT)
            return finish(16);
        if (tapped && (answer == NO || answer == UNREAD)) {
            have_no_tap = 1;
            no_tap = last_tap;
        }
        fprintf(report, "BUTTON TEST: asked for No, read %d (3 = No, 2 = Yes, -2 = unreadable)\n",
                answer);
        if (answer == NO_ANSWER) {
            blind = 1;
        } else {
            wait_ms(1500);
            sprintf(text, "%s Do the reverse test now? Please press Yes.",
                    was_read[answer == NO    ? 0
                             : answer == YES ? 1
                                             : 2]);
            answer = ask(3, text, ANSWER_TIME, 0);
            if (answer == NOT_SENT)
                return finish(17);
            fprintf(report, "MENU TEST: asked for Yes, read %d\n", answer);
            if (answer == NO)
                skip = 1;
            else if (answer == NO_ANSWER)
                blind = 1;
        }
        wait_ms(1500);
    }
    if (!skip) {
        fflush(report);
        camera_was_on = camera_was_off = camera_on = reverse_changes = 0;
        reverse_value = 0;
        answer = ask(1, "Foot on brake. Press OK, shift to reverse for 10 seconds, then Park.",
                     ANSWER_TIME, 1);
        if (answer == NOT_SENT)
            return finish(18);
        if (answer != NOT_SHOWN)
            reverse = watch_reverse(answer == NO_ANSWER ? 45000 : 90000);
        fprintf(report, "REVERSE TEST at %u: %s. camera on %d, off %d, reverse signal changes %d\n",
                now(),
                reverse == REVERSE_OVER ? "seen and over"
                : reverse               ? "seen, end not seen"
                                        : "nothing seen",
                camera_was_on, camera_was_off, reverse_changes);
        wait_ms(2000);
    } else {
        fprintf(report, "REVERSE TEST: skipped, No was pressed\n");
    }

    /* Write everything and close the files. After the last message nothing is written any more. */
    alarm(0);
    fprintf(report, "CAMERA AND REVERSE MESSAGES: %u\n", kept_count);
    for (i = 0; i < kept_count; i++) {
        fprintf(report, "  %u from %x to %x number %x data", kept[i].time, kept[i].from, kept[i].to,
                kept[i].cid);
        for (k = 0; k < 0x20; k++)
            fprintf(report, " %02x", kept[i].data[k]);
        fprintf(report, "\n");
    }
    fprintf(report, "LOG LINES: %u\n", line_count);
    fflush(report);
    fwrite(kept_lines, 1, kept_lines_length, report);
    f = fopen(argv[2], "w");
    k = trace_count < TRACE_SIZE ? trace_count : TRACE_SIZE;
    if (f) {
        i = k < trace_count ? trace_count % TRACE_SIZE : 0;
        result = fwrite(trace + i, sizeof *trace, k - i, f);
        if (i)
            result += fwrite(trace, sizeof *trace, i, f);
        if (fclose(f))
            result = 0;
    } else {
        result = 0;
    }
    fprintf(report,
            "MESSAGE HEADERS: %u seen, %d written\nAFTER: %d free message slots\nRESULT: DONE, "
            "buttons %s, reverse %d\nEND\n",
            trace_count, result, R16(message_area + FREE_SLOTS), blind ? "NOT SEEN" : "SEEN",
            skip ? -1 : reverse);
    fclose(report);
    alarm(60);
    /* Maybe still in reverse: no message over the camera picture. */
    if (reverse == REVERSE_NOT_OVER) {
        printf("guide exit 21\n");
        fflush((FILE *)0);
        _exit(21);
    }
    send(CID_BEEP, 2);
    result = show(1, "All done. Press OK, then unplug the USB drive.");
    delay(2000);
    printf("guide exit %d\n", result ? 19 : 0);
    fflush((FILE *)0);
    _exit(result ? 19 : 0);
    return 0;
}
