"""Makes guest/patched/taskmgr.exe: the unit's start manager, with the answer of the system
controller chip built in. QEMU has no such chip, and the boot sequence would wait for it at step 5.

    python patch_taskmgr.py

The unit's own file is not changed. emulator/unit.py does the same in answer_upcheck. The patched
file is made for QEMU, never put it on a real unit."""

import struct

from run import FIRMWARE, HERE, OUT, compile_c, zig

BASE = 0x100000  # address of the first byte of the file

# Our code takes the room of the function that only reports the progress of a version update.
CODE_ADDRESS = 0x1096DC
CODE_ROOM = 0x200

# The function that starts a boot step, and the two places that hold its address
START_STEP = 0x109CA8
START_STEP_POINTERS = (0x11460C, 0x1146CC)

# Runs the original function. After step 5 it also calls the function that handles the answer of the
# chip (0x109c0c), with an answer that is all zeros.
SOURCE = '''
    .syntax unified
    .arm
    push  {r4, r5, r6, lr}
    sub   sp, sp, #0x40
    mov   r4, r0
    ldr   r6, [r4]
    ldr   r5, [r6, #0x10]       @ number of the step
    ldr   ip, =0x109ca8
    blx   ip
    cmp   r5, #5
    bne   1f
    mov   r0, #0                @ the answer: 0x40 bytes on the stack
    mov   r1, #0
0:  str   r1, [sp, r0]
    add   r0, r0, #4
    cmp   r0, #0x40
    bne   0b
    str   sp, [r4]
    mov   r0, r4
    ldr   ip, =0x109c0c
    blx   ip
    str   r6, [r4]
    mov   r0, #0
1:  add   sp, sp, #0x40
    pop   {r4, r5, r6, pc}
    .ltorg
'''


def main():
    program = bytearray((FIRMWARE / 'fs/sd0/taskmgr.exe').read_bytes())

    source, object_file, code_file = (OUT / name for name in ('step.S', 'step.o', 'step_code'))
    source.write_text(SOURCE)
    compile_c(source, object_file)
    zig('objcopy', '-O', 'binary', object_file, code_file)
    code = code_file.read_bytes()
    assert len(code) < CODE_ROOM
    program[CODE_ADDRESS - BASE : CODE_ADDRESS - BASE + len(code)] = code

    for pointer in START_STEP_POINTERS:
        assert struct.unpack_from('<I', program, pointer - BASE)[0] == START_STEP
        struct.pack_into('<I', program, pointer - BASE, CODE_ADDRESS)

    target = HERE / 'guest/patched/taskmgr.exe'
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(program)
    print('written', target)


if __name__ == '__main__':
    main()
