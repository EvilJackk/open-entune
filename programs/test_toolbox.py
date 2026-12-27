"""Tests toolbox, which does the jobs of the app Toolbox while the USB drive is plugged in.

The app is played by lines in the unit's log and by a look at every status that toolbox writes. The
programs that toolbox starts are played, too: what they write and when they end.

    python test_toolbox.py [part of a case name]

The environment variable TOOLBOX can name another program than out/toolbox.
"""

import os
import re
import struct
import sys
from collections import namedtuple

os.chdir(os.path.dirname(os.path.abspath(__file__)))
from emu import (
    CREATE,
    DELETE,
    DIRECTORY,
    EEXIST,
    EIO,
    ENOENT,
    ENOSPC,
    ENOSYS,
    SCREEN,
    Failure,
    parse_open,
    requested_size,
    stat_reply,
    statvfs_reply,
    words,
)
from emu_truck import (
    BEEP,
    FREE_COUNT,
    LOG,
    MESSAGE_AREA,
    SHOW,
    SLOTS,
    TruckWithCamera,
    few_free_slots,
    run_in_truck,
    traces_left,
    without,
)
from test_menu import FREE_MEMORY, RECORDED_LINES, STORAGE, TAPS_AND_SCREENS
from testing import find_cases, missing_texts, run_cases, wrong_exit

PROGRAM = os.environ.get('TOOLBOX', 'out/toolbox')
DRIVE, MEMORY = '/fs/U0/', '/tmp/open_entune/'
ARGUMENTS = [DRIVE[:-1], MEMORY[:-1]]
STATUS, CHILD_NOTE = MEMORY + 'status.txt', MEMORY + 'child'
REPORT, REPORT_COPY = MEMORY + 'report.txt', DRIVE + 'results/toolbox_1.txt'
RESULTS, COPY = DRIVE + 'results/', DRIVE + 'copy/'
VERSION_FILE = '/fs/sd0/13cymain_version.dat'
STATUS_LINK = '/fs/sd0/p6/entune/UIE/mainmenueapp/status.txt'

# Whether the truck is driving, kept by UIEPMng.exe
STATE_AREA, STATE_AREA_SIZE, DRIVING = '/tmp/SHM/UIEPMNG_STATE_SHARED', 96, 0x10

# The same numbers as in src/toolbox.c
STOP, FULL_COPY, HEALTH_CHECK, CHECK_FILES, SCREENSHOT = range(5)
SAVE_LOG, RECORD_TAPS, UNIT_INFO, REMOVE_APP, SEEN = range(5, 10)
IDLE, WORKING, FINISHED = range(3)
GOOD, STOPPED, CANNOT_WRITE, CANNOT_START, PROGRAM_FAILED, COPY_EXISTS = range(6)
DRIVE_TOO_SMALL, WITH_GAPS, DRIVE_FULL, UNUSUAL = range(6, 10)

REMOVED = 'Removed. Unplug the USB drive, then turn the truck off and on.'
NOT_REMOVED = 'The app could not be removed completely. See the report.'

OPEN_AND_ASK, RENAME, MAKE_FOLDER = 0, 4, 5  # subtypes of an open request
WNOHANG = 0x40
SIGKILL, SIGALRM, SIGCHLD, SIGSTOP, SIGCONT = 9, 14, 18, 23, 25
SIG_DFL, SIG_IGN = 0, 1
LOW, SENDING = 5, 50
FIRST_CHILD = 5001
GIGABYTE = 2**30

STATUS_FORM = re.compile(
    r'TBOX01 (\d{5}) (\d{5}) (\d) (\d) (\d\d) (\d{3}) ' + r'(\d{9}) ' * 6 + r'(\d\d) (.{40}) END\n'
)
Status = namedtuple('Status', 'ms beat request job state result percent values text')

# What a program does: (ms after its start, name of a method of Child, arguments)
LIST = (
    'box screen1\nphys b0000000 1000\nend\nstart\n# note\nbox ram\nend\ndev disk /dev/sd0 9 0 9 5\n'
)
DUMP_REPORT = [
    (100, 'line', 'dump 1.0'),
    (200, 'line', 'PLAN: 3884 MB of storage to copy, 0 MB on the drive already'),
    (3000, 'line', 'PROGRESS at 82684: 1942 MB to go, about 10 minutes'),
    (5000, 'line', 'MESSAGE at 110288: Copying: about 13 minutes. Press OK and wait for the beep.'),
    (7000, 'line', 'PROGRESS at 898597: looking again at part 100 of 200'),
    (9000, 'line', 'CHECK at 1149641: reading the copy back'),
]
FULL_DUMP = [*DUMP_REPORT, (11000, 'write', COPY + 'all_done', ''), (11500, 'exit', 0)]
CHECK_REPORT = [
    (100, 'line', 'entcheck 1.0'),
    (500, 'line', 'OK /a/1'),
    (2500, 'line', 'DIFFERENT /a/2 size 1 expected 2 sha256 0'),
    (2600, 'line', 'READ-ERROR /a/3 after 1 of 2'),
    (4500, 'line', 'MISSING /a/4'),
    (4600, 'line', 'checked 4: 1 ok, 2 different, 1 missing'),
    (4700, 'line', 'END'),
    (4800, 'exit', 0),
]
FILE_LIST = ''.join('%064d 5 /a/%d\n' % (i, i) for i in range(1, 5))
PICTURE = [(200, 'line', 'screenshot 1.0'), (10500, 'write', '', 'BM'), (10600, 'exit', 0)]
REMOVAL = [(100, 'line', 'install 1.1'), (900, 'exit', 0)]


class Child:
    """A program that toolbox has started."""

    priority = LOW
    is_stopped = False
    exit_status = None  # as waitpid() returns it
    ignores_signals = False

    def __init__(self, truck, number, arguments, actions):
        self.truck = truck
        self.number = number
        self.name = arguments[0]
        self.arguments = arguments
        for ms, method, *details in actions:
            truck.after(ms, self.act, method, details)

    def act(self, method, details):
        if self.exit_status is None:
            getattr(self, method)(*details)

    def report(self):
        return self.arguments[2 if self.name == 'entcheck' else 1]

    def write(self, path, text):
        """Writes to a file. A program ends when it cannot write to the drive."""
        path = path or self.arguments[2] + '.bmp'
        if self.truck.unplugged:
            self.exit(5)
            return
        assert path.rpartition('/')[0] in self.truck.folders, 'no folder for ' + path
        self.truck.files[path] = self.truck.files.get(path, b'') + text.encode()

    def line(self, text):
        self.write(self.report(), text + '\n')

    def set_priority(self, priority):
        self.priority = priority

    def exit(self, code):
        self.exit_status = code << 8

    def signal(self, number):
        if number == SIGSTOP:
            self.is_stopped = True
        elif number == SIGCONT:
            self.is_stopped = False
        elif number:
            assert self.is_stopped and self.priority == LOW, 'a signal while it sends a message'
            self.truck.child_signals.append(number)
            if number == SIGKILL:
                self.exit_status = SIGKILL
            elif not self.ignores_signals:
                self.truck.after(30, self.act, 'exit', [91])


class ToolboxTruck(TruckWithCamera):
    MESSAGES = {**TruckWithCamera.MESSAGES, 0x10: 'spawn', 0x11: 'wait'}
    KERNEL_CALLS = {**TruckWithCamera.KERNEL_CALLS, 26: 'signal_kill'}
    drive = DRIVE

    app = ()  # what the app asks for: (ms after the first status, request, job)
    also = ()  # what else happens: (ms after the first status, method, arguments)
    unplug_at = 20000  # ms after the first status. Without that toolbox would never end.
    programs = {}  # name -> what it does, for each start the next list if there are several
    # The drive
    size, free = 32 * GIGABYTE, 30 * GIGABYTE  # bytes
    is_full = False
    first_folders = (DRIVE[:-1], DRIVE + 'programs', DRIVE + 'app', MEMORY[:-1])
    memory_is_full = False

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.folders = {*self.first_folders}
        self.statuses = []
        self.children = {}
        self.child_signals = []
        self.started = []  # the arguments of each program
        self.status_removed = False
        for number, name in self.old_children():
            self.children[number] = Child(self, number, [name, DRIVE + 'x', '', ''], [])

    def old_children(self):
        note = self.files.get(CHILD_NOTE, b'').split()
        return [(int(note[0]), 'dump')] if note and note[0].isdigit() else []

    # The app

    def first_status(self):
        for ms, request, job in self.app:
            self.after(ms, self.ask_for, '%d/%d' % (request, job))
        for ms, method, *arguments in self.also:
            self.after(ms, getattr(self, method), *arguments)
        self.after(self.unplug_at, self.unplug)

    def ask_for(self, name):
        """The line that the app player writes when it is asked for a file that it may not read."""
        self.write_log(
            15,
            'REL    8000 UIEPExec.exe[src/UIEPImpl_Storage.cpp][#644]uiepImpl_file_get_size '
            'invalid path /open_entune/' + name,
        )

    def new_status(self):
        text = self.files[STATUS].decode()
        found = STATUS_FORM.fullmatch(text)
        assert found, 'bad status: %r' % text
        *numbers, length = [int(number) for number in found.groups()[:-1]]
        text = found[14].rstrip()
        assert len(text) == length, 'wrong length of the text: %r' % found[0]
        self.statuses.append(Status(self.ms(), *numbers[:6], tuple(numbers[6:]), text))
        if len(self.statuses) == 1:
            self.first_status()

    def plug_in(self):
        self.unplugged = False

    def fill_drive(self):
        self.is_full = True

    def fill_memory(self):
        self.memory_is_full = True

    def set_driving(self, value):
        area = self.shared[STATE_AREA]
        area[DRIVING : DRIVING + 4] = words(value)
        self.shared_before[STATE_AREA] = area.content()

    def set_free_slots(self, count):
        struct.pack_into('<H', self.shared[MESSAGE_AREA].memory, FREE_COUNT, count)

    def set_child_priority(self, priority):
        for child in self.children.values():
            child.priority = priority

    # Files

    def in_memory(self, path):
        return path.startswith(MEMORY)

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path.rstrip('/') or '/'
        if self.on_drive(path) and self.unplugged:
            return Failure(ENOENT)
        changing = request.subtype in (DELETE, RENAME, MAKE_FOLDER) or request.flags & CREATE
        if changing and not request.file_type and '/SHM/' not in path:
            assert self.on_drive(path) or self.in_memory(path), 'changes ' + path
            return self.change(request, path, connection, message)
        if path in self.folders or path in STORAGE or path == '/proc':
            self.connections[connection] = {'directory': path, 'position': 0}
            # opendir() asks in the same message what it is
            return 0, stat_reply(0, DIRECTORY) if request.subtype == OPEN_AND_ASK else b''
        return super().answer_open(connection, message)

    def change(self, request, path, connection, message):
        folder = path.rpartition('/')[0]
        if folder not in self.folders:
            return Failure(ENOENT)
        full = self.is_full if self.on_drive(path) else self.memory_is_full
        if request.subtype == MAKE_FOLDER:
            if path in self.folders:
                return Failure(EEXIST)
            if full:
                return Failure(ENOSPC)
            self.folders.add(path)
        elif request.subtype == RENAME:
            length = struct.unpack_from('<H', message, 0x22)[0]
            old = message[0x28 + (length + 7 & ~7) :].split(b'\0')[0].decode()
            self.files[path] = self.files.pop('/' + old.lstrip('/'))
            if path == STATUS:
                self.new_status()
        else:
            assert path != STATUS or request.subtype == DELETE, 'half a status could be read'
            if full and path not in self.files and request.subtype != DELETE:
                return Failure(ENOSPC)
            self.status_removed |= path == STATUS
            return super().answer_open(connection, message)
        return 0, b''

    def answer_write(self, connection, message):
        path = self.path_of(connection)
        if connection not in SCREEN and path:
            if self.on_drive(path) and self.unplugged:
                return Failure(EIO)
            if self.is_full if self.on_drive(path) else self.memory_is_full:
                return Failure(ENOSPC)
        return super().answer_write(connection, message)

    def answer_sync(self, connection, message):
        if self.on_drive(self.path_of(connection)) and self.unplugged:
            return Failure(EIO)
        return super().answer_sync(connection, message)

    def answer_devctl(self, connection, message):
        folder = self.connections.get(connection, {}).get('directory')
        if folder is None:
            return super().answer_devctl(connection, message)
        if self.on_drive(folder):
            return statvfs_reply(self.size, self.free)
        if STORAGE[folder] is None:
            return Failure(ENOSYS)
        return statvfs_reply(*(512 * blocks for blocks in STORAGE[folder]))

    def answer_stat(self, connection, message):
        if 'directory' in self.connections.get(connection, {}):
            return 0, stat_reply(FREE_MEMORY, DIRECTORY)
        return super().answer_stat(connection, message)

    def answer_read(self, connection, message):
        """Reading a folder gives entries: number, position, size, length of the name, name."""
        folder = self.connections.get(connection, {})
        if 'directory' not in folder:
            return super().answer_read(connection, message)
        assert folder['directory'] == '/proc'
        names = [b'1', b'boot', b'dumper', b'4099', b'self', b'20485']
        entries = b''
        for name in names[folder['position'] :]:
            size = 20 + len(name) + 8 & ~7
            entry = struct.pack('<QQhh', 9, 9, size, len(name)) + name
            entries += entry.ljust(size, b'\0')
        folder['position'] = len(names)
        assert len(entries) <= requested_size(message)
        return len(entries), entries

    # Programs

    def answer_spawn(self, connection, message):
        """The request has the attributes, the files, then path, arguments and environment."""
        _, search_length, path_length = struct.unpack_from('<HHH', message, 2)
        file_count, argument_count = struct.unpack_from('<HH', message, 0x60)
        files = struct.unpack_from('<%dI' % file_count, message, 0x6C)
        assert files == (0, 1, 2), 'the program gets other open files'
        strings = message[0x6C + 4 * file_count + search_length :]
        path = strings[:path_length].split(b'\0')[0].decode()
        arguments = strings[path_length:].decode('latin1').split('\0')
        if path not in self.files or self.unplugged:
            return Failure(ENOENT)
        name = path.rpartition('/')[2]
        actions = self.programs[name]
        if isinstance(actions[0], list):
            actions = actions[sum(started[0] == name for started in self.started)]
        assert not any(child.exit_status is None for child in self.children.values()), 'two jobs'
        number = FIRST_CHILD + len(self.started)
        self.started.append(arguments[:argument_count])
        self.children[number] = Child(self, number, self.started[-1], actions)
        return number, b''

    def answer_wait(self, connection, message):
        options, number = struct.unpack_from('<2I', message, 4)
        assert options & WNOHANG, 'waits without an end'
        child = self.children[number]
        if child.exit_status is None:
            return 0, bytes(40)
        del self.children[number]
        exited = child.exit_status & 127 == 0
        code = child.exit_status >> 8 if exited else child.exit_status
        return number, words(18, 1 if exited else 2, 0, number, 0, code) + bytes(16)

    def call_signal_kill(self, node, process, thread, number, *_):
        child = self.children.get(process)
        if not child or child.exit_status is not None:
            return Failure(3)  # there is no such program
        child.signal(number)
        return 0

    def call_sched_get(self, process, thread, parameters, *_):
        if not process:
            return super().call_sched_get(process, thread, parameters)
        priority = self.children[process].priority
        self.write(parameters, words(priority, priority) + bytes(32))
        return 2


DRIVE_FILES = {
    DRIVE + 'programs/list.txt': LIST.encode(),
    DRIVE + 'programs/files.txt': FILE_LIST.encode(),
    DRIVE + 'started1.txt': b'started\n',
    DRIVE + 'started3.txt': b'started\n',
    VERSION_FILE: b'0000 41 14 0101018D \r\n',
    STATUS_LINK: b'',
    **{
        DRIVE + 'programs/' + name: b''
        for name in ('toolbox', 'dump', 'entcheck', 'screenshot', 'install')
    },
}


def run(*app, files=(), missing=(), truck_class=ToolboxTruck, change=None, **options):
    """Runs toolbox. app: what the app asks for, see ToolboxTruck."""

    def prepare(shared, semaphores):
        shared[STATE_AREA] = bytes(STATE_AREA_SIZE)
        if change:
            change(shared, semaphores)

    options.setdefault('sleep_factor', 15)
    options.setdefault('unplug_at', max([ms for ms, _, _ in app], default=0) + 8000)
    all_files = {**DRIVE_FILES, **dict(files)}
    for path in missing:
        del all_files[path]
    return run_in_truck(
        truck_class, PROGRAM, ARGUMENTS, change=prepare, files=all_files, app=app, **options
    )


def report_of(truck):
    return truck.files.get(REPORT, b'').decode('latin1')


def results(truck):
    """The different ends of jobs that the app could see: (request, job, result, values, text)."""
    ends = []
    for status in truck.statuses:
        end = (status.request, status.job, status.result, status.values, status.text)
        if status.state == FINISHED and end not in ends:
            ends.append(end)
    return ends


def check(truck, *ends, code=5, beeps=1, shown=(), free_slots=SLOTS):
    """What must be true after every run. ends: (request, job, result) of each finished job."""
    problems = wrong_exit(truck, code) + truck.mistakes
    found = [end[:3] for end in results(truck)]
    if found != list(ends):
        problems.append('results %s, expected %s' % (found, list(ends)))
    if [message.text for message in truck.shown] != list(shown):
        problems.append('messages shown: %s' % [message.text for message in truck.shown])
    numbers = [message.number for message in truck.received]
    if numbers.count(BEEP) != beeps or set(numbers) - {BEEP, SHOW}:
        problems.append('%d beeps, messages %s' % (numbers.count(BEEP), set(numbers)))
    for before, after in zip(truck.statuses, truck.statuses[1:]):
        if after.beat != before.beat + 1:
            problems.append('beat %d after %d' % (after.beat, before.beat))
        if after.ms - before.ms < 950:
            problems.append('two statuses in %d ms' % (after.ms - before.ms))
    if any(child.exit_status is None for child in truck.children.values()):
        problems.append('a program still runs')
    if code == 5 and (STATUS in truck.files or CHILD_NOTE in truck.files):
        problems.append('status or note left behind')
    if 'SECRET' in report_of(truck) + truck.output.decode('latin1'):
        problems.append('private text in the report')
    if max(truck.priorities, default=0) > SENDING or truck.priority != LOW:
        problems.append('priorities %s' % set(truck.priorities))
    if truck.created:
        problems.append('created shared memory or locks: %s' % truck.created)
    return problems + traces_left(truck, free_slots)


def expect(condition, problem):
    return [] if condition else [problem]


def result_time(truck):
    """When the app could see the first result, in ms after the first status."""
    return next(s.ms for s in truck.statuses if s.state == FINISHED) - truck.statuses[0].ms


def last_beep(truck):
    beeps = [message.time for message in truck.received if message.number == BEEP]
    return beeps[-1] // 10**6 - truck.statuses[0].ms


def longest_gap(truck):
    """The longest time without a new status, in ms. The app gives up after some seconds."""
    times = [status.ms for status in truck.statuses]
    return max(after - before for before, after in zip(times, times[1:]))


# Jobs that go well


def test_only_plugged_in():
    truck = run(unplug_at=6000)
    problems = check(truck) + missing_texts(report_of(truck), ['LINK: the app can read', 'GONE'])
    problems += expect(all(s.state == IDLE for s in truck.statuses), 'not idle')
    markers = [path for path in truck.files if '/started' in path]
    problems += expect(not markers, 'start markers are left: %s' % markers)
    problems += expect(longest_gap(truck) < 1500, 'gap of %d ms' % longest_gap(truck))
    return problems + expect(truck.ms() < truck.statuses[-1].ms + 7000, 'noticed late'), truck


def test_health_check():
    truck = run((1000, 41234, HEALTH_CHECK))
    problems = check(truck, (41234, HEALTH_CHECK, GOOD))
    values = (1504, 3599, FREE_MEMORY >> 20, 3, 1024, 0)
    problems += expect(results(truck)[0][3:] == (values, 'health_1.txt'), results(truck))
    texts = ['storage /fs/sd0/p6: 234417 KB free', 'memory: 228 MB', 'programs: 3 running']
    saved = truck.files[RESULTS + 'health_1.txt'].decode()
    return problems + missing_texts(saved, [*texts, 'NOTHING UNUSUAL']), truck


def test_health_check_is_unusual():
    truck = run((1000, 41234, HEALTH_CHECK), change=few_free_slots(800))
    problems = check(truck, (41234, HEALTH_CHECK, UNUSUAL), free_slots=800)
    # few_free_slots() changes only the count, and traces_left() compares it with the list
    return [p for p in problems if 'slots free' not in p], truck


def test_unit_info():
    truck = run((1000, 50000, UNIT_INFO))
    problems = check(truck, (50000, UNIT_INFO, GOOD))
    _, _, _, values, text = results(truck)[0]
    good = text == '01018D' and values[:4] == (1504, 3599, 1, 30720)
    return problems + expect(good, results(truck)), truck


def test_unit_info_without_version_file():
    truck = run((1000, 50000, UNIT_INFO), missing=[VERSION_FILE])
    problems = check(truck, (50000, UNIT_INFO, GOOD))
    return problems + expect(results(truck)[0][4] == '?', results(truck)), truck


def test_save_log():
    truck = run((1000, 50000, SAVE_LOG), busy=False)
    problems = check(truck, (50000, SAVE_LOG, GOOD))
    saved = truck.files[RESULTS + 'log_1.bin']
    log = truck.physical[LOG].content()
    # Saving takes some seconds without a new status, so the app has to be told before
    told = any(s.state == WORKING for s in truck.statuses)
    problems += expect(told, 'the app was not told that it works')
    return problems + expect(
        len(saved) == len(log) and saved[4096:9999] == log[4096:9999], 'not the log'
    ), truck


def test_results_get_new_names():
    files = {RESULTS + 'log_1.bin': b'old', RESULTS + 'log_2.bin': b'old'}
    truck = run((1000, 50000, SAVE_LOG), files=files)
    problems = check(truck, (50000, SAVE_LOG, GOOD))
    kept = truck.files[RESULTS + 'log_1.bin'] == b'old' == truck.files[RESULTS + 'log_2.bin']
    return problems + expect(kept and results(truck)[0][4] == 'log_3.bin', 'wrong name'), truck


def record(seconds=None, also=(), **options):
    stop = [(seconds * 1000, 50001, STOP)] if seconds else []
    also = [*also, *((ms + 1000, *rest) for ms, *rest in TAPS_AND_SCREENS)]
    options.setdefault('unplug_at', 130000)
    return run((1000, 50000, RECORD_TAPS), *stop, also=also, **options)


def seconds_to_go(truck):
    """The first status with a job comes before the job begins."""
    return [s.values[0] for s in truck.statuses if s.state == WORKING][1:]


def test_record_taps():
    truck = record()
    problems = check(truck, (50000, RECORD_TAPS, GOOD), beeps=2)
    saved = truck.files[RESULTS + 'taps_1.txt'].decode()
    lines = [line for line in saved.splitlines() if any(part in line for part in RECORDED_LINES)]
    problems += expect(len(lines) == len(RECORDED_LINES) and '1799' not in saved, saved[:300])
    problems += expect(results(truck)[0][3][:3] == (0, 3, 2), results(truck))
    counts = seconds_to_go(truck)
    return problems + expect(counts == sorted(counts, reverse=True), 'counts %s' % counts), truck


def test_record_taps_stopped():
    truck = record(30)
    problems = check(truck, (50000, RECORD_TAPS, GOOD))
    return problems + expect(results(truck)[0][3][1:3] == (2, 2), results(truck)), truck


def test_check_files():
    truck = run((1000, 50000, CHECK_FILES), programs={'entcheck': CHECK_REPORT})
    problems = check(truck, (50000, CHECK_FILES, GOOD))
    problems += expect(results(truck)[0][3] == (4, 1, 2, 1, 0, 0), results(truck))
    percents = {s.percent for s in truck.statuses if s.state == WORKING}
    problems += expect({25, 75} <= percents, 'percents %s' % percents)
    wanted = ['entcheck', DRIVE + 'programs/files.txt', RESULTS + 'files_1.txt']
    return problems + expect(truck.started == [wanted], truck.started), truck


def test_screenshot():
    truck = run((1000, 50000, SCREENSHOT), programs={'screenshot': PICTURE}, unplug_at=20000)
    problems = check(truck, (50000, SCREENSHOT, GOOD), beeps=2)
    problems += expect(results(truck)[0][4] == 'screenshot_1.bmp', results(truck))
    wanted = ['screenshot', RESULTS + 'screenshot_1.txt', RESULTS + 'screenshot_1', '10']
    counts = seconds_to_go(truck)
    problems += expect(counts[0] in (9, 10) and counts[-1] in (0, 1), counts)
    return problems + expect(truck.started == [wanted], truck.started), truck


def copy(*app, dump=FULL_DUMP, **options):
    options.setdefault('unplug_at', 20000)
    return run((1000, 50000, FULL_COPY), *app, programs={'dump': dump}, **options)


def test_full_copy():
    truck = copy()
    problems = check(truck, (50000, FULL_COPY, GOOD))
    wanted = ['dump', RESULTS + 'copy_1.txt', MEMORY + 'list.txt', COPY[:-1]]
    problems += expect(truck.started == [wanted], truck.started)
    list_text = truck.files[MEMORY + 'list.txt'].decode()
    problems += expect(list_text == LIST.replace('start\n', ''), list_text)
    seen = [(s.percent, *s.values[:3]) for s in truck.statuses if s.state == WORKING]
    for step in ((0, 3884, 0, 0), (35, 1942, 10, 1), (80, 0, 0, 2), (91, 0, 0, 3)):
        problems += expect(step in seen, 'no step %s in %s' % (step, sorted(set(seen))))
    return problems, truck


def test_full_copy_is_there():
    truck = copy(files={COPY + 'all_done': b''})
    return check(truck, (50000, FULL_COPY, COPY_EXISTS)) + expect(not truck.started, 'ran'), truck


def test_drive_too_small_for_a_copy():
    truck = copy(free=2 * GIGABYTE)
    problems = check(truck, (50000, FULL_COPY, DRIVE_TOO_SMALL))
    problems += expect(results(truck)[0][3][0] == 2048, results(truck))
    return problems + expect(not truck.started, 'ran'), truck


def test_begun_copy_goes_on_with_less_space():
    truck = copy(free=2 * GIGABYTE, files={COPY + 'disk_0046_1.prt': b'x'})
    return check(truck, (50000, FULL_COPY, GOOD)), truck


def copy_ends(code, result):
    truck = copy(dump=[(100, 'line', 'dump 1.0'), (3000, 'exit', code)])
    return check(truck, (50000, FULL_COPY, result)), truck


def test_copy_is_complete_but_the_last_message_failed():
    truck = copy(dump=[*FULL_DUMP[:-1], (11500, 'exit', 19)])
    return check(truck, (50000, FULL_COPY, GOOD)), truck


def test_dump_stopped_itself_and_goes_on():
    truck = copy(dump=[[(3000, 'exit', 91)], [(3000, 'exit', 90)], FULL_DUMP], unplug_at=70000)
    problems = check(truck, (50000, FULL_COPY, GOOD))
    return problems + expect(len(truck.started) == 3, truck.started), truck


def test_dump_stops_itself_every_time():
    truck = copy(dump=[[(1000, 'exit', 91)]] * 9, unplug_at=140000)
    problems = check(truck, (50000, FULL_COPY, PROGRAM_FAILED))
    problems += expect(results(truck)[0][3][5] == 91, results(truck))
    return problems + expect(len(truck.started) == 6, truck.started), truck


def test_stop_between_two_tries():
    truck = copy((9000, 50001, STOP), dump=[[(1000, 'exit', 91)]] * 9)
    problems = check(truck, (50000, FULL_COPY, STOPPED))
    return problems + expect(len(truck.started) == 1, truck.started), truck


def test_remove_app():
    truck = run((1000, 50000, REMOVE_APP), programs={'install': REMOVAL}, owner='OK')
    problems = check(truck, (50000, REMOVE_APP, GOOD), beeps=2, shown=[REMOVED])
    wanted = [RESULTS + 'remove_1.txt', DRIVE + 'app', DRIVE + 'started1.txt', 'remove']
    return problems + expect(truck.started == [['install', *wanted]], truck.started), truck


def test_remove_app_fails():
    programs = {'install': [(900, 'exit', 37)]}
    truck = run((1000, 50000, REMOVE_APP), programs=programs, owner='OK')
    return check(truck, (50000, REMOVE_APP, PROGRAM_FAILED), beeps=2, shown=[NOT_REMOVED]), truck


def test_removing_cannot_be_stopped():
    programs = {'install': [(3000, 'exit', 0)]}
    app = (1000, 50000, REMOVE_APP), (2000, 50001, STOP)
    truck = run(*app, programs=programs, owner='OK')
    problems = check(truck, (50000, REMOVE_APP, GOOD), beeps=2, shown=[REMOVED])
    return problems + expect(not truck.child_signals, 'signals sent'), truck


# Requests


def test_several_jobs():
    app = (1000, 50000, UNIT_INFO), (3000, 50001, SEEN), (5000, 50002, HEALTH_CHECK)
    truck = run(*app)
    problems = check(truck, (50000, UNIT_INFO, GOOD), (50002, HEALTH_CHECK, GOOD))
    states = [s.state for s in truck.statuses if 4500 < s.ms - truck.statuses[0].ms < 5000]
    return problems + expect(set(states) <= {IDLE}, 'result is still there: %s' % states), truck


def test_repeated_request_runs_once():
    app = [(1000 + 500 * i, 50000, SAVE_LOG) for i in range(5)]
    truck = run(*app)
    problems = check(truck, (50000, SAVE_LOG, GOOD))
    return problems + expect(RESULTS + 'log_2.bin' not in truck.files, 'ran twice'), truck


def test_second_job_waits_for_nobody():
    truck = copy((3000, 50001, HEALTH_CHECK), (3500, 50002, FULL_COPY))
    problems = check(truck, (50000, FULL_COPY, GOOD))
    return problems + expect(len(truck.started) == 1, truck.started), truck


ODD_REQUESTS = (
    '',
    '50000',
    '50000/',
    '/2',
    'x/2',
    '50000/x',
    '50000/2x',
    '50000/10',
    '50000/99999999999',
    '0/2',
    '-5/2',
    '100000/2',
    '99999999999/2',
    '50000/2/3',
    '50000/' + '2' * 200,
    '5' * 230,
)


def test_odd_requests():
    also = [(1000 + 300 * i, 'ask_for', name) for i, name in enumerate(ODD_REQUESTS)]
    truck = run(also=also, unplug_at=12000)
    problems = check(truck) + expect(not truck.started, 'a program was started')
    return problems + expect(all(s.state == IDLE for s in truck.statuses), 'not idle'), truck


def test_stop_and_seen_without_a_job():
    return check(run((1000, 50000, STOP), (2000, 50001, SEEN))), None


class AskedBefore(ToolboxTruck):
    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.ask_for('50000/2')


def test_request_from_before_the_start():
    truck = run_in_truck(AskedBefore, PROGRAM, ARGUMENTS, files=dict(DRIVE_FILES), unplug_at=5000)
    return check(truck), truck


# The drive


UNPLUGGED = {
    'full copy': (FULL_COPY, 'dump', FULL_DUMP),
    'file check': (CHECK_FILES, 'entcheck', CHECK_REPORT),
    'screenshot': (SCREENSHOT, 'screenshot', PICTURE),
    'recording': (RECORD_TAPS, '', []),
    'removal': (REMOVE_APP, 'install', REMOVAL),
}


def unplugged_during(name, ms):
    job, program, actions = UNPLUGGED[name]
    truck = run((1000, 50000, job), programs={program: actions}, unplug_at=ms, owner='OK')
    # The app says that the drive is gone, not that the job failed
    problems = expect({end[:3] for end in results(truck)} <= {(50000, job, GOOD)}, results(truck))
    shown = [message.text for message in truck.shown]
    beeps = [message.number for message in truck.received].count(BEEP)
    ends = [end[:3] for end in results(truck)]
    problems += check(truck, *ends, beeps=beeps, shown=shown)
    problems += expect(truck.status_removed, 'the old status is still there')
    return problems, truck


def test_unplugged_program_does_not_end():
    truck = run((1000, 50000, FULL_COPY), programs={'dump': DUMP_REPORT[:2]}, unplug_at=4000)
    return check(truck) + expect(truck.child_signals == [SIGALRM], truck.child_signals), truck


def test_unplugged_program_ignores_signals():
    truck = copy(dump=DUMP_REPORT[:2], unplug_at=4000, truck_class=Deaf)
    return check(truck) + expect(truck.child_signals[-1] == SIGKILL, truck.child_signals), truck


def test_plugged_in_again_at_once():
    # toolbox looks every other second, so it does not notice a short gap
    also = [(4900, 'unplug'), (5900, 'plug_in')]
    truck = run((8000, 50000, UNIT_INFO), also=also, unplug_at=14000)
    return check(truck, (50000, UNIT_INFO, GOOD)), truck


def full_drive(job):
    truck = run((1000, 50000, job), is_full=True, programs={'screenshot': [(900, 'exit', 5)]})
    return check(truck, (50000, job, CANNOT_WRITE)), truck


def test_drive_gets_full_while_recording():
    truck = record(20, unplug_at=30000, also=[(10000, 'fill_drive')])
    problems = check(truck, (50000, RECORD_TAPS, CANNOT_WRITE))
    return problems + expect(RESULTS + 'taps_1.txt' not in truck.files, 'half a file'), truck


def test_program_is_not_on_the_drive():
    truck = run((1000, 50000, SCREENSHOT), missing=[DRIVE + 'programs/screenshot'])
    return check(truck, (50000, SCREENSHOT, CANNOT_START)), truck


def test_lists_are_not_on_the_drive():
    missing = [DRIVE + 'programs/files.txt', DRIVE + 'programs/list.txt']
    truck = run((1000, 50000, CHECK_FILES), (3000, 50001, FULL_COPY), missing=missing)
    ends = (50000, CHECK_FILES, CANNOT_START), (50001, FULL_COPY, CANNOT_START)
    return check(truck, *ends), truck


# Stopping a program


def test_stop_a_copy():
    notes = {COPY + name + '.try%d' % i: b'' for name in ('screen1', 'ram') for i in (1, 2)}
    truck = copy((5000, 50001, STOP), files={**notes, COPY + 'other': b''})
    problems = check(truck, (50000, FULL_COPY, STOPPED))
    left = sorted(path for path in truck.files if path.startswith(COPY))
    problems += expect(left == [COPY + 'other'], 'left in the copy: %s' % left)
    return problems + expect(truck.child_signals == [SIGALRM], truck.child_signals), truck


def test_stop_waits_while_a_message_is_sent():
    also = [(4500, 'set_child_priority', SENDING), (8500, 'set_child_priority', LOW)]
    truck = copy((5000, 50001, STOP), dump=DUMP_REPORT[:4], also=also)
    problems = check(truck, (50000, FULL_COPY, STOPPED))
    end = next(s.ms for s in truck.statuses if s.state == FINISHED) - truck.statuses[0].ms
    return problems + expect(end > 8500, 'stopped at %d ms' % end), truck


def test_stop_a_file_check():
    app = (1000, 50000, CHECK_FILES), (4900, 50001, STOP)
    truck = run(*app, programs={'entcheck': CHECK_REPORT})
    problems = check(truck, (50000, CHECK_FILES, STOPPED))
    return problems + expect(results(truck)[0][3][:3] == (4, 1, 2), results(truck)), truck


def test_stop_a_screenshot():
    app = (1000, 50000, SCREENSHOT), (4000, 50001, STOP)
    return check(run(*app, programs={'screenshot': PICTURE}), (50000, SCREENSHOT, STOPPED)), None


class Deaf(ToolboxTruck):
    """The program that was started does not react to the first signals."""

    def answer_spawn(self, connection, message):
        answer = super().answer_spawn(connection, message)
        self.children[answer[0]].ignores_signals = True
        return answer


# The camera


def reverse_at_the_end(truck, end_of_job):
    """The app sees the result at once, only the beep waits. The camera is on up to 25 s."""
    problems = expect(result_time(truck) < end_of_job, 'result at %d ms' % result_time(truck))
    problems += expect(longest_gap(truck) < 1500, 'gap of %d ms' % longest_gap(truck))
    beep = last_beep(truck)
    return problems + expect(27000 < beep < 29000, 'beep after %d ms' % beep)


def test_reverse_when_the_picture_is_saved():
    also = [(9000, 'camera_does', 'on'), (25000, 'camera_does', 'off')]
    truck = run(
        (1000, 50000, SCREENSHOT), programs={'screenshot': PICTURE}, also=also, unplug_at=35000
    )
    problems = check(truck, (50000, SCREENSHOT, GOOD), beeps=2)
    return problems + reverse_at_the_end(truck, 14000), truck


def test_reverse_when_the_recording_ends():
    also = [(121500, 'camera_does', 'on'), (145000, 'camera_does', 'off')]
    truck = run((1000, 50000, RECORD_TAPS), also=also, unplug_at=155000)
    problems = check(truck, (50000, RECORD_TAPS, GOOD), beeps=2)
    problems += expect(result_time(truck) < 124000, 'result at %d ms' % result_time(truck))
    problems += expect(longest_gap(truck) < 1500, 'gap of %d ms' % longest_gap(truck))
    return problems + expect(last_beep(truck) > 147000, 'beep at %d' % last_beep(truck)), truck


def test_next_job_while_the_beep_waits():
    also = [(9000, 'camera_does', 'on'), (25000, 'camera_does', 'off')]
    truck = run(
        (1000, 50000, SCREENSHOT),
        (15000, 50001, SEEN),
        (17000, 50002, UNIT_INFO),
        programs={'screenshot': PICTURE},
        also=also,
        unplug_at=35000,
    )
    ends = (50000, SCREENSHOT, GOOD), (50002, UNIT_INFO, GOOD)
    return check(truck, *ends, beeps=2) + reverse_at_the_end(truck, 14000), truck


def test_unplugged_while_the_beep_waits():
    also = [(9000, 'camera_does', 'on')]
    truck = run(
        (1000, 50000, SCREENSHOT), programs={'screenshot': PICTURE}, also=also, unplug_at=20000
    )
    problems = check(truck, (50000, SCREENSHOT, GOOD))
    late = truck.ms() - truck.statuses[-1].ms
    return problems + expect(late < 7000, 'noticed after %d ms' % late), truck


def test_reverse_from_the_start():
    also = [(500, 'camera_does', 'off')]
    truck = run((3000, 50000, UNIT_INFO), camera_before=['on'], also=also, unplug_at=12000)
    problems = check(truck, (50000, UNIT_INFO, GOOD))
    return problems + expect(last_beep(truck) > 2400, 'beep at %d' % last_beep(truck)), truck


def test_reverse_while_removing():
    also = [(1200, 'camera_does', 'on'), (15000, 'camera_does', 'off')]
    truck = run(
        (1000, 50000, REMOVE_APP), programs={'install': REMOVAL}, also=also, unplug_at=30000
    )
    problems = check(truck, (50000, REMOVE_APP, GOOD), beeps=2, shown=[REMOVED])
    after = truck.shown[0].ms - truck.statuses[0].ms
    problems += expect(longest_gap(truck) < 1500, 'gap of %d ms' % longest_gap(truck))
    return problems + expect(after > 17000, 'message after %d ms' % after), truck


def test_message_is_tried_again():
    """For ten seconds the unit has too few free message slots."""
    also = [(1200, 'set_free_slots', 300), (11200, 'set_free_slots', SLOTS)]
    truck = run(
        (1000, 50000, REMOVE_APP), programs={'install': REMOVAL}, also=also, unplug_at=30000
    )
    problems = check(truck, (50000, REMOVE_APP, GOOD), beeps=2, shown=[REMOVED])
    return problems + missing_texts(report_of(truck), ['not sent (-99), 19 tries left']), truck


def test_message_is_given_up():
    truck = run(
        (1000, 50000, REMOVE_APP),
        programs={'install': REMOVAL},
        also=[(1200, 'set_free_slots', 300)],
        unplug_at=90000,
    )
    problems = check(truck, (50000, REMOVE_APP, GOOD), free_slots=300)
    return problems + missing_texts(saved_report(truck), ['(-99), 0 tries left']), truck


def test_unplugged_while_the_message_waits():
    also = [(1200, 'camera_does', 'on'), (15000, 'camera_does', 'off')]
    truck = run((1000, 50000, REMOVE_APP), programs={'install': REMOVAL}, also=also, unplug_at=8000)
    return check(truck, (50000, REMOVE_APP, GOOD), beeps=2, shown=[REMOVED]), truck


def test_reverse_during_a_copy():
    also = [(3000, 'camera_does', 'on'), (15000, 'camera_does', 'off')]
    truck = copy(also=also)
    problems = check(truck, (50000, FULL_COPY, GOOD))
    return problems + expect(longest_gap(truck) < 1500, 'gap %d ms' % longest_gap(truck)), truck


# The own report on the drive


def saved_report(truck, number=1):
    return truck.files.get(RESULTS + 'toolbox_%d.txt' % number, b'').decode('latin1')


def test_reports_are_kept():
    truck = run(files={RESULTS + 'toolbox_1.txt': b'old'}, unplug_at=4000)
    problems = check(truck) + expect(saved_report(truck) == 'old', 'the old report is gone')
    problems += missing_texts(saved_report(truck, 2), ['toolbox 1.0', 'LINK: the app can read'])
    return problems + expect(not any(s.text for s in truck.statuses), 'a text in the status'), truck


def test_report_tells_about_driving():
    also = [(1000, 'set_driving', 1), (7000, 'set_driving', 0)]
    truck = run(also=also, unplug_at=14000)
    lines = re.findall(r'DRIVING: (.*) at', saved_report(truck))
    return check(truck) + expect(lines == ['0', '1', '0'], 'driving: %s' % lines), truck


def test_nobody_knows_about_driving():
    truck = run(change=without(STATE_AREA), unplug_at=5000)
    return check(truck) + missing_texts(saved_report(truck), ['DRIVING: not known']), truck


def test_nothing_is_written_after_ok():
    """With OK the owner may pull the drive."""
    truck = run((1000, 50000, UNIT_INFO), (4000, 50001, SEEN), unplug_at=12000)
    problems = check(truck, (50000, UNIT_INFO, GOOD))
    return problems + expect('50001' not in saved_report(truck), 'written after OK'), truck


def test_player_lines_are_saved():
    """Requests that do not arrive must leave a trace, but without private text."""
    also = [
        (1000, 'write_log', 15, 'REL 1 UIEPExec.exe[src/a.cpp]invalid path /open_entune'),
        (1500, 'write_log', 15, 'REL 1 UIEPExec.exe[src/a.cpp]request(SECRET)'),
        (1600, 'write_log', 15, 'REL 1 phone.exe SECRET'),
    ]
    truck = run(also=also, unplug_at=8000)
    problems = check(truck) + missing_texts(saved_report(truck), ['PLAYER REL 1 UIEPExec.exe'])
    return problems + expect('SECRET' not in saved_report(truck), 'private text'), truck


# Bad starts, faults in the program itself


class IgnoresEndedPrograms(ToolboxTruck):
    """What started toolbox can have passed on that the end of a program is ignored."""

    def __init__(self, *arguments, **options):
        super().__init__(*arguments, **options)
        self.signal_handlers[SIGCHLD] = SIG_IGN


def test_ended_programs_are_not_ignored():
    truck = run(unplug_at=4000, truck_class=IgnoresEndedPrograms)
    return check(truck) + expect(truck.signal_handlers[SIGCHLD] == SIG_DFL, 'still ignored'), truck


def test_unit_not_ready():
    truck = run(change=without('/tmp/SHM/MM21_EVENT_TABLE'))
    problems = check(truck, code=10, beeps=0)
    return problems + expect(DRIVE + 'started1.txt' in truck.files, 'marker deleted'), truck


def test_wrong_arguments():
    truck = run_in_truck(ToolboxTruck, PROGRAM, ARGUMENTS[:1], files=dict(DRIVE_FILES))
    return wrong_exit(truck, 2), truck


def test_old_program_is_stopped_first():
    truck = run(files={CHILD_NOTE: b'4321\n'}, unplug_at=4000)
    problems = check(truck) + expect(truck.child_signals == [SIGALRM], truck.child_signals)
    return problems + missing_texts(report_of(truck), ['STOPPING 4321']), truck


def test_old_program_ended_already():
    truck = run(files={CHILD_NOTE: b'4321\n'}, unplug_at=4000, truck_class=NoOldProgram)
    return check(truck) + expect(not truck.child_signals, truck.child_signals), truck


class NoOldProgram(ToolboxTruck):
    def old_children(self):
        return []


def damaged_note(content):
    truck = run((1000, 50000, UNIT_INFO), files={CHILD_NOTE: content}, truck_class=NoOldProgram)
    return check(truck, (50000, UNIT_INFO, GOOD)), truck


def test_memory_is_full():
    # Then the app sees no status and says that nobody answers
    truck = run(also=[(2000, 'fill_memory')], unplug_at=8000)
    return check(truck), truck


class CrashesWhileWorking(ToolboxTruck):
    """A fault or the time limit ends toolbox itself while a program runs."""

    number = 11

    def call_timer_timeout(self, *arguments):
        result = super().call_timer_timeout(*arguments)
        if self.children and self.number:
            number, self.number = self.number, None
            return self.run_signal_handler(number)
        return result


def ends_itself(number):
    truck = copy(truck_class=CrashesWhileWorking, number=number)
    problems = wrong_exit(truck, 90 if number == 11 else 91) + traces_left(truck)
    note = truck.files.get(CHILD_NOTE)
    problems += expect(note == b'%d\n' % FIRST_CHILD, 'note %s' % note)
    # The next start finds the note and the program that still runs
    files = {path: truck.files[path] for path in truck.files if path.startswith((MEMORY, DRIVE))}
    again = run((4000, 50001, UNIT_INFO), files=files)
    problems += check(again, (50001, UNIT_INFO, GOOD))
    return problems + expect(again.child_signals == [SIGALRM], again.child_signals), again


CASES = {name: (test,) for name, test in find_cases(globals()).items()}
for name in UNPLUGGED:
    for ms in range(900, 13000, 1100):
        CASES['unplugged during %s after %d ms' % (name, ms)] = unplugged_during, name, ms
for name, job in (
    ('health check', HEALTH_CHECK),
    ('log', SAVE_LOG),
    ('screenshot', SCREENSHOT),
):
    CASES['full drive, ' + name] = full_drive, job
for code, result in ((5, CANNOT_WRITE), (30, DRIVE_FULL), (32, WITH_GAPS), (33, WITH_GAPS),
                     (31, PROGRAM_FAILED), (1, PROGRAM_FAILED)):  # fmt: skip
    CASES['dump ends with %d' % code] = copy_ends, code, result
for name, content in (('empty', b''), ('junk', b'\xff' * 30), ('zero', b'0\n'), ('one', b'1\n')):
    CASES['damaged note, ' + name] = damaged_note, content
for number in (11, SIGALRM):
    CASES['signal %d during a copy' % number] = ends_itself, number
NAMES = list(CASES)


def run_case(number):
    test, *arguments = CASES[NAMES[number]]
    problems, truck = test(*arguments)
    return problems, report_of(truck) if truck else ''


if __name__ == '__main__':
    sys.exit(run_cases(NAMES, run_case, sys.argv[1:]))
