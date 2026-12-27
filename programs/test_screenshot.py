"""Tests screenshot, which saves what the display shows as a picture on the USB drive.

The fake unit has made-up framebuffers, and a made-up /bin/screen with the records that lead to
them. Each picture is compared with one that numpy lays together from the same framebuffers.

    python test_screenshot.py [part of a case name]
"""

import hashlib
import io
import os
import random
import struct
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
import numpy
from emu import (
    CREATE,
    DELETE,
    DIRECTORY,
    EIO,
    ENOENT,
    ENOSPC,
    EPERM,
    PROT_READ,
    READ,
    SCREEN,
    TRUNCATE,
    WRITE,
    Failure,
    parse_open,
    requested_size,
    stat_reply,
    words,
)
from emu_lib import MAP_PHYSICAL, LibUnit, SharedMemory
from entune_config import have
from PIL import Image
from testing import find_cases, missing_texts, run_cases, wrong_exit

PROGRAM = 'out/screenshot'
DRIVE = '/fs/U0/'
REPORT, PICTURE = DRIVE + 'report.txt', DRIVE + 'picture'
PRIORITY = 5  # what screenshot lowers itself to
TIME_LIMIT = 60  # seconds, without the delay
CRASH_SIGNALS, ALARM_SIGNAL = (4, 5, 6, 7, 8, 10, 11, 12), 14
PROT_NOCACHE = 0x800

# Exit codes
SAVED, WRONG_ARGUMENTS, NO_REPORT, NO_DRIVE, NO_LOW_PRIORITY = 0, 2, 4, 5, 6
ONLY_FIXED, NOTHING, CRASHED, TOO_LATE = 20, 22, 90, 91

WIDTH, HEIGHT = 800, 480
FULL_SCREEN = (0, 0, WIDTH, HEIGHT)

# Physical addresses. Only the ones that the graphics chip mixes into are not always the same.
MEMORY = range(0x80000000, 0xC0000000)
MENUS, APP, SIGNS, MAP = (
    (0xB0000000, 0xB0180000),
    (0xB0EC0000, 0xB1040000),
    (0xB11C0000, 0xB1340000),
    (0xB14C0000, 0xB1640000),
)
MIXED = 0xBAE00000, 0xBB000000

# /bin/screen: its code, its global data, and where the made-up records are
SCREEN_PROCESS = 28693
CODE, CODE_SIZE, ELF_CODE_SIZE = 0x100000, 0x59FF0, 0x84
DATA, DATA_SIZE, DISPLAY_COUNT, DISPLAY_LIST = 0x15A000, 0x3000, 0x15C540, 0x15C544
RECORDS, RECORDS_SIZE = 0x200000, 0x8000
REAL_MD5 = b'020e0ae634fa3c3d7dac3f3573d854d8'

# Its ways of mixing and pixel formats
OPAQUE, BY_ALPHA, UNKNOWN_MIXING = 0, 3, 7
RGBA8888, RGBX8888, VIDEO = 8, 9, 14
# Window values are there twice: as they are set, and this far before as they were when mixed
COMMITTED = 0x64


def made_up(seed, alpha=255):
    """A picture of noise: red, green, blue and alpha of each pixel."""
    pixels = numpy.random.default_rng(seed).integers(0, 256, (HEIGHT, WIDTH, 4), numpy.uint8)
    pixels[..., 3] = alpha
    return pixels


def made_up_menus(seed):
    """Two solid bars, with a see-through area for the app or the map between them."""
    pixels = made_up(seed)
    pixels[60:400, :, 3] = 0
    return pixels


def made_up_signs(seed):
    """See-through, with two boxes. The second one is half transparent."""
    pixels = made_up(seed, 0)
    pixels[100:200, 50:300, 3] = 255
    pixels[250:300, 400:700, 3] = numpy.arange(300) * 254 // 299
    return pixels


def lay_together(*layers):
    """The picture of these full-screen layers, the first one is at the back."""
    result = numpy.zeros((HEIGHT, WIDTH, 3))
    for layer in layers:
        alpha = layer[..., 3:] / 255
        result = layer[..., :3] * alpha + result * (1 - alpha)
    return numpy.rint(result).astype(int)


def mix(*windows):
    """What the graphics chip makes of windows that are solid or see-through at each pixel."""
    result = numpy.zeros((HEIGHT, WIDTH, 4), numpy.uint8)
    for window in windows:
        solid = window[..., 3] == 255
        result[solid] = window[solid]
    return result


class Display:
    """The framebuffers, and the records of /bin/screen that say how they are shown."""

    def __init__(self):
        code = bytearray(random.Random(1).randbytes(CODE_SIZE))
        code[ELF_CODE_SIZE : ELF_CODE_SIZE + 4] = words(CODE_SIZE)
        self.areas = {
            CODE: code,
            DATA: bytearray(DATA_SIZE),
            RECORDS: bytearray(RECORDS_SIZE),
        }
        self.next_record = RECORDS
        self.framebuffers = {}  # physical address -> SharedMemory
        self.windows = {}  # name -> address of the record
        # The first display is another one, which is not in use
        displays = self.reserve(2 * 0xB30)
        self.address = displays + 0xB30
        self.put(DISPLAY_COUNT, 2)
        self.put(DISPLAY_LIST, displays)
        self.put(self.address + 0x1C, 100)  # updates
        self.put(self.address + 0x38, 1)  # attached
        self.put(self.address + 0x44, WIDTH, HEIGHT)

    def reserve(self, size):
        address = self.next_record
        self.next_record += size + 15 & ~15
        assert self.next_record <= RECORDS + RECORDS_SIZE
        return address

    def put(self, address, *values):
        self.put_bytes(address, words(*values))

    def put_bytes(self, address, content):
        start = max(area for area in self.areas if area <= address)
        self.areas[start][address - start : address - start + len(content)] = content

    def read(self, address, size):
        """What /proc/<process>/as gives: nothing for an address without memory."""
        for start, content in self.areas.items():
            if start <= address < start + len(content):
                return bytes(content[address - start : address - start + size])
        return None

    def fill(self, address, pixels, stride=None):
        """Puts a picture into a framebuffer. In memory the order is blue, green, red, alpha."""
        rows = pixels[..., [2, 1, 0, 3]]
        if stride:
            padding = numpy.full((rows.shape[0], stride - 4 * rows.shape[1]), 0x55, numpy.uint8)
            rows = numpy.hstack((rows.reshape(rows.shape[0], -1), padding))
        content = rows.tobytes()
        if address in self.framebuffers:
            self.framebuffers[address][: len(content)] = content
        else:
            self.framebuffers[address] = SharedMemory(content)

    def add_window(self, name, addresses, pictures, **settings):
        """A window with one framebuffer for each picture. Returns the address of its record."""
        stride = settings.get('stride')
        images = []
        for address, pixels in zip(addresses, pictures, strict=False):
            self.fill(address, pixels, stride)
            height, width = pixels.shape[:2]
            image = self.reserve(0x58)
            self.put(image, width, height, settings.get('format', RGBA8888))
            self.put(image + 0x28, address, 0, stride or 4 * width)
            images.append(image)
        buffers = self.reserve(0x88 * len(images))
        for number, image in enumerate(images):
            self.put(buffers + 0x88 * number, image)
        stream = self.reserve(0x18)
        self.put_bytes(stream, struct.pack('<bb', len(images), settings.get('front', 0)))
        self.put(stream + 0x10, buffers)
        window = self.windows[name] = self.reserve(0x440)
        self.put(window + 0x13C, stream)
        self.put(window + 0x13C - COMMITTED, stream)
        self.place(name, **settings)
        return window

    def place(self, name, only_set=False, **settings):
        """Says where and how a window is shown. only_set: it has not been mixed like this yet."""
        window = self.windows[name]
        shown = settings.get('shown', FULL_SCREEN)
        source = settings.get('source', FULL_SCREEN)
        transparency = settings.get('transparency', BY_ALPHA)
        for start in (window,) if only_set else (window, window - COMMITTED):
            self.put(start + 0x144, *[256 * value for value in shown[:2]])
            self.put(start + 0x154, *[256 * value for value in shown[2:]])
            self.put(start + 0x164, *[256 * value for value in source[:2]])
            self.put(start + 0x174, *[256 * value for value in source[2:]])
            how = settings.get('turned', 0), transparency, 0, settings.get('alpha', 255), 0, 0
            self.put_bytes(start + 0x194, struct.pack('<HBBBBB', *how))
        self.put(window + 0x2A0, transparency)

    def show(self, *layers, mixed=()):
        """layers: (order, name) of the windows on the pipelines. mixed: names of the windows that
        the graphics chip mixes into the window 'front layer', from back to front."""
        pipelines = self.reserve(0x2C * 4)
        for number, (order, name) in enumerate(layers):
            pipeline = pipelines + 0x2C * number
            self.put(pipeline, number + 1)
            self.put(pipeline + 8, order)
            self.put(pipeline + 0x24, self.windows[name])
        self.put(self.address + 0x7F0, 4, pipelines)
        self.put(self.address + 0x108, self.windows.get('front layer', 0))
        link = self.address + 0x15C
        for name in mixed:
            self.put(link, self.windows[name])
            link = self.windows[name] + 0xD4

    def show_directly(self, name):
        """Nothing is mixed: this window has the place of the front layer."""
        self.put(self.address + 0x174, self.windows[name])
        self.put(self.address + 0x180, 1)

    def new_picture(self, name, front):
        """The program that owns the window has drawn into another framebuffer."""
        stream = struct.unpack('<I', self.read(self.windows[name] + 0x13C, 4))[0]
        self.put_bytes(stream + 1, struct.pack('<b', front))
        updates = struct.unpack('<I', self.read(self.address + 0x1C, 4))[0]
        self.put(self.address + 0x1C, updates + 1)


def app_page():
    """An app is open: the graphics chip mixes the app and the menus over it into the front layer,
    and the map lies behind them."""
    display = Display()
    menus, app = made_up_menus(1), made_up(2)
    display.add_window('app', APP, [made_up(3), app], front=1)
    display.add_window('menus', MENUS, [menus, made_up_menus(4)])
    display.add_window('front layer', MIXED, [mix(app, menus), made_up(5)])
    display.add_window('map', MAP, [made_up(6)], transparency=OPAQUE)
    display.show((4, 'front layer'), (1, 'map'), mixed=('app', 'menus'))
    return display, lay_together(app, menus)


class Unit(LibUnit):
    """The kernel's part: the programs in /proc, and memory at physical addresses."""

    def __init__(self, display=None, arguments=(REPORT, PICTURE), files=None, is_known=True):
        super().__init__(PROGRAM, [PROGRAM, *arguments], files or {})
        self.display = display
        self.physical = display.framebuffers if display else {}
        self.programs = ['1', 'boot', '4099', 'self', '8200']
        if display:
            self.programs.append(str(SCREEN_PROCESS))
            if is_known:
                self.know(display.areas[CODE])
        self.priorities = set()  # at every opened file
        self.writes = self.copies = 0

    def know(self, code):
        """Makes the program take this code for the one of the real /bin/screen."""
        place = self.program.b.index(REAL_MD5)
        assert self.program.b.count(REAL_MD5) == 1
        segment = next(s for s in self.program.ph if 0 <= place - s.offset < s.file_size)
        self.write(segment.vaddr + place - segment.offset, hashlib.md5(code).hexdigest().encode())

    def before_copy(self, number):
        """Comes before each copy of a framebuffer. The tests change the display here."""

    def before_write(self, number):
        """Comes before each write to the drive. Returns a Failure if it fails."""

    def answer_map(self, connection, message):
        flags = struct.unpack_from('<I', message, 28)[0]
        if flags & MAP_PHYSICAL:
            self.copies += 1
            self.before_copy(self.copies)
        return super().answer_map(connection, message)

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path.rstrip('/')
        self.priorities.add(self.priority)
        changing = request.flags & (WRITE | CREATE | TRUNCATE) or request.subtype == DELETE
        assert path.startswith(DRIVE) or not changing, 'changes ' + path
        if path == '/proc':
            self.connections[connection] = {'names': self.programs}
            return 0, stat_reply(0, DIRECTORY)
        if path.startswith('/proc/') and path.endswith('/as'):
            assert request.flags & 3 == READ, 'memory of a program opened for more than reading'
            process = path.split('/')[2]
            assert process != '1', 'opens the memory of the kernel'
            if process == '4099':
                return Failure(EPERM)
            self.connections[connection] = {'process': process, 'position': 0}
            return 0, b''
        return super().answer_open(connection, message)

    def answer_seek(self, connection, message):
        if 'process' not in self.connections[connection]:
            return super().answer_seek(connection, message)
        origin, position = struct.unpack_from('<H2xq', message, 4)
        assert origin == 0
        self.connections[connection]['position'] = position
        return 0, struct.pack('<q', position)

    def answer_read(self, connection, message):
        source = self.connections[connection]
        if 'names' in source:
            entries = b''.join(self.entry(name.encode()) for name in source['names'])
            source['names'] = ()
            return len(entries), entries
        if 'process' not in source:
            return super().answer_read(connection, message)
        size = requested_size(message)
        if source['process'] == str(SCREEN_PROCESS):
            content = self.display.read(source['position'], size)
        else:
            # Another program at the same address
            content = bytes(size) if source['position'] == CODE else None
        if content is None:
            return Failure(EIO)
        source['position'] += len(content)
        return len(content), content

    def entry(self, name):
        """An entry of a folder: number, position, size, length of the name, name."""
        size = 20 + len(name) + 8 & ~7
        return (struct.pack('<QQhh', 9, 9, size, len(name)) + name).ljust(size, b'\0')

    def answer_write(self, connection, message):
        if connection not in SCREEN:
            self.writes += 1
            failure = self.before_write(self.writes)
            if failure:
                return failure
        return super().answer_write(connection, message)


def run(unit, code=SAVED):
    """Runs screenshot to its end. Returns the problems and the report."""
    unit.run(100)
    problems = wrong_exit(unit, code)
    if unit.alarm_seconds and unit.priorities - {PRIORITY}:
        problems.append('opened files at priority %s' % unit.priorities)
    for mapping in unit.mappings:
        area = range(mapping.offset, mapping.offset + mapping.size)
        if area[0] not in MEMORY or area[-1] not in MEMORY:
            problems.append('maps %s' % mapping.name)
        if mapping.protection != PROT_READ | PROT_NOCACHE:
            problems.append('maps %s with %#x' % (mapping.name, mapping.protection))
    return problems, unit.files.get(REPORT, b'').decode('latin1')


def read_picture(unit, ending=''):
    """The pixels of a saved picture: red, green, blue, and alpha if the file has it."""
    content = unit.files[PICTURE + ending + '.bmp']
    kind, size, _, start, _, width, height = struct.unpack_from('<2sIIIIii', content)
    planes, bits, compression = struct.unpack_from('<HHI', content, 26)
    channels = bits // 8
    stride = width * channels + 3 & ~3
    assert (kind, planes, compression, start) == (b'BM', 1, 0, 54), 'the header is wrong'
    assert size == len(content) == 54 + stride * height, 'the size is wrong'
    rows = numpy.frombuffer(content, numpy.uint8, offset=start).reshape(height, stride)
    pixels = rows[::-1, : width * channels].reshape(height, width, channels)
    return pixels[..., [2, 1, 0, 3][:channels]].astype(int)


def compare(unit, expected, ending='', tolerance=0):
    """A problem, if a saved picture is not the expected one."""
    if PICTURE + ending + '.bmp' not in unit.files:
        return ['picture%s.bmp is missing' % ending]
    found = read_picture(unit, ending)
    if found.shape != expected.shape:
        return ['picture%s.bmp is %s' % (ending, found.shape)]
    different = (numpy.abs(found - expected) > tolerance).any(axis=2)
    if not different.any():
        return []
    return ['picture%s.bmp: %d pixels differ' % (ending, different.sum())]


def wrong_files(unit, *endings):
    """A problem, if there are other files than the report and the pictures with these endings."""
    expected = {REPORT} | {PICTURE + ending + '.bmp' for ending in endings}
    found = {path for path in unit.files if path.startswith(DRIVE)}
    return [] if found == expected else ['the drive has %s' % sorted(found)]


def shows(display, expected, tolerance=0):
    """The program must be sure of the picture and save nothing else."""
    unit = Unit(display)
    problems, report = run(unit)
    problems += compare(unit, expected, '', tolerance) + wrong_files(unit, '')
    problems += missing_texts(report, ['RESULT: saved (0)\nEND\n'])
    return problems, report


# What the display shows


def test_app_under_the_menus():
    return shows(*app_page())


def test_other_programs_can_open_the_picture():
    display, expected = app_page()
    unit = Unit(display)
    problems, report = run(unit)
    with Image.open(io.BytesIO(unit.files[PICTURE + '.bmp'])) as image:
        if image.mode != 'RGB' or (numpy.asarray(image) != expected).any():
            problems.append('Pillow reads another picture')
    return problems, report


def test_map_signs_and_menus_on_three_pipelines():
    display = Display()
    menus, signs, background = made_up_menus(1), made_up_signs(2), made_up(3)
    display.add_window('menus', MENUS, [menus])
    display.add_window('front layer', MIXED, [mix(menus)])
    display.add_window('signs', SIGNS, [signs])
    display.add_window('map', MAP, [background])
    display.show((4, 'front layer'), (1, 'map'), (3, 'signs'), mixed=('menus',))
    # The display controller rounds after each layer, numpy only at the end
    return shows(display, lay_together(background, signs, menus), 1)


def test_second_framebuffer_is_the_one_on_the_display():
    display = Display()
    shown = made_up(1)
    display.add_window('map', MAP, [made_up(2), shown], front=1)
    display.show((1, 'map'))
    return shows(display, lay_together(shown))


def test_only_window_is_shown_without_mixing():
    display = Display()
    app = made_up(1)
    display.add_window('app', APP, [app])
    display.add_window('front layer', MIXED, [made_up(2)])
    display.show((4, 'front layer'), mixed=('app',))
    display.show_directly('app')
    return shows(display, lay_together(app))


def test_part_of_a_framebuffer_enlarged_at_the_edge():
    display = Display()
    pixels = made_up(1)[:200, :300]
    options = {'source': (20, 10, 200, 100), 'shown': (500, 380, 400, 200), 'stride': 1280}
    display.add_window('map', MAP, [pixels], **options)
    display.show((1, 'map'))
    expected = numpy.zeros((HEIGHT, WIDTH, 3), int)
    enlarged = pixels[10:110, 20:220, :3].repeat(2, axis=0).repeat(2, axis=1)
    expected[380:, 500:] = enlarged[:100, :300]
    return shows(display, expected)


def test_window_that_is_faded_as_a_whole():
    display = Display()
    signs, background = made_up(1), made_up(2)
    display.add_window('map', MAP, [background])
    display.add_window('signs', SIGNS, [signs], alpha=100)
    display.show((1, 'map'), (2, 'signs'))
    signs = signs.copy()
    signs[..., 3] = 100
    return shows(display, lay_together(background, signs))


def test_alpha_is_ignored_where_it_has_no_meaning():
    problems = []
    for settings in ({'format': RGBX8888}, {'transparency': OPAQUE}):
        display = Display()
        pixels = made_up(1, 77)
        display.add_window('map', MAP, [pixels], **settings)
        display.show((1, 'map'))
        found, report = shows(display, pixels[..., :3].astype(int))
        problems += ['%s: %s' % (settings, problem) for problem in found]
    return problems, report


def test_window_that_has_moved_but_is_not_mixed_again():
    display, expected = app_page()
    display.place('app', only_set=True, shown=(300, 200, 400, 240))
    return shows(display, expected)


def test_unused_pipelines_and_window_without_a_picture():
    display = Display()
    background = made_up(1)
    display.add_window('map', MAP, [background])
    display.add_window('signs', SIGNS, [made_up(2)], front=-1)
    display.show((1, 'map'), (3, 'signs'))
    return shows(display, lay_together(background))


# The display changes meanwhile


def test_new_picture_during_the_copy():
    problems = []
    for moment in (1, 2, 3, 4):
        display, _ = app_page()
        menus, new_app = made_up_menus(1), made_up(9)

        class Changing(Unit):
            def before_copy(self, number, moment=moment, display=display):
                if number == moment:
                    display.fill(APP[0], new_app)
                    display.fill(MIXED[1], mix(new_app, menus))
                    display.new_picture('app', 0)
                    display.new_picture('front layer', 1)
                    # The programs already draw into the framebuffers of the old picture again
                    display.fill(APP[1], made_up(10))
                    display.fill(MIXED[0], made_up(11))

        unit = Changing(display)
        found, report = run(unit)
        found += compare(unit, lay_together(new_app, menus)) + wrong_files(unit, '')
        found += missing_texts(report, ['copied, attempt 2\n', 'RESULT: saved (0)'])
        problems += ['at copy %d: %s' % (moment, problem) for problem in found]
    return problems, report


def test_window_is_ready_before_the_front_layer_is_mixed():
    display, expected = app_page()
    menus = made_up_menus(1)
    display.fill(MIXED[0], mix(made_up(8), menus))

    class MixedLate(Unit):
        def before_copy(self, number):
            if number == 9:  # the third attempt, each copies four framebuffers
                display.fill(MIXED[0], mix(made_up(2), menus))

    unit = MixedLate(display)
    problems, report = run(unit)
    problems += compare(unit, expected) + wrong_files(unit, '')
    return problems + missing_texts(report, ['copied, attempt 3\n']), report


def test_display_that_changes_all_the_time():
    display, expected = app_page()

    class NeverStill(Unit):
        def before_copy(self, number):
            display.new_picture('map', 0)

    unit = NeverStill(display)
    started = unit.time
    problems, report = run(unit)
    problems += compare(unit, expected) + wrong_files(unit, '', '_1', '_2', '_3', '_4')
    expected_texts = [
        'copied, attempt 20\n',
        'NOT SURE: the display changed during every attempt\n',
        'RESULT: saved, but not sure (0)\n',
    ]
    if unit.time - started > 5e9:
        problems.append('takes %.1f s' % ((unit.time - started) / 1e9))
    return problems + missing_texts(report, expected_texts), report


# Not sure: the single framebuffers are saved, too


def test_front_layer_is_not_what_its_windows_show():
    display, _ = app_page()
    other = made_up(20)
    display.fill(MIXED[0], other)
    unit = Unit(display)
    problems, report = run(unit)
    layers = made_up(6), other, made_up(2), made_up_menus(1)
    problems += compare(unit, lay_together(other)) + wrong_files(unit, '', '_1', '_2', '_3', '_4')
    for number, pixels in enumerate(layers, 1):
        problems += compare(unit, pixels.astype(int), '_%d' % number)
    text = 'NOT SURE: the front layer is not what its windows show\n'
    return problems + missing_texts(report, [text]), report


def test_layers_that_the_program_cannot_draw():
    problems = []
    for settings, reason in (
        ({'format': VIDEO}, 'this framebuffer cannot be shown in the picture'),
        ({'turned': 180}, 'this framebuffer is turned or mirrored'),
        ({'transparency': UNKNOWN_MIXING}, 'this framebuffer is mixed in a way that'),
    ):
        display = Display()
        menus = made_up_menus(1)
        display.add_window('video', MAP, [made_up(2)], **settings)
        display.add_window('menus', MENUS, [menus])
        display.show((1, 'video'), (4, 'menus'))
        unit = Unit(display)
        found, report = run(unit)
        found += missing_texts(report, ['NOT SURE: ' + reason, 'RESULT: saved, but not sure (0)'])
        if (read_picture(unit)[:60] != menus[:60, :, :3]).any():
            found.append('the menus are wrong')
        if 'format' not in settings:
            found += compare(unit, made_up(2).astype(int), '_1')
        elif unit.files.get(PICTURE + '_1.raw') != display.framebuffers[MAP[0]].content():
            found.append('picture_1.raw is wrong or missing')
        found += compare(unit, menus.astype(int), '_2')
        problems += ['%s: %s' % (settings, problem) for problem in found]
    return problems, report


# No usable records: only the framebuffers with a fixed address are saved


def only_fixed(unit, reason):
    """The menus and the app have a picture, the map is black and the rest is not there."""
    display = unit.display or Display()
    display.framebuffers.clear()
    pictures = {MENUS[0]: made_up_menus(1), APP[1]: made_up(2), MAP[0]: made_up(3) * 0}
    for address, pixels in pictures.items():
        display.fill(address, pixels)
    unit.physical = display.framebuffers
    unit.refused = {0xB0300000}
    # Memory that nobody uses is empty
    for address in (*MENUS, *APP, *SIGNS, *MAP):
        if address not in pictures:
            display.fill(address, made_up(3) * 0)
    problems, report = run(unit, ONLY_FIXED)
    problems += wrong_files(unit, '_b0000000', '_b1040000')
    problems += compare(unit, pictures[MENUS[0]].astype(int), '_b0000000')
    problems += compare(unit, pictures[APP[1]].astype(int), '_b1040000')
    texts = ['ERROR: ' + reason, 'b0300000 cannot be mapped', 'b14c0000 has only one colour']
    return problems + missing_texts(report, texts), report


def test_bin_screen_is_not_running():
    return only_fixed(Unit(), '/bin/screen of version 0141 is not running')


def test_bin_screen_of_another_version():
    unit = Unit(app_page()[0])
    unit.display.areas[CODE][0x59000] ^= 1
    return only_fixed(unit, '/bin/screen of version 0141 is not running')


def test_nothing_is_shown():
    display = Display()
    display.show()
    return only_fixed(Unit(display), 'nothing is shown')


def test_nothing_at_all():
    unit = Unit()
    unit.refused = set(range(0xB0000000, 0xB2000000, 0x10000))
    problems, report = run(unit, NOTHING)
    return problems + wrong_files(unit) + missing_texts(report, ['RESULT: nothing found']), report


def test_framebuffer_that_cannot_be_mapped():
    unit = Unit(app_page()[0])
    unit.refused = {MIXED[0]}
    problems, report = run(unit, ONLY_FIXED)
    # The other eight fixed addresses exist only in the other tests
    unit_files = ['_%x' % address for address in (MENUS[0], MENUS[1], APP[0], APP[1], MAP[0])]
    problems += wrong_files(unit, *unit_files)
    return problems + missing_texts(report, ['a framebuffer cannot be mapped']), report


def test_wrong_values_in_every_record():
    """The program must end by itself, and run() finds out if it looks outside of the memory."""
    numbers = random.Random(5)
    values = (0, 1, 3, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0x4A000000, 0xBFFFF000, RECORDS + 0x7FFC)
    problems, ends = [], set()
    used = app_page()[0].next_record - RECORDS
    for _ in range(30):
        display, _ = app_page()
        changes = [
            (RECORDS + 4 * numbers.randrange(used // 4), numbers.choice(values)) for _ in range(25)
        ]
        for place, value in changes:
            display.put(place, value)
        unit = Unit(display)
        found, report = run(unit)
        if unit.exit in ('exit 0', 'exit 20', 'exit 22'):
            found = [problem for problem in found if not problem.startswith('ended with')]
        ends.add(unit.exit)
        problems += ['with %s: %s' % (changes, problem) for problem in found]
    if len(ends) < 2:
        problems.append('every run ended with %s' % ends)
    return problems, report


def test_wrong_value_in_each_important_field():
    problems = []
    window, image, display_record = 'window', 'image', 'display'
    for record, offset, value in (
        (display_record, 0x7F0, 5),  # pipelines
        (display_record, 0x7F4, 0),
        (display_record, 0x44, 1280),  # width
        (window, 0x13C, 0),  # stream
        (window, 0x13C, 2),
        (window, 0x144, 0x7FFFFF00),  # x
        (window, 0x154, 0),  # width
        (window, 0x164, -256),  # source x
        (window, 0x174, 801 * 256),  # source width
        (image, 0x00, 0),  # width
        (image, 0x04, 0x10000),  # height
        (image, 0x28, 0x4A101000),  # address: a device
        (image, 0x28, 0xBFFFF000),  # the end of the memory
        (image, 0x28, 0xB14C0002),
        (image, 0x2C, 1),
        (image, 0x30, 100),  # stride
        (image, 0x30, 0x7FFFFFFC),
    ):
        display = Display()
        display.add_window('map', MAP, [made_up(1)])
        display.show((1, 'map'))
        # add_window() makes the image first
        start = {
            window: display.windows['map'],
            image: display.address + 0xB30,
            display_record: display.address,
        }[record]
        display.put(start + offset, value)
        unit = Unit(display)
        found, report = run(unit, ONLY_FIXED)
        problems += ['%s+%#x: %s' % (record, offset, problem) for problem in found]
    return problems, report


def test_windows_that_follow_each_other_in_a_circle():
    display, _ = app_page()
    display.put(display.windows['menus'] + 0xD4, display.windows['app'])
    unit = Unit(display)
    problems, report = run(unit, ONLY_FIXED)
    return problems + missing_texts(report, ['too many windows in one framebuffer']), report


# The drive, arguments, time and priority


def test_drive_pulled_or_full():
    problems = []
    for error in (EIO, ENOSPC):
        for good_writes in (0, 1, 2, 3, 10, 21):

            class Pulled(Unit):
                def before_write(self, number, good_writes=good_writes, error=error):
                    return Failure(error) if number > good_writes else None

            unit = Pulled(app_page()[0], (REPORT, PICTURE, '0', 'all'))
            found, report = run(unit, NO_DRIVE)
            if unit.writes > good_writes + 4:
                found.append('writes %d times' % unit.writes)
            problems += [
                'error %d after %d writes: %s' % (error, good_writes, problem) for problem in found
            ]
    return problems, report


def test_picture_cannot_be_opened():
    class NoPicture(Unit):
        def answer_open(self, connection, message):
            if parse_open(message).path.endswith('.bmp'):
                return Failure(ENOENT)
            return super().answer_open(connection, message)

    problems, report = run(NoPicture(app_page()[0]), NO_DRIVE)
    return problems + missing_texts(report, ['picture.bmp cannot be opened']), report


def test_report_cannot_be_opened():
    class NoReport(Unit):
        def answer_open(self, connection, message):
            if parse_open(message).path == REPORT:
                return Failure(ENOENT)
            return super().answer_open(connection, message)

    unit = NoReport(app_page()[0])
    problems, report = run(unit, NO_REPORT)
    return problems + (['wrote %s' % list(unit.files)] if unit.writes else []), report


def test_wrong_arguments():
    problems = []
    for arguments in (
        (),
        (REPORT,),
        (REPORT, PICTURE, ''),
        (REPORT, PICTURE, '-1'),
        (REPORT, PICTURE, '601'),
        (REPORT, PICTURE, '99999999999'),
        (REPORT, PICTURE, '5s'),
        (REPORT, PICTURE, '0', 'everything'),
        (REPORT, PICTURE, '0', 'all', 'more'),
        ('/fs/sd0/report.txt', PICTURE),
        (REPORT, '/tmp/picture'),
        (REPORT, '/fs/U0'),
        (REPORT, DRIVE + 'x' * 200),
    ):
        unit = Unit(app_page()[0], arguments)
        found, report = run(unit, WRONG_ARGUMENTS)
        if unit.opened:
            found.append('opened %s' % unit.opened)
        problems += ['%s: %s' % (arguments, problem) for problem in found]
    return problems, report


def test_waits_before_the_picture():
    display, _ = app_page()
    menus, app = made_up_menus(1), made_up(30)
    unit = Unit(display, (REPORT, PICTURE, '15'))
    started = unit.time

    class Late:
        first_copy = 0

    def change(number):
        if number == 1:
            Late.first_copy = unit.time - started
            display.fill(APP[1], app)
            display.fill(MIXED[0], mix(app, menus))

    unit.before_copy = change
    problems, report = run(unit)
    if not 15e9 <= Late.first_copy < 16e9:
        problems.append('waits %.1f s' % (Late.first_copy / 1e9))
    if abs(unit.alarm_seconds - 15 - TIME_LIMIT) > 0.01:
        problems.append('the time limit is %s s' % unit.alarm_seconds)
    return problems + compare(unit, lay_together(app, menus)), report


def test_all_framebuffers_if_asked():
    display, expected = app_page()
    unit = Unit(display, (REPORT, PICTURE, '0', 'all'))
    problems, report = run(unit)
    layers = '', '_1', '_2', '_3', '_4'
    fixed = '_b0000000', '_b0180000', '_b0ec0000', '_b1040000', '_b14c0000'
    problems += compare(unit, expected) + wrong_files(unit, *layers, *fixed)
    problems += compare(unit, made_up_menus(4).astype(int), '_b0180000')
    return problems + missing_texts(report, ['RESULT: saved (0)']), report


def test_does_nothing_if_its_priority_cannot_be_lowered():
    class FixedPriority(Unit):
        def call_sched_set(self, *_):
            return Failure(EPERM)

    unit = FixedPriority(app_page()[0])
    unit.run(100)
    problems = wrong_exit(unit, NO_LOW_PRIORITY)
    return problems + (['opened %s' % unit.opened] if unit.opened else []), ''


def signal_at_first_copy(number):
    class Interrupted(Unit):
        def answer_map(self, connection, message):
            if struct.unpack_from('<I', message, 28)[0] & MAP_PHYSICAL:
                return self.run_signal_handler(number), b''
            return super().answer_map(connection, message)

    return Interrupted(app_page()[0])


def test_ends_quietly_after_each_crash_signal():
    problems = []
    for number in CRASH_SIGNALS:
        found, report = run(signal_at_first_copy(number), CRASHED)
        problems += ['signal %d: %s' % (number, problem) for problem in found]
    return problems, report


def test_ends_at_its_time_limit():
    unit = signal_at_first_copy(ALARM_SIGNAL)
    problems, report = run(unit, TOO_LATE)
    if abs(unit.alarm_seconds - TIME_LIMIT) > 0.01:
        problems.append('the time limit is %s s' % unit.alarm_seconds)
    return problems, report


def test_knows_the_real_bin_screen():
    path = have('unit_files') + '/files/bin/screen'
    if not os.path.exists(path):
        print('not checked, it needs unit_files: the code of the real /bin/screen', flush=True)
        return [], ''
    display, expected = app_page()
    with open(path, 'rb') as file:
        display.areas[CODE][:] = file.read(CODE_SIZE)
    unit = Unit(display, is_known=False)
    problems, report = run(unit)
    return problems + compare(unit, expected), report


CASES = find_cases(globals())


def run_case(number):
    return list(CASES.values())[number]()


if __name__ == '__main__':
    sys.exit(run_cases(list(CASES), run_case, sys.argv[1:], workers=6))
