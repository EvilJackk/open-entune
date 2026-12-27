/* convcheck: only for the PC tests. Shows what the unit's own text converter writes for plain
   letters. The text of an app page is UTF-16. */
#include "../src/unit.h"

extern int API_Convert_Code(const void *, void *, int, int, u32);

int main(void) {
    static const u16 utf16[] = {'O', 'K', '.', ' ', '1', 0};
    static u32 converted[8];
    int i, result = API_Convert_Code(utf16, converted, 9, 13, 20);
    printf("convert %d:", result);
    for (i = 0; i < 6; i++)
        printf(" %08x", converted[i]);
    printf("\n");
    fflush(0);
    _exit(0);
    return 0;
}
