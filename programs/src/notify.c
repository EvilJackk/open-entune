/* notify: one beep, then one message with an OK button on the unit's own screen.
   It uses the same library, the same two messages and the same shared text area as the unit's own
   program for apps. It sends two messages in total, writes nothing to the unit's storage, and stops
   at the first thing that is not as expected.

   Usage: notify <report file> "<text>"
   The text can have 1 to 640 plain ASCII characters.

   The code that connects and sends is repeated in guide.c and screen.h with small differences. It
   stays that way because these programs were tested on a real unit exactly as they are built. */
#include "unit.h"

#define MAX_TEXT 640

static FILE *report;
static void *text_lock;
static volatile int lock_held;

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
    fprintf(report,
            code ? "RESULT: NOTIFY FAILED (%d)\nEND\n" : "RESULT: BOTH MESSAGES SENT (%d)\nEND\n",
            code);
    printf("notify exit %d\n", code);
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

/* How many message slots are free? Only reads. -1 = cannot be read. */
static int free_slots(void) {
    int fd = shm_open(needed_areas[0], 0, 0), count;
    u8 *area;
    if (fd < 0)
        return -1;
    area = mmap(0, 4096, PROT_READ, MAP_SHARED, fd, 0, 0);
    close(fd);
    if (area == MAP_FAILED)
        return -1;
    count = R16(area + FREE_SLOTS);
    munmap(area, 4096);
    return count;
}

/* Sends a message to kingdom.exe in the name of UIEPMng.exe. There is no time limit during the
   call: being stopped halfway could leave a lock of the unit closed. */
static int send(u16 cid, const void *data, u16 size) {
    static u32 message[8];
    u16 *header = (u16 *)message;
    int result;
    memset(message, 0, sizeof message);
    header[2] = UIEPMNG;
    header[3] = UIEPMNG;
    header[4] = cid;
    header[5] = size;
    if (size == 2)
        header[8] = *(const u16 *)data;
    alarm(0);
    setprio(0, PRIORITY_SENDING);
    result = _sys_SndMsg(KINGDOM, size + MESSAGE_DATA, message, 0);
    setprio(0, PRIORITY_LOW);
    alarm(30);
    return result;
}

int main(int argc, char **argv) {
    u32 i, length, size = 0;
    int start_priority, result, fd;
    u16 beep = 0;
    volatile u32 *text_area = 0;
    catch_signals(on_fault, on_alarm);
    alarm(30);
    start_priority = getprio(0);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        fflush((FILE *)0);
        _exit(6);
    }
    if (argc != 3) {
        printf("usage: notify report text\n");
        fflush((FILE *)0);
        _exit(2);
    }
    length = strlen(argv[2]);
    for (i = 0; i < length; i++)
        if (argv[2][i] < 32 || argv[2][i] > 126)
            break;
    if (!length || length > MAX_TEXT || i != length) {
        printf("text must be 1 to 640 plain characters\n");
        fflush((FILE *)0);
        _exit(3);
    }
    report = fopen(argv[1], "w");
    if (!report) {
        printf("cannot open report\n");
        fflush((FILE *)0);
        _exit(4);
    }
    fprintf(report, "notify 1.0\nstarted at priority %d, running at %d\n", start_priority,
            getprio(0));
    fflush(report);

    /* 1. Is the unit fully started? Only looks. */
    for (i = 0; i < COUNT(needed_areas); i++) {
        fd = shm_open(needed_areas[i], 0, 0);
        if (fd < 0) {
            fprintf(report, "1 READY: no, %s: %s\n", needed_areas[i], strerror(errno));
            return finish(10);
        }
        close(fd);
    }
    result = free_slots();
    if (result < FREE_SLOTS_NEEDED) {
        fprintf(report, "1 READY: no, only %d free message slots\n", result);
        return finish(11);
    }
    fprintf(report, "1 READY: ok, %d free message slots\n2 CONNECT: starting\n", result);
    fflush(report);

    /* 2. Connect. No time limit here either, for the same reason as in send(). */
    alarm(0);
    setprio(0, PRIORITY_SENDING);
    result = _sys_SetupMM21API(0);
    if (!result)
        result = _sys_LinkShareData("ENT_SHDATA_MISC", &text_area, &size);
    if (!result)
        result = ArtStd_InterProcessMutexCreate(&text_lock, "ENT_MISC_LOCK", 0);
    setprio(0, PRIORITY_LOW);
    alarm(30);
    if (result || !text_area || size < TEXT_AREA_SIZE) {
        fprintf(report, "2 CONNECT: failed (%d), text area %u bytes\n", result, size);
        return finish(12);
    }
    if (MsgLog_SndRcv_GetEnabled() != MESSAGES_ENABLED) {
        fprintf(report, "2 CONNECT: messages are switched off on this unit\n");
        return finish(13);
    }
    fprintf(report, "2 CONNECT: ok, text area %u bytes\n3 BEEP: sending\n", size);
    fflush(report);

    /* 3. Beep. */
    result = send(CID_BEEP, &beep, 2);
    if (result) {
        fprintf(report, "3 BEEP: not sent (%d)\n", result);
        return finish(14);
    }
    fprintf(report, "3 BEEP: sent\n");
    fflush(report);
    sleep(2);

    /* 4. Message: text, length and type go into the shared area under its lock, then one message
       says "show it". */
    result = ArtStd_InterProcessMutexGet(&text_lock, 500);
    if (result) {
        fprintf(report, "4 MESSAGE: the text area is busy (%d), nothing written\n", result);
        return finish(15);
    }
    lock_held = 1;
    setprio(0, PRIORITY_SENDING);
    text_area[TEXT_TYPE] = 1;
    for (i = 0; i < length; i++)
        text_area[i] = (u8)argv[2][i];
    text_area[length] = 0;
    text_area[TEXT_LENGTH] = length;
    result = ArtStd_InterProcessMutexRelease(&text_lock);
    lock_held = 0;
    setprio(0, PRIORITY_LOW);
    if (result) {
        fprintf(report, "4 MESSAGE: lock not released (%d)\n", result);
        return finish(16);
    }
    result = send(CID_SHOW, 0, 0);
    if (result) {
        fprintf(report, "4 MESSAGE: not sent (%d)\n", result);
        return finish(17);
    }
    fprintf(report, "4 MESSAGE: sent, %u characters\n", length);
    fflush(report);
    sleep(2); /* time for the screen program to collect it */
    result = free_slots();
    fprintf(report, "5 AFTER: %d free message slots\n", result);
    return finish(0);
}
