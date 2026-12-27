"""Makes guest/patched/peripheral.exe: the unit's storage service, with the routine for the 4 MB
flash chip replaced by one that uses ordinary memory. run.py fills that memory from flash.bin.

    python patch_peripheral.py

The unit's own file is not changed. emulator/unit.py does the same in class Flash. The patched file
is made for QEMU, never put it on a real unit."""

import struct

from run import FIRMWARE, HERE, OUT, compile_c, zig

BASE = 0x100000  # address of the first byte of the file

FLASH_ROUTINE = 0x110104
# Another function with enough room for our code. Its addresses are read before it is overwritten.
CODE_START = 0x1112C0
CODE_END = 0x1115E0
CHIP_POINTER_ADDRESS = 0x1112BC
BUFFER_TABLE_ADDRESS = 0x1115E0

# The code that maps the chip, in which "mov reg, #0x5c000000" becomes "mov reg, #0x15c00000"
MAP_CODE = range(0x110178, 0x1102A4, 4)
MOV_IMMEDIATE_MASK = 0x0FF00FFF
MOV_CHIP_ADDRESS = (0x03A00317, 0x03A0045C)  # two ways to encode the same number
NEW_IMMEDIATE = 0x557

SOURCE = '''
typedef unsigned char u8;
typedef unsigned int u32;

enum { CHIP_TABLE = 0xc01, READ = 0xc02, WRITE = 0xc03, ERASE = 0xc04, STATUS = 0xc07 };
#define CHIP (*(volatile u8 *volatile *)CHIP_POINTER)
#define FIXED_BUFFER (*(volatile u8 *volatile *)(*(volatile u32 *)BUFFER_TABLE + 4))
#define CHIP_SIZE 0x400000
#define SECTOR 0x10000

/* args: offset in the chip, size, buffer, 1 = use the fixed buffer instead.
   For CHIP_TABLE only the address of the table. */
__attribute__((section(".text.a")))
int flash(int handle, u32 command, volatile u32 *args, u32 unused, volatile u32 *result) {
    if (command == CHIP_TABLE) {
        volatile u8 *table = (volatile u8 *)args[0];
        if (table)
            for (u32 i = 0; i < 0x200; i++)
                table[i] = 0;
        return 1;
    }
    volatile u8 *chip = CHIP + args[0];
    if (command == ERASE) {
        chip -= args[0] & (SECTOR - 1);
        for (u32 i = 0; i < SECTOR; i++)
            chip[i] = 0xff;
        return 1;
    }
    if (command == STATUS) {
        if (result)
            *result = 0;
        return 1;
    }
    if (command != READ && command != WRITE)
        return 1;
    u32 size = args[1];
    if (args[0] > CHIP_SIZE || size > CHIP_SIZE || args[0] + size > CHIP_SIZE)
        return 0;
    volatile u8 *buffer = args[3] != 1 ? (volatile u8 *)args[2] : FIXED_BUFFER;
    if (command == READ) {
        for (u32 i = 0; i < size; i++)
            buffer[i] = chip[i];
    } else {
        /* writing can only clear bits, as in the real chip */
        for (u32 i = 0; i < size; i++)
            chip[i] &= buffer[i];
        if (result)
            *result = ~0u;
    }
    return 1;
}
'''


def main():
    program = bytearray((FIRMWARE / 'fs/sd0/peripheral.exe').read_bytes())

    def read(address):
        return struct.unpack_from('<I', program, address - BASE)[0]

    def write(address, value):
        struct.pack_into('<I', program, address - BASE, value)

    source, object_file, code_file = (OUT / name for name in ('flash.c', 'flash.o', 'flash_code'))
    source.write_text(SOURCE)
    addresses = [
        '-DCHIP_POINTER=%#x' % read(CHIP_POINTER_ADDRESS),
        '-DBUFFER_TABLE=%#x' % read(BUFFER_TABLE_ADDRESS),
    ]
    compile_c(source, object_file, '-Os', '-fno-builtin', *addresses)
    layout = ['-Ttext=%#x' % CODE_START, '-e', 'flash', '--oformat=binary']
    zig('ld.lld', *layout, object_file, '-o', code_file)
    code = code_file.read_bytes()
    assert len(code) <= CODE_END - CODE_START
    program[CODE_START - BASE : CODE_START - BASE + len(code)] = code

    # The first instruction of the old routine becomes a jump to the new one.
    distance = (CODE_START - FLASH_ROUTINE - 8) >> 2
    write(FLASH_ROUTINE, 0xEA000000 | (distance & 0xFFFFFF))

    found = [a for a in MAP_CODE if read(a) & MOV_IMMEDIATE_MASK in MOV_CHIP_ADDRESS]
    assert len(found) == 1, found
    write(found[0], (read(found[0]) & ~0xFFF) | NEW_IMMEDIATE)

    target = HERE / 'guest/patched/peripheral.exe'
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(program)
    print('written', target)


if __name__ == '__main__':
    main()
