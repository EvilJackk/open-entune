"""Tests writetest, which writes one file to the unit's storage, reads it back and deletes it.

Whatever goes wrong, the unit's files must be the same afterwards as they were before.

    python test_writetest.py [part of a case name]
"""

import os
import struct
import sys
from dataclasses import dataclass

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import (
    CREATE,
    DELETE,
    EBUSY,
    EIO,
    ENOSPC,
    EPERM,
    EROFS,
    Failure,
    Unit,
    parse_open,
    requested_size,
)
from testing import missing_texts, run_cases, wrong_exit

TEST_FILE = '/fs/sd0/entune_write_test.tmp'
REPORT = '/report'
FIRST_LINE = b'entune write test, safe to delete\n'  # how writetest knows its own file
UNIT_FILES = {'/fs/sd0/vup.exe': b'system file', '/fs/sd0/syncdummy': b''}
ANY_CONTENT = object()

CRASH_SIGNALS = (4, 5, 6, 7, 8, 10, 11, 12)
ALARM_SIGNAL = 14


# Fake units in which something goes wrong


def failing(request, errno, path=TEST_FILE, good_ones=0):
    """Requests of this kind ('read', 'write' or 'sync') for a file fail, after some good ones."""
    method = 'answer_' + request

    class Failing(Unit):
        count = 0

    def answer(self, connection, message):
        if self.path_of(connection) == path:
            self.count += 1
            if self.count > good_ones:
                return Failure(errno)
        return getattr(Unit, method)(self, connection, message)

    setattr(Failing, method, answer)
    return Failing


def signal_during(request, number):
    """A crash signal, or the alarm, arrives with the first such request for the test file."""
    method = 'answer_' + request

    class Interrupted(Unit):
        arrived = False

    def answer(self, connection, message):
        result = getattr(Unit, method)(self, connection, message)
        if self.path_of(connection) == TEST_FILE and not self.arrived:
            self.arrived = True
            return self.run_signal_handler(number), b''
        return result

    setattr(Interrupted, method, answer)
    return Interrupted


def refusing(errno, condition):
    """Requests to open or delete a file fail if condition(request) is true."""

    class Refusing(Unit):
        def answer_open(self, connection, message):
            if condition(parse_open(message)):
                return Failure(errno)
            return super().answer_open(connection, message)

    return Refusing


def creates_test_file(request):
    return request.path == TEST_FILE and request.flags & CREATE


def is_test_file(request):
    return request.path == TEST_FILE


def is_report(request):
    return request.path == REPORT


def deletes(request):
    return request.subtype == DELETE


class DeletesAtSecondTry(Unit):
    tries = 0

    def answer_open(self, connection, message):
        if deletes(parse_open(message)):
            self.tries += 1
            if self.tries == 1:
                return Failure(EBUSY)
        return super().answer_open(connection, message)


class FlipsOneBit(Unit):
    def answer_read(self, connection, message):
        size, content = super().answer_read(connection, message)
        if self.path_of(connection) == TEST_FILE and size > 2000:
            content = bytearray(content)
            content[2000] ^= 1
        return size, bytes(content)


class TakesSmallPieces(Unit):
    def answer_write(self, connection, message):
        if self.path_of(connection) == TEST_FILE:
            size = min(requested_size(message), 1000)
            message = message[:4] + struct.pack('<I', size) + message[8 : 16 + size]
        return super().answer_write(connection, message)


class FixedPriority(Unit):
    def call_sched_set(self, *_):
        return Failure(EPERM)


@dataclass
class Case:
    name: str
    unit: type = Unit  # the fake unit it runs in
    file_before: bytes = None  # content of the test file at the start, None = there is no file
    arguments: tuple = (REPORT,)
    # What has to come out
    exit_code: int = 0
    report_has: tuple = ()
    file_after: bytes = None  # what is left of the test file: nothing, except in two cases


CASES = [
    Case(
        'normal run',
        report_has=[
            'started at priority 150, running at 5',
            '1 WRITE: ok, 4096 bytes',
            '2 READ BACK: ok, all 4096 bytes match',
            '3 DELETE: ok',
            '4 GONE: ok',
            'RESULT: WRITE TEST PASSED (0)\nEND\n',
        ],
    ),
    # A file with this name is there already
    Case(
        'leftover from an earlier run',
        file_before=FIRST_LINE + b'x' * 500,
        report_has=['0 leftover from an earlier run: removed', 'PASSED'],
    ),
    Case('empty leftover', file_before=b'', report_has=['removed', 'PASSED']),
    Case(
        "someone else's file with that name is left alone",
        file_before=b'not ours',
        exit_code=7,
        report_has=['left alone', 'FAILED (7)'],
        file_after=b'not ours',
    ),
    # Storage errors
    Case(
        'storage is read-only',
        refusing(EROFS, creates_test_file),
        exit_code=10,
        report_has=['cannot create the file', 'FAILED (10)', 'END'],
    ),
    Case(
        'storage cannot be looked at',
        refusing(EIO, is_test_file),
        exit_code=8,
        report_has=['cannot look'],
    ),
    Case(
        'storage full',
        failing('write', ENOSPC),
        exit_code=11,
        report_has=['stopped after 0 bytes', '3 DELETE: ok', '4 GONE: ok'],
    ),
    Case(
        'flush fails',
        failing('sync', EIO),
        exit_code=12,
        report_has=['flush to storage failed', '3 DELETE: ok', '4 GONE: ok'],
    ),
    Case(
        'read-back fails',
        failing('read', EIO),
        exit_code=14,
        report_has=['2 READ BACK: failed', '4 GONE: ok'],
    ),
    Case(
        'one wrong bit in read-back',
        FlipsOneBit,
        exit_code=15,
        report_has=['NOT the same', '4 GONE: ok'],
    ),
    Case('storage takes it in small pieces', TakesSmallPieces, report_has=['PASSED']),
    Case(
        'delete works on second try',
        DeletesAtSecondTry,
        report_has=['3 DELETE: ok', 'PASSED'],
    ),
    Case(
        'delete refused is reported',
        refusing(EROFS, deletes),
        exit_code=16,
        report_has=['3 DELETE: failed', 'NOT confirmed'],
        file_after=ANY_CONTENT,
    ),
    # The report on the USB drive
    Case('USB stick pulled during the test', failing('write', EIO, path=REPORT, good_ones=1)),
    Case('report cannot be opened: nothing is written', refusing(EIO, is_report), exit_code=4),
    Case('no report name given', arguments=(), exit_code=2),
    # Priority and signals
    Case('priority cannot be lowered: nothing is written', FixedPriority, exit_code=6),
    *[
        Case(
            'crash signal %d while the file exists: file removed' % number,
            signal_during('write', number),
            exit_code=90,
        )
        for number in CRASH_SIGNALS
    ],
    Case('crash during read-back: file removed', signal_during('read', 11), exit_code=90),
    Case(
        'time limit hit during flush: file removed',
        signal_during('sync', ALARM_SIGNAL),
        exit_code=91,
    ),
]


def run_case(number):
    test = CASES[number]
    files = dict(UNIT_FILES)
    if test.file_before is not None:
        files[TEST_FILE] = test.file_before
    unit = test.unit('out/writetest', ['writetest', *test.arguments], files).run()
    report = files.pop(REPORT, b'').decode('latin1')
    problems = wrong_exit(unit, test.exit_code) + missing_texts(report, test.report_has)

    content = files.pop(TEST_FILE, None)
    if test.file_after is ANY_CONTENT:
        if content is None:
            problems.append('the test file is gone')
    elif content != test.file_after:
        problems.append('content of the test file at the end: %s' % (content and content[:40]))
    if files != UNIT_FILES:
        problems.append('files changed: %s' % {path: c[:40] for path, c in files.items()})
    touched = {request.path for request in unit.opened} | set(unit.deleted)
    if touched - {TEST_FILE, REPORT, '/dev/null'}:
        problems.append('opened or deleted other files: %s' % touched)

    if test.name == 'normal run':
        if unit.synced != [TEST_FILE] or unit.deleted != [TEST_FILE]:
            problems.append('flushed %s, deleted %s' % (unit.synced, unit.deleted))
        if abs(unit.alarm_seconds - 30) >= 0.01:
            problems.append('the time limit is %s s' % unit.alarm_seconds)
    return problems, report


if __name__ == '__main__':
    sys.exit(run_cases([case.name for case in CASES], run_case, sys.argv[1:]))
