/* toolbox: does the jobs of the app Toolbox while the USB drive is plugged in. The app is
   app/toolbox/toolbox.ui.

   Usage: toolbox <folder of the USB drive> <folder in memory>

   The app cannot start programs, it can only read files. So it asks for a file that does not exist,
   /open_entune/<request>/<job>. The app player writes that name into the unit's log, and this
   program finds it there. The answer is status.txt in the folder in memory, see write_status().

   One job runs at a time, in this program or in another one from the drive. Between two jobs
   nothing on the drive is open, so that it can be unplugged. Then this program ends. */
static void on_log_line(const char *line);
#define ON_LOG_LINE(line) on_log_line(line)
#include "screen.h"
#include "jobs.h"

/* readdir: where an entry has its name */
#define ENTRY_NAME 20
/* waitpid */
#define WNOHANG 0x40
/* kill */
#define SIGKILL 9
#define SIGSTOP 23
#define SIGCONT 25

/* The number is the last part of a request. STOP ends the job that runs, SEEN says that the result
   was read. */
enum {
    STOP,
    FULL_COPY,
    HEALTH_CHECK,
    CHECK_FILES,
    SCREENSHOT,
    SAVE_LOG,
    RECORD_TAPS,
    UNIT_INFO,
    REMOVE_APP,
    SEEN
};

enum { IDLE, WORKING, FINISHED };

/* How a job ended. The app has a text for each number. */
enum {
    GOOD,
    STOPPED,
    CANNOT_WRITE,
    CANNOT_START,
    PROGRAM_FAILED, /* values[5] is its exit code */
    COPY_EXISTS,
    DRIVE_TOO_SMALL, /* values[0] is its free space in MB */
    WITH_GAPS,
    DRIVE_FULL,
    UNUSUAL,
    NOT_FINISHED = -1
};

/* What the steps of a full copy are for the progress: their share of the time on trip 6 */
#define PERCENT_COPIED 70
#define PERCENT_COMPARED 91

#define COPY_NEEDS_MB 5000
#define SCREENSHOT_DELAY 10
#define RECORDING_TIME 120000 /* ms */
#define VERSION_FILE "/fs/sd0/13cymain_version.dat"
/* The same link as in install.c */
#define STATUS_LINK "/fs/sd0/p6/entune/UIE/mainmenueapp/status.txt"

/* Below this the health check calls it unusual. My unit had 222 MB and 1,024 slots free. */
#define LITTLE_MEMORY 50 /* MB */
#define FEW_SLOTS 900

static const char *drive, *memory;

static struct {
    u32 request, percent, values[6];
    int number, state, result;
    char text[41];
    u32 started_at;
    int begun, stopping, tries;
} job;

static u32 new_request, new_job, last_request;

/* The program from the drive that does the job, 0 = none */
static int child, child_result;
static u32 child_ended_at, stop_asked_at;
static char report_path[200];
static int report_position;

/* The own report: where it goes on the drive, and when a line came that is not there yet */
static char own_report_path[200];
static u32 unsaved_line_at; /* 0 = all of them are there */

/* UIEPMng.exe keeps here whether the truck is driving, and the app player reads it for the app */
#define STATE_AREA "/tmp/SHM/UIEPMNG_STATE_SHARED"
#define STATE_AREA_SIZE 96
#define STATE_DRIVING 0x10
#define MAX_DRIVING_LINES 50
static u8 *state_area;

static const char *in_folder(const char *folder, const char *name) {
    static char paths[8][200];
    static u32 last;
    last = (last + 1) % COUNT(paths);
    sprintf(paths[last], "%s/%s", folder, name);
    return paths[last];
}

static const char *on_drive(const char *name) {
    return in_folder(drive, name);
}

static int exists(const char *path) {
    return !access(path, 0);
}

static int starts_with(const char *text, const char *start) {
    while (*start)
        if (*text++ != *start++)
            return 0;
    return 1;
}

static u32 read_number(const char **text) {
    u32 value = 0;
    while (**text >= '0' && **text <= '9')
        value = value * 10 + (u32)(*(*text)++ - '0');
    return value;
}

/* The number behind a word, 0 if the word is not in the text */
static u32 number_after(const char *text, const char *word) {
    const char *found = strstr(text, word);
    if (!found)
        return 0;
    found += strlen(word);
    return read_number(&found);
}

/* Requests from before this program started are not carried out. The app repeats a request until it
   is answered, so each number counts only once. Returns 0 if the line is not a request. */
static int read_request(const char *line) {
    static const char mark[] = "invalid path /open_entune/";
    const char *p = strstr(line, mark);
    u32 request, number;
    if (!p)
        return 0;
    p += sizeof mark - 1;
    request = read_number(&p);
    if (!request || request > 99999 || *p++ != '/' || *p < '0' || *p > '9')
        return 0;
    number = read_number(&p);
    if (*p > ' ' || number > SEEN)
        return 0;
    if (request != last_request) {
        new_request = request;
        new_job = number;
    }
    return 1;
}

/* The report has the lines of the app player, too: when requests do not arrive, they tell why. */
static void on_log_line(const char *line) {
    u32 lines = player_lines;
    if (scanning_old_lines || read_request(line))
        return;
    note_player_line(line);
    if (player_lines != lines)
        unsaved_line_at = now();
}

static void open_state_area(void) {
    int fd = shm_open(STATE_AREA, O_RDONLY, 0);
    if (fd >= 0) {
        state_area = mmap(0, STATE_AREA_SIZE, PROT_READ, MAP_SHARED, fd, 0, 0);
        close(fd);
    }
    if (fd < 0 || state_area == MAP_FAILED) {
        state_area = 0;
        fprintf(report, "DRIVING: not known, %s\n", strerror(errno));
    }
}

/* While the truck is driving, the app has nothing to tap. If that stays so in a parked truck, the
   report has to tell why. */
static void note_driving(void) {
    static u32 last, lines;
    u32 driving;
    if (!state_area || lines == MAX_DRIVING_LINES)
        return;
    driving = R32(state_area + STATE_DRIVING);
    if (lines && driving == last)
        return;
    last = driving;
    lines++;
    fprintf(report, "DRIVING: %u at %u\n", driving, now());
    unsaved_line_at = now();
}

/* The app reads its status once a second, without being told when it changes: first the size, then
   the content. So every status has the same size, and a new one replaces the old one in one step.
   The first number counts up: when it stands still, nobody is here. Returns 0 if it is too early
   for a new one. */
static int write_status(void) {
    static u32 beat, written_at;
    static char status[200];
    const char *new_path = in_folder(memory, "status.new");
    int file, good;
    u32 length;
    if (beat && now() - written_at < 1000)
        return 0;
    written_at = now();
    fflush(report); /* after a fault it is the only trace */
    beat = beat % 99999 + 1;
    length = (u32)sprintf(
        status,
        "TBOX01 %05u %05u %u %u %02u %03u %09u %09u %09u %09u %09u %09u %02u %-40.40s END\n", beat,
        job.request, job.number, job.state, job.result, job.percent, job.values[0], job.values[1],
        job.values[2], job.values[3], job.values[4], job.values[5], strlen(job.text), job.text);
    file = open(new_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (file < 0)
        return 1;
    good = write(file, status, length) == (int)length;
    if (!close(file) && good)
        rename(new_path, in_folder(memory, "status.txt"));
    return 1;
}

/* Puts the report on the drive. While toolbox works, it is kept in memory. */
static void save_report(void) {
    int from, to, n;
    unsaved_line_at = 0;
    fflush(report);
    from = open(in_folder(memory, "report.txt"), O_RDONLY);
    to = open(own_report_path, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    while (from >= 0 && to >= 0 && (n = read(from, block, sizeof block)) > 0)
        if (write(to, block, (u32)n) != n)
            break;
    if (from >= 0)
        close(from);
    if (to >= 0) {
        fsync(to);
        close(to);
    }
}

/* The next free name for a result, such as results/health_2.txt. The app shows its last part. */
static const char *new_result(const char *name, const char *ending) {
    static char path[200];
    u32 number = 0;
    do {
        sprintf(job.text, "%s_%u.%s", name, ++number, ending);
        sprintf(path, "%s/results/%s", drive, job.text);
    } while (exists(path) && number < 9999);
    return path;
}

/* Returns 0 if the file could not be written. Then it is deleted. */
static int close_result(FILE *file, const char *path) {
    int good = !fflush(file) && !ferror(file) && !fsync(fileno(file));
    if (fclose(file) || !good) {
        unlink(path);
        return 0;
    }
    return 1;
}

/* A beep, and after a removal a message, too. Both wait until the camera has been off for 2
   seconds. Toolbox goes on in the meantime, or the app would think that nobody is here. */
static int notice_tries; /* how often it may still be tried, 0 = there is nothing to tell */
static int beep_is_sent;
static const char *notice_text;

static void set_notice(const char *text) {
    notice_tries = 20;
    beep_is_sent = 0;
    notice_text = text;
}

/* When too few message slots are free, nothing is sent. Then it is tried again for a minute. */
static void give_notice(void) {
    static u32 failed_at;
    int result = 0;
    if (!notice_tries || camera_on || (camera_line_seen && now() - camera_changed_at < 2000) ||
        (failed_at && now() - failed_at < 3000))
        return;
    /* This looks at the log until the very last moment. */
    if (!wait_camera_off(400))
        return;
    if (!beep_is_sent) {
        result = send(CID_BEEP, 2);
        beep_is_sent = !result;
    }
    if (!result && notice_text)
        result = show(1, notice_text);
    failed_at = result ? now() : 0;
    if (result) {
        notice_tries--;
        unsaved_line_at = now();
        fprintf(report, "NOTICE at %u: not sent (%d), %d tries left\n", now(), result,
                notice_tries);
        return;
    }
    notice_tries = 0;
    if (notice_text)
        fprintf(report, "MESSAGE at %u: %s\n", now(), notice_text);
}

/* The other programs */

/* A note in memory has the number of the program that runs. If toolbox itself ends too early, the
   next one can stop it. */
static void note_child(void) {
    const char *path = in_folder(memory, "child");
    FILE *file;
    if (!child) {
        unlink(path);
        return;
    }
    file = fopen(path, "w");
    if (!file)
        return;
    fprintf(file, "%d\n", child);
    fclose(file);
}

static int start_program(const char *name, const char *a, const char *b, const char *c,
                         const char *d) {
    static const int files[] = {0, 1, 2};
    static const u32 inheritance[32];
    const char *arguments[] = {name, a, b, c, d, 0};
    const char *path = in_folder(on_drive("programs"), name);
    child = spawn(path, COUNT(files), files, inheritance, arguments, 0);
    stop_asked_at = 0;
    if (child <= 0) {
        fprintf(report, "%s cannot be started: %s\n", path, strerror(errno));
        child = 0;
        return CANNOT_START;
    }
    fprintf(report, "STARTED %s as %d at %u\n", name, child, now());
    note_child();
    return NOT_FINISHED;
}

/* Has the program ended? Then child_result is its exit code, or 128 and the number of a signal. */
static int child_has_ended(void) {
    int status = 0, result;
    if (!child)
        return 1;
    result = waitpid(child, &status, WNOHANG);
    if (!result)
        return 0;
    child_result = result < 0 ? 127 : status & 127 ? 128 + (status & 127) : status >> 8 & 255;
    fprintf(report, "ENDED with %d at %u\n", child_result, now());
    child = 0;
    child_ended_at = now();
    note_child();
    return 1;
}

/* Ends a program the way its own time limit does. Its signal handler gives back the lock it holds.
   But it must not be ended while it sends a message, because the unit's library would keep a lock.
   It sends at PRIORITY_SENDING and does everything else at PRIORITY_LOW, so its priority tells,
   while it stands still. Call this again and again until the program has ended. */
static void stop_program(int process) {
    static u32 last_try;
    u32 time = now();
    if (!stop_asked_at)
        stop_asked_at = time ? time : 1;
    else if (time - last_try < 500)
        return;
    last_try = time;
    setprio(0, PRIORITY_SENDING);
    if (!kill(process, SIGSTOP)) {
        if (getprio(process) == PRIORITY_LOW)
            kill(process, time - stop_asked_at < 30000 ? SIGALRM : SIGKILL);
        kill(process, SIGCONT);
    }
    setprio(0, PRIORITY_LOW);
}

/* Left over from a toolbox that ended too early. Two programs would write to the same files. */
static void stop_old_program(void) {
    FILE *file = fopen(in_folder(memory, "child"), "r");
    char line[20] = "";
    const char *p = line;
    int process;
    if (!file)
        return;
    fgets(line, sizeof line, file);
    fclose(file);
    process = (int)read_number(&p);
    fprintf(report, "STOPPING %d from before\n", process);
    while (process > 1 && !kill(process, 0) && (!stop_asked_at || now() - stop_asked_at < 60000)) {
        stop_program(process);
        alarm(60);
        delay(100);
    }
    note_child();
}

/* Calls on_line for each new line in the report of the program that runs. */
static void follow_report(void (*on_line)(const char *line)) {
    int file, n, i, start;
    while ((file = open(report_path, O_RDONLY)) >= 0) {
        n = lseek(file, report_position, SEEK_SET) == report_position
                ? read(file, block, sizeof block - 1)
                : 0;
        close(file);
        for (i = start = 0; i < n; i++)
            if (block[i] == '\n') {
                block[i] = 0;
                on_line((char *)block + start);
                start = i + 1;
            }
        report_position += start;
        if (!start)
            return;
        poll();
    }
}

/* The jobs. start_... and ..._step return NOT_FINISHED or how the job ended. */

/* dump has a message at its start that the app replaces: the copy of its list has no "start". For
   its notes about boxes see forget_tries(). */
static int make_copy_list(const char *path) {
    static char line[256];
    FILE *from = fopen(on_drive("programs/list.txt"), "r"), *to = fopen(path, "w");
    int good = from && to;
    while (good && fgets(line, sizeof line, from))
        if (!starts_with(line, "start"))
            good = fprintf(to, "%s", line) >= 0;
    if (from)
        fclose(from);
    if (to && fclose(to))
        good = 0;
    return good;
}

/* dump leaves out a box of its list after two tries that did not come to an end, because the box
   could be what stopped it. When the owner stopped it, the tries do not count. */
static void forget_tries(void) {
    static char line[256];
    char *end;
    FILE *list = fopen(on_drive("programs/list.txt"), "r");
    while (list && fgets(line, sizeof line, list)) {
        if (!starts_with(line, "box "))
            continue;
        for (end = line + 4; (u8)*end > ' ';)
            end++;
        sprintf(end, ".try1");
        unlink(in_folder(on_drive("copy"), line + 4));
        sprintf(end, ".try2");
        unlink(in_folder(on_drive("copy"), line + 4));
    }
    if (list)
        fclose(list);
}

static u32 mb_to_copy;

static int start_dump(void) {
    const char *list = in_folder(memory, "list.txt");
    if (!make_copy_list(list))
        return CANNOT_START;
    sprintf(report_path, "%s", new_result("copy", "txt"));
    report_position = 0;
    mb_to_copy = 0;
    job.tries++;
    return start_program("dump", report_path, list, on_drive("copy"), 0);
}

static int start_full_copy(void) {
    u32 total = 0, free_mb;
    if (exists(on_drive("copy/all_done")))
        return COPY_EXISTS;
    mkdir(on_drive("copy"), 0777);
    free_mb = free_kb(on_drive("copy"), &total) >> 10;
    /* A copy that was begun needs less, and dump says it when the drive is full. */
    if (total && free_mb < COPY_NEEDS_MB && !exists(on_drive("copy/disk_0046_1.prt"))) {
        job.values[0] = free_mb;
        return DRIVE_TOO_SMALL;
    }
    return start_dump();
}

static void set_copy_progress(u32 percent, u32 phase) {
    if (percent > job.percent && percent < 100)
        job.percent = percent;
    job.values[2] = phase;
}

/* values: MB to go, minutes to go, and what it does: 0 = it starts, 1 = it copies, 2 = it compares
   the copy with the unit once more, 3 = it reads the copy back */
static void read_dump_line(const char *line) {
    if (starts_with(line, "PLAN: ")) {
        mb_to_copy = number_after(line, "PLAN: ");
        job.values[0] = mb_to_copy;
    } else if (starts_with(line, "PROGRESS at ")) {
        if (strstr(line, "looking again")) {
            u32 parts = number_after(line, " of ");
            u32 share = parts ? number_after(line, "part ") * 100 / parts : 0;
            job.values[0] = job.values[1] = 0;
            set_copy_progress(PERCENT_COPIED + share * (PERCENT_COMPARED - PERCENT_COPIED) / 100,
                              2);
        } else {
            u32 left = number_after(line, ": ");
            job.values[0] = left;
            job.values[1] = number_after(line, "about ");
            if (mb_to_copy >= left && mb_to_copy)
                set_copy_progress((mb_to_copy - left) * PERCENT_COPIED / mb_to_copy, 1);
        }
    } else if (starts_with(line, "CHECK at ")) {
        job.values[0] = job.values[1] = 0;
        set_copy_progress(PERCENT_COMPARED, 3);
    }
}

static int full_copy_step(void) {
    if (!child) { /* between two tries */
        if (job.stopping)
            return STOPPED;
        return now() - child_ended_at < 20000 ? NOT_FINISHED : start_dump();
    }
    follow_report(read_dump_line);
    if (!child_has_ended())
        return NOT_FINISHED;
    if (exists(on_drive("copy/all_done")))
        return GOOD;
    if (job.stopping) {
        forget_tries();
        return STOPPED;
    }
    switch (child_result) {
    case 5:
        return CANNOT_WRITE;
    case 30:
        return DRIVE_FULL;
    case 32:
    case 33:
        return WITH_GAPS;
    case 10: /* the unit was not ready, or was too busy for messages */
    case 11:
    case 90: /* dump ended itself. It goes on where it was and leaves out what stopped it. */
    case 91:
        if (job.tries < 6)
            return NOT_FINISHED;
    }
    return PROGRAM_FAILED;
}

/* values: files in the list, as expected, different or not readable, missing */
static void read_entcheck_line(const char *line) {
    if (starts_with(line, "OK "))
        job.values[1]++;
    else if (starts_with(line, "DIFFERENT ") || starts_with(line, "READ-ERROR "))
        job.values[2]++;
    else if (starts_with(line, "MISSING "))
        job.values[3]++;
}

static u32 files_checked(void) {
    return job.values[1] + job.values[2] + job.values[3];
}

static int start_check_files(void) {
    static char line[1024];
    const char *path = on_drive("programs/files.txt");
    FILE *list = fopen(path, "r");
    if (!list)
        return CANNOT_START;
    while (fgets(line, sizeof line, list))
        job.values[0] += strlen(line) > 68;
    fclose(list);
    sprintf(report_path, "%s", new_result("files", "txt"));
    report_position = 0;
    return start_program("entcheck", path, report_path, 0, 0);
}

static int check_files_step(void) {
    int ended = child_has_ended();
    follow_report(read_entcheck_line);
    if (job.values[0])
        job.percent = files_checked() * 100 / job.values[0];
    if (!ended)
        return NOT_FINISHED;
    if (!child_result && files_checked() == job.values[0] && job.values[0])
        return GOOD;
    return job.stopping ? STOPPED : child_result == 5 ? CANNOT_WRITE : PROGRAM_FAILED;
}

/* values: seconds until the picture is taken */
static int start_screenshot(void) {
    static char picture[200], seconds[4];
    new_result("screenshot", "bmp");
    sprintf(picture, "%s/results/%s", drive, job.text);
    picture[strlen(picture) - 4] = 0; /* the program adds the ending */
    sprintf(report_path, "%s.txt", picture);
    sprintf(seconds, "%u", SCREENSHOT_DELAY);
    job.values[0] = SCREENSHOT_DELAY;
    return start_program("screenshot", report_path, picture, seconds, 0);
}

static int screenshot_step(void) {
    u32 seconds = (now() - job.started_at) / 1000;
    job.values[0] = seconds < SCREENSHOT_DELAY ? SCREENSHOT_DELAY - seconds : 0;
    job.percent = seconds < SCREENSHOT_DELAY ? seconds * 100 / SCREENSHOT_DELAY : 100;
    if (!child_has_ended())
        return NOT_FINISHED;
    if (job.stopping)
        return STOPPED;
    if (child_result)
        return child_result == 5 ? CANNOT_WRITE : PROGRAM_FAILED;
    set_notice(0);
    return GOOD;
}

/* install deletes the app without a question, because the app has asked already. The folder with
   the status goes, too, so the unit itself has to show the result. */
static int start_remove_app(void) {
    sprintf(report_path, "%s", new_result("remove", "txt"));
    return start_program("install", report_path, on_drive("app"), on_drive("started1.txt"),
                         "remove");
}

static int remove_app_step(void) {
    if (!child_has_ended())
        return NOT_FINISHED;
    set_notice(child_result ? "The app could not be removed completely. See the report."
                            : "Removed. Unplug the USB drive, then turn the truck off and on.");
    return child_result ? PROGRAM_FAILED : GOOD;
}

/* How many programs run: each has a folder in /proc with its number as the name. */
static u32 count_programs(void) {
    void *folder = opendir("/proc");
    u32 count = 0;
    u8 *entry;
    if (!folder)
        return 0;
    while ((entry = readdir(folder)))
        count += entry[ENTRY_NAME] >= '0' && entry[ENTRY_NAME] <= '9';
    closedir(folder);
    fprintf(report, "  programs: %u running\n", count);
    return count;
}

/* values: MB of storage free, in all, MB of memory free, programs, free message slots, partitions
   that could not be read */
static int health_check(void) {
    const char *path = new_result("health", "txt");
    FILE *own_report = report, *file = fopen(path, "w");
    int unusual;
    if (!file)
        return CANNOT_WRITE;
    report = file;
    fprintf(report, "HEALTH CHECK at %u\n", now());
    job.values[5] = read_storage(&job.values[0], &job.values[1]);
    job.values[0] >>= 10;
    job.values[1] >>= 10;
    job.values[2] = read_memory();
    job.values[3] = count_programs();
    job.values[4] = R16(message_area + FREE_SLOTS);
    fprintf(report, "  message slots: %u free of %u\n", job.values[4], SLOTS);
    unusual = job.values[5] || job.values[2] < LITTLE_MEMORY || job.values[4] < FEW_SLOTS;
    fprintf(report, unusual ? "SOMETHING IS UNUSUAL\n" : "NOTHING UNUSUAL\n");
    report = own_report;
    if (!close_result(file, path))
        return CANNOT_WRITE;
    return unusual ? UNUSUAL : GOOD;
}

static int save_log(void) {
    return copy_log(new_result("log", "bin")) ? GOOD : CANNOT_WRITE;
}

static int start_record_taps(void) {
    start_recording();
    return NOT_FINISHED;
}

/* values: seconds to go, taps, screens */
static int record_taps_step(void) {
    u32 time = now() - recording_start;
    const char *path;
    FILE *file;
    job.values[0] = time < RECORDING_TIME ? (RECORDING_TIME - time + 999) / 1000 : 0;
    job.values[1] = tap_count;
    job.values[2] = screen_count;
    job.percent = time < RECORDING_TIME ? time / (RECORDING_TIME / 100) : 100;
    if (!job.stopping && time < RECORDING_TIME)
        return NOT_FINISHED;
    path = new_result("taps", "txt");
    file = fopen(path, "w");
    if (!file) {
        recording = 0;
        return CANNOT_WRITE;
    }
    end_recording(file);
    if (!close_result(file, path))
        return CANNOT_WRITE;
    if (!job.stopping)
        set_notice(0);
    return GOOD;
}

/* values: MB of storage free, in all, minutes since the start, MB free on the drive.
   text: the software version, the last word of a file with one line */
static int unit_info(void) {
    static char line[64];
    FILE *file = fopen(VERSION_FILE, "r");
    u32 end, total = 0;
    if (file) {
        fgets(line, sizeof line, file);
        fclose(file);
    }
    end = strlen(line);
    while (end && (u8)line[end - 1] <= ' ')
        line[--end] = 0;
    sprintf(job.text, "%s", end < 6 ? "?" : line + end - 6);
    read_storage(&job.values[0], &job.values[1]);
    job.values[0] >>= 10;
    job.values[1] >>= 10;
    job.values[2] = now() / 60000;
    job.values[3] = free_kb(on_drive("programs"), &total) >> 10;
    return GOOD;
}

static const struct {
    int (*start)(void), (*step)(void);
} jobs[SEEN] = {
    [FULL_COPY] = {start_full_copy, full_copy_step},
    [HEALTH_CHECK] = {health_check, 0},
    [CHECK_FILES] = {start_check_files, check_files_step},
    [SCREENSHOT] = {start_screenshot, screenshot_step},
    [SAVE_LOG] = {save_log, 0},
    [RECORD_TAPS] = {start_record_taps, record_taps_step},
    [UNIT_INFO] = {unit_info, 0},
    [REMOVE_APP] = {start_remove_app, remove_app_step},
};

static int drive_is_there(void) {
    return exists(on_drive("programs/toolbox"));
}

static int drive_is_gone;

static void job_result(int result) {
    if (result == NOT_FINISHED)
        return;
    if (result != GOOD && !drive_is_there()) {
        drive_is_gone = 1; /* that is why it failed */
        return;
    }
    if (result == PROGRAM_FAILED)
        job.values[5] = (u32)child_result;
    job.state = FINISHED;
    job.result = result;
    fprintf(report, "RESULT of request %u: %d\n", job.request, result);
    save_report();
}

static void answer_request(void) {
    int number = (int)new_job;
    u32 request = last_request = new_request;
    new_request = 0;
    fprintf(report, "REQUEST %u at %u: %d\n", request, now(), number);
    if (number == SEEN) {
        if (job.state == FINISHED)
            job.state = IDLE;
        return;
    }
    if (number == STOP) {
        job.stopping = job.state == WORKING && job.number != REMOVE_APP;
        return;
    }
    if (job.state == WORKING) {
        fprintf(report, "  another job is running\n");
        return;
    }
    memset(&job, 0, sizeof job);
    job.request = request;
    job.number = number;
    job.state = WORKING;
}

/* A job begins right after a status that says so. Some jobs take seconds without a new status. */
static void begin_job(void) {
    job.begun = 1;
    job.started_at = now();
    mkdir(on_drive("results"), 0777);
    job_result(jobs[job.number].start());
}

/* The drive is asked every other second. It is gone when it was missing twice. */
static void look_for_drive(void) {
    static u32 looked_at;
    static int missing;
    if (now() - looked_at < 2000)
        return;
    looked_at = now();
    missing = drive_is_there() ? 0 : missing + 1;
    drive_is_gone |= missing == 2;
}

/* Not after each request: with the last one the owner says OK, and may pull the drive then. */
static void save_new_lines(void) {
    if (unsaved_line_at && job.state != WORKING && now() - unsaved_line_at > 3000)
        save_report();
}

/* A program that writes to the drive ends by itself when that fails. */
static void end_without_drive(void) {
    u32 start = now();
    unlink(in_folder(memory, "status.txt"));
    recording = 0;
    while (child && !child_has_ended() && now() - start < 90000) {
        if (now() - start > 10000)
            stop_program(child);
        poll();
        delay(100);
    }
    /* The app that was removed cannot say so itself. */
    while (notice_tries && notice_text && now() - start < 60000) {
        poll();
        give_notice();
    }
    fprintf(report, "THE DRIVE IS GONE at %u\nEND\n", now());
    fclose(report);
    quit(5);
}

int main(int argc, char **argv) {
    static char marker[] = "started1.txt";
    if (argc != 3) {
        printf("usage: toolbox drive memory\n");
        quit(2);
    }
    drive = argv[1];
    memory = argv[2];
    start_report(in_folder(memory, "report.txt"), "toolbox 1.0");
    /* If this was inherited as "ignore", waitpid() could not tell how a program ended. */
    signal(SIGCHLD, SIG_DFL);
    stop_old_program();
    connect();
    open_state_area();
    note_driving();
    /* This start was a good one. The markers only count starts that were cut short. */
    for (; marker[7] <= '3'; marker[7]++)
        unlink(on_drive(marker));
    write_status();
    fprintf(report, "LINK: the app %s read the status\n", exists(STATUS_LINK) ? "can" : "CANNOT");
    mkdir(on_drive("results"), 0777);
    sprintf(own_report_path, "%s", new_result("toolbox", "txt"));
    job.text[0] = 0;
    save_report();
    set_notice(0);
    while (!drive_is_gone) {
        look_for_drive();
        poll();
        give_notice();
        note_driving();
        save_new_lines();
        if (!recording)
            delay(47);
        if (new_request)
            answer_request();
        if (job.state == WORKING && job.begun) {
            if (job.stopping && child)
                stop_program(child);
            job_result(jobs[job.number].step());
        }
        if (write_status() && job.state == WORKING && !job.begun)
            begin_job();
    }
    end_without_drive();
    return 0;
}
