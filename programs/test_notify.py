"""Tests notify, which gives one beep and shows one message on the unit's screen.

It runs with the unit's real libacua.so. The shared memory is made by the unit's own start-up code.

    python test_notify.py [part of a case name]
    python test_notify.py -v      one normal run, with every kernel call
"""

import os
import struct
import sys
from dataclasses import dataclass

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import EAGAIN, EBADF, EIO, EROFS, WRITE, Failure, parse_open
from emu_lib import LibUnit
from emu_truck import (
    APP_THREAD,
    BEEP,
    FREE_COUNT,
    MESSAGE_AREA,
    MESSAGE_SERVER,
    ONE_BUTTON,
    SCREEN_SERVER,
    SCREEN_THREAD,
    SHOW,
    SLOTS,
    TEXT_AREA,
    TEXT_AREA_USED,
    TEXT_LENGTH,
    TEXT_LOCK,
    Truck,
    few_free_slots,
    lock_taken,
    messages_switched_off,
    refuse,
    run_in_truck,
    signal_while_locked,
    without,
)
from testing import missing_texts, run_cases, wrong_exit

REPORT = '/report'
TEXT = 'This test is done. You can unplug the USB drive and turn off the truck.'
CRASH_SIGNAL, ALARM_SIGNAL = 11, 14

# What has to exist before notify may start: the unit's own start-up code makes all of it
SHARED_MEMORY = [
    MESSAGE_AREA,
    '/tmp/SHM/System_Mutex',
    '/tmp/SHM/System_Interlocked',
    '/tmp/SHM/MM21_SEMAPHORE_TABLE',
    '/tmp/SHM/MM21_SEMAPHORE_MUTEX_mtx',
    '/tmp/SHM/MM21_MEM_MUTEX_mtx',
    '/tmp/SHM/MM21_EVENT_TABLE',
    '/tmp/SHM/MM21_SEMAPHORE_SEMAPHORE00000_mtx',
    '/tmp/SHM/MM21_SEMAPHORE_MUTEX00000_mtx',
    '/tmp/SHM/TTBL',
    '/tmp/SHM/MM21_SEMAPHORE_SEMAPHORE00001_mtx',
    '/tmp/SHM/MM21_SEMAPHORE_MUTEX00001_mtx',
    '/tmp/SHM/MM21MSGLOG_ENABLE_FLAG',
    TEXT_AREA,
]


# Trucks in which something is different


class StartedAt150(Truck):
    priority = 150


class NoMessageServer(Truck):
    servers = (SCREEN_SERVER,)


class NoScreenProgram(Truck):
    servers = (MESSAGE_SERVER,)


class ScreenNotRegistered(Truck):
    node = 1


class SignalFails(Truck):
    def call_msg_send_pulse(self, *_):
        return Failure(EAGAIN)


class StaleConnection(Truck):
    """The first connection has gone bad: the library must open a new one and send only once."""

    failed = False

    def call_msg_send_pulse(self, *arguments):
        if not self.failed:
            self.failed = True
            return Failure(EBADF)
        return super().call_msg_send_pulse(*arguments)


class FixedPriority(Truck):
    call_sched_set = refuse


class NoReport(Truck):
    def answer_open(self, connection, message):
        if parse_open(message).path == REPORT:
            return Failure(EROFS)
        return super().answer_open(connection, message)


class PulledAfterBeep(Truck):
    """The USB drive is gone after the beep: every later write to the report fails."""

    def answer_write(self, connection, message):
        if self.received and self.path_of(connection) == REPORT:
            return Failure(EIO)
        return super().answer_write(connection, message)


def no_text_lock(shared, semaphores):
    del semaphores[TEXT_LOCK]


def small_text_area(shared, semaphores):
    shared[TEXT_AREA] = shared[TEXT_AREA][:0x800]


@dataclass
class Case:
    name: str
    truck: type = Truck
    text: str = TEXT
    arguments: tuple = None  # instead of report and text
    change: object = None  # what is different in shared memory, see run_in_truck
    # What has to come out
    exit_code: int = 0
    messages: tuple = ()  # that reach the screen program
    writes_text: bool = False  # into the shared text area
    report_has: tuple = ()


BOTH = {'messages': (BEEP, SHOW), 'writes_text': True}

CASES = [
    Case(
        'normal run',
        **BOTH,
        report_has=[
            '4 MESSAGE: sent, 71 characters',
            '5 AFTER: 1024 free',
            'RESULT: BOTH MESSAGES SENT (0)\nEND\n',
        ],
    ),
    Case('longest text, 640', text='A' * 640, **BOTH, report_has=['sent, 640 characters']),
    Case(
        'started at priority 150',
        StartedAt150,
        **BOTH,
        report_has=['started at priority 150, running at 5'],
    ),
    # Wrong arguments
    Case('text too long', text='A' * 641, exit_code=3),
    Case('empty text', text='', exit_code=3),
    Case('text with odd characters', text='caf\xe9', exit_code=3),
    Case('no text given', arguments=[REPORT], exit_code=2),
    Case('report cannot be opened', NoReport, exit_code=4),
    Case('priority cannot be lowered', FixedPriority, exit_code=6),
    # The unit is not ready, or not as expected
    Case(
        'too few free slots',
        change=few_free_slots(300),
        exit_code=11,
        report_has=['only 300 free'],
    ),
    Case(
        'messages switched off',
        change=messages_switched_off,
        exit_code=13,
        report_has=['switched off'],
    ),
    Case(
        'text lock does not exist',
        change=no_text_lock,
        exit_code=12,
        report_has=['2 CONNECT: failed'],
    ),
    Case(
        'text area too small',
        change=small_text_area,
        exit_code=12,
        report_has=['text area 2048 bytes'],
    ),
    # Sending fails
    Case('message server missing', NoMessageServer, exit_code=14, report_has=['3 BEEP: not sent']),
    Case(
        'screen program not registered',
        ScreenNotRegistered,
        exit_code=14,
        report_has=['3 BEEP: not sent'],
    ),
    Case(
        'signal to the screen program fails',
        SignalFails,
        exit_code=14,
        report_has=['3 BEEP: not sent'],
    ),
    Case('connection went stale once', StaleConnection, **BOTH),
    Case(
        'text lock held by someone else',
        change=lock_taken,
        exit_code=15,
        messages=(BEEP,),
        report_has=['text area is busy'],
    ),
    Case(
        'crash while holding the lock',
        signal_while_locked(Truck, CRASH_SIGNAL, messages_before=1),
        exit_code=90,
        messages=(BEEP,),
    ),
    Case(
        'time-out while holding the lock',
        signal_while_locked(Truck, ALARM_SIGNAL, messages_before=1),
        exit_code=91,
        messages=(BEEP,),
    ),
    Case('stick pulled after the beep', PulledAfterBeep, **BOTH),
    *[
        Case(
            'missing ' + path.rsplit('/', 1)[1],
            change=without(path),
            exit_code=10,
            report_has=['1 READY: no'],
        )
        for path in SHARED_MEMORY
    ],
    # The library keeps the messages until the screen program is there
    Case('screen program not open yet', NoScreenProgram, writes_text=True),
]


def run(case, verbose=False):
    """Returns the truck after the run, and the report."""
    arguments = [REPORT, case.text] if case.arguments is None else case.arguments
    truck = run_in_truck(
        case.truck, 'out/notify', arguments, case.change, seconds=60, verbose=verbose
    )
    return truck, truck.files.get(REPORT, b'').decode('latin1')


def check(case, truck, report):
    problems = wrong_exit(truck, case.exit_code) + missing_texts(report, case.report_has)
    messages = [(message.number, message.receiver) for message in truck.received]
    if messages != [(number, SCREEN_THREAD) for number in case.messages]:
        problems.append('messages %s' % [(hex(a), hex(b)) for a, b in messages])
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    written = [r.path for r in truck.opened if r.flags & WRITE and r.path != REPORT]
    if written or truck.deleted:
        problems.append('opened for writing %s, deleted %s' % (written, truck.deleted))
    if truck.priority != 5 and case.exit_code not in (6, 90, 91):
        problems.append('ended at priority %d' % truck.priority)

    if case.change is lock_taken:
        if abs(truck.waited_ms - 500) >= 5:
            problems.append('waited %s ms for the lock' % truck.waited_ms)
    elif truck.semaphores.get(TEXT_LOCK, 1) != 1:
        problems.append('text lock left closed')
    if case.exit_code in (90, 91) and ('post', TEXT_LOCK) not in truck.semaphore_log:
        problems.append('lock not given back')
    if not case.writes_text and TEXT_AREA in truck.shared:
        if truck.shared[TEXT_AREA].content() != truck.shared_before[TEXT_AREA]:
            problems.append('text area changed')
    if case.messages == (BEEP, SHOW) and len(messages) == 2:
        problems += check_both_messages(case, truck)
    return problems


def check_both_messages(case, truck):
    """The two messages must be exactly what the unit's own app program would send."""
    problems = []
    beep, show = truck.received
    # Sender twice, number, length of the content and an empty byte
    if (
        struct.unpack_from('<4HB', beep.data, 4) != (APP_THREAD, APP_THREAD, BEEP, 2, 0)
        or len(beep.data) != 18
        or beep.data[16:] != b'\0\0'
        or beep.code
    ):
        problems.append('beep message wrong %s' % beep.data.hex())
    if (
        struct.unpack_from('<4HB', show.data, 4) != (APP_THREAD, APP_THREAD, SHOW, 0, 0)
        or len(show.data) != 16
        or show.code
    ):
        problems.append('show message wrong %s' % show.data.hex())

    text = case.text.encode('utf-32-le') + bytes(4)
    length_and_buttons = struct.unpack_from('<2I', show.text_area, TEXT_LENGTH)
    if not show.text_area.startswith(text) or length_and_buttons != (len(case.text), ONE_BUTTON):
        problems.append('text area wrong')
    if (
        truck.shared[TEXT_AREA].content()[TEXT_AREA_USED:]
        != (truck.shared_before[TEXT_AREA][TEXT_AREA_USED:])
    ):
        problems.append('wrote past the text area')
    if show.lock_count != 1:
        problems.append('lock still closed when the message arrived')

    if show.time - beep.time < 1.5e9:
        problems.append('only %.1f s from beep to message' % ((show.time - beep.time) / 1e9))
    if truck.priority_when_sending != 50:
        problems.append('sent at priority %d' % truck.priority_when_sending)
    if max(truck.priorities) > 50:
        problems.append('priority went up to %d' % max(truck.priorities))
    # The library itself loses one slot when a connection goes stale
    expected = SLOTS - 1 if case.truck is StaleConnection else SLOTS
    free = struct.unpack_from('<H', truck.shared[MESSAGE_AREA].memory, FREE_COUNT)[0]
    if free != expected:
        problems.append('%d slots are free, expected %d' % (free, expected))
    return problems


def check_text_format():
    """The text format notify writes must be the one of the unit's own converter."""
    unit = LibUnit('out/convcheck', ['convcheck'], {}).run()
    characters = struct.unpack('<6I', 'OK. 1\0'.encode('utf-32-le'))
    expected = ' '.join('%08x' % character for character in characters)
    return missing_texts(unit.output.decode(), [expected]), ''


def run_case(number):
    if number == len(CASES):
        return check_text_format()
    truck, report = run(CASES[number])
    return check(CASES[number], truck, report), report


if __name__ == '__main__':
    if sys.argv[1:] == ['-v']:
        truck, report = run(CASES[0], verbose=True)
        print('exit', truck.exit, 'log', truck.log, truck.output, '\n' + report)
        sys.exit()
    names = [case.name for case in CASES] + ["text format equals the unit's own converter"]
    sys.exit(run_cases(names, run_case, sys.argv[1:]))
