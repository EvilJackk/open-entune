"""Tests menu, a menu made of Yes/No messages: health check, tap recording and copy of the log.

It runs with the unit's real libacua.so in a truck with a reversing camera and a USB drive.

    python test_menu.py [part of a case name]
    python test_menu.py -v [sleep factor]      one run through all items, with every kernel call

The environment variable MENU can name another program than out/menu.
"""

import os
import random
import re
import struct
import sys
from dataclasses import dataclass

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import (
    DELETE,
    DIRECTORY,
    EIO,
    ENOSPC,
    ENOSYS,
    PROT_WRITE,
    READ,
    SCREEN,
    STATVFS,
    STATVFS_SIZE,
    TRUNCATE,
    WRITE,
    Failure,
    parse_open,
    stat_reply,
    statvfs_reply,
)
from emu_truck import (
    BEEP,
    FREE_COUNT,
    LOG,
    LOG_SIZE,
    MESSAGE_AREA,
    ONE_BUTTON,
    RECORDER_SIZE,
    SCREEN_THREAD,
    SHOW,
    SLOTS,
    TWO_BUTTONS,
    Moment,
    TruckWithCamera,
    after_press,
    after_shown,
    few_free_slots,
    lock_taken,
    messages_switched_off,
    refuse,
    run_in_truck,
    signal_while_locked,
    traces_left,
    without,
)
from testing import list_line, missing_texts, run_cases, wrong_exit

PROGRAM = os.environ.get('MENU', 'out/menu')
CRASH_SIGNAL, ALARM_SIGNAL = 11, 14

DRIVE = '/u/'
REPORT, FILE_LIST, LOG_COPY = DRIVE + 'report.txt', DRIVE + 'files.txt', DRIVE + 'log'

# Storage of the truck, in blocks of 512 bytes: (size, free for use). The system image answers for
# '/', and has no free space to tell.
STORAGE = {
    '/': None,
    '/prog1': (1195968, 455284),
    '/fs/sd0/p3': (40928, 26302),
    '/fs/sd0/p4': (3440576, 942710),
    '/fs/sd0/p5': (1073088, 604994),
    '/fs/sd0/p6': (499648, 468834),
    '/fs/sd0/p7': (1122240, 583796),
}
FREE_MEMORY = 228 * 2**20 + 12345  # the size of /proc

# The messages menu shows
READY = 'Menu ready. Stay parked. Press OK.'
ASK_HEALTH = "1 of 3: Check the unit's health? No = next."
ASK_RECORD = '2 of 3: Record your taps for 2 minutes? No = next.'
ASK_LOG = '3 of 3: Copy the log (can hold phone data)? No = next.'
ASK_FINISH = 'Finish? Yes = finish. No = back to the first item.'
HEALTH_STARTS = 'This takes about half a minute. Press OK and wait for the beep.'
HEALTH_GOOD = 'All 3 system files are good. Free: 1.5 GB storage, 228 MB memory.'
HEALTH_3_BAD = '3 of 16 files are not as expected. See report.txt. Press OK.'
OTHER_VERSION = 'This unit has a different version than our list. Press OK.'
NO_LIST = 'The file list is not on the USB drive. Press OK.'
EMPTY_LIST = 'The file list is empty. Press OK.'
RECORD_STARTS = 'Press OK, then use the screen. No phone, no typing. Beep = it is over.'
RECORDED = 'Recorded %d taps and %d screens. Press OK.'
LOG_COPIED = 'The log is on the USB drive. Press OK.'
LOG_NOT_COPIED = 'The log could not be saved. Is the USB drive full? Press OK.'
FIVE_COPIES = 'Five copies are on the drive already. Press OK.'
FINISHED = 'Finished. Press OK, then unplug the USB drive.'
CLOSED = 'Menu closed. Press OK, then unplug the USB drive.'

QUESTIONS = [ASK_HEALTH, ASK_RECORD, ASK_LOG, ASK_FINISH]
RESULTS_WITH_BEEP = (HEALTH_GOOD, HEALTH_3_BAD, OTHER_VERSION, EMPTY_LIST)
LONGEST_TEXT = 71  # characters

HEALTH_ROUND = [ASK_HEALTH, HEALTH_STARTS, HEALTH_GOOD]
# With TAPS_AND_SCREENS, see below. The screen of the message itself is not counted.
RECORD_ROUND = [ASK_RECORD, RECORD_STARTS, RECORDED % (3, 2)]
LOG_ROUND = [ASK_LOG, LOG_COPIED]
ALL_ITEMS = HEALTH_ROUND + RECORD_ROUND + LOG_ROUND + [ASK_FINISH]

# What the owner presses for these messages (see TruckWithCamera.owner)
SKIP_ALL = 'OK No No No Yes OK'
ONLY_HEALTH = 'OK Yes OK OK No No Yes OK'
ONLY_RECORD = 'OK No Yes OK OK No Yes OK'
ONLY_LOG = 'OK No No Yes OK Yes OK'
CHOOSE_ALL = 'Yes OK OK Yes OK OK Yes OK '
ALL_THREE = 'OK ' + CHOOSE_ALL + 'Yes OK'

# What the owner does while the recording runs: ms after its start, method of the truck, arguments.
# The recording ends after 120 s, so the last touch must not be in it.
TAPS_AND_SCREENS = [
    (5000, 'touch', 101, 201, 0x1701),
    (5100, 'log_screen', 'AUD001_FRM'),
    (20000, 'touch', 102, 202, 0x1702),
    (20100, 'log_screen', 'AUD001_FRM', 'Hide'),
    (20110, 'log_screen', 'APP001_FRM'),
    (119000, 'touch', 103, 203, 0x1703),
    (126000, 'touch', 9, 9, 0x1799),
]


def lines_for_touch(x, y, button):
    lines = []
    for direction in ('down', 'up'):
        lines.append('finger %s x=%d y=%d' % (direction, x, y))
        lines.append('button %s x=%d y=%d number=%x' % (direction, x, y, button))
    return lines


RECORDED_LINES = [
    *lines_for_touch(101, 201, 0x1701),
    '::ShowForm][AUD001_FRM]',
    *lines_for_touch(102, 202, 0x1702),
    '::HideForm][AUD001_FRM]',
    '::ShowForm][APP001_FRM]',
    *lines_for_touch(103, 203, 0x1703),
]

# System files for the health check, and lists of them
SIZES = (0, 1, 64, 65536, 200001, 70000) + (5000,) * 10
SYSTEM_FILES = {'/a/good%d' % i: random.Random(i).randbytes(size) for i, size in enumerate(SIZES)}
UNREADABLE = '/a/readerror'
GOOD_LIST = [list_line(path, SYSTEM_FILES[path]) for path in ('/a/good2', '/a/good3', '/a/good4')]
LIST_WITH_3_BAD = [list_line(*item) for item in list(SYSTEM_FILES.items())[:13]] + [
    list_line('/a/good13', b'x' * 5000),
    list_line('/a/missing', b'12'),
    list_line(UNREADABLE, b'34'),
]
LIST_OF_OTHER_VERSION = GOOD_LIST[:1] + [
    list_line(path, b'another version') for path in ('/a/good3', '/a/good4')
]
WINDOWS_LIST_WITH_JUNK = ['# comment\r\n', '\r\n', 'x' * 2000 + '\n'] + [
    line.replace('\n', '\r\n') for line in GOOD_LIST
]
with open('out/files.txt') as list_file:
    REAL_LIST = list_file.readlines()

# All shared memory the program needs, taken from its source
with open('src/screen.h') as source:
    SHARED_MEMORY = [MESSAGE_AREA] + [
        '/tmp/SHM/' + name for name in re.findall(r'M "(\w+)"', source.read())
    ]


class MenuTruck(TruckWithCamera):
    drive = DRIVE
    file_list = GOOD_LIST  # lines of the list for the health check, None = it is not on the drive
    during_recording = ()  # see TAPS_AND_SCREENS
    slots_used_up = None  # the Moment when other programs take most of the message slots
    pulled = None  # the Moment when the USB drive is pulled
    pulled_during_log_copy = False
    drive_size = None  # bytes: more do not fit on the USB drive
    file_delay = 0  # ms for each 64 KB read from a file or written to the drive
    print_delay = 0  # ms for each line the program prints

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.files.update(SYSTEM_FILES)
        self.files[UNREADABLE] = b'34'
        self.log_when_copied = None
        if self.file_list is not None:
            self.files[FILE_LIST] = ''.join(self.file_list).encode()

    def message_shown(self, index, ms_until_press):
        super().message_shown(index, ms_until_press)
        if self.shown[index].text == RECORD_STARTS:
            for ms, method, *arguments in self.during_recording:
                self.after(ms_until_press + ms, getattr(self, method), *arguments)
        self.at_moment(self.slots_used_up, index, ms_until_press, self.use_up_slots)
        self.at_moment(self.pulled, index, ms_until_press, self.unplug)

    def use_up_slots(self):
        self.shared[MESSAGE_AREA][FREE_COUNT : FREE_COUNT + 2] = struct.pack('<H', 300)

    def answer_open(self, connection, message):
        request = parse_open(message)
        if request.path in STORAGE or request.path == '/proc':
            assert request.flags & 3 == READ, 'directory opened for more than reading'
            self.connections[connection] = {'directory': request.path}
            return 0, b''
        answer = super().answer_open(connection, message)
        if request.path.startswith(LOG_COPY) and request.flags & TRUNCATE:
            self.log_when_copied = self.physical[LOG].content()
            if self.pulled_during_log_copy:
                self.unplug()
        return answer

    def answer_devctl(self, connection, message):
        directory = self.connections.get(connection, {}).get('directory')
        if directory is None:
            return super().answer_devctl(connection, message)
        command, size = struct.unpack_from('<2I', message, 4)
        assert (command, size) == (STATVFS, STATVFS_SIZE) and directory in STORAGE, (
            command,
            directory,
        )
        if STORAGE[directory] is None:
            return Failure(ENOSYS)
        total, free = (512 * blocks for blocks in STORAGE[directory])
        return statvfs_reply(total, free)

    def answer_stat(self, connection, message):
        if self.connections.get(connection, {}).get('directory') == '/proc':
            return 0, stat_reply(FREE_MEMORY, DIRECTORY)
        return super().answer_stat(connection, message)

    def answer_read(self, connection, message):
        path = self.path_of(connection)
        if path == UNREADABLE:
            return Failure(EIO)
        answer = super().answer_read(connection, message)
        if path and not isinstance(answer, Failure):
            self.takes(self.file_delay * len(answer[1]) // 65536)
        return answer

    def answer_write(self, connection, message):
        if connection in SCREEN:
            self.writes.append((self.ms(), 'screen'))
            self.takes(self.print_delay)
        if self.on_drive(self.path_of(connection)):
            self.takes(self.file_delay * len(message) // 65536)
            if self.unplugged:
                return Failure(EIO)
            used = sum(len(self.files[path]) for path in self.files if self.on_drive(path))
            if self.drive_size and used + len(message) - 16 > self.drive_size:
                return Failure(ENOSPC)
        return super().answer_write(connection, message)


@dataclass
class Case:
    name: str
    simulated: dict  # attributes of the truck that are different, see the classes for them
    exit_code: int
    shown: list = None  # all messages, None = not checked
    result: str = None  # the last line of a complete report, None = the report is not checked
    truck: type = MenuTruck
    change: object = None  # what is different in shared memory, see run_in_truck
    arguments: tuple = (REPORT, FILE_LIST, LOG_COPY)
    # What else has to come out
    report_has: tuple = ()
    report_lacks: tuple = ()
    recording: bool = False  # the report has TAPS_AND_SCREENS in the right order
    log_copies: int = 0  # so many, and the last one is the same as the log
    log_copy_deleted: bool = False
    first_message_after: int = 0  # ms after the start: until then the camera is on
    next_message_after: Moment = None  # the camera is on until this moment
    minutes: tuple = None  # the menu is open for (at least, at most)
    free_slots: int = SLOTS  # message slots at the end


def finishes(name, simulated, shown, **expected):
    """The menu starts, is used and ends the normal way."""
    shown = [READY] + shown + [FINISHED]
    return Case(name, simulated, 0, shown, 'DONE (0)', **expected)


def closes(name, simulated, exit_code, shown, **expected):
    """The menu starts, but something is wrong later: it says so, and the report is complete."""
    shown = [READY] + shown + [CLOSED]
    return Case(name, simulated, exit_code, shown, 'DONE (%d)' % exit_code, **expected)


def stops(name, exit_code, simulated=None, shown=(), **expected):
    """Something is wrong at the start: the program stops, usually without a message."""
    result = 'STOPPED (%d)' % exit_code
    return Case(name, simulated or {}, exit_code, list(shown), result, **expected)


CASES = [
    finishes(
        'all three items, true speed',
        dict(owner=ALL_THREE, sleep_factor=1, during_recording=TAPS_AND_SCREENS),
        ALL_ITEMS,
        recording=True,
        report_has=[
            'storage /: 227642 KB free of 597984 KB',
            'storage /fs/sd0/p4: 471355 KB free of 1720288 KB',
            'memory: 228 MB free',
            'files: 3 checked, 3 good, 0 different, 0 missing',
            'LOG COPY 1',
            '3 taps, 2 screens opened',
            'camera off, tap recorder ok',
            'RESULT: DONE (0)',
        ],
        report_lacks=['number=1799'],
    ),
    finishes(
        'health check only',
        dict(owner=ONLY_HEALTH),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
    ),
    finishes(
        'log copy only',
        dict(owner=ONLY_LOG, busy=False),
        [ASK_HEALTH, ASK_RECORD] + LOG_ROUND + [ASK_FINISH],
        log_copies=1,
    ),
    finishes(
        'log copy while the log is busy',
        dict(owner=ONLY_LOG),
        [ASK_HEALTH, ASK_RECORD] + LOG_ROUND + [ASK_FINISH],
    ),
    finishes(
        'recording only',
        dict(owner=ONLY_RECORD, during_recording=TAPS_AND_SCREENS),
        [ASK_HEALTH] + RECORD_ROUND + [ASK_LOG, ASK_FINISH],
        recording=True,
    ),
    finishes('nothing chosen', dict(owner=SKIP_ALL), QUESTIONS),
    finishes(
        'second round',
        dict(
            owner='OK No No No No ' + CHOOSE_ALL + 'No No No No Yes OK',
            during_recording=TAPS_AND_SCREENS,
        ),
        QUESTIONS + ALL_ITEMS + QUESTIONS,
        report_has=['3 taps, 2 screens'],
    ),
    finishes(
        'recording twice',
        dict(
            owner='OK ' + 'No Yes OK OK No No ' * 2 + 'No No No Yes OK',
            during_recording=TAPS_AND_SCREENS,
        ),
        ([ASK_HEALTH] + RECORD_ROUND + [ASK_LOG, ASK_FINISH]) * 2 + QUESTIONS,
    ),
    finishes(
        'sixth log copy',
        dict(owner='OK ' + 'No No Yes OK No ' * 6 + 'No No No Yes OK', busy=False),
        ([ASK_HEALTH, ASK_RECORD] + LOG_ROUND + [ASK_FINISH]) * 5
        + [ASK_HEALTH, ASK_RECORD, ASK_LOG, FIVE_COPIES, ASK_FINISH]
        + QUESTIONS,
        log_copies=5,
    ),
    # The file list
    finishes(
        'some files are not good',
        dict(owner=ONLY_HEALTH, file_list=LIST_WITH_3_BAD),
        [ASK_HEALTH, HEALTH_STARTS, HEALTH_3_BAD, ASK_RECORD, ASK_LOG, ASK_FINISH],
        report_has=[
            'DIFFERENT /a/good13 size 5000 expected 5000',
            'MISSING /a/missing',
            'READ-ERROR /a/readerror',
            '16 checked, 13 good, 2 different, 1 missing',
        ],
    ),
    finishes(
        'list of another version',
        dict(owner=ONLY_HEALTH, file_list=LIST_OF_OTHER_VERSION),
        [ASK_HEALTH, HEALTH_STARTS, OTHER_VERSION, ASK_RECORD, ASK_LOG, ASK_FINISH],
    ),
    finishes(
        'no list on the drive',
        dict(owner='OK Yes OK No No Yes OK', file_list=None),
        [ASK_HEALTH, NO_LIST, ASK_RECORD, ASK_LOG, ASK_FINISH],
    ),
    finishes(
        'the real list, files not there',
        dict(owner=ONLY_HEALTH, file_list=REAL_LIST),
        [ASK_HEALTH, HEALTH_STARTS, OTHER_VERSION, ASK_RECORD, ASK_LOG, ASK_FINISH],
        report_has=['files: 430 checked'],
    ),
    finishes(
        'empty list',
        dict(owner=ONLY_HEALTH, file_list=[]),
        [ASK_HEALTH, HEALTH_STARTS, EMPTY_LIST, ASK_RECORD, ASK_LOG, ASK_FINISH],
    ),
    finishes(
        'list with Windows line ends and rubbish',
        dict(owner=ONLY_HEALTH, file_list=WINDOWS_LIST_WITH_JUNK),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
    ),
    # The tap recorder, slow storage
    finishes(
        'recorder starts again during the recording',
        dict(
            owner=ONLY_RECORD,
            during_recording=TAPS_AND_SCREENS,
            recorder_used=RECORDER_SIZE - 16 * 26,
        ),
        [ASK_HEALTH] + RECORD_ROUND + [ASK_LOG, ASK_FINISH],
        recording=True,
    ),
    finishes(
        'recorder off while recording',
        dict(owner=ONLY_RECORD, during_recording=TAPS_AND_SCREENS, recorder_on=False),
        [ASK_HEALTH, ASK_RECORD, RECORD_STARTS, RECORDED % (0, 2), ASK_LOG, ASK_FINISH],
    ),
    finishes(
        'very slow storage, 20 seconds for each 64 KB',
        dict(owner=ALL_THREE, during_recording=TAPS_AND_SCREENS, file_delay=20000),
        ALL_ITEMS,
    ),
    # One or more of the ways to see an answer do not work
    finishes(
        'slot used again at once',
        dict(owner=ONLY_HEALTH, slot_keeps_answer=False),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
        report_has=['copy 2, message slot -1'],
    ),
    finishes(
        'receiver not found',
        dict(owner=ONLY_HEALTH, receiver_shows='not listed'),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
        report_has=['receiver not in the thread table', 'copy -1, message slot 2'],
    ),
    finishes(
        'receiver holds another answer than the slot',
        dict(owner=SKIP_ALL, receiver_shows='other answer'),
        QUESTIONS,
        report_has=['copy 2, message slot 3'],
    ),
    finishes(
        'only the tap recorder knows',
        dict(owner=ONLY_HEALTH, receiver_shows='not listed', slot_keeps_answer=False),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
        report_has=['copy -1, message slot -1, button 1608', 'message slot -1, button 1626'],
    ),
    finishes(
        'no history',
        dict(owner=SKIP_ALL, history_readable=False),
        QUESTIONS,
        report_has=['history no'],
    ),
    closes(
        'answer cannot be read',
        dict(
            owner='OK Yes OK',
            receiver_shows='not listed',
            slot_keeps_answer=False,
            recorder_on=False,
        ),
        24,
        [ASK_HEALTH],
        report_has=['MENU CLOSED: the button could not be read'],
    ),
    closes('answers cannot be seen at all', dict(owner='OK Yes', answers_visible=False), 23, []),
    closes(
        'nobody presses at the start',
        dict(owner='nobody'),
        23,
        [],
        report_has=['nobody pressed a button'],
    ),
    closes(
        'nobody presses at a question',
        dict(owner='OK No nobody'),
        23,
        [ASK_HEALTH, ASK_RECORD],
    ),
    closes(
        'nobody presses after the health check',
        dict(owner='OK Yes OK nobody'),
        23,
        HEALTH_ROUND,
    ),
    closes(
        'nobody presses before the recording',
        dict(owner='OK No Yes nobody'),
        23,
        [ASK_HEALTH, ASK_RECORD, RECORD_STARTS],
        report_lacks=['RECORDING'],
    ),
    # The unit does not show a message
    Case(
        'unit refuses once, at the start',
        dict(owner='refused ' + SKIP_ALL),
        0,
        [READY, READY] + QUESTIONS + [FINISHED],
        'DONE (0)',
    ),
    finishes(
        'unit refuses twice, at a question',
        dict(owner='OK refused refused No No No Yes OK'),
        [ASK_HEALTH] * 2 + QUESTIONS,
    ),
    stops('unit always refuses', 20, dict(owner='refused ' * 9), [READY] * 3),
    closes(
        'unit starts to refuse',
        dict(owner='OK No ' + 'refused ' * 9),
        27,
        [ASK_HEALTH] + [ASK_RECORD] * 3,
        report_has=['the unit did not show a message'],
    ),
    # The reversing camera: no message and no beep while it is on
    finishes(
        'camera on at the start',
        dict(owner=SKIP_ALL, camera_before=['on'], camera_after_start=[(30000, 'off')]),
        QUESTIONS,
        report_has=['camera ON'],
        first_message_after=30000,
    ),
    finishes(
        'camera on at the start, seen in the other ring',
        dict(
            owner=SKIP_ALL,
            camera_before=['picture off', 'picture on'],
            camera_after_start=[(30000, 'off')],
        ),
        QUESTIONS,
        report_has=['camera ON'],
        first_message_after=30000,
    ),
    finishes(
        'camera went off before the start',
        dict(owner=SKIP_ALL, camera_before=['on', 'off']),
        QUESTIONS,
        report_has=['camera off'],
    ),
    finishes(
        'camera screen only marked to close',
        dict(
            owner=SKIP_ALL,
            camera_before=['on', 'marked to close'],
            camera_after_start=[(30000, 'off')],
        ),
        QUESTIONS,
        report_has=['camera ON'],
        first_message_after=30000,
    ),
    finishes(
        'camera on, the display line alone does not end it',
        dict(
            owner=SKIP_ALL,
            camera_before=['on'],
            camera_after_start=[(8000, 'picture off'), (30000, 'off')],
        ),
        QUESTIONS,
        report_has=['camera ON'],
        first_message_after=30000,
    ),
    finishes(
        'camera on, another camera screen closes',
        dict(
            owner=SKIP_ALL,
            camera_before=['on'],
            camera_after_start=[(8000, 'other screen closes'), (30000, 'off')],
        ),
        QUESTIONS,
        report_has=['camera ON'],
        first_message_after=30000,
    ),
    finishes(
        'camera comes on during the last write to the drive',
        dict(
            owner=SKIP_ALL,
            print_delay=5000,
            camera=[after_press(4, 1500, 'on'), after_press(4, 30000, 'off')],
        ),
        QUESTIONS,
        next_message_after=after_press(4, 30000),
    ),
    Case(
        'message slots run low',
        dict(owner='OK No', slots_used_up=after_press(1, 600)),
        25,
        [READY, ASK_HEALTH],
        'DONE (25)',
        report_has=['a message could not be sent'],
        free_slots=300,
    ),
    stops('camera stays on at the start', 21, dict(camera_before=['on'])),
    finishes(
        'camera during a question',
        dict(
            owner=SKIP_ALL,
            press_delays={1: 50000},
            camera=[after_shown(1, 300, 'on'), after_shown(1, 40000, 'off')],
        ),
        QUESTIONS,
        report_has=['CAMERA OPENED while this message was up'],
    ),
    finishes(
        'camera during a question, longer than its time',
        dict(
            owner=SKIP_ALL,
            press_delays={1: 150000},
            camera=[after_shown(1, 10000, 'on'), after_shown(1, 140000, 'off')],
        ),
        QUESTIONS,
    ),
    finishes(
        'camera early in a question, late press',
        dict(
            owner=SKIP_ALL,
            press_delays={1: 110000},
            camera=[after_shown(1, 300, 'on'), after_shown(1, 5000, 'off')],
        ),
        QUESTIONS,
    ),
    closes(
        'camera hides the question for good',
        dict(owner='OK nobody', camera=[after_shown(1, 300, 'on'), after_shown(1, 140000, 'off')]),
        23,
        [ASK_HEALTH],
    ),
    finishes(
        'camera right after a press',
        dict(owner=SKIP_ALL, camera=[after_press(1, 20, 'on'), after_press(1, 15000, 'off')]),
        QUESTIONS,
        next_message_after=after_press(1, 15000),
    ),
    finishes(
        'camera just before the next message',
        dict(owner=SKIP_ALL, camera=[after_press(1, 1200, 'on'), after_press(1, 15000, 'off')]),
        QUESTIONS,
        next_message_after=after_press(1, 15000),
    ),
    finishes(
        'camera on and off quickly, twice',
        dict(
            owner=SKIP_ALL,
            camera=[
                after_press(1, 20, 'on'),
                after_press(1, 900, 'off'),
                after_press(1, 1500, 'on'),
                after_press(1, 9000, 'off'),
            ],
        ),
        QUESTIONS,
        next_message_after=after_press(1, 9000),
    ),
    finishes(
        'camera during the health check',
        dict(owner=ONLY_HEALTH, camera=[after_press(2, 100, 'on'), after_press(2, 30000, 'off')]),
        HEALTH_ROUND + [ASK_RECORD, ASK_LOG, ASK_FINISH],
        next_message_after=after_press(2, 30000),
    ),
    finishes(
        'camera during the log copy',
        dict(owner=ONLY_LOG, camera=[after_press(3, 10, 'on'), after_press(3, 30000, 'off')]),
        [ASK_HEALTH, ASK_RECORD] + LOG_ROUND + [ASK_FINISH],
        next_message_after=after_press(3, 30000),
    ),
    finishes(
        'camera during the recording',
        dict(owner=ONLY_RECORD, camera=[after_press(3, 10000, 'on'), after_press(3, 60000, 'off')]),
        [ASK_HEALTH, ASK_RECORD, RECORD_STARTS, RECORDED % (0, 1), ASK_LOG, ASK_FINISH],
        report_has=['::ShowForm][BM001_FRM]', '::HideForm][BM001_FRM]'],
    ),
    finishes(
        'camera on when the recording ends',
        dict(
            owner=ONLY_RECORD, camera=[after_press(3, 110000, 'on'), after_press(3, 150000, 'off')]
        ),
        [ASK_HEALTH, ASK_RECORD, RECORD_STARTS, RECORDED % (0, 1), ASK_LOG, ASK_FINISH],
        next_message_after=after_press(3, 150000),
    ),
    finishes(
        'camera just before the last message',
        dict(owner=SKIP_ALL, camera=[after_press(4, 100, 'on'), after_press(4, 30000, 'off')]),
        QUESTIONS,
        next_message_after=after_press(4, 30000),
    ),
    finishes(
        'camera a little later before the last message',
        dict(owner=SKIP_ALL, camera=[after_press(4, 300, 'on'), after_press(4, 30000, 'off')]),
        QUESTIONS,
        next_message_after=after_press(4, 30000),
    ),
    # The report is complete before the last message, so it says that all went well
    Case(
        'camera stays on before the last message',
        dict(owner='OK No No No Yes', camera=[after_press(4, 100, 'on')]),
        26,
        [READY] + QUESTIONS,
        'DONE (0)',
    ),
    Case(
        'camera stays on before a question',
        dict(owner='OK No No', camera=[after_press(2, 100, 'on')]),
        26,
        [READY, ASK_HEALTH, ASK_RECORD],
        'DONE (26)',
        report_has=['camera stayed on, message not shown'],
    ),
    # The USB drive is pulled or full
    Case(
        'drive pulled during the health check',
        dict(owner='OK Yes OK', pulled=after_press(2, 5)),
        5,
        [READY, ASK_HEALTH, HEALTH_STARTS],
    ),
    Case(
        'drive pulled during the log copy',
        dict(owner='OK No No Yes', pulled_during_log_copy=True),
        5,
        [READY, ASK_HEALTH, ASK_RECORD, ASK_LOG],
    ),
    Case(
        'drive pulled during the recording',
        dict(owner='OK No Yes OK', pulled=after_press(3, 50000)),
        5,
        [READY, ASK_HEALTH, ASK_RECORD, RECORD_STARTS],
    ),
    Case(
        'drive pulled during a question',
        dict(owner='OK No', pulled=after_shown(1, 700)),
        5,
        [READY, ASK_HEALTH],
    ),
    finishes(
        'drive full during the log copy',
        dict(owner=ONLY_LOG, drive_size=200000),
        [ASK_HEALTH, ASK_RECORD, ASK_LOG, LOG_NOT_COPIED, ASK_FINISH],
        report_has=['FAILED'],
        log_copy_deleted=True,
    ),
    Case('drive full from the start', dict(drive_size=50), 4, []),
    # The start
    stops(
        'log cannot be read',
        22,
        dict(log_readable=False),
        report_has=['the log cannot be read'],
    ),
    Case('no arguments', {}, 2, [], arguments=()),
    Case('priority cannot be lowered', dict(call_sched_set=refuse), 6, []),
    stops('text lock held by someone else', 15, change=lock_taken),
    stops(
        'few free slots',
        11,
        change=few_free_slots(300),
        report_has=['only 300 free'],
        free_slots=300,
    ),
    stops('messages switched off', 13, change=messages_switched_off),
    Case(
        'crash while holding the lock',
        dict(owner='OK'),
        90,
        [READY],
        truck=signal_while_locked(MenuTruck, CRASH_SIGNAL, messages_before=2),
    ),
    Case(
        'time-out while holding the lock',
        dict(owner='OK'),
        91,
        [READY],
        truck=signal_while_locked(MenuTruck, ALARM_SIGNAL, messages_before=2),
    ),
    # The menu closes by itself after half an hour
    Case(
        'half an hour, slow presses',
        dict(owner='OK ' + 'No ' * 60, press_delay=60000, sleep_factor=200),
        0,
        None,
        'DONE (0)',
        minutes=(30, 36),
    ),
    finishes(
        'two hundred messages',
        dict(
            owner='OK ' + 'No No No No ' * 50 + 'No No No Yes OK', press_delay=300, sleep_factor=100
        ),
        QUESTIONS * 51,
    ),
]

# What each signal to the screen program is for when the owner chooses all three items
SIGNALS = [
    'beep',
    READY,
    ASK_HEALTH,
    HEALTH_STARTS,
    'beep',
    HEALTH_GOOD,
    ASK_RECORD,
    RECORD_STARTS,
    'beep',
    RECORDED % (3, 2),
    ASK_LOG,
    LOG_COPIED,
    ASK_FINISH,
    'beep',
    FINISHED,
]


def signal_fails(number):
    """The menu stops at a signal that fails, except for the beep before the last message."""
    exit_code, result = 25, 'DONE (25)'
    before = SIGNALS[: number - 1]
    if number <= 2:
        exit_code = 13 + number
        result = 'STOPPED (%d)' % exit_code
    elif number == len(SIGNALS) - 1:
        exit_code, result = 0, 'DONE (0)'
        before = SIGNALS
    elif number == len(SIGNALS):
        exit_code, result = 19, 'DONE (0)'
    return Case(
        'signal %d fails' % number,
        dict(owner=ALL_THREE, during_recording=TAPS_AND_SCREENS, failing_signal=number),
        exit_code,
        [text for text in before if text != 'beep'],
        result,
        free_slots=SLOTS - 1,
    )


CASES += [signal_fails(number) for number in range(1, len(SIGNALS) + 1)]
CASES += [
    stops('missing ' + path.rsplit('/', 1)[1], 10, change=without(path), report_has=['READY: no'])
    for path in SHARED_MEMORY
]


def run(case, verbose=False):
    """Returns the truck after the run, and the report."""
    truck = run_in_truck(
        case.truck,
        PROGRAM,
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
    if case.result:
        if 'RESULT: ' + case.result not in report or not report.endswith('END\n'):
            problems.append('report does not end with ' + case.result)
    if any(
        part in report + truck.output.decode('latin1') for part in ('SECRET', '555-', '0100 HOME')
    ):
        problems.append('private text in the report')
    problems += check_messages(case, truck)
    problems += check_times(case, truck)
    problems += check_only_reads(case, truck)
    problems += traces_left(truck, case.free_slots, lock_was_taken=case.change is lock_taken)
    if case.log_copies:
        problems += check_log_copies(case, truck)
    if case.recording:
        problems += check_recording(report)

    priority_lowered = case.exit_code not in (2, 6, 90, 91)
    if max(truck.priorities, default=0) > 50 or priority_lowered and truck.priority != 5:
        problems.append('priorities %s, at the end %d' % (set(truck.priorities), truck.priority))
    return problems


def check_messages(case, truck):
    problems = []
    texts = [message.text for message in truck.shown]
    if case.shown is not None and texts != case.shown:
        problems.append('messages shown: %s' % texts)
    if any(len(text) > LONGEST_TEXT for text in texts):
        problems.append('text too long')
    for message in truck.shown:
        expected = TWO_BUTTONS if message.text in QUESTIONS else ONE_BUTTON
        if message.buttons != expected:
            problems.append('wrong buttons %d for: %s' % (message.buttons, message.text))

    numbers = [message.number for message in truck.received]
    if (
        set(numbers) - {SHOW, BEEP}
        or numbers.count(SHOW) != len(texts)
        or any(message.receiver != SCREEN_THREAD for message in truck.received)
    ):
        problems.append('messages sent %s' % [hex(number) for number in numbers])
    if texts and texts[-1] in (FINISHED, CLOSED):
        # One beep at the start, one at the end, and one for each result the owner waits for
        beeps = 2 + sum(t in RESULTS_WITH_BEEP or t.startswith('Recorded') for t in texts)
        if numbers.count(BEEP) != beeps and not truck.failing_signal:
            problems.append('%d beeps, expected %d' % (numbers.count(BEEP), beeps))
        if any(ms >= truck.shown[-1].ms for ms, _ in truck.writes):
            problems.append('wrote to the drive after the last message')
    return problems


def check_times(case, truck):
    problems = []
    start = 60000  # the truck's clock when the program starts
    if case.first_message_after and truck.shown[0].ms < start + case.first_message_after + 1000:
        problems.append('first message too early')
    if case.next_message_after:
        message, _, ms, _ = case.next_message_after
        pressed = truck.shown[message].ms + truck.presses[message][1]
        if truck.shown[message + 1].ms < pressed + ms + 1000:
            problems.append(
                'next message %d ms after the press' % (truck.shown[message + 1].ms - pressed)
            )
    if case.minutes:
        shortest, longest = case.minutes
        minutes = (truck.shown[-1].ms - start) / 60000
        if not shortest <= minutes <= longest or truck.shown[-1].text != FINISHED:
            problems.append('ended after %.1f minutes with: %s' % (minutes, truck.shown[-1].text))
    return problems


def check_only_reads(case, truck):
    problems = []
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    changed = [
        request.path
        for request in truck.opened
        if (request.flags & WRITE or request.subtype == DELETE) and not truck.on_drive(request.path)
    ]
    if changed:
        problems.append('opened for writing or deleted: %s' % changed)
    if bool(truck.deleted) != case.log_copy_deleted or any(
        not path.startswith(LOG_COPY) for path in truck.deleted
    ):
        problems.append('deleted: %s' % truck.deleted)

    writable = [m for m in truck.mappings if m.protection & PROT_WRITE and '.so' not in m.name]
    # The unit's library maps each area once for writing. The program's own mappings must be
    # read-only, so no area may come twice.
    names = [mapping.name for mapping in writable]
    twice = {name for name in names if names.count(name) > 1}
    # The library writes to the first page of the history only. After a failed signal it also
    # opens the log, to write an error line.
    allowed = {hex(LOG)} if truck.failing_signal else set()
    large = {m.name for m in writable if m.name.startswith('0x9f') and m.size > 0x1000}
    if twice or large - allowed:
        problems.append('own mapping writable: %s' % (twice | large))
    return problems


def check_log_copies(case, truck):
    copies = [truck.files.get(LOG_COPY + '%d.bin' % number) for number in range(1, 7)]
    there = [bool(copy) for copy in copies]
    last = copies[case.log_copies - 1]
    if (
        there != [number < case.log_copies for number in range(6)]
        or last != truck.log_when_copied
        or len(last) != LOG_SIZE
    ):
        return ['log copies wrong: %s' % [copy and len(copy) for copy in copies]]
    return []


def check_recording(report):
    problems = []
    lines = [line.split() for line in report.split('RECORDING at', 1)[1].splitlines()[1:]]
    end = next(i for i, line in enumerate(lines) if 'screens' in line)
    times = [int(line[0]) for line in lines[:end]]
    recorded = [' '.join(line[2:]) for line in lines[:end]]
    if times != sorted(times) or times[-1] > 121000:
        problems.append('times out of order %s' % times)
    if [line for line in recorded if 'ONS' not in line] != RECORDED_LINES:
        problems.append('recording differs %s' % recorded)
    first_touch = times[recorded.index(RECORDED_LINES[0])]
    if abs(first_touch - 4700) > 400:
        problems.append('first tap at %d ms' % first_touch)
    return problems


def run_case(number):
    truck, report = run(CASES[number])
    return check(CASES[number], truck, report), report


def show_all_items(sleep_factor):
    simulated = dict(owner=ALL_THREE, during_recording=TAPS_AND_SCREENS, sleep_factor=sleep_factor)
    truck, report = run(Case('all items', simulated, 0), verbose=True)
    print('exit', truck.exit, 'log', truck.log, truck.output, '\n' + report)
    for message in truck.shown:
        print(message)
    print({path: len(truck.files[path]) for path in truck.files if truck.on_drive(path)})


if __name__ == '__main__':
    if sys.argv[1:2] == ['-v']:
        show_all_items(int(sys.argv[2]) if len(sys.argv) > 2 else 20)
        sys.exit()
    sys.exit(run_cases([case.name for case in CASES], run_case, sys.argv[1:]))
