/* writetest: shows that we can write to the head unit's own storage, and cleans up after itself.
   It creates one new 4 KB file, flushes it to storage, reads it back, compares it, deletes it and
   confirms that it is gone. It never overwrites a file: ours is only created if the name is free.

   Usage: writetest <report file> */
#include "unit.h"

#define TEST_FILE "/fs/sd0/entune_write_test.tmp"
#define SIZE 4096

static const char header[] = "entune write test, safe to delete\n";
#define HEADER_LENGTH (sizeof header - 1)

static u8 written[SIZE], read_back[SIZE + 1];
/* 1 while our file may exist. Then every way out of the program deletes it. */
static volatile int file_exists;

static void on_fault(int signal_number) {
    (void)signal_number;
    if (file_exists)
        unlink(TEST_FILE);
    _exit(90);
}

/* the time limit is over */
static void on_alarm(int signal_number) {
    (void)signal_number;
    if (file_exists)
        unlink(TEST_FILE);
    _exit(91);
}

static int same(const u8 *a, const u8 *b, u32 n) {
    while (n--)
        if (*a++ != *b++)
            return 0;
    return 1;
}

/* Reads the whole file into read_back. Returns its size, or -1 with the reason in errno. */
static int read_test_file(void) {
    int fd = open(TEST_FILE, O_RDONLY), size = 0, n;
    if (fd < 0)
        return -1;
    while (size < SIZE + 1 && (n = read(fd, read_back + size, SIZE + 1 - (u32)size)) > 0)
        size += n;
    if (size < SIZE + 1 && n < 0) {
        int error = errno;
        close(fd);
        errno = error;
        return -1;
    }
    close(fd);
    return size;
}

static int finish(FILE *report, int code) {
    fprintf(report,
            code ? "RESULT: WRITE TEST FAILED (%d)\nEND\n"
                 : "RESULT: WRITE TEST PASSED (%d)\nEND\n",
            code);
    printf("write test exit %d\n", code);
    fclose(report);
    return code;
}

int main(int argc, char **argv) {
    FILE *report;
    u32 i, random, done;
    int start_priority, fd, n, error, code = 0;
    catch_signals(on_fault, on_alarm);
    alarm(30);
    start_priority = getprio(0);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        return 6;
    }
    if (argc != 2) {
        printf("usage: writetest report\n");
        return 2;
    }
    report = fopen(argv[1], "w");
    if (!report) {
        printf("cannot open report\n");
        return 4;
    }
    random = time(0);
    fprintf(report,
            "writetest 1.0\nstarted at priority %d, running at %d, user id %u, time %u\nfile: %s\n",
            start_priority, getprio(0), getuid(), random, TEST_FILE);
    fflush(report);

    /* 0. A file left over from an interrupted run is removed, but only if it is ours. */
    n = read_test_file();
    if (n >= 0) {
        u32 length = (u32)n < HEADER_LENGTH ? (u32)n : HEADER_LENGTH;
        if (n > SIZE || !same(read_back, (const u8 *)header, length)) {
            fprintf(report, "0 a different file already has this name: left alone\n");
            return finish(report, 7);
        }
        fprintf(report, "0 leftover from an earlier run: %s\n",
                unlink(TEST_FILE) ? "could not remove" : "removed");
        fflush(report);
    } else if (errno != ENOENT) {
        error = errno;
        fprintf(report, "0 cannot look at the storage: %s\n", strerror(error));
        return finish(report, 8);
    }

    /* 1. Write. The contents differ in every run, so a match can only come from this run. */
    for (i = 0; i < SIZE; i++) {
        random = random * 1103515245u + 12345u;
        written[i] = (u8)(random >> 16);
    }
    memcpy(written, header, HEADER_LENGTH);
    file_exists = 1;
    fd = open(TEST_FILE, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0) {
        error = errno;
        file_exists = 0;
        fprintf(report, "1 WRITE: cannot create the file: %s\n", strerror(error));
        return finish(report, 10);
    }
    for (done = 0; done < SIZE; done += (u32)n) {
        n = write(fd, written + done, SIZE - done);
        if (n <= 0)
            break;
    }
    error = errno;
    if (done != SIZE) {
        fprintf(report, "1 WRITE: stopped after %u bytes: %s\n", done, strerror(error));
        code = 11;
    } else if (fsync(fd)) {
        error = errno;
        fprintf(report, "1 WRITE: flush to storage failed: %s\n", strerror(error));
        code = 12;
    }
    if (close(fd) && !code) {
        error = errno;
        fprintf(report, "1 WRITE: close failed: %s\n", strerror(error));
        code = 13;
    }
    if (!code)
        fprintf(report, "1 WRITE: ok, %u bytes written and flushed to storage\n", done);
    fflush(report);

    /* 2. Read back and compare every byte. */
    if (!code) {
        n = read_test_file();
        if (n < 0) {
            error = errno;
            fprintf(report, "2 READ BACK: failed: %s\n", strerror(error));
            code = 14;
        } else if (n != SIZE || !same(read_back, written, SIZE)) {
            fprintf(report, "2 READ BACK: %d bytes, NOT the same as written\n", n);
            code = 15;
        } else {
            fprintf(report, "2 READ BACK: ok, all %d bytes match\n", n);
        }
        fflush(report);
    }

    /* 3. Delete, whatever happened before. */
    if (unlink(TEST_FILE) && unlink(TEST_FILE)) {
        error = errno;
        fprintf(report, "3 DELETE: failed: %s\n", strerror(error));
        if (!code)
            code = 16;
    } else {
        fprintf(report, "3 DELETE: ok\n");
    }

    /* 4. Confirm that it is gone. */
    if (read_test_file() < 0 && errno == ENOENT) {
        file_exists = 0;
        fprintf(report, "4 GONE: ok, the file no longer exists\n");
    } else {
        fprintf(report, "4 GONE: NOT confirmed, remove %s by hand\n", TEST_FILE);
        if (!code)
            code = 17;
    }
    return finish(report, code);
}
