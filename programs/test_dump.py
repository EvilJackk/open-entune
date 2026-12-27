"""Tests dump, which copies the unit's storage and memory to the USB drive.

It runs with the unit's real libacua.so in the truck of emu_truck.py, with the made-up storage of
emu_storage.py and a USB drive that can be slow, full, pulled or faulty. Every copy is unpacked
again with unpack/unpack_dump.py.

    python test_dump.py [part of a case name]
    python test_dump.py full       the real list with the whole 3.9 GB storage, takes some minutes
    python test_dump.py speed      how much work the program has with each kind of content

Environment variables: DUMP = another program than out/dump, JOBS = cases at the same time. For
"full": WRITE = speed of the USB drive in MB/s, PULL = the drive is pulled once, at this write.
"""

import contextlib
import io
import os
import random
import re
import struct
import sys
import tempfile
import time
from collections import namedtuple

os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, '../unpack')
import unpack_dump
from emu import (
    CREATE,
    DELETE,
    EIO,
    ENOENT,
    ENOSPC,
    EOVERFLOW,
    LARGE_FILE,
    LIBC,
    PROT_READ,
    READ,
    SCREEN,
    TRUNCATE,
    WRITE,
    Failure,
    parse_open,
    requested_size,
)
from elf import Elf  # found by way of emu.py
from emu_lib import LIBRARIES, MAP_FIXED, MAP_PHYSICAL, SEMAPHORE, Mapping
from emu_storage import (
    BOOT_FLASH,
    BOOT_FLASH_SIZE,
    SECTOR,
    Device,
    FileOnDisk,
    boot_flash_content,
    example_disk,
    made_up,
    memory_content,
    programs,
)
from emu_truck import (
    HISTORY,
    LOG_MARKER,
    MESSAGE_AREA,
    SECRET,
    TEXT_AREA,
    TEXT_AREA_USED,
    TEXT_LOCK,
    TruckWithCamera,
    after_press,
    refuse,
    run_in_truck,
    without,
)
from entune_config import have
from testing import find_cases, missing_texts, run_cases, wrong_exit
from unicorn import UC_HOOK_BLOCK, UC_HOOK_CODE, UC_PROT_READ, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
)

PROGRAM = os.environ.get('DUMP', 'out/dump')
CRASH_SIGNALS, ALARM_SIGNAL = (4, 5, 6, 7, 8, 10, 11, 12), 14
READ_BOOT_FLASH = '_Z17FromDrv_ReadAdr_2jiPh'  # the function of libacua.so

DRIVE = '/fs/U0/'
REPORT, LIST, COPY = DRIVE + 'report1.txt', DRIVE + 'list.txt', DRIVE + 'copy/'
ARGUMENTS = (REPORT, LIST, DRIVE + 'copy')
REAL_LIST = 'usb/dump/list.txt'

PART = 16 << 20  # a storage device is copied in parts of this size
PART_SECTORS = PART // SECTOR
BLOCK = 65536
DISK, DISK_SECTORS = '/dev/sd0', 7684096  # the unit's internal storage
MEMORY = range(0x80000000, 0xC0000000)

# The messages dump shows
STARTS = 'Full copy to USB. Stay parked, leave the truck on. Press OK.'
GOES_ON = 'Going on with the copy. Stay parked, leave the truck on. Press OK.'
ESTIMATE = 'Copying: about N minutes. Press OK and wait for the beep.'
FINISHED = 'Copy finished. Press OK, then unplug the USB drive.'
WITH_GAPS = 'Copy ended with gaps, see report. Press OK, then unplug.'
DRIVE_FULL = 'The USB drive is full. Press OK, then unplug it.'
LONGEST_TEXT = 71  # characters

# Exit codes of dump
OK, WRONG_ARGUMENTS, NO_LIST, NO_DRIVE, NO_LOW_PRIORITY = 0, 2, 3, 5, 6
NOT_READY, NO_SPACE, GAPS, CRASHED, TIME_LIMIT = 10, 30, 33, 90, 91

NOT_FOUND, REFUSED = ENOENT, 0xFFFFFFFF  # errors of a piece in a box


# Lines for the list of what to copy


def disk(first, last, sectors=DISK_SECTORS):
    """Copy these parts of the internal storage."""
    return 'dev disk %s %d %d %d 60\n' % (DISK, sectors, first, last)


def box(name, *lines):
    """Copy several small things into one item."""
    return '\n'.join(['box ' + name, *lines, 'end\n'])


COPY_BOOT_FLASH = box('nor', 'nor %x %x' % (BOOT_FLASH, BOOT_FLASH_SIZE))
CHECK_BOOT_FLASH = 'check nor\n'


class DumpTruck(TruckWithCamera):
    drive = DRIVE
    owner = 'OK ' * 40
    sleep_factor = 1
    busy = False

    devices = {}  # path -> Device
    write_speed = 8e6  # of the USB drive, in bytes per second
    drive_size = None  # bytes: more do not fit on the USB drive
    pulled_at_write = None  # the drive is pulled at the write with this number (1 = first)
    pulled_at_sync = None
    misread_once = ()  # names of files on the drive that are read wrong the first time
    # The unit writes to its own storage while it is copied: a list of (part, numbers of blocks in
    # it) that change as soon as the next part is read
    changes = ()
    flash_fails_at = None  # reading the boot flash fails from the call with this number on
    flash_hangs_at = None  # the unit does not answer this call
    folder_on_pc = None  # large files of the drive are kept here instead of in memory

    DEVICE_SPEED, DRIVE_READ_SPEED = 30e6, 20e6

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.drive_writes = self.syncs = 0
        self.wrong_opens = []
        self.already_misread = set()
        self.already_changed = set()
        self.boot_flash = boot_flash_content()
        self.flash_reads = []  # (address, size, priority)
        self.flash_watched = False
        self.after(100, self.write_private_line)

    def write_private_line(self):
        self.write_log(9, 'REL     200 [name] ' + SECRET.decode())
        self.after(500, self.write_private_line)

    def call_clock_time(self, clock, new, old, *_):
        """Looking at the clock takes 2 microseconds here, not the millisecond of the other tests:
        this program looks very often."""
        self.time += 2000
        self.run_events(self.time)
        if old:
            self.write(old, struct.pack('<Q', self.time))
        self.check_time_limit()

    def transfer(self, size, bytes_per_second):
        """Reading or writing takes its time."""
        self.time += int(size / bytes_per_second * 1e9)
        self.check_time_limit()

    # Files and devices

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path
        if not self.on_drive(path):
            self._check_only_reads(request)
        if path in self.devices:
            assert request.flags & 3 == READ, 'device opened for more than reading'
            self.connections[connection] = {
                'device': self.devices[path],
                'position': 0,
                'large': bool(request.flags & LARGE_FILE),
            }
            return 0, b''
        in_other_folder = path.count('/') > DRIVE.count('/') and not path.startswith(COPY)
        if self.on_drive(path) and request.flags & CREATE and in_other_folder:
            return Failure(ENOENT)
        return super().answer_open(connection, message)

    def _check_only_reads(self, request):
        shared = request.file_type == SEMAPHORE or request.path.startswith(
            ('/dev/name/', '/dev/shmem', '/tmp/SHM')
        )
        if request.flags & (WRITE | CREATE | TRUNCATE) and not shared:
            self.wrong_opens.append((request.path, hex(request.flags)))
        if request.subtype == DELETE:
            self.wrong_opens.append((request.path, 'delete'))

    def answer_seek(self, connection, message):
        target = self.connections.get(connection, {})
        if 'device' not in target:
            return super().answer_seek(connection, message)
        assert struct.unpack_from('<H', message, 4)[0] == 0, 'position is not from the start'
        target['position'] = struct.unpack_from('<q', message, 8)[0]
        return 0, struct.pack('<Q', target['position'])

    def answer_read(self, connection, message):
        target = self.connections.get(connection, {})
        if 'device' in target:
            return self._read_device(target, requested_size(message))
        position = target.get('position')
        answer = super().answer_read(connection, message)
        path = self.path_of(connection)
        if isinstance(answer, Failure) or not self.on_drive(path):
            return answer
        size, content = answer
        self.transfer(size, self.DRIVE_READ_SPEED)
        name = path.rsplit('/', 1)[1]
        if name in self.misread_once and name not in self.already_misread and position == BLOCK:
            self.already_misread.add(name)
            content = content[:100] + bytes([content[100] ^ 4]) + content[101:]
        return size, content

    def _read_device(self, target, size):
        device, position = target['device'], target['position']
        if position >= 1 << 31 and not target['large']:
            return Failure(EOVERFLOW)
        if device.is_bad(position, size):
            self.takes(20)
            return Failure(EIO)
        content = device.read(position, size)
        target['position'] += len(content)
        device.reads += 1
        self.transfer(len(content), self.DEVICE_SPEED)
        for part, blocks in self.changes:
            if part not in self.already_changed and position >= (part + 1) * PART:
                self.already_changed.add(part)
                for block in blocks:
                    new = made_up(b'new%d %d' % (part, block), BLOCK)
                    device.changed[part * PART // BLOCK + block] = new
        return len(content), content

    def answer_write(self, connection, message):
        path = self.path_of(connection)
        if not self.on_drive(path):
            target = self.connections.get(connection)
            assert connection in SCREEN or 'semaphore' in target, 'write to %r' % target
            return super().answer_write(connection, message)
        self.drive_writes += 1
        if self.drive_writes == self.pulled_at_write:
            self.unplug()
        if self.unplugged:
            return Failure(EIO)
        size = requested_size(message)
        if self.drive_size is not None and self.used_on_drive() + size > self.drive_size:
            return Failure(ENOSPC)
        if isinstance(self.files[path], bytes):
            self.files[path] = self._growing_file(path)
        file = self.connections[connection]
        assert file['position'] == len(self.files[path]), 'writes in the middle of a file'
        self.files[path] += message[16 : 16 + size]
        file['position'] += size
        self.transfer(size, self.write_speed)
        return size, b''

    def _growing_file(self, path):
        if self.folder_on_pc and path.endswith('.prt'):
            return FileOnDisk(self.folder_on_pc)
        return bytearray(self.files[path])

    def files_on_drive(self):
        return {path: self.files[path] for path in self.files if self.on_drive(path)}

    def used_on_drive(self):
        return sum(len(content) for content in self.files_on_drive().values())

    def answer_sync(self, connection, message):
        self.syncs += 1
        if self.syncs == self.pulled_at_sync:
            self.unplug()
        if self.unplugged:
            return Failure(EIO)
        self.time += 30 * 10**6
        return super().answer_sync(connection, message)

    # Memory

    def answer_map(self, connection, message):
        size, protection, flags, file = struct.unpack_from('<QIIi', message, 16)
        address = struct.unpack_from('<Q', message, 48)[0]
        if flags & MAP_PHYSICAL and file < 0 and not flags & MAP_FIXED:
            if protection & 0x700 == PROT_READ:
                assert address in MEMORY, 'mapped a device: %x' % address
                if not self._is_simulated(address):
                    return self._map_made_up_memory(address, size, flags, protection)
            else:
                # The unit's library itself maps the message history, which it also writes
                assert HISTORY <= address < HISTORY + 0x10000, 'mapped to write: %x' % address
        answer = super().answer_map(connection, message)
        self._watch_boot_flash()
        return answer

    def _is_simulated(self, address):
        """The truck keeps the log, the history and the tap recorder in memory."""
        return any(
            start <= address < start + memory.size for start, memory in self.physical.items()
        )

    def _map_made_up_memory(self, address, size, flags, protection):
        place, size = self.new_mapping(size)
        self.uc.mem_map(place, size, UC_PROT_READ)
        self.write(place, memory_content(address, size))
        self.mappings.append(Mapping(hex(address), place, size, address, flags, protection))
        self.time += size // 50
        return 0, struct.pack('<QQQ', size, 0, place)

    def answer_unmap(self, connection, message):
        """Here memory that the program gives back is really gone, to see if it forgets some."""
        address, size = struct.unpack_from('<QQ', message, 8)
        if struct.unpack_from('<H', message, 2)[0] == 0:
            start, end = address & ~0xFFF, (address + size + 0xFFF) & ~0xFFF
            with contextlib.suppress(UcError):
                self.uc.mem_unmap(start, end - start)
        return super().answer_unmap(connection, message)

    # The boot flash. The program reads it with a function of libacua.so, which is replaced here.

    def _watch_boot_flash(self):
        library = next((m for m in self.mappings if m.name.endswith('libacua.so')), None)
        if self.flash_watched or not library:
            return
        self.flash_watched = True
        function = Elf(LIBRARIES + 'libacua.so').exports()[READ_BOOT_FLASH][0]
        place = library.address - library.offset + function
        self.uc.hook_add(UC_HOOK_CODE, self._read_boot_flash, begin=place, end=place)

    def _read_boot_flash(self, uc, *_):
        registers = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2)
        address, size, buffer = (uc.reg_read(register) for register in registers)
        self.flash_reads.append((address, size, self.priority))
        assert BOOT_FLASH <= address and address + size <= BOOT_FLASH + BOOT_FLASH_SIZE
        if len(self.flash_reads) == self.flash_hangs_at:
            self.stop('exit %d' % TIME_LIMIT, 'its time limit ended it')
            return
        if self.flash_fails_at and len(self.flash_reads) >= self.flash_fails_at:
            result = -38
        else:
            result = 0
            start = address - BOOT_FLASH
            self.write(buffer, self.boot_flash[start : start + size])
            self.time += 5 * 10**6
        uc.reg_write(UC_ARM_REG_R0, result & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))


def run(what_to_copy=None, files=None, truck=DumpTruck, arguments=ARGUMENTS, **options):
    """Runs dump with this list, or with the files an earlier run left on the drive."""
    files = dict(files or {})
    if what_to_copy is not None:
        files[LIST] = what_to_copy.encode()
    options = {'devices': {DISK: Device(DISK_SECTORS)}, 'seconds': 600, **options}
    return run_in_truck(truck, PROGRAM, list(arguments), files=files, **options)


def report_of(truck):
    return bytes(truck.files.get(REPORT, b'')).decode('latin1')


# Checks. Each returns a list of problems.


def check(truck, exit_code, messages=None):
    """What has to be right after every run. messages: all that were shown, None = not checked."""
    problems = wrong_exit(truck, exit_code) + truck.mistakes
    shown = [message.text for message in truck.shown]
    if messages is not None:
        if [re.sub(r'\d+ min', 'N min', text) for text in shown] != messages:
            problems.append('messages shown: %s' % shown)
    if any(len(text) > LONGEST_TEXT for text in shown):
        problems.append('message too long')
    problems += ['opened for writing: %s %s' % request for request in truck.wrong_opens]
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    if truck.semaphores.get(TEXT_LOCK, 1) != 1:
        problems.append('text lock left closed')
    if 'SECRET' in report_of(truck):
        problems.append('private text in the report')
    if any(priority != 50 for _, _, priority in truck.flash_reads):
        problems.append('boot flash read at the wrong priority')
    return problems


def newest_parts(truck, item):
    """Unpacks all parts of an item. Returns the last copy of each, number -> (header, content),
    and the files that cannot be unpacked."""
    parts, damaged = {}, []
    with tempfile.TemporaryDirectory(prefix='dump_') as folder:
        file_on_pc = os.path.join(folder, 'part')
        for path, content in truck.files.items():
            if not (path.startswith(COPY + item + '_') and path.endswith('.prt')):
                continue
            with open(file_on_pc, 'wb') as file:
                file.write(content)
            error, header, unpacked = unpack_dump.read_part(file_on_pc)
            if error:
                damaged.append('%s: %s' % (path, error))
                continue
            number = header['no']
            if number not in parts or parts[number][0]['pas'] < header['pas']:
                parts[number] = (header, unpacked)
    return parts, damaged


def check_parts(truck, item, device, numbers):
    """These parts are on the drive and are the same as on the device."""
    parts, problems = newest_parts(truck, item)
    for number in numbers:
        if number not in parts:
            problems.append('%s part %d missing' % (item, number))
            continue
        header, content = parts[number]
        start = number * PART
        size = min(PART, device.size - start)
        if (header['at'], header['len']) != (start, size) or content != device.read(start, size):
            problems.append('%s part %d has other content' % (item, number))
    return problems


Piece = namedtuple('Piece', 'kind name address error content')


def open_box(truck, item):
    """The pieces in a box, in the order of the list."""
    parts, _ = newest_parts(truck, item)
    content = b''.join(parts[number][1] for number in range(len(parts)))
    pieces = []
    position = 0
    while position < len(content):
        magic, kind, address, size, error, name = unpack_dump.BOX.unpack_from(content, position)
        assert magic == b'ENTBOX01', 'no piece at %d of box %s' % (position, item)
        position += unpack_dump.BOX.size
        name = name.split(b'\0')[0].decode()
        pieces.append(Piece(chr(kind), name, address, error, content[position : position + size]))
        position += size
    return pieces


def unpack_on_pc(truck, workers, without_item=None):
    """Runs unpack_dump.py on the whole copy.

    Returns True if it found no gaps, what it printed, and all files it made: path -> content.
    """
    with tempfile.TemporaryDirectory(prefix='dump_') as folder:
        source, target = os.path.join(folder, 'copy'), os.path.join(folder, 'unpacked')
        os.mkdir(source)
        for path, content in truck.files.items():
            name = path[len(COPY) :]
            if not path.startswith(COPY) or without_item and name.startswith(without_item + '_'):
                continue
            with open(os.path.join(source, name), 'wb') as file:
                file.write(content)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            complete = unpack_dump.main(source, target, workers=workers)
        unpacked = {}
        for path, _, names in os.walk(target):
            for name in names:
                full_name = os.path.join(path, name)
                with open(full_name, 'rb') as file:
                    key = os.path.relpath(full_name, target).replace(os.sep, '/')
                    unpacked[key] = file.read()
    return complete, printed.getvalue(), unpacked


# The cases. Each returns its problems and the report of the program.


def test_a_little_of_everything():
    devices = {DISK: Device(DISK_SECTORS), '/dev/ram0': Device(86016, seed=3, used=8)}
    truck = run(
        box('screen1', 'phys b0000000 300000', 'phys b2820000 177000')
        + 'start\n'
        + box('shm', 'shm /ARTMSG_MSGAREA', 'shm ENT_SHDATA_MISC', 'shm NOT_THERE')
        + box('ram', 'phys 9fe20000 172000', 'phys 9ffba000 1000')
        + 'dev tmp /dev/ram0 86016 0 99 5\n'
        + disk(46, 47)
        + disk(233, 234)
        + 'again tmp /dev/ram0 86016\n'
        + box('screen2', 'phys b0000000 300000')
        + 'check\n'
        + COPY_BOOT_FLASH
        + CHECK_BOOT_FLASH,
        devices=devices,
    )
    report = report_of(truck)
    problems = check(truck, OK, [STARTS, FINISHED])
    problems += check_parts(truck, 'tmp', devices['/dev/ram0'], range(3))
    problems += check_parts(truck, 'disk', devices[DISK], (46, 47, 233, 234))

    screens = [(piece.address, piece.error, piece.content) for piece in open_box(truck, 'screen1')]
    if screens != [
        (0xB0000000, 0, memory_content(0xB0000000, 0x300000)),
        (0xB2820000, 0, memory_content(0xB2820000, 0x177000)),
    ]:
        problems.append('the framebuffer is wrong')
    messages, texts, not_there = open_box(truck, 'shm')
    if (
        len(messages.content) < 0x20B000
        or (texts.kind, texts.name) != ('S', TEXT_AREA)
        or len(texts.content) < TEXT_AREA_USED
        or not_there.error != NOT_FOUND
    ):
        problems.append('shared memory is wrong')
    log, page = open_box(truck, 'ram')
    if (
        len(log.content) != 0x172000
        or log.content[LOG_MARKER : LOG_MARKER + 4] != b'\xe1' * 4
        or page.content != memory_content(0x9FFBA000, 0x1000)
    ):
        problems.append('memory is wrong')
    if open_box(truck, 'nor')[0].content != boot_flash_content():
        problems.append('boot flash is wrong')

    problems += missing_texts(report, ['RESULT: DONE (0)', ' 0 bad files'])
    if COPY + 'all_done' not in truck.files:
        problems.append('all_done is missing')
    return problems, report


def test_the_list_for_the_drive():
    """Every line is understood, and the PC script can unpack the copy."""
    with open(REAL_LIST) as file:
        real_list = file.read()
    lines = real_list.splitlines()
    problems = check_storage_lines(lines) + check_memory_lines(lines)
    if max(map(len, lines)) > 250:
        problems.append('line too long')

    # Only the first part of each line for the internal storage, and no second look at it
    small_list = re.sub(r'(dev disk .*? )(\d+) \d+ (\d+)\n', r'\1\2 \2 \3\n', real_list)
    small_list = small_list.replace('again disk %s %d\n' % (DISK, DISK_SECTORS), '')
    devices = memory_disks()
    devices[DISK] = Device(DISK_SECTORS, used=20)
    truck = run(small_list, devices=devices)
    report = report_of(truck)
    problems += check(truck, OK)
    if 'unknown line' in report:
        problems.append('unknown line')
    problems += check_parts(truck, 'tmpfs', devices['/dev/hd0'], range(6))
    problems += check_parts(truck, 'disk', devices[DISK], (46, 200, 185, 36, 0, 152, 48))
    memory = open_box(truck, 'ram')
    if len(memory) != 18 or any(piece.error for piece in memory):
        problems.append('%d memory areas' % len(memory))

    complete, printed, unpacked = unpack_on_pc(truck, workers=2, without_item='disk')
    if (
        not complete
        or 'screen1/layer_b0000000.png' not in unpacked
        or unpacked['tmpfs.img'] != devices['/dev/hd0'].read(0, devices['/dev/hd0'].size)
    ):
        problems.append('PC script: ' + printed)
    return problems, report


def memory_disks():
    return {
        '/dev/ram0': Device(86016, seed=3, used=4),
        '/dev/RAMDISK2': Device(4096, seed=4, used=9),
        '/dev/hd0': Device(180224, seed=5, used=2),
    }


def check_storage_lines(lines):
    """The lines for the internal storage cover all of it, once."""
    parts = []
    for line in lines:
        fields = line.split()
        if fields[:2] == ['dev', 'disk']:
            parts += range(int(fields[4]), int(fields[5]) + 1)
    if sorted(parts) != list(range((DISK_SECTORS + PART_SECTORS - 1) // PART_SECTORS)):
        return ['storage lines do not cover all parts once']
    return []


def check_memory_lines(lines):
    """Each page in the list is one that the unit's own programs map, as pidin showed it."""
    unit_files = have('unit_files')
    if not unit_files:
        print('not checked, it needs unit_files: the memory areas in list.txt', flush=True)
        return []
    in_use = []
    with open(unit_files + '/mem.txt', encoding='latin1') as file:
        for line in file:
            match = re.match(r'\s+/dev/mem\s+@\s*[0-9a-f]+ \(\s*([0-9a-f]+)\)\s+(\d+)([KM]?)', line)
            if match:
                start = int(match[1], 16)
                size = int(match[2]) * {'': 1, 'K': 1024, 'M': 1024**2}[match[3]]
                in_use.append(range(start, start + size))
    problems = []
    for line in lines:
        if line.startswith('phys '):
            start, size = (int(field, 16) for field in line.split()[1:3])
            pages = range(start, start + size, 4096)
            if not all(any(page in area for area in in_use) for page in pages):
                problems.append('%s: not all of it was in use' % line)
    return problems


def test_storage_larger_than_4_GB():
    sectors = 9000000
    device = Device(sectors, seed=9, used=70)
    truck = run(
        'start\n' + disk(127, 128, sectors) + disk(255, 257, sectors) + disk(274, 300, sectors),
        devices={DISK: device},
    )
    problems = check(truck, OK, [STARTS, FINISHED])
    problems += check_parts(truck, 'disk', device, (127, 128, 255, 256, 257, 274))
    return problems, report_of(truck)


def run_pulled(**pulled):
    """The drive is pulled during the first run. The second run has to complete the copy."""
    first = run(
        'start\n' + box('ram', 'phys b17c0000 1400000') + disk(46, 49) + 'check\n', **pulled
    )
    second = run(files=first.files_on_drive())
    problems = check(first, NO_DRIVE) + check(second, OK)
    problems += check_parts(second, 'disk', second.devices[DISK], range(46, 50))
    if open_box(second, 'ram')[0].content != memory_content(0xB17C0000, 0x1400000):
        problems.append('memory is wrong')
    return problems, report_of(second)


def test_drive_pulled_early():
    return run_pulled(pulled_at_write=2)


def test_drive_pulled_while_memory_is_copied():
    return run_pulled(pulled_at_write=60)


def test_drive_pulled_while_storage_is_copied():
    return run_pulled(pulled_at_write=420)


def test_drive_pulled_while_the_data_is_flushed():
    return run_pulled(pulled_at_sync=9)


def test_drive_pulled_many_times():
    """Six runs, each gets a little further, and no part is copied twice."""
    problems = []
    truck = run('start\n' + disk(200, 209), pulled_at_write=180)
    for write in (300, 260, 400, 350, None):
        problems += check(truck, NO_DRIVE)
        truck = run(files=truck.files_on_drive(), pulled_at_write=write)
    problems += check(truck, OK)
    problems += check_parts(truck, 'disk', truck.devices[DISK], range(200, 210))
    parts, _ = newest_parts(truck, 'disk')
    if any(header['pas'] > 1 for header, _ in parts.values()):
        problems.append('part copied twice')
    if truck.shown[0].text != STARTS:
        problems.append('says that it goes on, but part 46 is not there')
    return problems, report_of(truck)


def test_message_about_going_on():
    first = run('start\n' + disk(46, 47), pulled_at_write=200)
    if COPY + 'disk_0046_1.prt' not in first.files:
        return ['drive pulled too early for this case'], report_of(first)
    second = run(files=first.files_on_drive())
    return check(second, OK, [GOES_ON, FINISHED]), report_of(second)


def test_drive_full():
    devices = {DISK: Device(DISK_SECTORS, used=100)}
    first = run('start\n' + disk(46, 49), devices=devices, drive_size=30 << 20)
    problems = check(first, NO_SPACE, [STARTS, DRIVE_FULL])
    parts, damaged = newest_parts(first, 'disk')
    if damaged:
        problems.append('half file left')
    if not parts:
        problems.append('nothing kept')
    # The same drive with more space goes on
    second = run(files=first.files_on_drive(), devices=devices)
    problems += check(second, OK)
    problems += check_parts(second, 'disk', devices[DISK], range(46, 50))
    return problems, report_of(second)


def test_read_errors():
    """A bad sector costs a piece of 8 sectors, which gets a filler."""
    device = Device(DISK_SECTORS)
    first_bad = 46 * PART_SECTORS + 1000
    device.bad_sectors = {first_bad, first_bad + 1, 48 * PART_SECTORS - 1}
    truck = run('start\n' + disk(46, 47) + 'check\n', devices={DISK: device})
    report = report_of(truck)
    problems = check(truck, OK, [STARTS, FINISHED])
    parts, _ = newest_parts(truck, 'disk')
    expected = bytearray(device.read(46 * PART, PART))
    expected[1000 * SECTOR : 1008 * SECTOR] = unpack_dump.FILLER * 1024
    if parts[46][1] != expected or parts[46][0]['bad'] != 1 or parts[47][0]['bad'] != 1:
        problems.append('part 46 or 47 has other content')
    problems += missing_texts(
        report, ['UNREADABLE: disk sector %d' % first_bad, '2 unreadable pieces']
    )
    return problems, report


def test_storage_that_cannot_be_read_any_more():
    """The program gives it up and goes on with the next line."""
    devices = {DISK: Device(DISK_SECTORS), '/dev/ram0': Device(4096, seed=2)}
    devices[DISK].bad_sectors = set(range(46 * PART_SECTORS, 47 * PART_SECTORS, 8))
    truck = run('start\n' + disk(46, 50) + 'dev tmp /dev/ram0 4096 0 9 5\n', devices=devices)
    report = report_of(truck)
    problems = check(truck, GAPS, [STARTS, WITH_GAPS])
    problems += check_parts(truck, 'tmp', devices['/dev/ram0'], [0])
    problems += missing_texts(report, ['too many read errors'])
    return problems, report


def test_device_not_there():
    truck = run('start\ndev x /dev/none 4096 0 9 5\nagain x /dev/none 4096\n')
    report = report_of(truck)
    problems = check(truck, GAPS, [STARTS, WITH_GAPS])
    return problems + missing_texts(report, ['CANNOT OPEN /dev/none']), report


def test_storage_changes_while_it_is_copied():
    """A second look at everything finds the parts that changed, and copies only them again."""
    device = Device(6 * PART_SECTORS)
    truck = run(
        'start\n'
        + disk(0, 5, 6 * PART_SECTORS)
        + 'again disk %s %d\ncheck\n' % (DISK, 6 * PART_SECTORS),
        devices={DISK: device},
        changes=[(1, (0, 7, 200)), (3, (255,))],
    )
    report = report_of(truck)
    problems = check(truck, OK) + check_parts(truck, 'disk', device, range(6))
    parts, _ = newest_parts(truck, 'disk')
    copies = {number: header['pas'] for number, (header, _) in parts.items()}
    if copies != {0: 1, 1: 2, 2: 1, 3: 2, 4: 1, 5: 1}:
        problems.append('copies of each part: %s' % copies)
    problems += missing_texts(report, ['look 2: 2 parts had changed', 'look 3: 0 parts'])
    return problems, report


def test_bad_copies_are_repaired():
    truck = run(
        'start\n' + box('ram', 'phys 9ed00000 200000') + disk(46, 48) + 'check\n',
        misread_once=('disk_0047_1.prt', 'ram_0000_1.prt'),
    )
    report = report_of(truck)
    problems = check(truck, OK, [STARTS, FINISHED])
    problems += check_parts(truck, 'disk', truck.devices[DISK], (46, 47, 48))
    if open_box(truck, 'ram')[0].content != memory_content(0x9ED00000, 0x200000):
        problems.append('memory is wrong')
    if report.count('BAD COPY') != 2:
        problems.append('%d bad copies in the report, expected 2' % report.count('BAD COPY'))
    return problems, report


def test_boot_flash_is_left_alone_after_two_tries():
    truck = run(
        'start\n' + COPY_BOOT_FLASH + disk(46, 46),
        files={COPY + 'nor.try1': b'', COPY + 'nor.try2': b''},
    )
    report = report_of(truck)
    problems = check(truck, GAPS, [STARTS, WITH_GAPS])
    if truck.flash_reads:
        problems.append('boot flash was read')
    if COPY + 'disk_0046_1.prt' not in truck.files:
        problems.append('did not go on with the storage')
    return problems + missing_texts(report, ['nor: SKIPPED']), report


def test_boot_flash_hangs():
    """The program's time limit ends it, and the start script starts it again. The second run must
    be quick, leave the boot flash alone and tell the owner."""
    devices = {DISK: Device(DISK_SECTORS)}
    first = run(
        'start\n'
        + disk(46, 46)
        + 'again disk %s %d\ncheck\n' % (DISK, PART_SECTORS)
        + COPY_BOOT_FLASH.replace('box nor', 'box nor 1')  # one try only
        + CHECK_BOOT_FLASH,
        devices=devices,
        flash_hangs_at=3,
    )
    problems = check(first, TIME_LIMIT) + check_parts(first, 'disk', devices[DISK], [46])
    reads = devices[DISK].reads
    second = run(files=first.files_on_drive(), devices=devices, flash_hangs_at=3)
    report = report_of(second)
    problems += check(second, GAPS, [GOES_ON, WITH_GAPS])
    if second.flash_reads:
        problems.append('boot flash read again')
    if devices[DISK].reads != reads:
        problems.append('storage read again')
    problems += missing_texts(
        report, ['second look was done before', 'CHECK: done before', 'nor: SKIPPED']
    )
    return problems, report


def test_boot_flash_refuses():
    """After an error the rest of the boot flash is not read any more."""
    truck = run('start\n' + COPY_BOOT_FLASH + CHECK_BOOT_FLASH, flash_fails_at=5)
    report = report_of(truck)
    problems = check(truck, OK, [STARTS, FINISHED])
    content = open_box(truck, 'nor')[0].content
    good = 4 * BLOCK
    if (
        content[:good] != boot_flash_content()[:good]
        or content[good : 2 * good] != unpack_dump.FILLER * BLOCK
    ):
        problems.append('boot flash is wrong')
    unreadable = newest_parts(truck, 'nor')[0][0][0]['bad']
    if unreadable != 60 or len(truck.flash_reads) != 5:
        problems.append('%d reads, %d unreadable' % (len(truck.flash_reads), unreadable))
    return problems + missing_texts(report, ['stopped at 5c040000 (-38)']), report


def test_wrong_addresses():
    """Only the memory chips and the boot flash may be read: other addresses are devices."""
    wrong = ['48000000 1000', '5c000000 1000', 'bffff000 2000', 'c0000000 1000']
    wrong += ['80000800 1000', '90000000 0', '7ffff000 2000']
    areas = ['phys ' + area for area in wrong]
    areas += ['phys bffff000 1000', 'nor 5c3f0000 20000', 'nor 0 10000']
    truck = run('start\n' + box('ram', *areas))
    problems = check(truck, OK, [STARTS, FINISHED])
    errors = [piece.error for piece in open_box(truck, 'ram')]
    if errors != [REFUSED] * 7 + [0] + [REFUSED] * 2:
        problems.append('errors of the areas: %s' % errors)
    if truck.flash_reads:
        problems.append('boot flash was read')
    return problems, report_of(truck)


def run_slow(**options):
    """A copy that takes more than 45 seconds. Then a message tells how long it will take."""
    return run(
        'start\n' + disk(46, 57),
        devices={DISK: Device(DISK_SECTORS, used=90)},
        write_speed=2.5e6,
        **options,
    )


def test_estimate_after_45_seconds():
    truck = run_slow()
    report = report_of(truck)
    problems = check(truck, OK, [STARTS, ESTIMATE, FINISHED])
    estimate = next(message.text for message in truck.shown if 'about' in message.text)
    if not re.search('about [1-3] min', estimate):
        problems.append(estimate)
    return problems + missing_texts(report, ['PROGRESS at']), report


def test_nobody_presses():
    truck = run_slow(owner='nobody ' * 9)
    problems = check(truck, OK, [STARTS, ESTIMATE, FINISHED])
    problems += check_parts(truck, 'disk', truck.devices[DISK], range(46, 58))
    return problems, report_of(truck)


def check_wait_for_camera(truck, ms):
    """The second message comes so long after the first one, because the camera was on."""
    waited = truck.shown[1].ms - truck.shown[0].ms
    return ['second message after %d ms' % waited] if waited < ms else []


def test_camera_while_copying():
    truck = run_slow(camera=[after_press(0, 20000, 'on'), after_press(0, 52000, 'off')])
    problems = check(truck, OK, [STARTS, ESTIMATE, FINISHED])
    return problems + check_wait_for_camera(truck, 52000), report_of(truck)


def test_camera_at_the_end():
    truck = run(
        'start\n' + disk(46, 47),
        devices={DISK: Device(DISK_SECTORS, used=10)},
        camera=[after_press(0, 300, 'on'), after_press(0, 60000, 'off')],
    )
    problems = check(truck, OK, [STARTS, FINISHED])
    return problems + check_wait_for_camera(truck, 60000), report_of(truck)


def test_unit_not_ready():
    truck = run('start\n', change=without(MESSAGE_AREA))
    return check(truck, NOT_READY, []), report_of(truck)


def test_wrong_arguments():
    problems = []
    for arguments in ([REPORT, LIST, '/fs/sd0/copy'], [REPORT, LIST, '/fs/U'], [REPORT, LIST], []):
        truck = run('start\n', arguments=arguments)
        problems += check(truck, WRONG_ARGUMENTS, [])
        if truck.drive_writes:
            problems.append('wrote to the drive with the arguments %s' % arguments)
    return problems, report_of(truck)


def test_no_list():
    truck = run()
    return check(truck, NO_LIST, []), report_of(truck)


def test_folder_for_the_copy_missing():
    """Then nothing may be created anywhere else."""

    class NoFolder(DumpTruck):
        def answer_open(self, connection, message):
            request = parse_open(message)
            if request.path.startswith(COPY) and request.flags & CREATE:
                return Failure(ENOENT)
            return super().answer_open(connection, message)

    truck = run('start\n' + disk(46, 46), truck=NoFolder)
    problems = check(truck, NO_DRIVE)
    if any(path.startswith(COPY) for path in truck.files):
        problems.append('files created')
    return problems, report_of(truck)


def test_lowers_its_priority():
    truck = run('start\n' + disk(46, 46) + COPY_BOOT_FLASH + CHECK_BOOT_FLASH, priority=150)
    report = report_of(truck)
    problems = check(truck, OK)
    problems += missing_texts(report, ['started at priority 150, running at 5'])
    if not set(truck.priorities) <= {5, 50} or truck.priority != 5:
        problems.append('priorities %s, at the end %d' % (set(truck.priorities), truck.priority))
    truck = run('start\n', call_sched_set=refuse)
    return problems + check(truck, NO_LOW_PRIORITY, []), report


def run_with_signal(number, exit_code):
    """A signal comes in the middle of part 46."""

    class SignalWhileReading(DumpTruck):
        signal_sent = False

        def answer_read(self, connection, message):
            target = self.connections.get(connection, {})
            in_the_middle = 'device' in target and target['position'] > 46 * PART + (5 << 20)
            if in_the_middle and not self.signal_sent:
                self.signal_sent = True
                return self.run_signal_handler(number), b''
            return super().answer_read(connection, message)

    truck = run('start\n' + disk(46, 46), truck=SignalWhileReading)
    return check(truck, exit_code), report_of(truck)


def test_ends_quietly_after_each_crash_signal():
    problems = []
    for number in CRASH_SIGNALS:
        new_problems, report = run_with_signal(number, CRASHED)
        problems += ['signal %d: %s' % (number, problem) for problem in new_problems]
    return problems, report


def test_ends_at_its_time_limit():
    return run_with_signal(ALARM_SIGNAL, TIME_LIMIT)


def test_content_that_is_awkward_to_pack():
    """Every block must come back, also with the plain unpacker written in Python."""
    content = awkward_content()
    sectors = len(content) // SECTOR
    device = Device(sectors, content=content)
    truck = run('start\n' + disk(0, 9, sectors) + 'check\n', devices={DISK: device})
    problems = check(truck, OK, [STARTS, FINISHED]) + check_parts(truck, 'disk', device, [0])
    fast_unpacker = unpack_dump._lz4
    unpack_dump._lz4 = None
    try:
        problems += ['plain unpacker: ' + p for p in check_parts(truck, 'disk', device, [0])]
    finally:
        unpack_dump._lz4 = fast_unpacker
    return problems, report_of(truck)


def awkward_content():
    rnd = random.Random(3)
    blocks = [
        bytes(BLOCK),
        b'\xff' * BLOCK,
        b'abcd' * (BLOCK // 4),
        (b'abcde' * 13108)[:BLOCK],
        rnd.randbytes(BLOCK),
        bytes(BLOCK - 1) + b'x',
        b'x' + bytes(BLOCK - 1),
        rnd.randbytes(30000) + bytes(BLOCK - 30000),
        random_runs(rnd)[:BLOCK].ljust(BLOCK, b'q'),
        bytes(rnd.choice(b'ab') for _ in range(BLOCK)),
        b''.join(struct.pack('<I', i) for i in range(BLOCK // 4)),
        rnd.randbytes(BLOCK - 7) + bytes(7),
        (b'0123456789abcdef' * 4097)[3 : BLOCK + 3],
    ]
    # The last block is a short one
    return b''.join(blocks) + rnd.randbytes(1000)[:512] + b'z' * 1024 + bytes(512)


def random_runs(rnd):
    """Some random bytes, then the same byte many times, and so on."""
    content = b''
    for _ in range(300):
        content += rnd.randbytes(rnd.randrange(1, 40))
        content += bytes([rnd.randrange(4)]) * rnd.randrange(1, 900)
    return content


def test_nothing_is_left_open():
    """A long run closes its files, and gives memory and message slots back."""
    truck = run(
        'start\n' + box('ram', *['phys 9ed00000 e20000'] * 3) + disk(60, 99) + 'check\n',
        devices={DISK: Device(DISK_SECTORS, used=8)},
    )
    report = report_of(truck)
    problems = check(truck, OK)
    left_open = [
        target
        for target in truck.connections.values()
        if 'device' in target
        or 'path' in target
        and not target['path'].startswith('/fs/sd0')  # the libraries
    ]
    if len(left_open) > 1:  # the report is open until the end
        problems.append('%d files still open' % len(left_open))
    if memory_in_use(truck) > 60:
        problems.append('%d MB in use' % memory_in_use(truck))
    if '1024 free message slots' not in report.split('AFTER')[-1]:
        problems.append('message slots missing at the end')
    return problems, report


def memory_in_use(truck):
    return sum(end + 1 - start for start, end, _ in truck.uc.mem_regions()) >> 20


def test_files_in_the_copied_storage():
    """A storage with two file systems: the PC script finds every file in the copy."""
    image, trees = example_disk()
    sectors = len(image) // SECTOR
    device = Device(sectors, content=image)
    truck = run('start\n' + disk(0, 9, sectors), devices={DISK: device})
    problems = check(truck, OK) + check_parts(truck, 'disk', device, [0])
    complete, printed, unpacked = unpack_on_pc(truck, workers=1)
    if not complete:
        problems.append('PC script found gaps')
    for tree in trees:
        for path, content in tree.items():
            if isinstance(content, bytes) and not any(
                name.endswith(path) and found == content for name, found in unpacked.items()
            ):
                problems.append('file %s missing or different' % path)
    lists = [content for name, content in unpacked.items() if name.endswith('.txt')]
    if trees[0]['/link'] not in printed + b''.join(lists).decode('latin1'):
        problems.append('link not listed')
    if problems:
        problems.append('PC script: %s %s' % (printed[-900:], ' '.join(list(unpacked)[:20])))
    return problems, report_of(truck)


CASES = find_cases(globals())


def run_case(number):
    return list(CASES.values())[number]()


# The two longer runs


def measure_speed():
    """Instructions per byte for three kinds of content, and the size after packing."""

    class CountingTruck(DumpTruck):
        instructions = 0

        def __init__(self, *arguments, **options):
            super().__init__(*arguments, **options)
            self.uc.hook_add(UC_HOOK_BLOCK, self.count, begin=0x100000, end=0x160000)
            self.uc.hook_add(UC_HOOK_BLOCK, self.count, begin=LIBC, end=LIBC + 0x80000)

        def count(self, uc, address, size, _):
            self.instructions += size // 4

    megabyte = 1 << 20
    contents = {
        'programs': programs()[:megabyte],
        'unpackable': random.Random(1).randbytes(megabyte),
        'empty': bytes(megabyte),
    }
    for name, content in contents.items():
        sectors = PART_SECTORS
        devices = {DISK: Device(sectors, content=content * 16)}
        idle = run('start\n', truck=CountingTruck, devices=devices)
        copying = run('start\n' + disk(0, 0, sectors), truck=CountingTruck, devices=devices)
        per_byte = (copying.instructions - idle.instructions) / PART
        stored = 100 * len(copying.files[COPY + 'disk_0000_1.prt']) / PART
        print('%-11s %5.1f instructions per byte, stored %4.1f %%' % (name, per_byte, stored))


def run_full():
    """The whole storage with the real list, as it runs in the truck."""
    write_speed = float(os.environ.get('WRITE', '5')) * 1e6
    pulled_at_write = int(os.environ.get('PULL', '0'))
    devices = {DISK: Device(DISK_SECTORS, used=57), **memory_disks()}
    with tempfile.TemporaryDirectory(prefix='dump_', ignore_cleanup_errors=True) as folder:
        in_work, copy, target = (os.path.join(folder, name) for name in ('raw', 'copy', 'unpacked'))
        os.mkdir(in_work)
        os.mkdir(copy)
        options = dict(
            devices=devices,
            seconds=6000,
            changes=[(46, (1,)), (201, (3, 9))],
            folder_on_pc=in_work,
            write_speed=write_speed,
        )
        with open(REAL_LIST, 'rb') as file:
            files = {LIST: file.read()}
        started = time.time()
        problems = []
        if pulled_at_write:
            truck = run(files=files, pulled_at_write=pulled_at_write, **options)
            problems += check(truck, NO_DRIVE)
            files = truck.files_on_drive()
            print('pulled after %.0f s with %d MB' % (seconds_used(truck), megabytes_used(truck)))
        truck = run(files=files, **options)
        problems += check(truck, OK)
        print_full_run(truck, time.time() - started)

        for path, content in truck.files.items():
            if not path.startswith(COPY):
                continue
            file_on_pc = os.path.join(copy, path[len(COPY) :])
            if isinstance(content, FileOnDisk):
                content.file.close()
                os.rename(content.path, file_on_pc)
            else:
                with open(file_on_pc, 'wb') as file:
                    file.write(content)
        started = time.time()
        if not unpack_dump.main(copy, target, files=False, workers=3):
            problems.append('PC script found gaps')
        print('PC script %.0f s' % (time.time() - started))
        problems += compare_image(os.path.join(target, 'disk.img'), devices[DISK])
    print('FULL RUN:', problems or 'all 3.9 GB equal')
    return 1 if problems else 0


def seconds_used(truck):
    return truck.time / 1e9 - 60  # the truck's clock starts at 60 s


def megabytes_used(truck):
    return truck.used_on_drive() >> 20


def print_full_run(truck, seconds):
    lines = report_of(truck).split('\n')
    print('\n'.join(line for line in lines if not re.search(r'pass \d+: ', line))[-3000:])
    print('messages', [(message.text, message.ms) for message in truck.shown])
    sizes = [len(content) for content in truck.files_on_drive().values()]
    print(
        '%.0f s in the fake unit with %.0f MB/s for writing, %.0f s here'
        % (seconds_used(truck), truck.write_speed / 1e6, seconds)
    )
    print(
        '%d MB on the drive in %d files, the largest %d bytes, %d MB of memory in use'
        % (megabytes_used(truck), len(sizes), max(sizes), memory_in_use(truck))
    )


def compare_image(path, device):
    problems = []
    with open(path, 'rb') as file:
        for start in range(0, device.size, PART):
            if file.read(PART) != device.read(start, PART):
                problems.append('part %d differs' % (start // PART))
        if file.read(1):
            problems.append('image is too long')
    return problems


if __name__ == '__main__':
    if sys.argv[1:] == ['speed']:
        measure_speed()
        sys.exit()
    if sys.argv[1:] == ['full']:
        sys.exit(run_full())
    jobs = int(os.environ.get('JOBS', '8'))
    sys.exit(run_cases(list(CASES), run_case, sys.argv[1:], workers=jobs, fresh_process=True))
