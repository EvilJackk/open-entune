/* screen.h: messages on the unit's own screen, which button was pressed, and whether the reversing
   camera is on. Apart from the messages themselves everything is only read.

   Use: start_report(), connect(), then ask() as often as needed, with poll() or wait_ms() in
   between. */
#pragma once
#include "unit.h"

/* What ask() returns. The unit itself also answers 1 = Back and 4 = could not show it. */
enum {
    OK = 0,
    YES = 2,
    NO = 3,
    NO_ANSWER = -1,
    UNREAD = -2, /* answered, but the button is not known */
    NOT_SENT = -3,
    CAMERA_ON = -4,
    REFUSED = -5 /* the unit could not show the message */
};

#define ANSWER_NOT_SHOWN 4

/* Numbers of the buttons in the unit's own message box, as its tap recorder notes them */
#define BUTTON_YES 0x1608
#define BUTTON_NO 0x1626

/* Longest wait for the camera to go off, in ms */
#define CAMERA_WAIT 600000

/* A program that needs more lines of the unit's log defines this before the include. It gets every
   line of the two rings below. */
#ifndef ON_LOG_LINE
#define ON_LOG_LINE(line)
#endif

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
static void quit(int code) {
    printf("exit %d\n", code);
    fflush((FILE *)0);
    _exit(code);
}

static void stop(int code) {
    setprio(0, PRIORITY_LOW);
    fprintf(report, "RESULT: STOPPED (%d)\nEND\n", code);
    fclose(report);
    quit(code);
}

/* Sends a message to kingdom.exe in the name of UIEPMng.exe. There is no time limit during the
   call: being stopped halfway could leave a lock of the unit closed. */
static int send(u16 cid, u32 size) {
    static u32 message[8];
    u16 *header = (u16 *)message;
    int result;
    if (R16(message_area + FREE_SLOTS) < FREE_SLOTS_NEEDED)
        return -99;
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

/* The priority goes up before the lock is taken: it must never be held at low priority. */
static int show(u32 type, const char *text) {
    u32 i, length = strlen(text);
    int result;
    setprio(0, PRIORITY_SENDING);
    result = ArtStd_InterProcessMutexGet(&text_lock, 500);
    if (result) {
        setprio(0, PRIORITY_LOW);
        return result;
    }
    lock_held = 1;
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

/* The answer goes to UIEPMng.exe. The message history shows that one came; the message slot and the
   receiver's own copy show which button it was. */
static u32 asked_at, answered_at; /* asked_at 0 = not waiting for an answer */
static int answer_in_history, slot_answer;

static u8 *receiver_history(void) {
    static u8 *found;
    u32 i;
    if (history && !found)
        for (i = 0; i < HISTORY_THREADS && !found; i++)
            if (R16(history + HISTORY_FIRST + i * HISTORY_RECORD) == UIEPMNG)
                found = history + HISTORY_FIRST + i * HISTORY_RECORD;
    return found;
}

static void poll_history(void) {
    u8 *record = receiver_history(), *entry;
    u32 i;
    if (record && asked_at)
        for (i = 0; i < HISTORY_ENTRIES; i++) {
            entry = record + 8 + 16 * i;
            if (R16(entry + 12) == CID_SHOW && R16(entry + 10) == UIEPMNG &&
                (int)(R32(entry) - asked_at) >= 0) {
                answer_in_history = 1;
                answered_at = R32(entry);
            }
        }
}

static void poll_slots(void) {
    u32 i, value, time;
    if (!asked_at)
        return;
    for (i = 0; i < SLOTS; i++) {
        u8 *slot = message_area + i * SLOT_SIZE, *message = slot + SLOT_MESSAGE;
        time = R32(message);
        if (R16(message + MESSAGE_CID) != CID_SHOW || R32(slot + SLOT_RECEIVER) != UIEPMNG ||
            R32(slot + SLOT_BYTES) != MESSAGE_DATA + 4 || (int)(time - asked_at) < 0)
            continue;
        value = R32(message + MESSAGE_DATA);
        /* still the same message? */
        if (R32(message) == time && R16(message + MESSAGE_CID) == CID_SHOW && value <= 4) {
            slot_answer = value;
            answered_at = time;
        }
    }
}

static u32 thread_status[THREAD_STATUS_SIZE / 4], stack[0x4000 / 4];

/* Finds the receiver of the answers. Returns 0, or what went wrong. */
static const char *open_receiver(void) {
    u32 i, pid = 0;
    char name[40];
    u8 *table;
    int fd = shm_open("/tmp/SHM/TTBL", 0, 0);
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

/* The receiver keeps its last message in a buffer on its stack. */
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

/* What the app player and the app list reader write into the unit's log, for the report. Lines
   that can hold a position, a phone number or typed text are left out. For ON_LOG_LINE. */
#define MAX_PLAYER_LINES 300
__attribute__((unused)) static u32 player_lines;

__attribute__((unused)) static void note_player_line(const char *line) {
    static const char *const private[] = {"request(", "param(", "return(",
                                          "value",    "hdev",   "NATIVE_EVENT"};
    u32 i;
    if (!report || player_lines == MAX_PLAYER_LINES ||
        (!strstr(line, "UIEP") && !strstr(line, "AppDownloader")))
        return;
    for (i = 0; i < COUNT(private); i++)
        if (strstr(line, private[i]))
            return;
    player_lines++;
    fprintf(report, "PLAYER %s\n", line);
}

/* The unit's log shows whether the camera screen is open and, while recording, which screens open
   and close. All other lines are skipped. */
enum { RING_SCREENS, RING_DISPLAY, RINGS };

static const struct {
    u32 number, start, size;
} rings[RINGS] = {{9, 0x6c400, 0xe000}, {15, 0xba400, 0x10000}};

/* where the next entry of a ring will be written */
#define LOG_END(ring) R32(log_memory + LOG_POSITIONS + 8 * rings[ring].number)

/* We have read up to read_position. seen_end is where the ring ended at the last look. */
static u32 read_position[RINGS], seen_end[RINGS];
static u32 camera_line_seen, camera_changed_at;
static int camera_on, scanning_old_lines, recording;
/* what happened while recording */
static u32 taps_read, recording_start, tap_count, screen_count, timeline_length;
static char timeline[256 * 1024];

static u8 ring_byte(int ring, u32 at) {
    return R8(log_memory + rings[ring].start +
              (at >= rings[ring].size ? at - rings[ring].size : at));
}

static u32 ring_u16(int ring, u32 at) {
    return ring_byte(ring, at) | ring_byte(ring, at + 1) << 8;
}

static void log_line(int ring, u32 time, char *line) {
    char *p;
    int on = 0, off = 0, k;
    /* Two signs, kept apart, and the camera is off only when both are. The camera's screen is open:
       its last digit differs between units, the one tested here opens BM001. And the camera's
       picture is on the display. */
    static int screen_digit, picture_on;
    static const char *const recorded[] = {"::ShowForm][", "::HideForm][", "[ONS Show]", "MC_APPS"};
    (void)time;
    ON_LOG_LINE(line);
    if (ring == RING_SCREENS && (p = strstr(line, "][BM0")) && !strstr(line, "Pending")) {
        if (strstr(line, "ShowForm")) {
            screen_digit = p[6];
            on = 1;
        } else if (p[6] == screen_digit) {
            screen_digit = 0;
            off = 1;
        }
    }
    if (ring == RING_DISPLAY && (p = strstr(line, "Dispmng_Set_Display(")) &&
        (p = strstr(p, "0x"))) {
        on = p[2] == '0';
        off = p[2] == '3';
        if (on || off)
            picture_on = on;
    }
    if (on || off) {
        camera_on = screen_digit || picture_on;
        camera_line_seen = 1;
        camera_changed_at = now();
    }
    if (ring != RING_SCREENS || !recording || scanning_old_lines)
        return;
    for (k = 0; k < 4; k++)
        if ((p = strstr(line, recorded[k])))
            break;
    if (k < 4 && timeline_length + 300 < sizeof timeline) {
        screen_count += !k;
        /* our own clock, so that screens and taps stay in order */
        timeline_length +=
            sprintf(timeline + timeline_length, "  %6u ms  %s\n", now() - recording_start, p);
    }
}

static void poll_log(void) {
    static char line[256];
    int ring;
    u32 end, length, at, i, left, size;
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

/* Goes through everything that is still in the log: the camera may be on already. */
static void read_old_log(void) {
    int ring;
    u32 at;
    for (ring = 0; ring < RINGS; ring++) {
        seen_end[ring] = LOG_END(ring);
        at = seen_end[ring] + 4;
        read_position[ring] = at >= rings[ring].size ? 0 : at;
    }
    scanning_old_lines = 1;
    poll_log();
    scanning_old_lines = 0;
}

static u32 taps_used(void) {
    u32 used = tap_memory ? R32(tap_memory) : 0;
    return used <= TAPS_SIZE && !(used & 15) ? used : 0;
}

/* Number of the last button touched since the recorder was at this position, 0 = none */
static u32 last_button(u32 from) {
    u32 used = taps_used(), at, last = 0;
    if (used < from)
        from = 0;
    for (at = from; at < used; at += TAP_RECORD) {
        u8 *tap = tap_memory + 16 + at;
        u32 button = TAP_BUTTON(tap);
        if (tap[3] == 1 && !(button >> 31))
            last = button;
    }
    return last;
}

static void record_taps(u32 end) {
    for (; taps_read < end && timeline_length + 100 < sizeof timeline; taps_read += TAP_RECORD) {
        u8 *tap = tap_memory + 16 + taps_read;
        u32 button = TAP_BUTTON(tap);
        if (tap[3] != 1)
            continue;
        /* the unit writes one record without a button for each finger that goes down */
        if (button == NO_BUTTON)
            tap_count += tap[13] == 1;
        else if (button >> 31)
            continue;
        timeline_length += sprintf(
            timeline + timeline_length,
            button == NO_BUTTON ? "  %6u ms  finger %s x=%u y=%u\n"
                                : "  %6u ms  button %s x=%u y=%u number=%x\n",
            now() - recording_start, tap[13] ? "down" : "up", TAP_X(tap), TAP_Y(tap), button);
    }
}

static void poll_taps(void) {
    u32 used = taps_used();
    if (!recording || !tap_memory)
        return;
    if (used < taps_read) {
        /* the recorder was full and started again: first the last few before the end */
        if (taps_read >= TAPS_SIZE - 0x100)
            record_taps(TAPS_SIZE);
        taps_read = 0;
    }
    record_taps(used);
}

/* Looks at everything once. Must be called at least once a minute, or the alarm ends us. */
static void poll(void) {
    static u32 alarm_set_at;
    u32 time = now();
    if (time - alarm_set_at > 3000) {
        alarm_set_at = time;
        alarm(60);
    }
    poll_history();
    poll_slots();
    poll_log();
    poll_taps();
    delay(3);
}

static void wait_ms(u32 ms) {
    u32 start = now();
    while (now() - start < ms)
        poll();
}

/* Waits until the camera has been off for 2 seconds. Returns 0 when it stayed on. */
static int wait_camera_off(u32 limit) {
    u32 start = now();
    int polls = 0;
    for (;;) {
        poll();
        if (!camera_on && ++polls >= 5 && now() - start >= 100 &&
            (!camera_line_seen || now() - camera_changed_at >= 2000))
            return 1;
        if (now() - start > limit)
            return 0;
    }
}

/* Shows a message and waits for the answer. type: 1 = OK, 3 = Yes and No. limit: ms
   Not every program asks something. */
__attribute__((unused)) static int ask(u32 type, const char *text, u32 limit) {
    static int count;
    int answer = NO_ANSWER, copy, tries, covered = 0;
    u32 taps_before, start, button, camera_time;
    for (tries = 0; tries < 3; tries++) {
        if (!wait_camera_off(CAMERA_WAIT)) {
            fprintf(report, "camera stayed on, message not shown: %s\n", text);
            return CAMERA_ON;
        }
        taps_before = taps_used();
        answer_in_history = 0;
        slot_answer = NO_ANSWER;
        start = camera_time = now();
        asked_at = start ? start : 1;
        answer = show(type, text);
        fprintf(report, "MESSAGE %d at %u: %s\n", ++count, start, text);
        if (answer) {
            asked_at = 0;
            fprintf(report, "    not sent (%d)\n", answer);
            return NOT_SENT;
        }
        /* at least a minute more after the camera was on, but never more than half an hour */
        while (!answer_in_history && slot_answer < 0 &&
               (now() - start < limit || now() - camera_time < 60000) && now() - start < 1800000) {
            poll();
            if (camera_on) {
                camera_time = now();
                if (!covered++)
                    fprintf(report, "    CAMERA OPENED while this message was up, after %u ms\n",
                            camera_time - start);
            }
        }
        if (!answer_in_history && slot_answer < 0) {
            asked_at = 0;
            fprintf(report, "    no answer seen\n");
            return NO_ANSWER;
        }
        wait_ms(20);
        copy = receiver_answer();
        wait_ms(250);
        asked_at = 0;
        button = last_button(taps_before);
        fprintf(report, "    answer after %u ms: receiver's copy %d, message slot %d, button %x\n",
                answered_at - start, copy, slot_answer, button);
        /* the slot carries the time of the message, the copy does not */
        answer = slot_answer >= 0 ? slot_answer : copy;
        if (answer != ANSWER_NOT_SHOWN)
            break;
        fprintf(report, "    the unit could not show it\n");
        wait_ms(5000);
    }
    if (answer == ANSWER_NOT_SHOWN)
        return REFUSED;
    if (answer >= 0)
        return answer;
    if (type == 1)
        return OK;
    return button == BUTTON_YES ? YES : button == BUTTON_NO ? NO : UNREAD;
}

static u8 *map_physical(u32 address, u32 size) {
    u32 offset = address & 0xfff;
    u8 *p = mmap_device_memory(0, size + offset, PROT_READ, 0, address - offset);
    return p == MAP_FAILED ? 0 : p + offset;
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

/* The first call of a program: signals, time limit, priority, and the report file. */
static void start_report(const char *path, const char *title) {
    static char buffer[64 * 1024];
    int start_priority;
    catch_signals(on_fault, on_alarm);
    alarm(60);
    start_priority = getprio(0);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        quit(6);
    }
    report = fopen(path, "w");
    if (!report) {
        printf("cannot open report\n");
        quit(4);
    }
    /* The report stays in memory between steps, so that writing to the drive never delays
       polling. */
    setvbuf(report, buffer, 0, sizeof buffer);
    fprintf(report, "%s\nstarted at priority %d, running at %d\n", title, start_priority,
            getprio(0));
    if (fflush(report)) {
        printf("report cannot be written\n");
        quit(4);
    }
}

/* Checks that the unit is fully started, connects to its message system and opens everything that
   poll() reads. */
static void connect(void) {
    u32 i, size = 0;
    int fd, result;
    const char *receiver_error;
    for (i = 0; i < COUNT(needed_areas); i++) {
        fd = shm_open(needed_areas[i], 0, 0);
        if (fd < 0) {
            fprintf(report, "READY: no, %s: %s\n", needed_areas[i], strerror(errno));
            stop(10);
        }
        if (!i)
            message_area = mmap(0, MESSAGE_AREA_SIZE, PROT_READ, MAP_SHARED, fd, 0, 0);
        close(fd);
    }
    if (message_area == MAP_FAILED) {
        fprintf(report, "READY: no, message area not readable\n");
        stop(12);
    }
    if (R16(message_area + FREE_SLOTS) < FREE_SLOTS_NEEDED) {
        fprintf(report, "READY: no, only %d free message slots\n", R16(message_area + FREE_SLOTS));
        stop(11);
    }
    fprintf(report, "READY: ok, %d free message slots\nCONNECT: starting\n",
            R16(message_area + FREE_SLOTS));
    fflush(report);

    /* no time limit here either, for the same reason as in send() */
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
        stop(12);
    }
    if (MsgLog_SndRcv_GetEnabled() != MESSAGES_ENABLED) {
        fprintf(report, "CONNECT: messages are switched off on this unit\n");
        stop(13);
    }

    history = map_physical(HISTORY_ADDRESS, HISTORY_FIRST + HISTORY_THREADS * HISTORY_RECORD);
    tap_memory = map_physical(TAPS_ADDRESS, 16 + TAPS_SIZE);
    log_memory = map_physical(LOG_ADDRESS, LOG_SIZE);
    if (!log_memory || R32(log_memory + LOG_MARKER) != LOG_MARKER_VALUE ||
        LOG_END(RING_SCREENS) >= rings[RING_SCREENS].size ||
        LOG_END(RING_DISPLAY) >= rings[RING_DISPLAY].size) {
        fprintf(report, "CONNECT: the log cannot be read, so reverse cannot be seen\n");
        stop(22);
    }
    receiver_error = open_receiver();
    start_time = now();
    read_old_log();
    fprintf(report,
            "CONNECT: ok at %u. history %s, camera %s, tap recorder %s (%u bytes used), receiver's "
            "copy: %s\n",
            start_time, receiver_history() ? "ok" : "no", camera_on ? "ON" : "off",
            tap_memory ? "ok" : "no", taps_used(), receiver_error ? receiver_error : "ok");
    fflush(report);
}
