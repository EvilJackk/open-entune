/* unitwrite: only for the PC tests, never goes on a USB drive. Lets the unit's own library write to
   its message history, log and tap recorder, so that the tests can check the layouts that guide
   reads. */
#include "../src/unit.h"

// clang-format off
extern void MsgLog_History_SetData(u32, void *);
extern int ANA_RetailMsg(const char *, u32, ...);
extern int DREC_WriteTrcKey(void *, u32);
// clang-format on

int main(void) {
    static u32 message[8];
    static u8 tap[17];
    u16 *header = (u16 *)message;
    int i, setup = _sys_SetupMM21API(0);
    for (i = 0; i < 47; i++) {
        message[0] = 1000 + i;
        header[2] = KINGDOM;
        header[3] = KINGDOM;
        header[4] = 0x8800 + i;
        header[5] = 4;
        MsgLog_History_SetData(UIEPMNG, message);
    }
    ANA_RetailMsg("REL%8x IMPORTANT\t Dispmng_Set_Display(%d)\t 0x%x 1 1\r\n", 0x8000, 189, 0);
    ANA_RetailMsg("REL%8x LSDRV: LineSensDrv_RevSndMsg :%02X\r\n", 0x2000, 1);
    ANA_RetailMsg("REL%8x [ONS]HMI_SHOW_ONS(OnsID=%d)\n", 0x200, 205);
    ANA_RetailMsg("REL%8x must not appear\n", 0x4000000);
    /* a tap at 550,330 on button 0x1234 */
    tap[3] = 1;
    tap[5] = 550 >> 8;
    tap[6] = 550 & 255;
    tap[7] = 330 >> 8;
    tap[8] = 330 & 255;
    tap[11] = 0x12;
    tap[12] = 0x34;
    tap[13] = 1;
    i = DREC_WriteTrcKey(tap, 1);
    printf("setup %d tap %d\n", setup, i);
    fflush(0);
    _exit(0);
    return 0;
}
