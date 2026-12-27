"""Tests entcheck, which compares the unit's system files with a list of SHA-256 values.

Every result is compared with Python's own hashing.

    python test_entcheck.py [part of a case name]
    python test_entcheck.py full      also takes the system files over 3 MB
"""

import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import EIO, EPERM, EROFS, FIRMWARE, READ, Failure, HostFile, Unit, parse_open
from testing import find_cases, list_line, missing_texts, run_cases, sha256, shares, wrong_exit

PROGRAM = 'out/entcheck'
LIST, REPORT = '/list', '/report'
PRIORITY = 5  # what entcheck lowers itself to, below everything important on the unit
TIME_LIMIT = 240  # seconds
CRASH_SIGNALS = (4, 5, 6, 7, 8, 10, 11, 12)
ALARM_SIGNAL = 14


def run(files, arguments=(LIST, REPORT), unit_class=Unit):
    """Runs entcheck to its end. Returns the fake unit and the report."""
    unit = unit_class(PROGRAM, [PROGRAM, *arguments], files).run(200)
    return unit, unit.files.get(REPORT, b'').decode('latin1')


def with_list(files):
    """The files, and a correct list of them."""
    lines = ''.join(list_line(path, content) for path, content in files.items())
    return {**files, LIST: lines.encode()}


def test_files_of_18_sizes_around_the_block_borders():
    borders = (0, 1, 3, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 1023, 65535, 65536, 65537)
    numbers = random.Random(1)
    files = {'/x/f%d' % size: numbers.randbytes(size) for size in borders + (200001,)}
    unit, report = run(with_list(files))
    problems = wrong_exit(unit, 0)
    problems += missing_texts(report, ['checked 18: 18 ok, 0 different, 0 missing\nEND\n'])
    if report.count('\nOK ') != 18:
        problems.append('%d files are OK' % report.count('\nOK '))
    return problems, report


def test_good_changed_short_and_missing_files_in_one_list():
    good = b'A' * 5000
    changed = b'A' * 4999 + b'B'
    with_space = b'has space'
    files = {
        '/a/good': good,
        '/a/bit': changed,
        '/a/short': good[:-1],
        '/a/with space': with_space,
    }
    lines = [
        list_line('/a/good', good),
        list_line('/a/bit', good),
        list_line('/a/short', good),
        list_line('/a/gone\r', good),  # a list written on Windows
        '\njunk line\n',
        list_line('/a/with space', with_space).rstrip('\n'),
    ]
    files[LIST] = ''.join(lines).encode()
    unit, report = run(files)
    expected = [
        'OK /a/good\n',
        'DIFFERENT /a/bit size 5000 expected 5000 sha256 ' + sha256(changed),
        'DIFFERENT /a/short size 4999 expected 5000 sha256 ' + sha256(good[:-1]),
        'MISSING /a/gone\n',
        'OK /a/with space\n',
        'checked 5: 2 ok, 2 different, 1 missing\nEND\n',
        'user id: 0\n',
    ]
    return wrong_exit(unit, 0) + missing_texts(report, expected), report


def test_opens_everything_but_the_report_for_reading_only():
    content = b'z' * 100
    unit, report = run(with_list({'/a/good': content}))
    problems = wrong_exit(unit, 0)
    writable = [request.path for request in unit.opened if request.flags & 3 != READ]
    if writable != [REPORT]:
        problems.append('opened for writing: %s' % writable)
    if unit.files['/a/good'] != content:
        problems.append('a checked file was changed')
    return problems, report


def test_no_arguments():
    unit, report = run({}, arguments=())
    return wrong_exit(unit, 2), report


def test_no_list_so_no_report_is_made():
    unit, report = run({})
    problems = wrong_exit(unit, 3)
    if REPORT in unit.files:
        problems.append('there is a report')
    return problems, report


def test_report_cannot_be_made():
    class NoReport(Unit):
        def answer_open(self, connection, message):
            if parse_open(message).path == REPORT:
                return Failure(EROFS)
            return super().answer_open(connection, message)

    unit, report = run({LIST: b''}, unit_class=NoReport)
    return wrong_exit(unit, 4), report


def test_read_error_in_the_middle_of_a_file():
    class BadFile(Unit):
        def answer_read(self, connection, message):
            file = self.connections[connection]
            if file['path'] == '/a/bad' and file['position'] >= 0x8000:
                return Failure(EIO)
            return super().answer_read(connection, message)

    content = b'q' * 100000
    unit, report = run(with_list({'/a/bad': content, '/a/ok': content}), unit_class=BadFile)
    expected = ['READ-ERROR /a/bad after', 'OK /a/ok', 'END']
    return missing_texts(report, expected), report


def test_drive_pulled_after_two_writes_to_the_report():
    class Pulled(Unit):
        writes = 0

        def answer_write(self, connection, message):
            if self.path_of(connection):
                self.writes += 1
                if self.writes > 2:
                    return Failure(EIO)
            return super().answer_write(connection, message)

    files = with_list({'/a/x': b'q' * 100})
    files[LIST] *= 50
    unit, report = run(files, unit_class=Pulled)
    problems = wrong_exit(unit, 5)
    checked = sum(request.path == '/a/x' for request in unit.opened)
    if checked >= 5:
        problems.append('went on and checked %d files' % checked)
    return problems, report


def signal_at_first_file(number):
    """Runs entcheck, which gets this signal when it opens the file to be checked."""

    class Interrupted(Unit):
        def answer_open(self, connection, message):
            if parse_open(message).path == '/a/x':
                return self.run_signal_handler(number), b''
            return super().answer_open(connection, message)

    return run(with_list({'/a/x': b'q'}), unit_class=Interrupted)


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
    if unit.priority != PRIORITY:
        problems.append('runs at priority %d' % unit.priority)
    return problems, report


def test_lowers_its_priority_before_it_opens_a_file():
    class NotesPriority(Unit):
        def answer_open(self, connection, message):
            priorities.append(self.priority)
            return super().answer_open(connection, message)

    priorities = []
    unit, report = run(with_list({'/a/x': b'q'}), unit_class=NotesPriority)
    problems = wrong_exit(unit, 0)
    problems += missing_texts(report, ['started at priority 150, running at 5\n'])
    if set(priorities) != {PRIORITY}:
        problems.append('opened files at priority %s' % priorities)
    return problems, report


def test_does_nothing_if_its_priority_cannot_be_lowered():
    class FixedPriority(Unit):
        def call_sched_set(self, *_):
            return Failure(EPERM)

    unit, report = run({LIST: b''}, unit_class=FixedPriority)
    problems = wrong_exit(unit, 6)
    if REPORT in unit.files:
        problems.append('there is a report')
    return problems, report


def system_files():
    """(SHA-256, size, path) of the system files that build.py listed from the firmware folder."""
    with open('out/files.txt', encoding='latin1') as file:
        lines = [line.rstrip('\n').split(' ', 2) for line in file]
    largest = 10**12 if 'full' in sys.argv else 3_000_000
    return [(sha, int(size), path) for sha, size, path in lines if int(size) <= largest]


def check_system_files(entries):
    files = {path: HostFile(FIRMWARE + path) for _, _, path in entries}
    files[LIST] = ''.join('%s %d %s\n' % entry for entry in entries).encode()
    unit, report = run(files)
    problems = wrong_exit(unit, 0) + missing_texts(report, ['\nEND\n'])
    if report.count('\nOK ') != len(entries):
        bad = [line for line in report.split('\n') if line.startswith(('DIFF', 'MISS', 'READ'))]
        problems.append('%d of %d are OK: %s' % (report.count('\nOK '), len(entries), bad[:3]))
    return problems


def test_real_system_files():
    parts = shares(system_files(), lambda entry: entry[1] + 20000, 14)
    with ProcessPoolExecutor(14) as pool:
        return sum(pool.map(check_system_files, parts), []), ''


CASES = find_cases(globals())


def run_case(number):
    return list(CASES.values())[number]()


if __name__ == '__main__':
    names = [argument for argument in sys.argv[1:] if argument != 'full']
    sys.exit(run_cases(list(CASES), run_case, names))
