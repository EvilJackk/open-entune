"""Tests guide, which asks the owner to press a button and then to select reverse for a while.

It runs with the unit's real libacua.so in a truck that shows the messages, presses buttons, shifts
to reverse and writes its message history, log and tap recorder as firmware 0141 does.

    python test_guide.py [part of a case name]
    python test_guide.py -v [sleep factor]      one normal run, with every kernel call
"""

import os
import struct
import sys
from dataclasses import dataclass, field

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import EIO, PROT_WRITE, WRITE, Failure, words
from emu_truck import (
    APP_ROW,
    BEEP,
    CAMERA_ROW,
    CAMERA_SCREEN,
    CAMERA_THREAD,
    HISTORY,
    HISTORY_THREADS_USED,
    LOG,
    MESSAGE_AREA,
    NO,
    NORMAL_PICTURE_LINE,
    OK,
    ONE_BUTTON,
    RECORDER,
    REFUSED,
    REVERSE_SIGNAL,
    SCREEN_LINE,
    SCREEN_THREAD,
    SECRET,
    TEXT_AREA,
    TEXT_LOCK,
    THREAD_TABLE,
    TWO_BUTTONS,
    YES,
    TruckInUse,
    few_free_slots,
    lock_taken,
    messages_switched_off,
    refuse,
    run_in_truck,
    signal_while_locked,
    without,
)
from testing import missing_texts, run_cases, wrong_exit

REPORT, HEADER_LIST = '/report', '/list'
CRASH_SIGNAL, ALARM_SIGNAL = 11, 14
LONGEST_LIST = 131072  # headers that guide keeps

# The messages guide shows
WELCOME = 'Test started. Stay parked. Press OK.'
PRESS_NO = 'Button test. Please press No.'
PRESS_YES = ' Do the reverse test now? Please press Yes.'  # after what it read for the button test
READ_NO = 'You pressed No.' + PRESS_YES
READ_YES = 'You pressed Yes.' + PRESS_YES
NOT_READ = 'Button not read.' + PRESS_YES
SHIFT = 'Foot on brake. Press OK, shift to reverse for 10 seconds, then Park.'
THE_END = 'All done. Press OK, then unplug the USB drive.'
ALL_MESSAGES = [WELCOME, PRESS_NO, READ_NO, SHIFT, THE_END]

# What the owner does when all goes well: (button, ms until it is pressed) for each message
USUAL = [(OK, 1500), (NO, 2000), (YES, 2500), (OK, 3000), (OK, 2000)]
UNIT_REFUSES = (REFUSED, 50)


class GuideTruck(TruckInUse):
    """The truck guide was made for. The program must not depend on these button numbers."""

    buttons = {OK: (400, 330, 0x31531), YES: (250, 330, 0x31543), NO: (550, 330, 0x31544)}
    presses = USUAL
    # Reverse: 'on' or 'off', so many ms after the owner pressed OK for the message SHIFT
    reverse = [(3000, 'on'), (13000, 'off')]
    # Where the unit shows it: 'log' = the display lines in the log, 'message' = a message from the
    # camera program, 'sensor' = the reverse signal's own log line, 'screen' = as the real truck
    # did: the camera's screen opens and closes, and only the end has a display line
    signs = ('log', 'message', 'sensor')
    pulled_after = None  # the USB drive is gone after this many messages

    def message_shown(self, index, ms_until_press):
        if self.shown[index].text == SHIFT:
            for ms, state in self.reverse:
                self.after(ms_until_press + ms, self.shift, state == 'on')

    def shift(self, reverse):
        self.camera_on = reverse
        if 'screen' in self.signs:
            self.write_log(9, SCREEN_LINE % ('Show' if reverse else 'Hide', CAMERA_SCREEN))
            if not reverse:
                self.write_log(15, NORMAL_PICTURE_LINE)
        if 'sensor' in self.signs:
            self.write_log(13, 'REL    2000 LSDRV: LineSensDrv_RevSndMsg :%02X\r\n' % reverse)
        if 'message' in self.signs:
            sender = CAMERA_THREAD << 16 | CAMERA_THREAD
            message = words(self.tick(), sender, REVERSE_SIGNAL | 8 << 16, 0)
            message += bytes([0, 6, 0, 1, 0x5C, 0x25, 0xFB, reverse])
            self.pass_through_slot(SCREEN_THREAD, CAMERA_THREAD, message)
            self.add_to_history(CAMERA_ROW, CAMERA_THREAD, SCREEN_THREAD, REVERSE_SIGNAL, 8)
        if 'log' in self.signs:
            picture = 0 if reverse else 3
            self.write_log(
                15,
                'REL    8000 IMPORTANT\t Dispmng_Set_Display(189)\t 0x%d 1 1  5 5  2 5 5 0  '
                '1019 1 \r\n' % picture,
            )
            self.write_log(
                15,
                'REL    8000 DEBUG\t ggx_DispHWSys_SetDisplay(347)\t0 24 0xfff 0x38 0x34 0xac  '
                '%d 3 0  5 5 2 10 \r\n' % picture,
            )

    def answer_write(self, connection, message):
        path = self.path_of(connection)
        if path and self.pulled_after and len(self.shown) >= self.pulled_after:
            self.writes.append((self.ms(), path))
            return Failure(EIO)
        return super().answer_write(connection, message)


class FloodedTruck(GuideTruck):
    """The other programs send far more messages than guide's list can hold."""

    sleep_factor = 1

    def other_programs(self):
        for row in range(HISTORY_THREADS_USED):
            if row != APP_ROW:
                for _ in range(19):
                    self.add_to_history(row, 1, 0x400 + row, 7, 0)
        self.after(20, self.other_programs)


@dataclass
class Case:
    name: str
    # What happens: the class of the truck, and attributes of it that are different
    truck: type = GuideTruck
    simulated: dict = field(default_factory=dict)
    change: object = None  # what is different in shared memory, see run_in_truck
    arguments: tuple = (REPORT, HEADER_LIST)
    # What has to come out
    exit_code: int = 0
    shown: list = field(default_factory=ALL_MESSAGES.copy)
    report_has: tuple = ()
    report_lacks: tuple = ()
    report_complete: bool = True


CASES = [
    Case(
        'everything readable, true speed',
        simulated=dict(sleep_factor=1),
        report_has=[
            " ms: history yes, receiver's copy 0, message slot 0",
            "history yes, receiver's copy 3, message slot 3",
            "receiver's copy 2, message slot 2",
            'BUTTON TEST: asked for No, read 3',
            'MENU TEST: asked for Yes, read 2',
            'seen and over. camera on 1, off 1, reverse signal changes 2',
            'tap x=550 y=330 button=31544',
            'buttons SEEN, reverse 1',
            'Dispmng_Set_Display(189)',
            'LineSensDrv_RevSndMsg :01',
            'number f010 data',
        ],
    ),
    # One or more of the ways to see an answer do not work
    Case(
        'tap recorder off',
        simulated=dict(recorder_on=False),
        report_has=['read 3 (3', 'Yes, read 2'],
        report_lacks=['tap x='],
    ),
    Case(
        'answer slot used again at once',
        simulated=dict(slot_keeps_answer=False),
        report_has=['copy 3, message slot -1'],
    ),
    Case(
        'receiver not found, slot has it',
        simulated=dict(receiver_shows='not listed', sleep_factor=1),
        report_has=['receiver not in the thread table', 'copy -1, message slot 3'],
    ),
    Case(
        'only the recorder knows the button',
        simulated=dict(receiver_shows='not listed', slot_keeps_answer=False),
        shown=[WELCOME, PRESS_NO, NOT_READ, SHIFT, THE_END],
        report_has=['read -2', 'asked for Yes, read 2'],
    ),
    Case(
        'recorder says No at the menu',
        simulated=dict(
            receiver_shows='not listed',
            slot_keeps_answer=False,
            presses=[(OK, 1500), (NO, 2000), (NO, 900), (OK, 2000)],
        ),
        shown=[WELCOME, PRESS_NO, NOT_READ, THE_END],
        report_has=['asked for Yes, read 3', 'skipped, No was pressed'],
    ),
    Case(
        'only the history knows an answer came',
        simulated=dict(receiver_shows='not listed', slot_keeps_answer=False, recorder_on=False),
        shown=[WELCOME, PRESS_NO, NOT_READ, SHIFT, THE_END],
        report_has=['asked for Yes, read -2'],
    ),
    Case(
        'receiver holds another message',
        simulated=dict(receiver_shows='other message', sleep_factor=1),
        report_has=['copy -1, message slot 3'],
    ),
    Case(
        'no history, slot has it',
        simulated=dict(history_readable=False, sleep_factor=1),
        report_has=['history no (0 headers)', 'history no, receiver'],
    ),
    Case(
        'no answer can be seen at all',
        simulated=dict(answers_visible=False),
        shown=[WELCOME, SHIFT, THE_END],
        report_has=['no answer seen', 'buttons NOT SEEN', 'seen and over'],
    ),
    # The owner or the unit does something else
    Case(
        'nobody presses anything, no reverse',
        simulated=dict(presses=[], reverse=[]),
        shown=[WELCOME, SHIFT, THE_END],
        report_has=['nothing seen', 'reverse 0'],
    ),
    Case(
        'user presses Yes, then No',
        simulated=dict(presses=[(OK, 1500), (YES, 900), (NO, 900), (OK, 2000)]),
        shown=[WELCOME, PRESS_NO, READ_YES, THE_END],
        report_has=['read 2 (3', 'asked for Yes, read 3', 'REVERSE TEST: skipped', 'reverse -1'],
    ),
    Case(
        'unit refuses once, then shows it',
        simulated=dict(presses=[UNIT_REFUSES] + USUAL),
        shown=[WELCOME] + ALL_MESSAGES,
        report_has=['could not show it'],
    ),
    Case(
        'unit always refuses',
        simulated=dict(presses=[UNIT_REFUSES] * 9),
        exit_code=20,
        shown=[WELCOME] * 3,
        report_has=['STOPPED (20)'],
    ),
    Case(
        'unit refuses the reverse message',
        simulated=dict(presses=USUAL[:3] + [UNIT_REFUSES] * 3 + [(OK, 2000)], reverse=[]),
        shown=[WELCOME, PRESS_NO, READ_NO, SHIFT, SHIFT, SHIFT, THE_END],
        report_has=['nothing seen'],
    ),
    # Reverse, seen in different ways
    Case(
        'camera seen only in the log',
        simulated=dict(signs=('log',)),
        report_has=['camera on 1, off 1, reverse signal changes 0', 'MESSAGES: 0'],
    ),
    Case(
        'camera seen only as messages',
        simulated=dict(signs=('message',), sleep_factor=1),
        report_has=['camera on 1, off 1', 'MESSAGES: 2'],
    ),
    Case(
        'as on the truck',
        simulated=dict(signs=('screen',)),
        report_has=['seen and over. camera on 1, off 1, reverse signal changes 0', 'MESSAGES: 0'],
    ),
    Case(
        'as on the truck, reverse twice',
        simulated=dict(
            signs=('screen',),
            reverse=[(2000, 'on'), (5000, 'off'), (8000, 'on'), (20000, 'off')],
        ),
        report_has=['reverse 1'],
    ),
    Case(
        'as on the truck, reverse for three minutes',
        simulated=dict(signs=('screen',), reverse=[(2000, 'on'), (182000, 'off')]),
        report_has=['reverse 1'],
    ),
    Case(
        'as on the truck, reverse never ends',
        simulated=dict(signs=('screen',), reverse=[(2000, 'on')]),
        exit_code=21,
        shown=[WELCOME, PRESS_NO, READ_NO, SHIFT],
        report_has=['reverse 2'],
    ),
    Case(
        'only the reverse signal seen',
        simulated=dict(signs=('sensor',)),
        report_has=['camera on 0, off 0, reverse signal changes 2'],
    ),
    Case('reverse leaves no trace', simulated=dict(signs=()), report_has=['nothing seen']),
    Case(
        'log not readable',
        simulated=dict(log_readable=False, sleep_factor=1),
        report_has=['log not used', 'camera on 1, off 1'],
    ),
    Case(
        'reverse never ends',
        simulated=dict(reverse=[(3000, 'on')]),
        exit_code=21,
        shown=[WELCOME, PRESS_NO, READ_NO, SHIFT],
        report_has=['seen, end not seen', 'reverse 2'],
    ),
    Case(
        'reverse before pressing OK',
        simulated=dict(presses=USUAL[:3] + [None, (OK, 2000)]),
        report_has=['reverse was seen before any button', 'seen and over'],
    ),
    Case(
        'reverse twice',
        simulated=dict(
            signs=('log', 'sensor'),
            reverse=[(2000, 'on'), (5000, 'off'), (8000, 'on'), (20000, 'off')],
        ),
        report_has=['reverse 1'],
    ),
    # Full lists, the USB drive, the start
    Case(
        'history already full',
        simulated=dict(old_messages=33),
        report_has=['history ok (19 headers)'],
    ),
    Case(
        'tap recorder starts again in between',
        simulated=dict(recorder_used=0x3FF0),
        report_has=['read 3 (3'],
    ),
    Case('far too many messages', FloodedTruck, report_has=['%d written' % LONGEST_LIST]),
    Case(
        'stick pulled after the second message',
        simulated=dict(pulled_after=2),
        report_complete=False,
    ),
    Case(
        'started at priority 150',
        simulated=dict(priority=150),
        report_has=['started at priority 150, running at 5'],
    ),
    Case('no arguments', arguments=(), exit_code=2, shown=[]),
    Case(
        'priority cannot be lowered', simulated=dict(call_sched_set=refuse), exit_code=6, shown=[]
    ),
    Case('text lock held by someone else', change=lock_taken, exit_code=15, shown=[]),
    Case(
        'few free slots',
        change=few_free_slots(300),
        exit_code=11,
        shown=[],
        report_has=['only 300 free'],
    ),
    Case('messages switched off', change=messages_switched_off, exit_code=13, shown=[]),
    Case(
        'crash while holding the lock',
        signal_while_locked(GuideTruck, CRASH_SIGNAL, messages_before=2),
        exit_code=90,
        shown=[WELCOME],
    ),
    Case(
        'time-out while holding the lock',
        signal_while_locked(GuideTruck, ALARM_SIGNAL, messages_before=2),
        exit_code=91,
        shown=[WELCOME],
    ),
    # Signal 1 to the screen program is the beep, the others are the messages
    *[
        Case(
            'signal %d fails' % number,
            simulated=dict(failing_signal=number),
            exit_code=exit_code,
            shown=ALL_MESSAGES[: max(0, number - 2)],
        )
        for number, exit_code in ((1, 14), (2, 15), (3, 16), (4, 17), (5, 18))
    ],
    *[
        Case(
            'missing ' + path.rsplit('/', 1)[1],
            change=without(path),
            exit_code=10,
            shown=[],
            report_has=['READY: no'],
        )
        for path in (
            MESSAGE_AREA,
            THREAD_TABLE,
            TEXT_AREA,
            '/tmp/SHM/MM21_EVENT_TABLE',
            '/tmp/SHM/System_Mutex',
        )
    ],
]


def run(case, verbose=False):
    """Returns the truck after the run, and the report."""
    truck = run_in_truck(
        case.truck,
        'out/guide',
        list(case.arguments),
        case.change,
        verbose=verbose,
        **case.simulated,
    )
    return truck, truck.files.get(REPORT, b'').decode('latin1')


def check(case, truck, report):
    problems = wrong_exit(truck, case.exit_code) + truck.mistakes
    problems += missing_texts(report, case.report_has)
    problems += ['unexpected text: ' + text for text in case.report_lacks if text in report]
    problems += check_messages(case, truck)
    problems += check_nothing_private(truck, report)
    problems += check_only_reads(truck)
    if truck.semaphores.get(TEXT_LOCK) != 1 and case.change is not lock_taken:
        problems.append('text lock left closed')
    if max(truck.priorities, default=0) > 50:
        problems.append('priority went up to %d' % max(truck.priorities))
    if case.exit_code in (0, 21) and case.report_complete:
        if 'RESULT: DONE' not in report or not report.endswith('END\n'):
            problems.append('report not finished')
        problems += check_header_list(case, truck)
    return problems


def check_messages(case, truck):
    problems = []
    texts = [message.text for message in truck.shown]
    if texts != case.shown:
        problems.append('messages shown: %s' % texts)
    for message in truck.shown:
        expected = TWO_BUTTONS if 'Please press' in message.text else ONE_BUTTON
        if message.buttons != expected:
            problems.append('wrong buttons %d for: %s' % (message.buttons, message.text))
    beeps = [message for message in truck.received if message.number == BEEP]
    if len(truck.received) != len(truck.shown) + len(beeps) or len(beeps) > 2:
        problems.append('extra messages were sent')
    if any(message.receiver != SCREEN_THREAD for message in truck.received):
        problems.append('message to someone else')
    if texts and texts[-1] == THE_END:
        if any(ms >= truck.shown[-1].ms for ms, _ in truck.writes):
            problems.append('wrote to the drive after the last message')
    return problems


def check_nothing_private(truck, report):
    """SECRET must not be in the report, neither as text nor as hex numbers."""
    problems = []
    if any(part in report for part in ('SECRET', '555', '53 45 43', '35 35 35', '35 2d 30')):
        problems.append('private text in the report')
    if SECRET[:6] in truck.files.get(HEADER_LIST, b''):
        problems.append('private text in the list')
    return problems


def check_only_reads(truck):
    problems = []
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    written = [r.path for r in truck.opened if r.flags & WRITE]
    if set(written) - {REPORT, HEADER_LIST} or truck.deleted:
        problems.append('opened for writing %s, deleted %s' % (written, truck.deleted))
    writable = [
        mapping
        for mapping in truck.mappings
        if mapping.protection & PROT_WRITE
        and mapping.offset in (LOG, RECORDER, HISTORY)
        and mapping.size > 0x1000
    ]
    # After a failed signal the library itself opens the log to write an error line
    if writable and not truck.failing_signal:
        problems.append('own mapping writable %s' % writable)
    return problems


def check_header_list(case, truck):
    """The list must have every message header that was in the history, and no others."""
    content = truck.files[HEADER_LIST]
    listed = [struct.unpack_from('<2I4H', content, i) for i in range(0, len(content), 16)]
    if case.truck is FloodedTruck:
        if len(listed) != LONGEST_LIST:
            return ['list length %d' % len(listed)]
        return []
    problems = []
    listed = set(listed)
    invented = listed - set(truck.headers)
    if invented:
        problems.append('headers that were never sent: %s' % list(invented)[:3])
    if truck.sleep_factor == 1:
        # The list is written shortly before the last message
        list_time = truck.shown[-1].ms - 3000
        missed = [h for h in truck.headers if h[0] < list_time and h not in listed]
        if missed:
            problems.append('%d of %d message headers missed' % (len(missed), len(truck.headers)))
        times = [ms for ms, _ in truck.writes]
        longest_pause = max((b - a for a, b in zip(times, times[1:])), default=0)
        if longest_pause < 1000:
            problems.append('drive written all the time')
    return problems


def run_case(number):
    truck, report = run(CASES[number])
    return check(CASES[number], truck, report), report


def show_normal_run(sleep_factor):
    truck, report = run(Case('normal', simulated={'sleep_factor': sleep_factor}), verbose=True)
    print('exit', truck.exit, 'log', truck.log, truck.output, '\n' + report)
    for message in truck.shown:
        print(message)
    print(len(truck.files.get(HEADER_LIST, b'')) // 16, 'headers', truck.writes)


if __name__ == '__main__':
    if sys.argv[1:2] == ['-v']:
        show_normal_run(int(sys.argv[2]) if len(sys.argv) > 2 else 10)
        sys.exit()
    sys.exit(run_cases([case.name for case in CASES], run_case, sys.argv[1:]))
