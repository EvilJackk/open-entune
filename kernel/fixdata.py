"""Makes a clean copy of the unit's kernel. The copy taken from the running unit has a used data
section with counters and heap addresses. This puts the values back that a fresh start needs.

    python fixdata.py <procnto-smp-instr> <output>"""

import struct
import sys

KERNEL_BASE = 0xFE018000

DATA_START = 0xFE09D458
DATA_END = 0xFE09F344
BSS_END = 0xFE0A6248

# Descriptors of memory pools
POOLS = [
    0xFE09D4BC,
    0xFE09D734,
    0xFE09D768,
    0xFE09D8F8,
    *range(0xFE09E9E0, 0xFE09EC80, 0x20),
]

# Single variables that start as 0
ZERO_WORDS = [
    0xFE09D4E4,
    0xFE09D4E8,
    0xFE09D4F4,
    0xFE09D4F8,
    0xFE09D504,
    0xFE09D508,
    0xFE09D640,
    0xFE09D830,
    0xFE09E988,
    0xFE09EC88,
    0xFE09ECCC,
    0xFE09ED0C,
    0xFE09F20C,
    0xFE09F214,
    0xFE09F284,
    0xFE09F288,
    0xFE09F29C,
    0xFE09F2A0,
    0xFE09F2A4,
    0xFE09F2AC,
    0xFE09F2B0,
    0xFE09F2B4,
]
ZERO_RANGES = [
    (0xFE09D918, 0xFE09D960),
    (0xFE09D9F8, 0xFE09E980),
    (DATA_END, BSS_END),
]

# Variables that start with another value
KEPT_POINTER = 0xFE09EC98
START_VALUES = {
    0xFE09EC94: 0xFFFFFFFF,
    KEPT_POINTER: 0xFE09B230,
    0xFE09F1F8: 0xFE09F204,
    0xFE09D7BC: 0xFFFFFFFB,
    0xFE09D7C0: 0xFFFFFFFF,
}
# The kernel's command line: arguments, PATH and LD_LIBRARY_PATH
COMMAND_LINE = range(0xFE09D980, 0xFE09D9F8)


def is_runtime_address(value):
    """Is it an address in the heap or in the start-up area with the system page?"""
    return 0xE0000000 <= value < 0xF8000000 or 0xFC400000 <= value < 0xFC800000


def clean(kernel):
    """Returns the clean kernel, and a list of the further words that were set to 0."""
    kernel = bytearray(kernel)

    def read(address):
        return struct.unpack_from('<I', kernel, address - KERNEL_BASE)[0]

    def write(address, value):
        struct.pack_into('<I', kernel, address - KERNEL_BASE, value)

    for pool in POOLS:  # nothing allocated yet
        write(pool + 4, 0)
        write(pool + 8, 0)
        write(pool + 0x14, read(pool + 0x14) & 0xFFFF)
        write(pool + 0x18, 0)
        write(pool + 0x1C, 0)
    for address in ZERO_WORDS:
        write(address, 0)
    for address, value in START_VALUES.items():
        write(address, value)
    for start, end in ZERO_RANGES:
        for address in range(start, end, 4):
            write(address, 0)

    zeroed = []
    for address in range(DATA_START, DATA_END, 4):
        if address in COMMAND_LINE or address == KEPT_POINTER:
            continue
        value = read(address)
        if value == 0x80000000 and read(address + 4) == 0:
            write(address + 4, 0xFFFFFFFF)
        elif is_runtime_address(value):
            zeroed.append((hex(address), hex(value)))
            write(address, 0)
    return bytes(kernel), zeroed


def main():
    source, target = sys.argv[1:3]
    with open(source, 'rb') as f:
        kernel, zeroed = clean(f.read())
    with open(target, 'wb') as f:
        f.write(kernel)
    print('clean kernel written; further addresses set to 0:', zeroed)


if __name__ == '__main__':
    main()
