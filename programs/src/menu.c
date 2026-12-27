/* menu: a small menu on the unit's own screen, made of Yes/No messages. Runs from the USB drive and
   only reads from the unit.
   1. Health check: compares the system files with a list, and shows free storage and memory.
   2. Records taps and screens for two minutes.
   3. Copies the unit's log to the USB drive.

   Usage: menu <report file> <file list> <start of the names for log copies> */
#include "screen.h"
#include "jobs.h"
#include "sha256.h"

#define ANSWER_TIME 120000 /* ms */
#define RECORDING_TIME 120000
/* After half an hour the menu closes by itself. */
#define MENU_TIME 1800000
#define MAX_LOG_COPIES 5

static char line[1024], text[160];
static const char *list_path, *log_path;
static int log_copies;

static int same(const char *a, const char *b, u32 n) {
    while (n--)
        if (*a++ != *b++)
            return 0;
    return 1;
}

/* Writes the report to the drive. When the drive was pulled: stop without another word. */
static void save_report(void) {
    if (fflush(report) || ferror(report))
        quit(5);
}

/* Beep, then the result as a message. After one thing could not be sent nothing more is sent: each
   failure costs the unit one of its message slots. */
static int show_result(const char *result) {
    if (!wait_camera_off(CAMERA_WAIT))
        return CAMERA_ON;
    if (send(CID_BEEP, 2)) {
        fprintf(report, "    beep not sent\n");
        return NOT_SENT;
    }
    return ask(1, result, ANSWER_TIME);
}

static int health_check(void) {
    FILE *list, *f;
    u32 ok = 0, bad = 0, missing = 0, total, free_sum, storage_sum, memory_mb;
    u32 unreadable_partitions, start;
    int result;
    char digest[65];
    sha_t sha;
    list = fopen(list_path, "r");
    if (!list) {
        fprintf(report, "HEALTH CHECK: list not found\n");
        return ask(1, "The file list is not on the USB drive. Press OK.", ANSWER_TIME);
    }
    result = ask(1, "This takes about half a minute. Press OK and wait for the beep.", ANSWER_TIME);
    if (result) {
        fclose(list);
        return result;
    }
    start = now();
    fprintf(report, "HEALTH CHECK at %u\n", start);
    unreadable_partitions = read_storage(&free_sum, &storage_sum);
    memory_mb = read_memory();

    while (fgets(line, sizeof line, list)) {
        char *path;
        u32 length = strlen(line), expected_size = 0, size = 0, n;
        while (length && (line[length - 1] == '\n' || line[length - 1] == '\r'))
            line[--length] = 0;
        if (length < 68 || line[64] != ' ')
            continue;
        path = line + 65;
        while (*path >= '0' && *path <= '9')
            expected_size = expected_size * 10 + (u32)(*path++ - '0');
        if (*path++ != ' ')
            continue;
        f = fopen(path, "r");
        if (!f) {
            missing++;
            fprintf(report, "  MISSING %s\n", path);
            continue;
        }
        sha_init(&sha);
        while ((n = fread(block, 1, sizeof block, f)) != 0) {
            sha_add(&sha, block, n);
            size += n;
            poll();
        }
        n = ferror(f); /* from here on: could it not be read? */
        fclose(f);
        sha_hex(&sha, digest);
        if (!n && size == expected_size && same(digest, line, 64)) {
            ok++;
        } else {
            bad++;
            fprintf(report, "  %s %s size %u expected %u\n", n ? "READ-ERROR" : "DIFFERENT", path,
                    size, expected_size);
        }
        poll();
    }
    result = ferror(list);
    fclose(list);
    total = ok + bad + missing;
    fprintf(report, "  files: %u checked, %u good, %u different, %u missing, %u s\n", total, ok,
            bad, missing, (now() - start) / 1000);
    save_report();
    if (result)
        quit(5);

    if (!total)
        sprintf(text, "The file list is empty. Press OK.");
    else if (ok == total && unreadable_partitions)
        sprintf(text, "All %u system files are good. Free storage not read. %u MB memory.", total,
                memory_mb);
    else if (ok == total)
        /* 97656 KB are 0.1 GB */
        sprintf(text, "All %u system files are good. Free: %u.%u GB storage, %u MB memory.", total,
                free_sum / 97656 / 10, free_sum / 97656 % 10, memory_mb);
    else if (bad + missing > total / 4)
        sprintf(text, "This unit has a different version than our list. Press OK.");
    else
        sprintf(text, "%u of %u files are not as expected. See report.txt. Press OK.",
                bad + missing, total);
    return show_result(text);
}

static int save_log(void) {
    char path[200];
    int good;
    if (log_copies == MAX_LOG_COPIES)
        return ask(1, "Five copies are on the drive already. Press OK.", ANSWER_TIME);
    sprintf(path, "%s%d.bin", log_path, ++log_copies);
    fprintf(report, "LOG COPY %d at %u: %s\n", log_copies, now(), path);
    good = copy_log(path);
    if (!good)
        log_copies--;
    save_report();
    return ask(1,
               good ? "The log is on the USB drive. Press OK."
                    : "The log could not be saved. Is the USB drive full? Press OK.",
               ANSWER_TIME);
}

static int record(void) {
    int answer = ask(1, "Press OK, then use the screen. No phone, no typing. Beep = it is over.",
                     ANSWER_TIME);
    if (answer != OK)
        return answer;
    start_recording();
    while (now() - recording_start < RECORDING_TIME)
        poll();
    end_recording(report);
    save_report();
    sprintf(text, "Recorded %u taps and %u screens. Press OK.", tap_count, screen_count);
    return show_result(text);
}

int main(int argc, char **argv) {
    static const char *const questions[] = {
        "1 of 3: Check the unit's health? No = next.",
        "2 of 3: Record your taps for 2 minutes? No = next.",
        "3 of 3: Copy the log (can hold phone data)? No = next."};
    static int (*const actions[])(void) = {health_check, record, save_log};
    int answer, i, result, code = 0;
    if (argc != 4) {
        printf("usage: menu report list logname\n");
        quit(2);
    }
    start_report(argv[1], "menu 1.2");
    list_path = argv[2];
    log_path = argv[3];
    connect();
    if (!wait_camera_off(CAMERA_WAIT))
        stop(21);
    result = send(CID_BEEP, 2);
    if (result) {
        fprintf(report, "BEEP: not sent (%d)\n", result);
        stop(14);
    }
    wait_ms(1500);
    answer = ask(1, "Menu ready. Stay parked. Press OK.", ANSWER_TIME);
    if (answer == NOT_SENT)
        stop(15);
    if (answer == REFUSED)
        stop(20);
    while (answer >= 0) { /* a negative answer ends the menu */
        for (i = 0; i < 3 && answer >= 0; i++) {
            wait_ms(1000);
            answer = ask(3, questions[i], ANSWER_TIME);
            save_report();
            if (answer == YES) {
                wait_ms(1000);
                answer = actions[i]();
                save_report();
            }
        }
        if (answer < 0)
            break;
        wait_ms(1000);
        answer = ask(3, "Finish? Yes = finish. No = back to the first item.", ANSWER_TIME);
        if (answer == YES || now() - start_time > MENU_TIME)
            break;
    }
    if (answer < 0) {
        static const char *const reasons[] = {"",
                                              "nobody pressed a button",
                                              "the button could not be read",
                                              "a message could not be sent",
                                              "the camera stayed on",
                                              "the unit did not show a message"};
        fprintf(report, "MENU CLOSED: %s\n", reasons[-answer]);
        code = 22 - answer; /* 23 to 27 */
    }
    fprintf(report, "AFTER: %d free message slots\nRESULT: DONE (%d)\nEND\n",
            R16(message_area + FREE_SLOTS), code);
    alarm(0);
    if (fclose(report))
        quit(5);
    alarm(60);
    printf("exit %d\n", code);
    fflush((FILE *)0);

    /* From here on nothing is written, because the last message says that the drive may be
       unplugged. The camera is checked right before the beep and the message. */
    if (answer == NOT_SENT || answer == CAMERA_ON || !wait_camera_off(CAMERA_WAIT))
        _exit(code ? code : 26);
    send(CID_BEEP, 2);
    result = show(1, code ? "Menu closed. Press OK, then unplug the USB drive."
                          : "Finished. Press OK, then unplug the USB drive.");
    delay(500);
    _exit(result ? 19 : code);
    return 0;
}
