"""Shows a custom app and starts and stops the reversing camera, to see which screen wins.

It runs functions of kingdom.exe inside the program's own message loop, as its message handler
would. Saves c0_*.png to c5_*.png. Run it from emulator/out/cam:

    python -W ignore ../../run_unit.py -app ../../my_app -all -no io-pkt -n 5 -t 250 -u 34 ^
        -x ../../steps/camera.py
"""

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
)

from steps.helpers import APPS, HOME, UP, Screen

ARGUMENTS = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
# Addresses in kingdom.exe
RECEIVE = 0x1083A4  # the function that takes the next message; gfx.py answers it (rcvmsg)
SPARE_MEMORY = 0x14DEE00
SET_CAMERA_TYPE = 0x2D12B4
SET_CAMERA = 0x2D0EB8
WATCHED = [
    (0x2D0A34, 'show 2d0a34'),
    (0x8884E4, 'page manager open'),
    (0x888238, 'page manager close'),
    (0x2D0524, 'shown 2d0524'),
    (0x2D045C, 'ended 2d045c'),
    (0x2D0918, 'stop 2d0918'),
    (0x2D0BEC, 'page made 2d0bec'),
]
MENU_CHANNEL = 0x1F0


class Caller:
    """Calls functions of kingdom.exe at the moment when its main loop asks for the next message."""

    def __init__(self, unit):
        self.unit = unit
        self.waiting = []  # (address, arguments)
        self.interrupted = None  # registers of the main loop while a function of ours runs
        self.receive = unit.graphics.rcvmsg
        unit.graphics.rcvmsg = self.on_receive

    def call(self, address, *arguments):
        self.waiting.append((address, arguments))
        # Any touch event wakes the main loop.
        self.unit.graphics.touch(UP, 0, 0)
        self.unit.graphics.wake()

    def on_receive(self, proc, thread, channel, size, buffer, *rest):
        emulator = proc.uc
        if self.interrupted:
            # The function has returned to RECEIVE: go on with the call that it interrupted.
            emulator.context_restore(self.interrupted)
            self.interrupted = None
            channel, size, buffer = [emulator.reg_read(r) for r in ARGUMENTS[:3]]
        if channel == MENU_CHANNEL and self.waiting:
            address, arguments = self.waiting.pop(0)
            self.interrupted = emulator.context_save()
            self.unit.note('CALL', '%x %s' % (address, [hex(a) for a in arguments]))
            values = list(arguments) + [0] * (len(ARGUMENTS) - len(arguments))
            for register, value in zip(ARGUMENTS, values):
                emulator.reg_write(register, value)
            emulator.reg_write(UC_ARM_REG_LR, RECEIVE)
            emulator.reg_write(UC_ARM_REG_PC, address)
            return values[0]  # goes into r0
        return self.receive(proc, thread, channel, size, buffer, *rest)


def run(unit):
    screen = Screen(unit)
    screen.go(0.5)
    caller = Caller(unit)
    kingdom = unit.graphics.waiting_thread[0]

    def watch(address, name):
        def on_call(emulator, *_):
            values = tuple(emulator.reg_read(r) for r in ARGUMENTS[:3])
            unit.trace_line('ENT camera code %s r0=%x r1=%x r2=%x' % ((name,) + values))

        kingdom.uc.hook_add(UC_HOOK_CODE, on_call, begin=address, end=address)

    def handle_message(handler, value):
        """Calls a message handler of kingdom.exe. It finds the value at +0x17 of the message."""
        message = SPARE_MEMORY + 0x10
        kingdom.write(SPARE_MEMORY, b'D' + b'\0' * 15)
        kingdom.write(message, b'\0' * 0x17 + bytes([value]) + b'\0' * 40)
        caller.call(handler, SPARE_MEMORY, message)
        screen.go(2)

    for address, name in WATCHED:
        watch(address, name)
    screen.go(0.1)
    screen.touch(UP, 0, 0)
    screen.go(0.5)
    handle_message(SET_CAMERA_TYPE, 1)
    screen.go(2)
    screen.snap('c0_type_given', layers=True)
    screen.tap(626, 440, 2)  # OK on the caution page
    screen.snap('c0_after_ok')

    screen.key(HOME, 2)
    screen.key(APPS, 2.5)
    screen.snap('c0_apps')
    screen.tap(180, 362, 2)  # OK in the hint about apps on the phone
    screen.tap(697, 440, 2)  # right arrow
    screen.tap(497, 165, 3)  # the app's icon
    screen.tap(630, 370, 1.5)  # OK in the question about the phone's data plan
    screen.snap('c1_app', layers=True)
    screen.tap(200, 260, 1)  # Count up

    unit.trace_line('STEP camera start')
    handle_message(SET_CAMERA, 1)
    screen.snap('c2_camera_on', layers=True)
    screen.go(8)
    screen.snap('c3_camera_on', layers=True)
    unit.trace_line('STEP camera stop')
    handle_message(SET_CAMERA, 0)
    screen.go(3)
    screen.snap('c4_camera_off', layers=True)
    screen.tap(200, 260, 1)  # Count up: the app must still answer
    screen.snap('c5_count')
