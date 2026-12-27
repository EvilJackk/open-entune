"""The emulated unit with the data of one real truck, for run_unit.py -truck <folder>.

Files, saved settings and memory come from an unpacked full copy (docs/full-copy.md), which is only
read. New and changed files live in the memory of the PC.

PRIVATE: pictures and trace of such a run show data of the owner. They go into the folder private.
"""

import datetime
import glob
import mmap
import os
import re
import struct

from unicorn import UC_HOOK_CODE

import qnx
from entune_config import have
from qnx_process import library_call_hook
from unit import KEPT_RAM, KEPT_RAM_SIZE, UNIT_FILES, Unit

# Partitions of the unit's storage, where the unit mounts them
PARTITIONS = {
    't177': '/',
    't177.2': '/fs/sd0/p3',
    't177.3': '/fs/sd0/p4',
    't177.4': '/fs/sd0/p5',
    't177.5': '/fs/sd0/p6',
    't177.6': '/fs/sd0/p7',
}

# Function of libGpsClk.so that asks for the time of the GPS receiver
GPS_FUNCTION = '_Z19ClockGPS_GetGPSTimeP15TG_GPS_RET_PRAM'
# The GPS receiver and the phone status answer from this unit time on (nanoseconds).
ANSWERS_FROM = 9 * 10**9

# UTC time at which the shared memory of the truck was copied
COPY_TIME = have('copy_time')

LARGE_FILE = 1 << 20


def private():
    """Makes the output folder and goes there.

    The environment variable OUT names a subfolder, so that several runs can go on at once.
    """
    folder = (qnx.HERE + '/private/' + os.environ.get('OUT', '')).rstrip('/')
    os.makedirs(folder, exist_ok=True)
    os.chdir(folder)
    if not os.path.exists('PRIVATE_NOTE.txt'):
        with open('PRIVATE_NOTE.txt', 'w') as note:
            note.write(
                'PRIVATE. Everything in this folder was made with the data of a real truck '
                '(names, numbers, places may be visible).\n'
                'Do not publish it, do not copy it into reports.\n'
            )


def bcd(number):
    return number // 10 * 16 + number % 10


class TruckUnit(Unit):
    overlay = True

    def __init__(self, folder, log=None, verbose=True):
        super().__init__(log, verbose)
        self.time_ns = self.start_ns = 3 * 10**9
        self.copy_folder = folder.replace('\\', '/').rstrip('/')
        # Paths deleted or renamed by the unit
        self.gone = set()
        # Large files, mapped into memory
        self.large_files = {}

        unit_files = ('/', UNIT_FILES + '/files')
        self.mounts.remove(unit_files)
        for partition, path in PARTITIONS.items():
            partition_folder = self.copy_folder + '/files/' + partition
            if os.path.isdir(partition_folder):
                self.mounts.append((path, partition_folder))
        self.mounts.append(unit_files)
        self.dirs |= set(PARTITIONS.values())
        # A link of the real unit that is not in the file lists
        self.links['/fs/backup'] = '/fs/sd0/p3/sys/srid'
        self.fill_kept_ram()

        # Time of the GPS receiver: fixed start time, and the unit time of the first answer
        self.gps_start = None
        self.gps_first_answer = None

        # The driver's clock: difference to GPS time, whether vehicle.exe waits for an answer, and
        # the minute of the last answer
        self.user_clock_offset = None
        self.user_clock_due = False
        self.user_clock_minute = None
        self.vehicle = None
        self.phone_answered = False

        if os.environ.get('UNIT_MSG'):
            self.trace_messages(os.environ['UNIT_MSG'])

    def trace_messages(self, receivers):
        """Writes messages between the unit's programs into the trace, to find faults.

        receivers: the variable UNIT_MSG, hexadecimal numbers of receivers with commas, or 'all'.
        """
        wanted = None
        if receivers != 'all':
            wanted = {int(number, 16) for number in receivers.split(',')}

        def on_send(proc, thread, args):
            receiver = args[0] & 0xFFFF
            if wanted is not None and receiver not in wanted:
                return
            try:
                data = proc.read(args[2], min(args[1] & 0xFFFF, 200))
                self.trace_line(
                    'MSG %s/%d to %#x: %s' % (proc.name, thread.tid, receiver, data.hex())
                )
            except Exception:
                pass

        self.library_hooks.append(library_call_hook('libacua.so', '_sys_SndMsg', on_send))

    def fill_kept_ram(self):
        """Saved settings, start marks (0x9fe1de00) and the DRAM backup"""
        blob = self.phys_blocks[0][2]
        total = 0
        for path in sorted(glob.glob(self.copy_folder + '/ram/phys_9*.bin')):
            addr = int(re.search(r'phys_(\w+)\.bin', path).group(1), 16)
            if KEPT_RAM <= addr < KEPT_RAM + KEPT_RAM_SIZE:
                with open(path, 'rb') as file:
                    data = file.read()
                blob.mem[addr - KEPT_RAM : addr - KEPT_RAM + len(data)] = data
                total += len(data)
        text = '%d KB of kept memory (settings, start marks) filled from the copy' % (total >> 10)
        self.note('TRUCK', text)

    def gps(self, when=None):
        """Answers for the GPS receiver with the PC's clock, or from a start time on (UTC)."""
        if when:
            self.gps_start = datetime.datetime.strptime(when, '%Y-%m-%d %H:%M')
        setattr(self.graphics, GPS_FUNCTION, self.answer_gps)
        self.stub_filters['libGpsClk.so'] = lambda func: func == GPS_FUNCTION
        source = when + ' UTC at the start' if when else 'clock of the PC'
        self.note('STAND-IN', 'time of the GPS receiver: ' + source)
        self.answer_user_clock()

    def gps_time(self):
        if not self.gps_start:
            return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        first = self.start_ns if self.gps_first_answer is None else self.gps_first_answer
        return self.gps_start + datetime.timedelta(seconds=(self.time_ns - first) / 1e9)

    def answer_gps(self, proc, thread, result, *_):
        if self.time_ns - self.start_ns < ANSWERS_FROM:
            return 0
        if self.gps_first_answer is None:
            self.gps_first_answer = self.time_ns
        now = self.gps_time()
        fields = (now.year % 100, now.month, now.day, now.hour, now.minute, now.second)
        data = b'\0' * 5 + b'\xa4' + bytes(bcd(field) for field in fields) + b'\0' * 4
        proc.write(result, data)
        return 1

    def answer_user_clock(self):
        """Answers for the system controller chip, which keeps the clock setting of the driver.

        vehicle.exe asks for it with bus message 25 9f c1 and gets the answer d1. The first value
        is the last answer in the copy of the truck's shared memory.
        """
        path = self.copy_folder + '/shm/shm_tmp_SHM_USERTIME_DATA.bin'
        if not os.path.exists(path) or not COPY_TIME:
            return
        with open(path, 'rb') as file:
            data = file.read(10)
        user_time = datetime.datetime(data[0] | data[1] << 8, *data[2:7])
        copy_time = datetime.datetime.strptime(COPY_TIME, '%Y-%m-%d %H:%M:%S')
        self.user_clock_offset = user_time - copy_time
        self.library_hooks.append(library_call_hook('libacua.so', '_sys_SndMsg', self.on_bus_send))
        self.library_hooks.append(self.hook_vehicle_clock)

    def on_bus_send(self, proc, thread, args):
        """vehicle.exe sends a message to the chip."""
        if proc.name != 'vehicle.exe' or args[0] & 0xFFFF != 0x3AB:
            return
        data = proc.read(args[2] + 0x18, 16)
        if data[:3] == b'\x25\x9f\xc1':
            self.user_clock_due = True
            self.note(
                'STAND-IN',
                "the driver's own clock (kept by the system controller chip): "
                "answered by us with the truck's value",
            )
        elif data[:3] == b'\x25\x9f\xc0':
            # The driver sets the clock.
            new = datetime.datetime(data[8] << 8 | data[9], *data[10:15])
            self.user_clock_offset = new - self.gps_time()
            self.user_clock_due = True

    def hook_vehicle_clock(self, proc, name, base, elf):
        if proc.name == 'vehicle.exe' and name == 'libacua.so' and not self.vehicle:
            self.vehicle = proc
            proc.uc.hook_add(UC_HOOK_CODE, self.on_vehicle_clock, begin=0x1077C0, end=0x1077C0)

    def on_vehicle_clock(self, _uc, _addr, _size, _data):
        """The clock thread of vehicle.exe has received its message of every second.

        Once a minute, and when it has asked, the message is replaced by the answer of the chip.
        """
        proc = self.vehicle
        now = self.gps_time() + self.user_clock_offset
        if not self.phone_answered and self.time_ns - self.start_ns > ANSWERS_FROM:
            self.phone_answered = True
            self.graphics.post(0x8D5, 0xB024, b'\0' * 0x40)
            self.note(
                'STAND-IN',
                'Bluetooth: message 0xb024 "no phone connected" to kingdom.exe '
                '(bluetooth.exe has no Bluetooth chip here and never sends it)',
            )
        new_minute = self.user_clock_minute is not None and now.minute != self.user_clock_minute
        if not self.user_clock_due and not new_minute:
            return
        message = proc.stack_pointer() + 8
        if proc.read32(message) & 0xFFFF != 0xF044:
            return
        self.user_clock_due = False
        self.user_clock_minute = now.minute
        date = (now.year >> 8, now.year & 255, now.month, now.day)
        clock = (now.hour, now.minute, now.second)
        proc.write(message, struct.pack('<HH', 0xAB05, 0x1C))
        proc.write(message + 0xC, b'\x9f\x31\xd1\0\x09\0\0\0' + bytes(date + clock + (0, 1)))

    def data(self, path):
        if path in self.files:
            return self.files[path]
        if path in self.gone:
            return None
        host_path = self.host(path)
        if (
            not host_path
            or not os.path.isfile(host_path)
            or os.path.getsize(host_path) <= LARGE_FILE
        ):
            return super().data(path)
        if host_path not in self.large_files:
            handle = os.open(host_path, os.O_RDONLY | os.O_BINARY)
            self.large_files[host_path] = mmap.mmap(handle, 0, access=mmap.ACCESS_READ)
        return self.large_files[host_path]

    def isdir(self, path):
        return path not in self.gone and super().isdir(path)

    def listdir(self, path):
        folder = path.rstrip('/') + '/'
        return [
            name
            for name in super().listdir(path)
            if folder + name not in self.gone or folder + name in self.files
        ]
