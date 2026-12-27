"""The emulated unit, controlled from the PC: copies files, runs commands, takes pictures.

    python pclink.py [full] [show] [stay] ["command" | "push pcfile unitfile"]...

full   with every file of the unit, not only a shell and a few tools
show   with a PC window for the picture
stay   keeps the unit running and asks for more commands

As a module:
    unit = Unit(full=True)
    unit.push('guest/speed', '/dev/shmem/speed')
    print(unit.run('/dev/shmem/speed'))
    data = unit.pull('/dev/shmem/x')
    unit.stop()

guest/pclink.c is the other side. Both share a piece of memory at address SHARED."""

import os
import pathlib
import struct
import subprocess
import sys
import time

# run.py reads these when it is imported
os.environ.setdefault('TAG', '_link')
os.environ.setdefault('PORT', '3395')
import run
from guestmem import SHARED, GuestMemory

# Layout of the shared memory, see struct link in guest/pclink.c
MAGIC = 0x4B4E494C
STATE = SHARED + 4
JOB = SHARED + 8  # then the size, the result and the name
SIZE = SHARED + 12
DATA = SHARED + 4096
MAX_DATA = (28 << 20) - 4096

FREE, REQUEST, DONE = range(3)
PUSH, PULL, RUN = 1, 2, 3

SMALL_SET = [
    'libc.so.3',
    'libcam.so.2',
    'cam-disk.so',
    'io-blk.so',
    'fs-qnx4.so',
    'devb-ram',
    'dinit',
    'mount',
    'waitfor',
    'pipe',
    'slogger',
    'mq',
    'mkdir',
    'sleep',
    'cp',
    'rm',
    'on',
    'slay',
    'sloginfo',
    'grep',
    'ksh',
    'ls',
    'cat',
    'uname',
    'pidin',
]


class Unit:
    def __init__(self, full=False, show=False, extra_script=''):
        """Boots the unit and waits until pclink answers. extra_script runs before that."""
        if show:
            os.environ['SHOW'] = 'gtk'
        run.build_startup()
        script = (run.HERE / 'tests/base.sh').read_text() + extra_script + '\n/guest/pclink\n'
        if full:
            files = run.all_files()
        else:
            files = run.boot_files(SMALL_SET)
            files.append(run.program_file('bin/sh', run.UNIT_BOOT / 'ksh'))
        files += run.guest_programs()
        files.append(run.script_file(script))
        files += run.replacement_files()
        run.write_image(files, run.run_shell_script())

        self.log = open(run.LOGS / 'pclink_serial.log', 'wb')
        start = time.time()
        self.process = subprocess.Popen(
            run.qemu_command(), stdin=subprocess.PIPE, stdout=self.log, stderr=subprocess.STDOUT
        )
        while not self.is_ready():
            if time.time() - start >= 60:
                self.stop()
                raise SystemExit('the unit did not answer')
            time.sleep(0.2)
        self.boot_seconds = time.time() - start

    def is_ready(self):
        """Has pclink started in the unit? Then the memory can be used, too."""
        try:
            self.memory = GuestMemory(self.process.pid, run.RAM)
            return self.memory.read(SHARED, 8) == struct.pack('<II', MAGIC, FREE)
        except (KeyError, OSError):
            return False

    def request(self, job, name, data=b'', wait=60):
        """Gives pclink a job. Returns its result and the data it sends back."""
        memory = self.memory
        if len(data) > MAX_DATA:
            raise ValueError('file too big for one step (28 MB)')
        if data:
            memory.write(DATA, data)
        memory.write(JOB, struct.pack('<III', job, len(data), 0) + name.encode() + b'\0')
        memory.write(STATE, struct.pack('<I', REQUEST))
        start = time.time()
        while struct.unpack('<I', memory.read(STATE, 4))[0] != DONE:
            if time.time() - start > wait:
                raise TimeoutError(name)
            time.sleep(0.002)
        size, result = struct.unpack('<Ii', memory.read(SIZE, 8))
        answer = memory.read(DATA, size) if job != PUSH and size else b''
        memory.write(STATE, struct.pack('<I', FREE))
        return result, answer

    def push(self, pc_file, unit_file):
        """Copies a file into the unit. Returns its size."""
        data = pathlib.Path(pc_file).read_bytes()
        written, _ = self.request(PUSH, unit_file, data)
        assert written == len(data), written
        return written

    def pull(self, unit_file):
        """Returns the contents of a file in the unit."""
        _, data = self.request(PULL, unit_file)
        return data

    def run(self, command, wait=60):
        """Runs a shell command in the unit. Returns what it prints."""
        redirected = '( %s ) > /dev/shmem/pclink.out 2>&1' % command
        _, output = self.request(RUN, redirected, wait=wait)
        return output.decode('latin1')

    def picture(self, file):
        path = run.qemu_path(pathlib.Path(file).resolve())
        run.monitor('screendump "%s" -f png' % path, 0.4)

    def stop(self):
        self.process.kill()
        self.process.wait()
        self.log.close()


def prompt(unit):
    """Asks for commands until "exit"."""
    while True:
        try:
            command = input('unit# ')
        except EOFError:
            return
        if command in ('exit', 'quit'):
            return
        words = command.split()
        if not words:
            continue
        try:
            print(unit.push(words[1], words[2]) if words[0] == 'push' else unit.run(command))
        except (TimeoutError, OSError, AssertionError) as e:
            print('no answer:', e)


def main():
    options = ('full', 'show', 'stay')
    args = sys.argv[1:]
    commands = [arg for arg in args if arg not in options]
    unit = Unit('full' in args, 'show' in args)
    try:
        print('unit ready after %.1f s' % unit.boot_seconds)
        for command in commands:
            words = command.split()
            if words[0] == 'push':
                start = time.time()
                size = unit.push(words[1], words[2])
                print('push %s: %d bytes in %.3f s' % (words[1], size, time.time() - start))
            else:
                print('# ' + command)
                print(unit.run(command))
        if 'stay' in args:
            prompt(unit)
    finally:
        unit.stop()


if __name__ == '__main__':
    main()
