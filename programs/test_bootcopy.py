"""Tests bootcopy, which copies the files of /proc/boot to the USB drive and checks each copy.

python test_bootcopy.py [part of a case name]
python test_bootcopy.py full      also copies every /proc/boot file of the firmware folder
"""

import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

os.chdir(os.path.dirname(os.path.abspath(__file__)))
import emu
from emu import (
    CREATE,
    EIO,
    ENOENT,
    EPERM,
    FIRMWARE,
    SCREEN,
    TRUNCATE,
    WRITE,
    Failure,
    parse_open,
    requested_size,
)
from testing import find_cases, missing_texts, run_cases, sha256, shares, wrong_exit

PROGRAM = 'out/bootcopy'
LIST = '/list'
DRIVE = '/fs/U0/check'
COPIES = DRIVE + '/boot1'
REPORT = DRIVE + '/bootreport1.txt'
PRIORITY = 5  # what bootcopy lowers itself to
TIME_LIMIT = 120  # seconds
CRASH_SIGNALS = (4, 5, 6, 7, 8, 10, 11, 12)
ALARM_SIGNAL = 14


class Unit(emu.Unit):
    """The only folders on the USB drive are DRIVE and COPIES: nothing can be made elsewhere."""

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.priorities = set()  # at every opened file
        self.written = []  # paths of the files opened for writing

    def answer_open(self, connection, message):
        request = parse_open(message)
        self.priorities.add(self.priority)
        if request.flags & (WRITE | CREATE | TRUNCATE):
            self.written.append(request.path)
            if request.path.rsplit('/', 1)[0] not in (DRIVE, COPIES):
                return Failure(ENOENT)
        return super().answer_open(connection, message)

    def is_copy(self, connection):
        return (self.path_of(connection) or '').startswith(COPIES)


def run(files, arguments=(LIST, COPIES, REPORT), unit_class=Unit):
    """Runs bootcopy to its end. Returns the fake unit and the report."""
    unit = unit_class(PROGRAM, [PROGRAM, *arguments], files).run(100)
    return unit, unit.files.get(REPORT, b'').decode('latin1')


def with_list(files):
    """The files, and the list that asks for all of them."""
    return {**files, LIST: ''.join(path + '\n' for path in files).encode()}


def copy_of(path):
    return COPIES + '/' + path.rsplit('/', 1)[1]


def wrong_copies(unit, report, originals):
    """Problems, if a copy is not the same as the original or the report does not confirm it."""
    problems = []
    for path, content in originals.items():
        if unit.files.get(copy_of(path)) != content:
            problems.append('%s was not copied right' % path)
        problems += missing_texts(report, ['OK %s %d %s\n' % (sha256(content), len(content), path)])
    return problems


def anything_written(unit):
    return ['opened for writing: %s' % unit.written] if unit.written else []


def test_files_of_10_sizes_around_the_block_borders():
    sizes = (0, 1, 1023, 1024, 1025, 32767, 32768, 32769, 65536, 200001)
    numbers = random.Random(1)
    files = {'/proc/boot/f%d' % size: numbers.randbytes(size) for size in sizes}
    unit, report = run(with_list(files))
    problems = wrong_exit(unit, 0) + wrong_copies(unit, report, files)
    problems += missing_texts(report, ['copied 10 of 10, 0 bad, 0 missing\nEND\n'])
    return problems, report


def test_writes_only_the_copy_and_the_report():
    content = b'k' * 5000
    unit, report = run(with_list({'/proc/boot/ksh': content}))
    problems = []
    if unit.files['/proc/boot/ksh'] != content:
        problems.append('the original was changed')
    if set(unit.written) != {COPIES + '/ksh', REPORT}:
        problems.append('opened for writing: %s' % unit.written)
    if unit.deleted:
        problems.append('deleted: %s' % unit.deleted)
    return problems, report


def test_lowers_its_priority_before_it_opens_a_file():
    unit, report = run(with_list({'/proc/boot/a': b'x'}))
    problems = wrong_exit(unit, 0)
    if unit.priorities != {PRIORITY}:
        problems.append('opened files at priority %s' % unit.priorities)
    return problems, report


def test_does_nothing_if_its_priority_cannot_be_lowered():
    class FixedPriority(Unit):
        def call_sched_set(self, *_):
            return Failure(EPERM)

    unit, report = run({LIST: b''}, unit_class=FixedPriority)
    return wrong_exit(unit, 6) + anything_written(unit), report


def test_missing_file_and_junk_in_a_list_from_windows():
    lines = ('/proc/boot/gone', '', 'junk', '/proc/boot/', '/proc/boot/b')
    files = {'/proc/boot/b': b'yy', LIST: ''.join(line + '\r\n' for line in lines).encode()}
    unit, report = run(files)
    problems = wrong_exit(unit, 0)
    problems += missing_texts(
        report, ['MISSING /proc/boot/gone\n', 'copied 1 of 2, 0 bad, 1 missing']
    )
    if unit.files[COPIES + '/b'] != b'yy':
        problems.append('/proc/boot/b was not copied right')
    return problems, report


def test_refuses_a_folder_that_is_not_on_the_usb_drive():
    problems = []
    for folder in ('/fs/sd0/check', '/proc/boot', 'x', '/fs/U'):
        unit, report = run(with_list({'/proc/boot/b': b'yy'}), (LIST, folder, REPORT))
        found = wrong_exit(unit, 2) + anything_written(unit)
        problems += ['folder %s: %s' % (folder, problem) for problem in found]
    return problems, report


def test_no_arguments():
    unit, report = run({}, ())
    return wrong_exit(unit, 2), report


def test_no_list_so_nothing_is_written():
    unit, report = run({})
    return wrong_exit(unit, 3) + anything_written(unit), report


def test_stops_if_the_folder_for_the_copies_is_missing():
    files = {'/proc/boot/b': b'yy', LIST: b'/proc/boot/b\n/proc/boot/b\n'}
    unit, report = run(files, (LIST, DRIVE + '/none', REPORT))
    return wrong_exit(unit, 5) + missing_texts(report, ['CANNOT-WRITE']), report


def test_read_error_in_the_middle_of_a_file():
    class BadFile(Unit):
        def answer_read(self, connection, message):
            file = self.connections[connection]
            if file['path'] == '/proc/boot/bad' and file['position'] >= 0x8000:
                return Failure(EIO)
            return super().answer_read(connection, message)

    files = {'/proc/boot/bad': b'q' * 100000, '/proc/boot/ok': b'z' * 9}
    unit, report = run(with_list(files), unit_class=BadFile)
    expected = ['BAD /proc/boot/bad', 'error 2', 'copied 1 of 2, 1 bad']
    return wrong_exit(unit, 0) + missing_texts(report, expected), report


def test_damaged_copy_is_noticed():
    class DamagedCopy(Unit):
        def answer_read(self, connection, message):
            size, content = super().answer_read(connection, message)
            if content and self.is_copy(connection):
                content = content[:-1] + bytes([content[-1] ^ 1])
            return size, content

    unit, report = run(with_list({'/proc/boot/a': b'q' * 5000}), unit_class=DamagedCopy)
    expected = ['BAD /proc/boot/a size 5000 copy 5000 error 0']
    return wrong_exit(unit, 0) + missing_texts(report, expected), report


def test_drive_pulled_after_0_1_2_5_or_9_writes():
    class Pulled(Unit):
        writes = 0

        def answer_write(self, connection, message):
            if connection not in SCREEN:
                self.writes += 1
                if self.writes > good_writes:
                    return Failure(EIO)
            return super().answer_write(connection, message)

    problems = []
    for good_writes in (0, 1, 2, 5, 9):
        files = {'/proc/boot/f%d' % i: b'q' * 3000 for i in range(40)}
        unit, report = run(with_list(files), unit_class=Pulled)
        found = wrong_exit(unit, 5)
        if len(unit.opened) >= 25:
            found.append('went on and opened %d files' % len(unit.opened))
        problems += ['%d good writes: %s' % (good_writes, problem) for problem in found]
    return problems, report


def test_file_without_an_end_is_cut_at_16_mb():
    class Endless(Unit):
        def answer_read(self, connection, message):
            if self.path_of(connection) == '/proc/boot/end':
                size = requested_size(message)
                return size, b'e' * size
            return super().answer_read(connection, message)

        def answer_write(self, connection, message):
            if self.is_copy(connection):
                return requested_size(message), b''
            return super().answer_write(connection, message)

    unit, report = run(with_list({'/proc/boot/end': b''}), unit_class=Endless)
    expected = ['BAD /proc/boot/end size 16777216']
    return wrong_exit(unit, 0) + missing_texts(report, expected), report


def signal_at_first_file(number):
    """Runs bootcopy, which gets this signal when it opens the file to be copied."""

    class Interrupted(Unit):
        def answer_open(self, connection, message):
            if parse_open(message).path == '/proc/boot/x':
                return self.run_signal_handler(number), b''
            return super().answer_open(connection, message)

    return run(with_list({'/proc/boot/x': b'1'}), unit_class=Interrupted)


def test_ends_quietly_after_each_crash_signal():
    problems = []
    for number in CRASH_SIGNALS:
        unit, report = signal_at_first_file(number)
        problems += ['signal %d: %s' % (number, problem) for problem in wrong_exit(unit, 90)]
    return problems, report


def test_ends_at_its_time_limit():
    unit, report = signal_at_first_file(ALARM_SIGNAL)
    problems = wrong_exit(unit, 91)
    if abs(unit.alarm_seconds - TIME_LIMIT) >= 0.01:
        problems.append('the time limit is %s s' % unit.alarm_seconds)
    return problems, report


def copy_boot_files(paths):
    files = {}
    for path in paths:
        with open(FIRMWARE + path, 'rb') as file:
            files[path] = file.read()
    unit, report = run(with_list(files))
    return wrong_exit(unit, 0) + wrong_copies(unit, report, files)


def all_real_boot_files():
    paths = ['/proc/boot/' + name for name in os.listdir(FIRMWARE + '/proc/boot')]
    parts = shares(paths, lambda path: os.path.getsize(FIRMWARE + path), 12)
    with ProcessPoolExecutor(12) as pool:
        return sum(pool.map(copy_boot_files, parts), []), ''


CASES = find_cases(globals())
if 'full' in sys.argv:
    CASES['all real boot files'] = all_real_boot_files


def run_case(number):
    return list(CASES.values())[number]()


if __name__ == '__main__':
    names = [argument for argument in sys.argv[1:] if argument != 'full']
    sys.exit(run_cases(list(CASES), run_case, names))
