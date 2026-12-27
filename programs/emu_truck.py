"""The truck around a program in the fake unit: the screen, the owner and the reversing camera.

    Truck            takes messages the way the unit's message server and screen program do
    TruckInUse       shows them, lets the owner press buttons, and writes the message history, the
                     log and the tap recorder in the layouts of firmware 0141
    TruckWithCamera  adds the reversing camera and a USB drive that can be pulled

run_in_truck() runs a program in one of them. Its keyword arguments replace attributes of the class:
that is how a test case says what happens in it.
"""

import heapq
import itertools
import random
import struct
from collections import namedtuple

from emu import (
    EAGAIN,
    EIO,
    ENOENT,
    ENOTTY,
    ENXIO,
    EPERM,
    READ,
    Failure,
    parse_open,
    requested_size,
    words,
)
from emu_lib import SLEEP, LibUnit, SharedMemory

# What the unit's programs share. The first four are the areas and the lock the tests change.
MESSAGE_AREA = '/dev/shmem/ARTMSG_MSGAREA'
TEXT_AREA = '/tmp/SHM/ENT_SHDATA_MISC'
TEXT_LOCK = '/ENT_MISC_LOCK'
THREAD_TABLE = '/tmp/SHM/TTBL'
MESSAGE_SWITCH = '/tmp/SHM/MM21MSGLOG_ENABLE_FLAG'

# The message area: number of the first free slot, count of free slots, then the slots
FIRST_FREE, FREE_COUNT = 0x20, 0x22
SLOTS, SLOT_SIZE = 1024, 0x82C
SLOT_NEXT, SLOT_HEADER, SLOT_DATA = 0x32, 0x34, 0x40  # the header is receiver, sender, size
# The text area: one word per character, then the length and which buttons to show
TEXT_LENGTH = 0xA04
TEXT_AREA_USED = 0xA0C

MESSAGE_SERVER = '/dev/name/local/ArtMsg_NodeMngThread'
SCREEN_SERVER = '/dev/name/local/KINGDOM_1F0'
# Numbers of threads and messages
SCREEN_THREAD = 0x1F0  # kingdom.exe
APP_THREAD = 0x732  # UIEPMng.exe: the messages carry its number, and it gets the answers
CAMERA_THREAD = 0x210
BEEP, SHOW = 0x882A, 0x8818
REVERSE_SIGNAL = 0xF010

# The buttons of a message, by the number in the answer. REFUSED: the unit could not show it.
OK, YES, NO, REFUSED = 0, 2, 3, 4
WORDS = {'OK': OK, 'Yes': YES, 'No': NO, 'refused': REFUSED}
ONE_BUTTON, TWO_BUTTONS = 1, 3  # OK alone, or Yes and No

# Memory the programs read by its physical address
HISTORY, RECORDER, LOG = 0x9FFAA000, 0x9FF52000, 0x9FE20000
LOG_SIZE = 0x10B000

HISTORY_ROWS, HISTORY_ROW_SIZE = 0xCC, 0x148
HISTORY_THREADS, HISTORY_THREADS_USED = 200, 60
APP_ROW, CAMERA_ROW = 37, 12  # rows of the two threads above
UNUSED = 0xFF

RECORDER_USED, RECORDER_ENTRIES, RECORDER_SIZE = 0x450, 0x460, 0x4000
FINGER = 0xFFFFFFFF  # instead of a button number: where the finger touched the screen

LogRing = namedtuple('LogRing', 'start size')
LOG_RINGS = {
    9: LogRing(0x6C420, 0xE000),
    13: LogRing(0xA4420, 0xE000),
    15: LogRing(0xBA420, 0x10000),
}
LOG_SWITCHES, LOG_POSITIONS, LOG_MARKER = 0x78, 0x88, 0x114

# The receiving thread of UIEPMng.exe and its stack, which holds the last message it got
RECEIVER_PROCESS, RECEIVER_THREAD = 180284, 2
RECEIVER_STACK, RECEIVER_STACK_SIZE = 0x28200000, 0x21000
THREAD_STATUS = 0xC0E00807  # DCMD_PROC_TIDSTATUS

# Stands for everything private in messages and log lines. It must never get into a report.
SECRET = b'SECRET 555-0100 HOME'

# Lines the unit writes to its log. The camera's screen is BM001_FRM.
SCREEN_LINE = 'REL     200 ##TRINITY##[CHMISurface::%sForm][%s]  '
CAMERA_SCREEN = 'BM001_FRM'
NORMAL_PICTURE_LINE = (
    'REL    8000 IMPORTANT\t Dispmng_Set_Display(189)\t 0x3 1 1  5 5  2 5 5 0  1019 1 \r\n'
)
CAMERA_PICTURE_LINE = (
    'REL    8000 IMPORTANT\t Dispmng_Set_Display(189)\t 0x0 3 1  5 5  5 5 5 0  96 1 \r\n'
)

# A message as the unit put it on the screen, and when (ms after the start of the fake truck)
Shown = namedtuple('Shown', 'buttons text ms')


class Message(namedtuple('Message', 'receiver sender data code text_area lock_count time')):
    """A message that reached the screen program, with the text area and its lock at that moment."""

    @property
    def number(self):
        return struct.unpack_from('<H', self.data, 8)[0]


# A moment in a test case: ms after a message (0 is the first one) was shown or was answered.
# "what" is what the camera does then.
Moment = namedtuple('Moment', 'message since_press ms what')


def after_shown(message, ms, what=None):
    return Moment(message, False, ms, what)


def after_press(message, ms, what=None):
    return Moment(message, True, ms, what)


class Truck(LibUnit):
    """Answers as the unit's message server and as kingdom.exe do."""

    MESSAGES = {**LibUnit.MESSAGES, 4: 'thread_name'}
    servers = (MESSAGE_SERVER, SCREEN_SERVER)
    node = 0  # the server's answer: 0 = the thread is registered
    priority = 100

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.received = []  # every Message to the screen program
        self.priorities = []
        self.priority_when_sending = None

    def answer_open(self, connection, message):
        path = parse_open(message).path
        if path.startswith('/dev/name/'):
            if path not in self.servers:
                return Failure(ENOENT)
            self.connections[connection] = {'server': path}
            return 0, b''
        return super().answer_open(connection, message)

    def answer_thread_name(self, connection, message):
        """The library asks the message server under which name a thread can be reached."""
        assert self.connections[connection].get('server') == MESSAGE_SERVER and len(message) == 0x28
        name = SCREEN_SERVER.rsplit('/', 1)[1].encode()
        return 0, words(self.node) + name.ljust(24, b'\0') + words(0)

    def call_sched_set(self, process, thread, policy, parameters, *_):
        super().call_sched_set(process, thread, policy, parameters)
        self.priorities.append(self.priority)
        return 0

    def call_msg_send_pulse(self, connection, priority, code, slot, *_):
        """The signal to the screen program: there is a message for you in this slot."""
        self.priority_when_sending = self.priority
        assert self.connections[connection].get('server') == SCREEN_SERVER
        area = self.shared[MESSAGE_AREA]
        start = slot * SLOT_SIZE
        receiver, sender, size = struct.unpack_from('<3I', area.memory, start + SLOT_HEADER)
        self.received.append(
            Message(
                receiver,
                sender,
                bytes(area[start + SLOT_DATA : start + SLOT_DATA + size]),
                code,
                bytes(self.shared[TEXT_AREA][0:TEXT_AREA_USED]),
                self.semaphores[TEXT_LOCK],
                self.time,
            )
        )
        # Put the slot back into the list of free ones, as the unit's ARTMSG_ABS_RcvMsg does
        next_free, free = struct.unpack_from('<2H', area.memory, FIRST_FREE)
        area[start + SLOT_NEXT : start + SLOT_NEXT + 2] = struct.pack('<H', next_free)
        area[FIRST_FREE : FIRST_FREE + 4] = struct.pack('<2H', slot, free + 1)
        return 0


class TruckInUse(Truck):
    """The truck is on, and its owner answers the messages."""

    # What the owner presses: one (button, ms until it is pressed) per message, None = nothing
    presses = ()
    buttons = {}  # button -> (x, y, its number in the tap recorder)

    # The ways to see an answer. The programs have to get along with one that does not work.
    answers_visible = True
    history_readable = True
    log_readable = True
    recorder_on = True
    recorder_used = 0  # bytes in the tap recorder at the start. It starts again when it is full.
    recorder_notes_finger = False  # True: each touch is also recorded without a button number
    slot_keeps_answer = True  # False: the slot of the answer is used again at once
    # What the receiver's own copy of the message shows: 'answer', 'other message' or 'other
    # answer'. 'not listed': the receiver is not in the thread table, so its memory is not found.
    receiver_shows = 'answer'

    failing_signal = None  # the signal to the screen program with this number fails (1 = first)
    busy = True  # other programs send messages and write to the log all the time
    old_messages = 5  # messages of the receiving thread in the history at the start
    # Sleeps under 10 ms take this many times longer, so that a test needs fewer rounds.
    # 1 is the truth: for the cases in which nothing may be missed.
    sleep_factor = 10

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.time = 60 * 10**9
        self.random = random.Random(5)
        self.events = []  # what happens later: a heap of (time, order, method, arguments)
        self.event_order = itertools.count()
        self.shown = []  # every Shown message
        self.mistakes = []  # what the program did although it must not
        self.signals = 0
        self.camera_on = False
        self.headers = []  # every message header written to the history
        self.writes = []  # (ms, path) of every write to a file

        if self.receiver_shows != 'not listed' and THREAD_TABLE in self.shared:
            self._list_receiver()
        if self.failing_signal:
            self._add_error_locks()
        self._prepare_history()
        self._prepare_log()
        self.physical[RECORDER] = SharedMemory(bytes(0x5000))
        self._set_word(RECORDER, RECORDER_USED, self.recorder_used)
        self.stack = bytearray(RECEIVER_STACK_SIZE)
        self.stack_pointer_of_receiver = RECEIVER_STACK + RECEIVER_STACK_SIZE - 0xC00
        for _ in range(self.old_messages):
            self.add_to_history(APP_ROW, 0x363, APP_THREAD, 0x203, 4)
        if self.busy:
            self.after(50, self.other_programs)

    def _list_receiver(self):
        table = self.shared[THREAD_TABLE]
        entry = next(i for i in range(0, 512 * 16, 16) if table[i : i + 2] == b'\0\0')
        table[entry : entry + 16] = words(
            APP_THREAD, RECEIVER_PROCESS, RECEIVER_THREAD, RECEIVER_THREAD
        )

    def _add_error_locks(self):
        """After a failed signal the library writes an error line. The truck has the lock for that,
        but the start-up code used here does not make it."""
        for kind in ('SEMAPHORE', 'MUTEX'):
            path = '/tmp/SHM/MM21_SEMAPHORE_%s0000%d_mtx'
            self.shared[path % (kind, 2)] = SharedMemory(self.shared[path % (kind, 1)].content())

    def _prepare_history(self):
        if not self.history_readable:
            self.refused.add(HISTORY)
            return
        self.physical[HISTORY] = history = SharedMemory(bytes(0x17000))
        for row in range(HISTORY_THREADS):
            start = HISTORY_ROWS + row * HISTORY_ROW_SIZE
            thread = APP_THREAD if row == APP_ROW else 0x400 + row
            header = struct.pack('<HBBI', thread, UNUSED, UNUSED, 0xAAAAAAAA)
            history[start : start + 8] = header if row < HISTORY_THREADS_USED else b'\xff' * 8

    def _prepare_log(self):
        self.physical[LOG] = log = SharedMemory(bytes(LOG_SIZE))
        log[LOG_MARKER : LOG_MARKER + 4] = b'\xe1' * 4 if self.log_readable else b'abcd'
        log[LOG_SWITCHES : LOG_SWITCHES + 8] = words(0xFFE7, 0xFFE7)
        for number, ring in LOG_RINGS.items():
            # Two rings start shortly before their end, so that lines are split there
            position = 40 if number == 13 else ring.size - 300
            entry = LOG_POSITIONS + 8 * number
            log[entry : entry + 8] = words(position, 0)

    def _word(self, area, offset):
        return struct.unpack_from('<I', self.physical[area].memory, offset)[0]

    def _set_word(self, area, offset, value):
        self.physical[area][offset : offset + 4] = words(value)

    # Time

    def ms(self):
        return self.time // 1000000

    def tick(self):
        """The unit's millisecond counter, as it stands in messages and log lines."""
        return self.ms() & 0xFFFFFFFF

    def after(self, ms, method, *arguments):
        """Something happens so many milliseconds from now."""
        event = (self.time + ms * 1000000, next(self.event_order), method, arguments)
        heapq.heappush(self.events, event)

    def run_events(self, until):
        while self.events and self.events[0][0] <= until:
            time, _, method, arguments = heapq.heappop(self.events)
            self.time = max(self.time, time)
            method(*arguments)

    def call_timer_timeout(self, clock, flags, notify, new, old, _):
        if not flags & SLEEP:
            return super().call_timer_timeout(clock, flags, notify, new, old, _)
        duration = struct.unpack('<Q', self.read(new, 8))[0]
        if duration < 10**7:
            duration *= self.sleep_factor
        end = self.time + duration
        self.run_events(end)
        self.time = max(self.time, end)
        return 0

    # What the unit writes into its memory

    def add_to_history(self, row, sender, receiver, number, size):
        """Notes a message header, with the same steps as the unit's MsgLog_History_SetData."""
        if not self.history_readable:
            return
        history = self.physical[HISTORY]
        start = HISTORY_ROWS + row * HISTORY_ROW_SIZE
        oldest, newest = history[start + 2], history[start + 3]
        if newest < oldest:
            entry = oldest
            oldest = (oldest + 1) % 20
        elif (oldest, newest) == (0, 19):
            entry = 0
            oldest = 1
        elif UNUSED in (oldest, newest):
            entry = oldest = 0
        else:
            entry = newest + 1
        time = self.tick()
        header = (time, time, sender, receiver, number, size)
        place = start + 8 + 16 * entry
        history[place : place + 16] = struct.pack('<2I4H', *header)
        history[start + 2 : start + 4] = bytes([oldest, entry])
        self.headers.append(header)

    def pass_through_slot(self, receiver, sender, data, used_again=False):
        """A message goes through its area. The content stays in the slot, which is free again."""
        area = self.shared[MESSAGE_AREA]
        start = struct.unpack_from('<H', area.memory, FIRST_FREE)[0] * SLOT_SIZE
        header, content = start + SLOT_HEADER, start + SLOT_DATA
        area[header : header + 12] = words(receiver, sender, len(data))
        area[content : content + len(data)] = data
        if used_again:
            other = words(self.tick(), sender | sender << 16, 0x203 | 4 << 16, 0)
            area[content : content + 32] = other + SECRET[:16]
            area[header : header + 4] = words(0x400)

    def write_log(self, ring_number, text):
        ring = LOG_RINGS[ring_number]
        log = self.physical[LOG]
        size = (len(text) + 4) & ~3
        line = struct.pack('<HHII', size, 0xC04B, 0, self.tick()) + text.encode().ljust(size, b'\0')
        position = self._word(LOG, LOG_POSITIONS + 8 * ring_number)
        for i, value in enumerate(line):
            log[ring.start + (position + i) % ring.size] = value
        self._set_word(LOG, LOG_POSITIONS + 8 * ring_number, (position + len(line)) % ring.size)

    def touch(self, x, y, button):
        """The owner touches the screen for a moment. The recorder notes finger down and up."""
        if not self.recorder_on:
            return
        numbers = (FINGER, button) if self.recorder_notes_finger else (button,)
        for down in (1, 0):
            for number in numbers:
                used = self._word(RECORDER, RECORDER_USED)
                if used + 16 > RECORDER_SIZE:
                    used = 0
                start = RECORDER_ENTRIES + used
                entry = struct.pack('>5B2HI3B', 0, 0, 1, 1, 0, x, y, number, down, 0, 0)
                self.physical[RECORDER][start : start + 16] = entry
                self._set_word(RECORDER, RECORDER_USED, used + 16)

    def other_programs(self):
        """The other programs work, too, and what they send and log is private."""
        row = self.random.randrange(HISTORY_THREADS_USED)
        if row != APP_ROW:
            number = 0x1000 + self.random.randrange(9)
            self.add_to_history(row, 0x100 + row, 0x400 + row, number, 32)
        message = words(self.tick(), 0, 0x1000 | 32 << 16, 0) + SECRET.ljust(32, b' ')
        self.pass_through_slot(0x400 + row, 0x100 + row, message)
        self.write_log(9, 'REL     200 [name] ' + SECRET.decode())
        self.write_log(15, 'REL    8000 mm ' + SECRET.decode())
        self.after(70, self.other_programs)

    # Messages on the screen and their answers

    def call_msg_send_pulse(self, connection, priority, code, slot, *_):
        self.signals += 1
        if self.signals == self.failing_signal:
            return Failure(EAGAIN)
        super().call_msg_send_pulse(connection, priority, code, slot)
        message = self.received[-1]
        if message.number == SHOW:
            self.show(message)
        return 0

    def show(self, message):
        length, buttons = struct.unpack_from('<2I', message.text_area, TEXT_LENGTH)
        text = message.text_area[: 4 * length].decode('utf-32-le')
        if self.camera_on:
            self.mistakes.append('message over the camera picture')
        if self.shown and self.ms() - self.shown[-1].ms < 1000:
            self.mistakes.append('messages too close together')
        index = len(self.shown)
        self.shown.append(Shown(buttons, text, self.ms()))
        press = self.presses[index] if index < len(self.presses) else None
        if press:
            button, ms = press
            self.after(ms, self.press, button)
        self.message_shown(index, press[1] if press else 0)

    def message_shown(self, index, ms_until_press):
        """For the classes below: what else happens after this message."""

    def press(self, button):
        """The owner presses a button of the message. The unit answers the same way, with the number
        REFUSED, when it could not show the message."""
        if button != REFUSED:
            self.touch(*self.buttons[button])
            self.message_closed()
        if not self.answers_visible:
            return
        header = (SCREEN_THREAD << 16 | SCREEN_THREAD, SHOW | 4 << 16, 0)
        answer = words(self.tick(), *header, button)
        self.pass_through_slot(
            APP_THREAD, SCREEN_THREAD, answer, used_again=not self.slot_keeps_answer
        )
        self.add_to_history(APP_ROW, SCREEN_THREAD, APP_THREAD, SHOW, 4)
        self._copy_on_stack(header, button)

    def message_closed(self):
        """For the classes below: what the unit does after a button was pressed."""

    def _copy_on_stack(self, header, button):
        live, dead = RECEIVER_STACK_SIZE - 0x400, 0x100
        # An old copy below the live part of the stack: the program must not use it
        self.stack[dead : dead + 20] = words(0, *header, 1)
        if self.receiver_shows == 'other message':
            return
        if self.receiver_shows == 'other answer':
            button = {YES: NO, NO: YES}.get(button, OK)
        self.stack[live : live + 20] = words(0, *header, button)

    # The receiver's memory, read through /proc

    def answer_open(self, connection, message):
        request = parse_open(message)
        if request.path.startswith('/proc/') and request.path.endswith('/as'):
            assert request.flags & 3 == READ, 'receiver opened for more than reading'
            if request.path != '/proc/%d/as' % RECEIVER_PROCESS:
                return Failure(ENOENT)
            self.connections[connection] = {'receiver': True, 'position': 0}
            return 0, b''
        return super().answer_open(connection, message)

    def _is_receiver(self, connection):
        return 'receiver' in self.connections.get(connection, {})

    def answer_devctl(self, connection, message):
        if not self._is_receiver(connection):
            return Failure(ENOTTY)
        command, size = struct.unpack_from('<2I', message, 4)
        assert (command, size) == (THREAD_STATUS, 0xE0), hex(command)
        status = bytearray(message[16 : 16 + size])
        assert struct.unpack_from('<I', status, 4)[0] == RECEIVER_THREAD
        struct.pack_into('<I', status, 0, RECEIVER_PROCESS)
        stack = (self.stack_pointer_of_receiver, RECEIVER_STACK, 0, RECEIVER_STACK_SIZE)
        struct.pack_into('<QQQI', status, 0x18, *stack)
        return 0, words(0, 0, size, 0) + bytes(status)

    def answer_seek(self, connection, message):
        if not self._is_receiver(connection):
            return super().answer_seek(connection, message)
        position = struct.unpack_from('<q', message, 8)[0]
        self.connections[connection]['position'] = position
        return 0, struct.pack('<Q', position)

    def answer_read(self, connection, message):
        if not self._is_receiver(connection):
            return super().answer_read(connection, message)
        size = requested_size(message)
        position = self.connections[connection]['position']
        start = position - RECEIVER_STACK
        live = position >= self.stack_pointer_of_receiver and start + size <= RECEIVER_STACK_SIZE
        assert live, 'read outside the live stack'
        return size, bytes(self.stack[start : start + size])

    def answer_write(self, connection, message):
        path = self.path_of(connection)
        if path:
            self.writes.append((self.ms(), path))
        return super().answer_write(connection, message)


class TruckWithCamera(TruckInUse):
    """The truck as it was seen on the road: its button numbers, two records per touch without and
    two with the button's number, its camera lines, and a log clock that runs 0.9 s behind."""

    buttons = {OK: (646, 355, 0x1644), YES: (212, 355, 0x1608), NO: (606, 341, 0x1626)}
    recorder_notes_finger = True
    sleep_factor = 20
    # What the owner does with each message, one word for each: 'OK', 'Yes', 'No', 'nobody' (no
    # button is pressed) or 'refused' (the unit answers that it could not show the message)
    owner = ''
    press_delay = 1200  # ms until the owner presses
    press_delays = {}  # the same for single messages: number of the message -> ms
    # What the reversing camera does, see camera_does()
    camera_before = ()  # before the program started: a list of words
    camera_after_start = ()  # a list of (ms, word)
    camera = ()  # a list of Moment
    drive = None  # the folder of the USB drive. Subclasses set it.

    LOG_DELAY = 927  # ms
    log_clock = False

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.unplugged = False
        self.stopped_at = None  # when the program's own time limit would end it, in seconds
        self.presses = [
            (WORDS[word], self.press_delays.get(i, self.press_delay)) if word != 'nobody' else None
            for i, word in enumerate(self.owner.split())
        ]
        for word in self.camera_before:
            self.camera_does(word)
        for ms, word in self.camera_after_start:
            self.after(ms, self.camera_does, word)

    def on_drive(self, path):
        return bool(path) and path.startswith(self.drive)

    def tick(self):
        delay = self.LOG_DELAY if self.log_clock else 0
        return (self.ms() - delay) & 0xFFFFFFFF

    def write_log(self, ring_number, text):
        self.log_clock = True
        super().write_log(ring_number, text)
        self.log_clock = False

    def log_screen(self, name, action='Show'):
        self.write_log(9, SCREEN_LINE % (action, name))

    def camera_does(self, what):
        """Writes the log lines of the camera.

        'on', 'off'            the camera's screen opens and closes, with all lines the truck wrote
        'marked to close'      its screen will be closed later: the camera is still on
        'other screen closes'  another screen of the camera program: it says nothing about this one
        'picture on', 'picture off'   only the line about the picture, in the other log ring
        """
        if what in ('on', 'picture on'):
            self.camera_on = True
        if what in ('off', 'picture off'):
            self.camera_on = False
        if what == 'on':
            self.write_log(9, 'REL     200 @@@KINGDOM@@@ Startup receive camera start  ')
            self.log_screen(CAMERA_SCREEN)
            self.write_log(9, 'REL     200 ##TRINITY##[CHMISurface::ShowForm OverScreen = true ')
        elif what == 'off':
            self.log_screen(CAMERA_SCREEN, 'Hide')
            self.write_log(15, NORMAL_PICTURE_LINE)
        elif what == 'marked to close':
            self.write_log(9, SCREEN_LINE % ('Hide', CAMERA_SCREEN) + 'Pending')
        elif what == 'other screen closes':
            self.log_screen('BM002_FRM', 'Hide')
        elif what == 'picture on':
            self.write_log(15, CAMERA_PICTURE_LINE)
        elif what == 'picture off':
            self.write_log(15, NORMAL_PICTURE_LINE)
        else:
            raise ValueError(what)
        self.time += 2000000

    def call_msg_send_pulse(self, connection, priority, code, slot, *_):
        result = super().call_msg_send_pulse(connection, priority, code, slot)
        if not result and self.camera_on and self.received[-1].number == BEEP:
            self.mistakes.append('beep over the camera picture')
        return result

    def message_shown(self, index, ms_until_press):
        number = 205 if self.shown[index].buttons == TWO_BUTTONS else 203
        self.write_log(
            9,
            'REL     200 [ONS Show]HMIShowOns(OnsID=%d, NumOfTexts=1, Timer=-1, LayerId=-1, '
            'AplID=141) ' % number,
        )
        self.log_screen('ONS001')
        for moment in self.camera:
            self.at_moment(moment, index, ms_until_press, self.camera_does, moment.what)

    def at_moment(self, moment, index, ms_until_press, method, *arguments):
        """Plans something for a Moment, if it belongs to the message with this index."""
        if moment and moment.message == index:
            ms = moment.ms + (ms_until_press if moment.since_press else 0)
            self.after(ms, method, *arguments)

    def message_closed(self):
        self.log_screen('ONS001', 'Hide')

    def unplug(self):
        self.unplugged = True

    def answer_open(self, connection, message):
        if self.unplugged and self.on_drive(parse_open(message).path):
            return Failure(ENXIO)
        return super().answer_open(connection, message)

    def answer_read(self, connection, message):
        if self.unplugged and self.on_drive(self.path_of(connection)):
            return Failure(EIO)
        return super().answer_read(connection, message)

    # The program's own time limit. The fake unit does not end the program, but notes the mistake.

    def call_timer_alarm(self, *arguments):
        super().call_timer_alarm(*arguments)
        self.stopped_at = self.time / 1e9 + self.alarm_seconds if self.alarm_seconds else None

    def check_time_limit(self):
        if self.stopped_at and self.time / 1e9 > self.stopped_at:
            self.mistakes.append(
                'its own time limit would have stopped it at %d s' % (self.time // 10**9)
            )
            self.stopped_at = None

    def takes(self, ms):
        """Something takes this long."""
        self.time += ms * 1000000
        self.check_time_limit()

    def call_timer_timeout(self, *arguments):
        result = super().call_timer_timeout(*arguments)
        self.check_time_limit()
        return result


def signal_while_locked(truck, number, messages_before):
    """A truck class in which a crash signal or the alarm comes at the worst moment: while the
    program holds the lock of the text area, to show the message after so many others."""

    class SignalWhileLocked(truck):
        holds_lock = False

        def answer_read(self, connection, message):
            answer = super().answer_read(connection, message)
            path = self.connections.get(connection, {}).get('semaphore')
            if path == TEXT_LOCK and len(self.received) == messages_before:
                self.holds_lock = True
            return answer

        def call_sched_set(self, *arguments):
            result = super().call_sched_set(*arguments)
            if self.holds_lock:
                self.holds_lock = False
                return self.run_signal_handler(number)
            return result

    return SignalWhileLocked


def without(path):
    """A change for run_in_truck: this shared memory does not exist, the unit is not ready."""

    def change(shared, semaphores):
        del shared[path]

    return change


def with_bytes(path, offset, content):
    """A change for run_in_truck: shared memory with other content."""

    def change(shared, semaphores):
        old = shared[path]
        shared[path] = old[:offset] + content + old[offset + len(content) :]

    return change


def lock_taken(shared, semaphores):
    """A change for run_in_truck: another program holds the lock of the text area."""
    semaphores[TEXT_LOCK] = 0


def few_free_slots(count):
    return with_bytes(MESSAGE_AREA, FREE_COUNT, struct.pack('<H', count))


messages_switched_off = with_bytes(MESSAGE_SWITCH, 0, bytes(4))


def refuse(self, *_):
    """To replace the method of a kernel call that the unit does not allow."""
    return Failure(EPERM)


def after_power_on():
    """The unit's shared memory (path -> bytes) and locks, made by the unit's own start-up code."""
    shared, semaphores = {}, {}
    unit = LibUnit('out/fakestart', ['fakestart'], {}, shared, semaphores).run()
    ready = unit.exit == 'exit 0' and unit.output.endswith(b'start 0 0 0 0 0 0\n')
    assert ready, (unit.exit, unit.log, unit.output)
    return {path: memory.content() for path, memory in shared.items()}, semaphores


def run_in_truck(
    truck, program, arguments, change=None, files=None, seconds=240, verbose=False, **attributes
):
    """Runs a program from out/ in a truck of this class, with other attributes if given.

    change(shared, semaphores) can alter what the program finds. Returns the truck.
    """
    shared, semaphores = after_power_on()
    if change:
        change(shared, semaphores)
    truck = type(truck.__name__, (truck,), attributes)(
        program,
        [program.rsplit('/', 1)[-1]] + arguments,
        dict(files or {}),
        {path: SharedMemory(content) for path, content in shared.items()},
        semaphores,
        verbose,
    )
    truck.shared_before = {path: memory.content() for path, memory in truck.shared.items()}
    return truck.run(seconds)


def traces_left(truck, free_slots=SLOTS, lock_was_taken=False):
    """Problems, if another program of the unit could notice that ours was there."""
    problems = []
    if truck.semaphores.get(TEXT_LOCK) != 1 and not lock_was_taken:
        problems.append('text lock left closed')
    if MESSAGE_AREA in truck.shared:
        area = truck.shared[MESSAGE_AREA].memory
        slot, free = struct.unpack_from('<2H', area, FIRST_FREE)
        listed = set()
        while slot not in listed and slot < SLOTS:
            listed.add(slot)
            slot = struct.unpack_from('<H', area, slot * SLOT_SIZE + SLOT_NEXT)[0]
        # few_free_slots() changes only the count, not the list
        if free != free_slots or len(listed) != free and free != 300:
            problems.append('%d slots free at the end, %d in the list' % (free, len(listed)))
    if not truck.failing_signal:
        for path in set(truck.shared_before) - {MESSAGE_AREA, TEXT_AREA}:
            problems += _unexpected_changes(path, truck)
    return problems


def _unexpected_changes(path, truck):
    """In the library's locks, connecting changes the count of users and clears two words."""
    before, after = truck.shared_before[path], truck.shared[path].content()
    allowed = {0: 2, 268: 0, 272: 0} if path.endswith('_mtx') else {}
    for offset in range(0, len(before), 4):
        old, new = before[offset : offset + 4], after[offset : offset + 4]
        if new != old and new != words(allowed.get(offset, -1)):
            return ['%s changed at %d: %s to %s' % (path, offset, old.hex(), new.hex())]
    return []
