/* bootcopy: copies files from the head unit to the USB drive and checks each copy. On the unit it
   only opens files for reading. It writes only to the folder and the report it is given.

   Usage: bootcopy <list file> <folder on the USB drive> <report file>
   List line: <path> */
#include "unit.h"
#include "sha256.h"

/* Much more than any file in the list has. It ends a read that would never end by itself. */
#define SIZE_LIMIT (16u * 1024 * 1024)

/* bits of the error value in the report */
#define WRITE_FAILED 1
#define READ_FAILED 2
#define TOO_BIG 4

static u8 block[32768];
static char line[512], copy_path[1024];

static void on_fault(int signal_number) {
    (void)signal_number;
    _exit(90);
}

/* the time limit is over */
static void on_alarm(int signal_number) {
    (void)signal_number;
    _exit(91);
}

static int same_digest(const char *a, const char *b) {
    int n = 64;
    while (n--)
        if (*a++ != *b++)
            return 0;
    return 1;
}

int main(int argc, char **argv) {
    FILE *list, *report;
    u32 folder_length, ok = 0, bad = 0, missing = 0, total = 0;
    catch_signals(on_fault, on_alarm);
    alarm(120);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        return 6;
    }
    if (argc != 4) {
        printf("usage: bootcopy list folder report\n");
        return 2;
    }
    folder_length = strlen(argv[2]);
    if (folder_length < 8 || folder_length > 400 || argv[2][0] != '/' || argv[2][1] != 'f' ||
        argv[2][2] != 's' || argv[2][3] != '/' || argv[2][4] != 'U') {
        printf("the folder must be on the USB drive\n");
        return 2;
    }
    list = fopen(argv[1], "r");
    if (!list) {
        printf("cannot open list\n");
        return 3;
    }
    report = fopen(argv[3], "w");
    if (!report) {
        printf("cannot open report\n");
        fclose(list);
        return 4;
    }
    fprintf(report, "bootcopy 1.0\n");
    while (fgets(line, sizeof line, list)) {
        char *name, original[65], copied[65];
        u32 length = strlen(line), size = 0, copy_size = 0, n, error = 0;
        FILE *in, *copy;
        sha_t sha;
        while (length && (line[length - 1] == '\n' || line[length - 1] == '\r'))
            line[--length] = 0;
        if (length < 2 || line[0] != '/')
            continue;
        name = line + length;
        while (name[-1] != '/')
            name--;
        if (!*name)
            continue;
        total++;
        memcpy(copy_path, argv[2], folder_length);
        copy_path[folder_length] = '/';
        memcpy(copy_path + folder_length + 1, name, strlen(name) + 1);
        in = fopen(line, "r");
        if (!in) {
            missing++;
            fprintf(report, "MISSING %s\n", line);
            if (fflush(report))
                return 5;
            continue;
        }
        copy = fopen(copy_path, "w");
        if (!copy) {
            fclose(in);
            fprintf(report, "CANNOT-WRITE %s\n", copy_path);
            fflush(report);
            printf("cannot write to the drive, stopping\n");
            return 5;
        }

        sha_init(&sha);
        while (size < SIZE_LIMIT && (n = fread(block, 1, sizeof block, in)) != 0) {
            sha_add(&sha, block, n);
            size += n;
            if (fwrite(block, 1, n, copy) != n) {
                error = WRITE_FAILED;
                break;
            }
            delay(1);
        }
        if (ferror(in))
            error |= READ_FAILED;
        if (size >= SIZE_LIMIT)
            error |= TOO_BIG;
        fclose(in);
        if (fclose(copy))
            error |= WRITE_FAILED;
        sha_hex(&sha, original);
        if (error & WRITE_FAILED) {
            fprintf(report, "WRITE-ERROR %s\n", copy_path);
            fflush(report);
            printf("cannot write to the drive, stopping\n");
            return 5;
        }

        /* read the copy back */
        sha_init(&sha);
        copied[0] = 0;
        copy = fopen(copy_path, "r");
        if (copy) {
            while ((n = fread(block, 1, sizeof block, copy)) != 0) {
                sha_add(&sha, block, n);
                copy_size += n;
                delay(1);
            }
            fclose(copy);
            sha_hex(&sha, copied);
        }
        if (!error && copy_size == size && same_digest(original, copied)) {
            ok++;
            fprintf(report, "OK %s %u %s\n", original, size, line);
        } else {
            bad++;
            fprintf(report, "BAD %s size %u copy %u error %u\n", line, size, copy_size, error);
        }
        if (fflush(report) || ferror(report)) {
            printf("report cannot be written, stopping\n");
            return 5;
        }
    }
    fprintf(report, "copied %u of %u, %u bad, %u missing\nEND\n", ok, total, bad, missing);
    fclose(report);
    fclose(list);
    printf("copied %u of %u, %u bad, %u missing\n", ok, total, bad, missing);
    return 0;
}
