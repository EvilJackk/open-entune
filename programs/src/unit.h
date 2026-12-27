/* What the programs use from the head unit (QNX 6.5, ARM): types, constants, and the functions of
   its C library and of libacua.so, the unit's own library. We have no QNX headers, this file
   replaces them. */
#pragma once

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef struct FILE FILE;

#define COUNT(array) (sizeof(array) / sizeof *(array))

/* Reads of memory that other programs of the unit write to */
#define R8(p) (*(volatile u8 *)(p))
#define R16(p) (*(volatile u16 *)(p))
#define R32(p) (*(volatile u32 *)(p))

/* open */
#define O_RDONLY 0
#define O_WRONLY 1
#define O_CREAT 0x100
#define O_TRUNC 0x200
#define O_EXCL 0x400
/* lseek */
#define SEEK_SET 0
#define SEEK_END 2
/* mmap */
#define PROT_READ 0x100
#define PROT_WRITE 0x200
#define PROT_NOCACHE 0x800
#define MAP_SHARED 1
#define MAP_PRIVATE_ANON 0x80002
#define MAP_FAILED ((void *)-1)
/* errno */
#define ENOENT 2
#define EEXIST 17
#define ENOSPC 28
#define ENOTEMPTY 93
#define errno (*__get_errno_ptr())

#define SIGALRM 14
#define SIGCHLD 18
#define SIG_DFL ((void (*)(int))0)
/* ILL TRAP ABRT DEADLK FPE BUS SEGV SYS */
#define FAULT_SIGNALS {4, 5, 6, 7, 8, 10, 11, 12}

/* A script on the USB drive starts at priority 100 to 150, and the thread of the unit's watchdog
   runs at 55. So every program goes down to LOW before it does anything else, and stays below the
   watchdog in the short library calls that other programs must not hold up. */
#define PRIORITY_LOW 5
#define PRIORITY_SENDING 50

/* Message system of libacua.so. A program is addressed by a number: 0x1f0 is kingdom.exe, the main
   screen program. Our messages go out in the name of 0x732, UIEPMng.exe, which then gets the
   answers. */
#define KINGDOM 0x1f0
#define UIEPMNG 0x732

/* Numbers of messages. SHOW opens a message box with the text from the shared text area; the answer
   has the same number. */
#define CID_BEEP 0x882a
#define CID_SHOW 0x8818

/* A message: time at 0, sender at 4 and 6, number at 8, size of the data at 10, data from 16 on */
#define MESSAGE_CID 8
#define MESSAGE_DATA 16

/* Shared memory /ARTMSG_MSGAREA: 1,024 slots, each for one message. A slot keeps its contents until
   it is used again. When no slot is free, the library restarts the unit. */
#define FREE_SLOTS 0x22 /* u16, in front of the first message */
#define FREE_SLOTS_NEEDED 512
#define SLOTS 1024
#define SLOT_SIZE 0x82c
#define SLOT_RECEIVER 0x34
#define SLOT_SENDER 0x38
#define SLOT_BYTES 0x3c /* size of the message with its header */
#define SLOT_MESSAGE 0x40
#define MESSAGE_AREA_SIZE 0x20b030

/* Shared memory ENT_SHDATA_MISC, in words: one character per word from 0 on, then these */
#define TEXT_LENGTH (0xa04 / 4)
#define TEXT_TYPE (0xa08 / 4) /* 1 = OK button, 3 = Yes and No buttons */
#define TEXT_AREA_SIZE 0xa0c  /* bytes */

/* MsgLog_SndRcv_GetEnabled() returns this while messages are switched on. */
#define MESSAGES_ENABLED 0xeeeeeeee

/* Message history: the last 20 message headers that each receiving thread got. One record per
   thread: receiver (u16), oldest entry (u8), newest entry (u8), then the entries from 8 on.
   An entry: time sent, time received, sender (u16), receiver (u16), number (u16), size (u16) */
#define HISTORY_ADDRESS 0x9ffaa0c0
#define HISTORY_FIRST 0xc
#define HISTORY_THREADS 200
#define HISTORY_RECORD 0x148
#define HISTORY_ENTRIES 20

/* The unit's log: several ring buffers. An entry: size of the text (u16), LOG_ENTRY_MARK (u16),
   time at 8 in two halves, text from 12 on */
#define LOG_ADDRESS 0x9fe20020
#define LOG_SIZE 0x10a000
#define LOG_SWITCHES 0x58
#define LOG_POSITIONS 0x68 /* 8 bytes per ring, first the position where the next entry goes */
#define LOG_MARKER 0xf4
#define LOG_MARKER_VALUE 0xe1e1e1e1
#define LOG_ENTRY_MARK 0xc04b
#define LOG_ENTRY_HEADER 12

/* The unit's tap recorder: number of bytes used, then records of 16 bytes from 16 on.
   A record: kind at 3 (1 = tap), x at 5, y at 7, number of the button at 9, finger down at 13.
   The numbers are big-endian. Each touch has one record for the finger itself, with NO_BUTTON. */
#define TAPS_ADDRESS 0x9ff52450
#define TAPS_SIZE 0x4000
#define TAP_RECORD 16
#define NO_BUTTON 0xffffffff
#define TAP_X(tap) ((tap)[5] << 8 | (tap)[6])
#define TAP_Y(tap) ((tap)[7] << 8 | (tap)[8])
#define TAP_BUTTON(tap) ((u32)(tap)[9] << 24 | (tap)[10] << 16 | (tap)[11] << 8 | (tap)[12])

/* Shared memory /tmp/SHM/TTBL: number of the program (u16), process at 4, thread at 8 */
#define THREAD_TABLE_ENTRIES 512
#define THREAD_TABLE_ENTRY 16

/* The call that pidin makes on /proc/<pid>/as: status of one thread. Then the words used here. */
#define DCMD_PROC_TIDSTATUS 0xc0e00807
#define THREAD_STATUS_SIZE 0xe0
#define STATUS_THREAD 1
#define STATUS_SP 6
#define STATUS_STACK 8
#define STATUS_STACK_SIZE 12

/* build.py reads the declarations: each one must start with "extern" and stay on one line. */
// clang-format off
extern FILE *fopen(const char *, const char *);
extern int fclose(FILE *);
extern u32 fread(void *, u32, u32, FILE *);
extern u32 fwrite(const void *, u32, u32, FILE *);
extern char *fgets(char *, int, FILE *);
extern int fprintf(FILE *, const char *, ...);
extern int printf(const char *, ...);
extern int sprintf(char *, const char *, ...);
extern int fflush(FILE *);
extern int ferror(FILE *);
extern int fileno(FILE *);
extern int setvbuf(FILE *, char *, int, u32);

extern int open(const char *, int, ...);
extern int open64(const char *, int, ...);
extern int close(int);
extern int read(int, void *, u32);
extern int write(int, const void *, u32);
extern int lseek(int, int, int);
extern long long lseek64(int, long long, int);
extern int fsync(int);
extern int unlink(const char *);
extern int rename(const char *, const char *);
extern int mkdir(const char *, u32);
extern int rmdir(const char *);
extern int access(const char *, int);
extern int symlink(const char *, const char *);
extern int readlink(const char *, char *, u32);
extern void *opendir(const char *);
extern void *readdir(void *);
extern int closedir(void *);
extern int sync(void);
extern int fstat64(int, void *);
extern int fstatvfs64(int, void *);
extern int devctl(int, int, void *, u32, int *);
extern int *__get_errno_ptr(void);
extern char *strerror(int);

extern int shm_open(const char *, int, u32);
extern void *mmap(void *, u32, int, int, int, u32, u32);
extern void *mmap_device_memory(void *, u32, int, int, u64);
extern int munmap(void *, u32);

extern void *memcpy(void *, const void *, u32);
extern void *memset(void *, int, u32);
extern u32 strlen(const char *);
extern int strcmp(const char *, const char *);
extern char *strstr(const char *, const char *);

extern void (*signal(int, void (*)(int)))(int);
extern u32 alarm(u32);
extern u32 time(u32 *);
extern u32 sleep(u32);
extern u32 delay(u32);
extern int setprio(int, int);
extern int getprio(int);
extern u32 getuid(void);
extern int uname(void *);
extern void _exit(int);
extern int spawn(const char *, int, const int *, const void *, const char *const *, char **);
extern int waitpid(int, int *, int);
extern int kill(int, int);

/* libacua.so */
extern int _sys_SetupMM21API(u32);
extern int _sys_SndMsg(u32, u32, void *, u32);
extern int _sys_LinkShareData(const char *, void *, u32 *);
extern u32 _sys_GetTickCount(void);
extern u32 MsgLog_SndRcv_GetEnabled(void);
extern int ArtStd_InterProcessMutexCreate(void *, const char *, u32);
extern int ArtStd_InterProcessMutexGet(void *, u32);
extern int ArtStd_InterProcessMutexRelease(void *);
// clang-format on

/* Without this a fault would make the unit's crash dumper write to the unit's storage. */
static inline void catch_signals(void (*on_fault)(int), void (*on_alarm)(int)) {
    static const u8 faults[] = FAULT_SIGNALS;
    u32 i;
    for (i = 0; i < sizeof faults; i++)
        signal(faults[i], on_fault);
    signal(SIGALRM, on_alarm);
}

/* Free and total size of the partition that a folder is on. The folder must exist only on the
   partition itself: "/" and "/fs/sd0" are answered by the system image in memory, which refuses
   with error 89. */
static inline u32 free_kb(const char *path, u32 *total_kb) {
    /* the fields as the unit's own df reads them, in words */
    enum { BLOCK_SIZE = 1, BLOCKS = 2, FREE_FOR_USE = 6 };

    u32 status[64], half_kb;
    int fd = open(path, O_RDONLY), result;
    if (fd < 0)
        return 0;
    memset(status, 0, sizeof status);
    result = fstatvfs64(fd, status);
    close(fd);
    half_kb = status[BLOCK_SIZE] / 512;
    /* the counts are 64 bits long, their upper halves must be 0 */
    if (result || !half_kb || status[BLOCKS + 1] || status[FREE_FOR_USE + 1] ||
        status[FREE_FOR_USE] > status[BLOCKS])
        return 0;
    *total_kb = status[BLOCKS] * half_kb / 2;
    return status[FREE_FOR_USE] * half_kb / 2;
}
