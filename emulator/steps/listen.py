"""Step file for run_unit.py -pre: writes into trace.txt what the menus and the app player say to
each other and how events reach the app. It only listens and changes nothing in any program.

    python run_unit.py -app my_app -all -no io-pkt -n 5 -w -pre steps/listen.py
"""

import struct

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3

from qnx_defs import signed32

# Addresses in kingdom.exe, UIEPExec.exe and graphics.exe
MENU_SENDS_TO_PLAYER = 0x280004
PLAYER_RECEIVES = 0x10ABCC
PLAYER_SENDS_TO_MENU = 0x10D04C
PLAYER_FUNCTIONS = [
    (0x12253C, 'pointer down (host)'),
    (0x13FB78, 'touch event to the app scene'),
    (0x12290C, 'key press (host)'),
    (0x1378FC, 'native event to the app'),
    (0x10EFA4, 'window visible'),
    (0x11DF04, 'invoke app'),
]
GRAPHICS_DISPLAY_REQUEST = 0x1071F4


class Listener:
    def __init__(self, unit):
        self.unit = unit

    def listen_to(self, proc):
        if proc.name == 'kingdom.exe':
            self.on_call(proc, MENU_SENDS_TO_PLAYER, self.menu_sends)
        elif proc.name == 'UIEPExec.exe':
            self.on_call(proc, PLAYER_RECEIVES, self.player_receives)
            self.on_call(proc, PLAYER_SENDS_TO_MENU, self.player_sends)
            for address, name in PLAYER_FUNCTIONS:
                self.on_call(proc, address, self.player_function, name)
        elif proc.name == 'graphics.exe':
            self.on_call(proc, GRAPHICS_DISPLAY_REQUEST, self.graphics_request)

    def on_call(self, proc, address, report, *extra):
        """Calls report(proc, r0 to r3, *extra) whenever proc runs the instruction at address."""

        def on_code(emulator, *_):
            registers = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
            report(proc, [emulator.reg_read(r) for r in registers], *extra)

        proc.uc.hook_add(UC_HOOK_CODE, on_code, begin=address, end=address)

    def player_state(self):
        for name, block in self.unit.shared_memory.items():
            if 'UIEPMNG_STATE_SHARED' in name:
                state = block.read(0, 10).hex()
                return 'state %s flags %02x widget %02x' % (
                    state,
                    block.read(3, 1)[0],
                    block.read(0x20, 1)[0],
                )
        return ''

    def menu_sends(self, proc, registers):
        number, message, size, _ = registers
        content = proc.read(message + 0x10, min(size, 0x30))
        self.unit.trace_line('ENT menu -> 0x732: %04x %s' % (number, content.hex(' ', 4)))

    def player_receives(self, proc, registers):
        message = proc.read(registers[0], 0x30)
        sender, _, number, size = struct.unpack_from('<4H', message, 4)
        content = message[0x10:].hex(' ', 4)
        self.unit.trace_line(
            'ENT player gets %04x from %04x len %d: %s | %s'
            % (number, sender, size, content, self.player_state())
        )

    def player_sends(self, proc, registers):
        number, content, size, _ = registers
        text = proc.read(content, min(size, 0x20)).hex(' ', 4) if content else ''
        self.unit.trace_line(
            'ENT player -> menu: %04x %s | %s' % (number & 0xFFFF, text, self.player_state())
        )

    def player_function(self, proc, registers, name):
        arguments = tuple(signed32(value) for value in registers)
        self.unit.trace_line(
            'ENT player inside: %s (%d, %d, %d, %d) | %s'
            % ((name,) + arguments + (self.player_state(),))
        )

    def graphics_request(self, proc, registers):
        request = registers[0]
        self.unit.trace_line(
            'ENT graphics gets display request type %#x flags %#x show list %s'
            % (
                proc.read32(request),
                proc.read32(request + 4),
                proc.read(request + 0x48, 32).hex(' ', 4),
            )
        )


def run(unit):
    listener = Listener(unit)
    original_spawn = unit.spawn

    def spawn(*args, **options):
        proc = original_spawn(*args, **options)
        listener.listen_to(proc)
        return proc

    unit.spawn = spawn
