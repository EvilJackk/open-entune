"""Runs a .ujbc file in the unit's real app player (UIEPExec.exe) on the PC, without a window.

    python player.py [FILE.ujbc]        prints what the player logs; without a file: an empty app

From Python:

    player = Player()
    player.start(data)
    player.tap(200, 260)
    print(player.log)
    player.stop()

It only listens. No byte of the player program is changed."""

import collections
import os
import struct
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[1:1] = [os.path.join(REPO, 'emulator'), REPO]
import entune_config  # noqa: F401  (adds the folders "pylibs" of entune.ini to sys.path)

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0

import gfx
from memory_limit import limit_memory
from qnx_defs import pack32
from run_unit import start_boot
from unit import Unit

APP_FOLDER = '/fs/sd0/p6/entune/UIE/mainmenueapp'
EMPTY_APP = b'ujbc\3\0\0\0' + struct.pack('>H', 26) + b'Copyright UIEvolution Inc.' + b'\0'
# The programs that the player needs
NEEDED = (
    'mq',
    'shmemallocator',
    'ArtMsg_Server.exe',
    'TimerEntryDrv',
    'UIEPMng.exe',
    'UIEPExec.exe',
    'dumper',
)

# Messages from UIEPMng.exe (0x737) to the player (0x732)
MANAGER, PLAYER = 0x737, 0x732
START = 0x8801
STOP = 0x8802
SHOW = 0x8807
POINTER_DOWN = 0x880A
POINTER_UP = 0x880B
POINTER_MOVE = 0x880C

# Addresses in UIEPExec.exe
WRITE_LOG = 0x12D2B0  # r0 = level, r1 = text
RUN_INSTRUCTION = 0x15F500  # r6 = instruction
CALL_FUNCTION = 0x161A24  # r5 = number of the built-in function
SEND_TO_MANAGER = 0x10D04C  # r0 = number of the message
STATE = 0x180D908


class Player:
    def __init__(self, needed=NEEDED):
        """Boots the unit until the player waits for an app. All programs that are not in needed are
        stopped then, which makes everything faster. None: all programs go on."""
        limit_memory(8)
        started = time.time()
        self.log = []  # (unit time, level, text) of everything the player logs
        self.instructions = collections.Counter()
        self.functions = collections.Counter()
        self.sent = []  # numbers of the messages to UIEPMng.exe

        self.unit = Unit(None, verbose=False)
        gfx.install(self.unit)
        self.unit.graphics.flash_io = self.unit.flash.io
        self.unit.freeze = ('RadioApp', 'navicore')
        self.unit.allow = lambda path, args: 'io-pkt' not in path
        start_boot(self.unit)
        self.unit.run(90, until=self.find_process)
        self.proc = self.find_process()
        assert self.proc, 'player did not come up: ' + str(self.unit.why)
        self.run(1.0, pc_seconds=20)
        if needed:
            self.stop_programs_except(needed)
        self.queue = next(
            queue
            for queue in self.unit.message_queues.values()
            if any(receiver[0].proc is self.proc for receiver in queue.receivers)
        )
        self.boot_time = time.time() - started
        self.boot_log_lines = len(self.unit.log)

        self.listen(WRITE_LOG, self.on_log, 0, 1)
        self.listen(RUN_INSTRUCTION, self.on_instruction, 6)
        self.listen(CALL_FUNCTION, self.on_function, 5)
        self.listen(SEND_TO_MANAGER, self.sent.append, 0)

    def find_process(self):
        for proc in self.unit.procs.values():
            if proc.name == 'UIEPExec.exe' and len(proc.threads) >= 5:
                return proc
        return None

    def stop_programs_except(self, needed):
        for proc in self.unit.procs.values():
            if proc.name not in needed and proc.exit_reason is None:
                for thread in proc.threads.values():
                    if thread.state == 'READY':
                        thread.state = 'STOPPED'
                    thread.prio = -1

    def listen(self, address, callback, *registers):
        """Calls callback whenever the player runs the instruction at address. Its arguments are the
        values of the registers, given by number: 0 for r0."""

        def on_code(emulator, *_):
            callback(*[emulator.reg_read(UC_ARM_REG_R0 + number) for number in registers])

        self.proc.uc.hook_add(UC_HOOK_CODE, on_code, begin=address, end=address)
        # Code that ran before was translated without the hook.
        self.proc.uc.ctl_flush_tb()

    def on_log(self, level, address):
        self.log.append((self.now(), level, self.text(address)))

    def on_instruction(self, instruction):
        self.instructions[instruction] += 1

    def on_function(self, function):
        self.functions[function] += 1

    def text(self, address):
        """Reads a text object of the player: at +8 a pointer to (length << 8), then UTF-16."""
        try:
            pointer = self.proc.read32(address + 8)
            if not pointer:
                return ''
            length = min(self.proc.read32(pointer) >> 8, 4000)
            return self.proc.read(pointer + 4, 2 * length).decode('utf-16-le', 'replace')
        except Exception as error:
            return '<%s>' % error

    def now(self):
        """Unit time in seconds."""
        return (self.unit.time_ns - self.unit.start_ns) / 1e9

    def run(self, seconds, pc_seconds=60):
        """Lets the unit run, at most pc_seconds on the PC. Returns why it stopped."""
        return self.unit.run(pc_seconds, unit_seconds=self.now() + seconds)

    def send(self, number, content=b''):
        """Sends the player a message as UIEPMng.exe would."""
        message = bytearray(0x200)
        struct.pack_into('<HHH', message, 4, PLAYER, MANAGER, number)
        message[0x10 : 0x10 + len(content)] = content
        self.unit.mq_send(self.proc, self.proc.threads[2], self.queue, bytes(message), 1)

    def add_file(self, name, content):
        """Puts a file into the app's folder, in memory only."""
        folder = APP_FOLDER
        while folder:
            self.unit.dirs.add(folder)
            folder = folder.rpartition('/')[0]
        self.unit.files[APP_FOLDER + '/' + name] = bytes(content)

    def start(self, app, seconds=1.0):
        """Starts an app, the content of a .ujbc file. None: there is no file."""
        if app is not None:
            self.add_file('main.ujbc', app)
        self.send(START)
        return self.run(seconds)

    def stop(self, seconds=0.3):
        self.send(STOP)
        return self.run(seconds)

    def down(self, x, y):
        self.send(POINTER_DOWN, pack32(x, y))

    def move(self, x, y):
        self.send(POINTER_MOVE, pack32(x, y))

    def up(self, x, y):
        self.send(POINTER_UP, pack32(x, y))

    def tap(self, x, y, hold=0.1, after=0.3):
        self.down(x, y)
        self.run(hold)
        self.up(x, y)
        self.run(after)

    def state(self):
        return self.proc.read32(STATE)

    def errors(self):
        """The error lines of the player's log (levels 1 to 4)."""
        return [line for line in self.log if 1 <= line[1] <= 4]

    def traces(self):
        """What the app wrote with "trace"."""
        return [text.split('TRACE: ', 1)[1] for _, _, text in self.log if 'TRACE: ' in text]

    def unit_log(self):
        """What all programs have logged since the player was ready."""
        return self.unit.log[self.boot_log_lines :]


def main():
    app = EMPTY_APP
    if len(sys.argv) > 1:
        with open(sys.argv[1], 'rb') as file:
            app = file.read()
    player = Player()
    print('boot %.1f s, unit time %.2f' % (player.boot_time, player.now()))
    started = time.time()
    why = player.start(app)
    print(why, '%.1f s' % (time.time() - started))
    player.run(1)
    for line in player.log:
        print('%8.3f %s %s' % line)
    for line in player.unit_log():
        print('%8.3f %s/%d %s' % line)
    print('player state', player.state(), dict(player.instructions))


if __name__ == '__main__':
    main()
