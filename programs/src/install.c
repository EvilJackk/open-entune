/* install: puts a custom app on the unit, or takes it away again. Asks before both.

   Usage: install <report file> <app folder> <start marker> [remove|toolbox]

   app.txt in the app folder names the app in its first line. Each other line has SHA-256, size and
   name of a file. Names with a / are files of the unit, which must be exactly these. The others
   are the files of the app. The unit keeps a copy of app.txt, so that any later version of this
   program knows what to delete.

   The start marker is deleted when the program is through. With "remove" the app is deleted
   without a question and without any message on the screen.

   "toolbox" is for the app Toolbox, which works together with the program toolbox. The app gets a
   link to the status that toolbox keeps in memory. If exactly this app is on the unit already,
   install ends with UP_TO_DATE before any message, and leaves the start marker to toolbox. */
#include "unit.h"

#define ON_LOG_LINE(line) note_player_line(line)
#include "screen.h"
#include "sha256.h"

#define ANSWER_TIME 300000 /* ms */

/* The unit makes the first folder itself. After a cold start, such as with an empty battery, it is
   empty. The unit looks at an app only if its list of apps is there. */
#define UNIT_FOLDER "/fs/sd0/p6/entune/UIE"
#define APP_FOLDER UNIT_FOLDER "/mainmenueapp"
#define LIST_FOLDER UNIT_FOLDER "/appdl"
#define APP_LIST LIST_FOLDER "/AppInfo.xml"
#define NEW_APP_LIST LIST_FOLDER "/AppInfo.new"
#define OUR_LIST LIST_FOLDER "/open_entune.txt"

/* The app reads its status from here. The link never changes, so the unit's storage is not written
   to while toolbox works, and after a restart there is no old status. */
#define STATUS_LINK APP_FOLDER "/status.txt"
#define STATUS_FILE "/tmp/open_entune/status.txt"

#define MAX_FILES 40
#define SPARE_KB 1024 /* stays free on the unit */

#define THEN_RESTART "Unplug the USB drive, then turn the truck off and on."

/* Exit codes, besides those of screen.h */
enum {
    BAD_LIST = 30,
    OTHER_SOFTWARE,
    BAD_APP_FILES,
    OTHER_APP,
    NO_APP_FOLDER,
    NO_SPACE,
    NOT_INSTALLED,
    NOT_REMOVED,
    UP_TO_DATE
};

struct entry {
    char digest[65], name[64];
    u32 size;
};

struct list {
    char app[21];
    u32 count;
    struct entry files[MAX_FILES];
};

static struct list on_drive, on_unit;
static struct entry list_on_drive = {.name = "app.txt"};
static const char *app_folder, *start_marker;
static u8 block[65536];
static char text[160];
static int connected, for_toolbox;

/* What is true so far, as the last message: after No, and after no answer. In the second case the
   question is still on the screen, under the last message. */
static const char *outcome = "Nothing was changed. You can unplug the USB drive.";
static const char *too_late = "Too late, nothing was changed. Press OK, then No.";

/* Moves the time limit. Long steps call this again and again. */
static void still_working(void) {
    if (connected)
        poll();
    else
        alarm(60);
}

/* Notes what went wrong with a file. Always returns 0. */
static int problem(const char *path, const char *what) {
    fprintf(report, "%s: %s (%s)\n", path, what, strerror(errno));
    return 0;
}

static int exists(const char *path) {
    return !access(path, 0);
}

static int is_unit_file(const struct entry *entry) {
    return entry->name[0] == '/';
}

static int is_app_list(const struct entry *entry) {
    return !strcmp(entry->name, "AppInfo.xml");
}

/* Letters, digits, dot, line and dash. A name must not lead out of the folder. */
static int is_safe_name(const char *name) {
    const char *p;
    for (p = name; *p; p++)
        if (!(*p >= '0' && *p <= '9') && !(*p >= 'A' && *p <= 'Z') && !(*p >= 'a' && *p <= 'z') &&
            *p != '_' && *p != '-' && (*p != '.' || p == name))
            return 0;
    return p > name;
}

static int read_entry(const char *line, struct entry *entry) {
    u32 i;
    memset(entry, 0, sizeof *entry);
    for (i = 0; i < 64; i++) {
        if (!(line[i] >= '0' && line[i] <= '9') && !(line[i] >= 'a' && line[i] <= 'f'))
            return 0;
        entry->digest[i] = line[i];
    }
    line += 64;
    if (*line++ != ' ' || *line < '0' || *line > '9')
        return 0;
    while (*line >= '0' && *line <= '9')
        entry->size = entry->size * 10 + (u32)(*line++ - '0');
    if (*line++ != ' ' || strlen(line) >= sizeof entry->name)
        return 0;
    memcpy(entry->name, line, strlen(line));
    return is_unit_file(entry) || is_safe_name(entry->name);
}

/* Returns 0 if something is wrong with the list. What could be read is in it all the same.
   A list without files of the unit is wrong: then nobody would check the unit's version. */
static int read_list(const char *path, struct list *list) {
    static char line[256];
    FILE *file = fopen(path, "r");
    int good = 1, has_app = 0, has_app_list = 0, has_unit_file = 0;
    u32 length, i;
    memset(list, 0, sizeof *list);
    sprintf(list->app, "An app");
    if (!file)
        return problem(path, "cannot be opened");
    for (i = 0; fgets(line, sizeof line, file); i++) {
        length = strlen(line);
        while (length && (line[length - 1] == '\n' || line[length - 1] == '\r'))
            line[--length] = 0;
        if (!i) {
            if (length && length < sizeof list->app)
                memcpy(list->app, line, length + 1);
            else
                good = 0;
        } else if (list->count < MAX_FILES && read_entry(line, &list->files[list->count])) {
            const struct entry *entry = &list->files[list->count++];
            has_app |= !strcmp(entry->name, "main.ujbc");
            has_app_list |= is_app_list(entry);
            has_unit_file |= is_unit_file(entry);
        } else {
            good = 0;
        }
    }
    good &= !ferror(file) && has_app && has_app_list && has_unit_file;
    fclose(file);
    if (!good)
        fprintf(report, "%s: not a correct list\n", path);
    return good;
}

/* Size of a file, or -1. Its SHA-256 goes to digest as text. */
static int hash_file(const char *path, char *digest) {
    sha_t sha;
    int file = open(path, O_RDONLY), size = 0, n;
    if (file < 0) {
        problem(path, "cannot be opened");
        return -1;
    }
    sha_init(&sha);
    while ((n = read(file, block, sizeof block)) > 0) {
        sha_add(&sha, block, (u32)n);
        size += n;
        still_working();
    }
    if (n < 0) {
        problem(path, "cannot be read");
        size = -1;
    }
    close(file);
    sha_hex(&sha, digest);
    return size;
}

static int is_as_listed(const char *path, const struct entry *entry) {
    char digest[65];
    int size = hash_file(path, digest);
    if (size < 0)
        return 0;
    if ((u32)size != entry->size || strcmp(digest, entry->digest)) {
        fprintf(report, "%s: %d bytes, not the file from the list (%u bytes)\n", path, size,
                entry->size);
        return 0;
    }
    return 1;
}

static const char *in_folder(const char *folder, const char *name) {
    static char paths[2][300];
    static int last;
    last = !last;
    sprintf(paths[last], "%s/%s", folder, name);
    return paths[last];
}

/* Copies a file from the drive to the unit and reads it back. */
static int copy_file(const struct entry *entry, const char *target) {
    const char *source = in_folder(app_folder, entry->name);
    int from = open(source, O_RDONLY), to, n, part, done, good = 1;
    if (from < 0)
        return problem(source, "cannot be opened");
    to = open(target, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (to < 0) {
        close(from);
        return problem(target, "cannot be created");
    }
    while (good && (n = read(from, block, sizeof block)) != 0) {
        if (n < 0)
            good = problem(source, "cannot be read");
        for (done = 0; good && done < n; done += part) {
            part = write(to, block + done, (u32)(n - done));
            if (part <= 0)
                good = problem(target, "cannot be written");
        }
        still_working();
    }
    if (good && fsync(to))
        good = problem(target, "cannot be saved");
    close(from);
    if (close(to) && good)
        good = problem(target, "cannot be closed");
    if (!good || !is_as_listed(target, entry))
        return 0;
    fprintf(report, "%s: %u bytes, checked\n", target, entry->size);
    return 1;
}

static int delete_file(const char *path) {
    if (unlink(path) && errno != ENOENT)
        return problem(path, "cannot be deleted");
    return 1;
}

static int delete_app_files(const struct list *list) {
    u32 i;
    int good = 1;
    for (i = 0; i < list->count; i++)
        if (!is_unit_file(&list->files[i]) && !is_app_list(&list->files[i]))
            good &= delete_file(in_folder(APP_FOLDER, list->files[i].name));
    return good;
}

/* The unit's list of apps goes first: without it the unit never starts the app. Our own list goes
   last, so that a removal that was cut short can be repeated. */
static int remove_app(void) {
    int good;
    fprintf(report, "REMOVING\n");
    fflush(report);
    good = delete_file(APP_LIST);
    sync();
    still_working();
    good &= delete_file(NEW_APP_LIST);
    good &= delete_file(STATUS_LINK);
    good &= delete_app_files(&on_unit);
    good &= delete_app_files(&on_drive);
    if (rmdir(APP_FOLDER) && errno == ENOTEMPTY)
        fprintf(report, "%s has files that are not from this app, they stay\n", APP_FOLDER);
    else if (exists(APP_FOLDER))
        good = problem(APP_FOLDER, "cannot be deleted");
    if (good)
        good = delete_file(OUR_LIST);
    sync();
    still_working();
    fprintf(report, good ? "REMOVED: the app is gone\n" : "NOT REMOVED completely\n");
    fflush(report);
    return good;
}

static int make_folder(const char *path) {
    if (mkdir(path, 0777) && errno != EEXIST)
        return problem(path, "cannot be made");
    return 1;
}

static int make_status_link(void) {
    if (!delete_file(STATUS_LINK))
        return 0;
    if (symlink(STATUS_FILE, STATUS_LINK))
        return problem(STATUS_LINK, "cannot be made");
    return 1;
}

/* The unit's list of apps comes last, in one step: until then the unit sees no app at all. */
static int copy_app(void) {
    const struct entry *app_list = 0;
    u32 i;
    fprintf(report, "INSTALLING\n");
    fflush(report);
    if (!make_folder(LIST_FOLDER) || !copy_file(&list_on_drive, OUR_LIST) ||
        !make_folder(APP_FOLDER))
        return 0;
    for (i = 0; i < on_drive.count; i++) {
        const struct entry *entry = &on_drive.files[i];
        if (is_app_list(entry))
            app_list = entry;
        else if (!is_unit_file(entry) && !copy_file(entry, in_folder(APP_FOLDER, entry->name)))
            return 0;
    }
    if ((for_toolbox && !make_status_link()) || !copy_file(app_list, NEW_APP_LIST))
        return 0;
    sync();
    still_working();
    if (rename(NEW_APP_LIST, APP_LIST))
        return problem(APP_LIST, "cannot be renamed");
    sync();
    still_working();
    fprintf(report, "INSTALLED\n");
    fflush(report);
    return 1;
}

/* Closes the report and shows the last message. From then on nothing is written to the drive. */
static void finish(int code, const char *message) {
    int result;
    fprintf(report, "AFTER: %d free message slots\nLAST MESSAGE: %s\nRESULT: DONE (%d)\nEND\n",
            R16(message_area + FREE_SLOTS), message, code);
    alarm(0);
    if (fclose(report))
        code = 5;
    report = 0;
    unlink(start_marker);
    printf("exit %d\n", code);
    fflush((FILE *)0);
    sync();
    alarm(60);
    if (!wait_camera_off(CAMERA_WAIT))
        _exit(26);
    result = send(CID_BEEP, 2);
    if (!result)
        result = show(1, message);
    delay(500);
    _exit(result ? 19 : code);
}

static int is_yes(const char *question) {
    int answer = ask(3, question, ANSWER_TIME);
    if (answer == NOT_SENT || answer == CAMERA_ON)
        stop(22 - answer);
    if (answer < 0)
        finish(22 - answer, answer == NO_ANSWER ? too_late : outcome);
    wait_ms(1000);
    return answer == YES;
}

static void check_drive_and_unit(void) {
    const char *list_path = in_folder(app_folder, list_on_drive.name);
    int size = hash_file(list_path, list_on_drive.digest);
    u32 i;
    if (size < 0 || !read_list(list_path, &on_drive))
        stop(BAD_LIST);
    list_on_drive.size = (u32)size;
    for (i = 0; i < on_drive.count; i++)
        if (is_unit_file(&on_drive.files[i]) &&
            !is_as_listed(on_drive.files[i].name, &on_drive.files[i]))
            stop(OTHER_SOFTWARE);
    fprintf(report, "CHECKED: the app is %s, and the unit has the software for it\n", on_drive.app);
}

/* Why the app on the drive cannot be installed: 0 if it can, else an exit code. */
static int find_obstacle(void) {
    u32 i, total_kb = 0, free_now, needed = SPARE_KB;
    for (i = 0; i < on_drive.count; i++) {
        const struct entry *entry = &on_drive.files[i];
        if (is_unit_file(entry))
            continue;
        needed += entry->size / 1024 + 1;
        if (!is_as_listed(in_folder(app_folder, entry->name), entry))
            return BAD_APP_FILES;
    }
    if (!exists(UNIT_FOLDER))
        return NO_APP_FOLDER;
    free_now = free_kb(UNIT_FOLDER, &total_kb);
    fprintf(report, "STORAGE: %u KB free, %u KB needed\n", free_now, needed);
    return free_now < needed ? NO_SPACE : 0;
}

/* Did this program install what is on the unit? Its own list says so. If only that is lost, the
   unit's list of apps is still the one from the drive. */
static int is_ours(void) {
    u32 i;
    if (exists(OUR_LIST))
        return 1;
    for (i = 0; i < on_drive.count; i++)
        if (is_app_list(&on_drive.files[i]) && exists(APP_LIST))
            return is_as_listed(APP_LIST, &on_drive.files[i]);
    return 0;
}

/* Is exactly the app from the drive on the unit, with nothing missing or damaged? */
static int is_up_to_date(void) {
    static char target[100];
    u32 i;
    if (!exists(APP_LIST) || !exists(OUR_LIST) || !is_as_listed(OUR_LIST, &list_on_drive))
        return 0;
    for (i = 0; i < on_drive.count; i++) {
        const struct entry *entry = &on_drive.files[i];
        const char *path = is_app_list(entry) ? APP_LIST : in_folder(APP_FOLDER, entry->name);
        if (!is_unit_file(entry) && !is_as_listed(path, entry))
            return 0;
    }
    if (readlink(STATUS_LINK, target, sizeof target - 1) < 0)
        return problem(STATUS_LINK, "is not a link");
    return !strcmp(target, STATUS_FILE);
}

/* Without any message: for an app that is in the way of the messages, too. */
static void remove_silently(void) {
    int good;
    read_list(in_folder(app_folder, list_on_drive.name), &on_drive);
    if (!is_ours()) {
        fprintf(report, "No app from open-entune is on the unit\n");
        stop(OTHER_APP);
    }
    read_list(OUR_LIST, &on_unit);
    good = remove_app();
    fprintf(report, "RESULT: DONE\nEND\n");
    if (fclose(report))
        quit(5);
    unlink(start_marker);
    quit(good ? 0 : NOT_REMOVED);
}

int main(int argc, char **argv) {
    static char digest[65];
    int ours, complete, damaged, obstacle, result;
    if (argc != 4 && argc != 5) {
        printf("usage: install report appfolder marker [remove|toolbox]\n");
        quit(2);
    }
    start_report(argv[1], "install 1.1");
    app_folder = argv[2];
    start_marker = argv[3];
    for_toolbox = argc == 5 && !strcmp(argv[4], "toolbox");
    if (argc == 5 && !for_toolbox)
        remove_silently();
    check_drive_and_unit();
    if (for_toolbox && is_up_to_date()) {
        fprintf(report, "UP TO DATE: the app is on the unit already\nRESULT: DONE\nEND\n");
        fclose(report);
        quit(UP_TO_DATE);
    }
    connect();
    connected = 1;

    ours = is_ours();
    complete = exists(APP_LIST);
    obstacle = find_obstacle();
    if (!wait_camera_off(CAMERA_WAIT))
        stop(21);
    if (complete && !ours)
        finish(OTHER_APP, "Another app is on the unit already. Nothing was changed.");
    if (!ours && obstacle == BAD_APP_FILES)
        finish(obstacle, "The app on the USB drive is damaged. Nothing was changed.");
    if (!ours && obstacle == NO_APP_FOLDER)
        finish(obstacle, "The unit has no folder for apps. Nothing was changed.");
    if (!ours && obstacle == NO_SPACE)
        finish(obstacle, "The unit has too little free storage. Nothing was changed.");
    result = send(CID_BEEP, 2);
    if (result) {
        fprintf(report, "BEEP: not sent (%d)\n", result);
        stop(14);
    }
    wait_ms(1500);
    if (ours) {
        read_list(OUR_LIST, &on_unit);
        hash_file(OUR_LIST, digest);
        /* With "toolbox" the same app gets here only if a part of it is missing or damaged. */
        damaged = for_toolbox && !strcmp(digest, list_on_drive.digest);
        sprintf(text,
                complete && !damaged ? "%s is installed. Remove it?"
                                     : "%s is incomplete. Remove it?",
                exists(OUR_LIST) ? on_unit.app : on_drive.app);
        if (!is_yes(text))
            finish(0, outcome);
        if (!remove_app())
            finish(NOT_REMOVED, "Not everything could be removed. See the report.");
        outcome = "Removed. " THEN_RESTART;
        too_late = "Too late, the old app was removed. Press OK, then No.";
        if (obstacle || (complete && !damaged && !strcmp(digest, list_on_drive.digest)))
            finish(obstacle, outcome);
    }
    sprintf(text, "Install %s? It gets an icon on the Apps page.", on_drive.app);
    if (!is_yes(text))
        finish(0, outcome);
    if (copy_app())
        finish(0, "Installed. " THEN_RESTART);
    if (remove_app())
        finish(NOT_INSTALLED, "That did not work. Nothing was installed. See the report.");
    finish(NOT_REMOVED, "That did not work. Plug the drive in again to clean up.");
    return 0;
}
