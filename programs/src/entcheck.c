/* entcheck: compares the system files of the head unit with a list of known-good sizes and SHA-256
   values. Only opens files for reading, and writes one report.

   Usage: entcheck <list file> <report file>
   List line: <SHA-256 as 64 hex digits> <size> <path> */
#include "unit.h"
#include "sha256.h"

#define UNAME_FIELD 257

static u8 block[65536];
static char line[1024];
static char system_name[5 * UNAME_FIELD + 64];

static void on_fault(int signal_number) {
    (void)signal_number;
    _exit(90);
}

/* the time limit is over */
static void on_alarm(int signal_number) {
    (void)signal_number;
    _exit(91);
}

static int same(const char *a, const char *b, u32 n) {
    while (n--)
        if (*a++ != *b++)
            return 0;
    return 1;
}

int main(int argc, char **argv) {
    FILE *list, *report;
    int start_priority;
    u32 ok = 0, bad = 0, missing = 0, total = 0;
    catch_signals(on_fault, on_alarm);
    alarm(240);
    start_priority = getprio(0);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        return 6;
    }
    printf("entcheck 1.0: hello from a program built from scratch\n");
    if (argc != 3) {
        printf("usage: entcheck list report\n");
        return 2;
    }
    list = fopen(argv[1], "r");
    if (!list) {
        printf("cannot open list\n");
        return 3;
    }
    report = fopen(argv[2], "w");
    if (!report) {
        printf("cannot open report\n");
        fclose(list);
        return 4;
    }
    fprintf(report, "entcheck 1.0\nstarted at priority %d, running at %d\n", start_priority,
            getprio(0));
    if (uname(system_name) != -1)
        fprintf(report, "system: %s %s %s %s\n", system_name, system_name + 2 * UNAME_FIELD,
                system_name + 3 * UNAME_FIELD, system_name + 4 * UNAME_FIELD);
    fprintf(report, "user id: %u\nstart time: %u\n", getuid(), time(0));
    while (fgets(line, sizeof line, list)) {
        char *path, digest[65];
        u32 length = strlen(line), expected_size = 0, size = 0, n;
        FILE *f;
        sha_t sha;
        while (length && (line[length - 1] == '\n' || line[length - 1] == '\r'))
            line[--length] = 0;
        if (length < 68 || line[64] != ' ')
            continue;
        path = line + 65;
        while (*path >= '0' && *path <= '9')
            expected_size = expected_size * 10 + (u32)(*path++ - '0');
        if (*path++ != ' ')
            continue;
        total++;
        f = fopen(path, "r");
        if (!f) {
            missing++;
            fprintf(report, "MISSING %s\n", path);
            if (fflush(report))
                return 5;
            continue;
        }
        sha_init(&sha);
        while ((n = fread(block, 1, sizeof block, f)) != 0) {
            sha_add(&sha, block, n);
            size += n;
            delay(1);
        }
        n = ferror(f); /* from here on: could it not be read? */
        fclose(f);
        sha_hex(&sha, digest);
        if (n) {
            bad++;
            fprintf(report, "READ-ERROR %s after %u of %u\n", path, size, expected_size);
        } else if (size == expected_size && same(digest, line, 64)) {
            ok++;
            fprintf(report, "OK %s\n", path);
        } else {
            bad++;
            fprintf(report, "DIFFERENT %s size %u expected %u sha256 %s\n", path, size,
                    expected_size, digest);
        }
        /* fails when the USB drive was pulled */
        if (fflush(report) || ferror(report)) {
            printf("report cannot be written, stopping\n");
            return 5;
        }
    }
    fprintf(report, "end time: %u\nchecked %u: %u ok, %u different, %u missing\nEND\n", time(0),
            total, ok, bad, missing);
    fclose(report);
    fclose(list);
    printf("checked %u: %u ok, %u different, %u missing\n", total, ok, bad, missing);
    return 0;
}
