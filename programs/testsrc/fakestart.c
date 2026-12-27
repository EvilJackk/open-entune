/* fakestart: only for the PC tests, never goes on a USB drive. Makes the shared memory areas with
   the unit's own start-up code, the way taskmgr.exe does it at power-on. */
#include "../src/unit.h"

// clang-format off
extern int ArtStd_ProcessInitialize(u32);
extern int Mutex_SystemInit(void);
extern int Interlocked_SystemInit(void);
extern int _Z21ARTMSG_ABS_SystemInitv(void);
extern int MsgLog_System_Initialize(void);
extern int _sys_CreateShareData(const char *, u32, void *, u32);
// clang-format on

int main(void) {
    static void *text_area, *text_lock;
    int process, mutexes, interlocked, messages, area, lock;
    process = ArtStd_ProcessInitialize(0);
    mutexes = Mutex_SystemInit();
    interlocked = Interlocked_SystemInit();
    _Z21ARTMSG_ABS_SystemInitv();
    MsgLog_System_Initialize();
    messages = _sys_SetupMM21API(0);
    area = _sys_CreateShareData("ENT_SHDATA_MISC", 324 * 1024, &text_area, 0);
    lock = ArtStd_InterProcessMutexCreate(&text_lock, "ENT_MISC_LOCK", 1);
    printf("start %d %d %d %d %d %d\n", process, mutexes, interlocked, messages, area, lock);
    fflush(0);
    _exit(0);
    return 0;
}
