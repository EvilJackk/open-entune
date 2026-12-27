"""The emulated head unit: its files, devices and memory on top of the kernel in qnx.py.

The files come from the firmware and from copies made on a real unit (see entune.ini). They are
only read. The answer_ functions stand in for hardware and programs that are missing here.
"""

import collections
import os
import re
import struct

import qnx
from entune_config import have, need
from qnx_defs import pack32, signed32
from qnx_files import DONE, File, unix_path
from qnx_memory import Blob
from qnx_process import library_call_hook, load_segments

FIRMWARE = need('firmware')
UNIT_FILES = need('unit_files')
UNIT_BOOT = need('unit_boot')
MAP_DISK = have('unit_map')
ENV = [
    'PATH=/proc/boot:/bin:/usr/bin:/:/fs/sd0',
    'LD_LIBRARY_PATH=/proc/boot:/lib:/usr/lib:/lib/dll:/:/fs/sd0',
    'GL_THREAD_PRIO=180',
    'HOME=/',
    'SHELL=/bin/sh',
]

# RAM that keeps its content while the car is off
KEPT_RAM = 0x9E000000
KEPT_RAM_SIZE = 0x2000000

FLASH = 0x5C000000
FLASH_SIZE = 0x400000

# A program's log line is written down this many times at most.
MAX_REPEATS = 30


def listed_files():
    """What a real unit listed with "ls -l": folders, {file: size}, {link: target}."""
    folders = set()
    files = {}
    links = {}
    folder = None
    with open(UNIT_FILES + '/file_lists.txt', encoding='latin1') as listing:
        for line in listing:
            line = line.rstrip('\r\n')
            match = re.match(r'^(/\S.*):$', line)
            if match:
                folder = match.group(1).rstrip('/') or '/'
                folders.add(folder)
                continue
            match = re.match(
                r'^([-dlcbns])\S+\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\w+\s+\d+\s+[\d:]+\s+(.*)$', line
            )
            if not match or not folder:
                continue
            kind, size, name = match.groups()
            if name in ('.', '..'):
                continue
            path = folder.rstrip('/') + '/' + name
            if kind == 'd':
                folders.add(path)
            elif kind == 'l':
                link, target = path.split(' -> ')
                links[link] = target
            elif kind == '-':
                files[path] = int(size)
    return folders, files, links


def listed_devices():
    """The names in /dev on a real unit."""
    devices = set()
    with open(UNIT_FILES + '/dev_list.txt', encoding='latin1') as listing:
        for line in listing:
            match = re.search(r'(/dev/\S+)\s*$', line) or re.match(
                r'^[-cbnsd]\S+\s.*\s(\S+)\s*$', line
            )
            if match:
                name = match.group(1)
                devices.add(name if name.startswith('/dev/') else '/dev/' + name)
    return devices


class Unit(qnx.Kernel):
    # Devices that the unit's own driver programs serve here; they get no stub.
    served_devices = ('/dev/shmemallocator',)

    # (program, text, function): calls function(proc) when the program logs a line with the text
    log_actions = ()

    def __init__(self, log=None, verbose=True):
        super().__init__(log)
        self.verbose = verbose
        folders, self.listed, self.links = listed_files()
        self.devices = listed_devices()
        self.dirs |= {path for path in folders if not path.startswith(('/fs/U0', '/tmp/SHM'))}
        self.dirs |= {
            '/tmp',
            '/tmp/SHM',
            '/dev',
            '/dev/shmem',
            '/dev/mq',
            '/dev/sem',
            '/var',
            '/var/tmp',
            '/fs',
            '/fs/tmpfs',
            '/map',
            '/fs/sd0',
            '/proc',
        }
        self.mounts = [
            ('/usr/lib/ldqnx.so.2', FIRMWARE + '/proc/boot/libc.so.3'),
            ('/', FIRMWARE),
            ('/', UNIT_FILES + '/files'),
            ('/proc/boot', UNIT_BOOT),
        ]
        if MAP_DISK:
            self.mounts.append(('/map', MAP_DISK))
        kept_ram = Blob('physical %#x' % KEPT_RAM, KEPT_RAM_SIZE)
        kept_ram.ensure(KEPT_RAM_SIZE)
        self.phys_blocks.append((KEPT_RAM, KEPT_RAM_SIZE, kept_ram))
        self.flash = Flash(self)
        # Device stubs by path
        self.stubs = {}
        # Files that the real unit has and that were asked for, but were not copied
        self.missing = set()

        # Log lines of the unit's programs: (time, program, thread, text)
        self.log = []
        self.log_repeats = collections.Counter()
        self.library_hooks.append(library_call_hook('libacua.so', 'ANA_RetailMsg', self.on_log))

    def on_log(self, proc, thread, args):
        """A program writes a line into the unit's log (ANA_RetailMsg takes printf arguments)."""
        try:
            text = self.format_log(proc, args)
        except Exception as error:
            text = '(log line could not be read: %s)' % error
        text = text.strip()
        self.log_repeats[proc.name, text] += 1
        if self.log_repeats[proc.name, text] > MAX_REPEATS:
            return
        self.log.append(((self.time_ns - self.start_ns) / 1e9, proc.name, thread.tid, text))
        self.trace_line('LOG %s/%d %s' % (proc.name, thread.tid, text))
        for name, part, action in self.log_actions:
            if name == proc.name and part in text:
                action(proc)

    def format_log(self, proc, args):
        """printf: arguments in r1 to r3, then on the stack; 64-bit ones start at an even place."""
        template = proc.cstring(args[0])
        sp = proc.stack_pointer()
        used = 1

        def next_word():
            nonlocal used
            word = args[used] if used < 4 else proc.read32(sp + 4 * (used - 4))
            used += 1
            return word

        def next_pair():
            nonlocal used
            used += used & 1
            low = next_word()
            return low, next_word()

        text = ''
        end = 0
        for match in re.finditer(
            r'%([-+ #0]*)(\*|\d+)?(?:\.(\*|\d+))?(hh|h|ll|l|z|j)?([diouxXcspfgeE%])', template
        ):
            text += template[end : match.start()]
            end = match.end()
            flags, width, precision, length, kind = match.groups()
            if kind == '%':
                text += '%'
                continue
            if width == '*':
                width = str(signed32(next_word()))
            if precision == '*':
                precision = str(signed32(next_word()))
            spec = '%' + (flags or '') + (width or '') + ('.' + precision if precision else '')
            if kind in 'fgeE':
                text += (spec + kind) % struct.unpack('<d', pack32(*next_pair()))[0]
                continue
            if length == 'll':
                low, high = next_pair()
                value = low | high << 32
            else:
                value = next_word()
            if kind in 'di':
                if length != 'll':
                    value = signed32(value)
                elif value >> 63:
                    value -= 1 << 64
                text += (spec + 'd') % value
            elif kind == 's':
                try:
                    text += (spec + 's') % (proc.cstring(value, 300) if value else '(null)')
                except Exception:
                    text += '<bad text>'
            elif kind == 'c':
                text += chr(value & 255)
            elif kind == 'p':
                text += '%#x' % value
            else:
                text += (spec + ('d' if kind == 'u' else kind)) % value
        return text + template[end:]

    def spawn(self, *args, **kwargs):
        proc = super().spawn(*args, **kwargs)
        if proc.name == 'kingdom.exe':
            answer_units(self, proc)
            self.stub_out(proc, proc.name, 0x1083A4, 'rcvmsg')
        if proc.name == 'peripheral.exe':
            self.stub_out(proc, proc.name, 0x110104, 'flash_io')
        return proc

    def device(self, proc, conn, path):
        """Devices of the real unit get a stub that accepts everything and never brings data."""
        if not re.match(r'^/proc/(\d+|self)/(as|ctl)$', path):
            if path in self.served_devices or not path.startswith('/dev/'):
                return None
            if path not in self.listed and path not in self.devices:
                return None
            if path not in self.stubs:
                self.note('DEVICE', '%s opens %s: stand-in without data' % (proc.name, path))
        if path not in self.stubs:
            self.stubs[path] = Stub(self, path)
        conn.file = File(path, self.stubs[path], 'py')
        return DONE

    def host(self, path):
        for _ in range(4):
            host_path = super().host(path)
            if host_path:
                return host_path
            if path not in self.links:
                break
            target = self.links[path]
            if not target.startswith('/'):
                target = unix_path(path.rsplit('/', 1)[0] + '/' + target)
            path = target
        return None

    def data(self, path):
        data = super().data(path)
        if data is None and path in self.listed and path not in self.missing:
            self.missing.add(path)
            self.note(
                'FILE NOT COPIED',
                '%s, %d bytes, is on the truck but we have no copy' % (path, self.listed[path]),
            )
        return data


class Flash:
    """The 4 MB flash chip. io() replaces the driver function 0x110104 of peripheral.exe."""

    def __init__(self, kernel):
        self.kernel = kernel
        self.blob = Blob('flash %#x' % FLASH, FLASH_SIZE)
        self.blob.ensure(FLASH_SIZE)
        self.blob.mem[:] = b'\xff' * FLASH_SIZE
        kernel.phys_blocks.append((FLASH, FLASH_SIZE, self.blob))

    def io(self, proc, thread, handle, command, arg, size, *_):
        """Commands: 0xC01 chip table, 0xC02 read, 0xC03 write, 0xC04 erase, 0xC07 status"""
        mem = self.blob.mem
        result = proc.read32(proc.stack_pointer())
        words = struct.unpack('<4I', proc.read(arg, 16)) if arg else (0,) * 4
        offset, length, buffer, buffer_kind = words
        if command in (0xC02, 0xC03):
            self.kernel.trace_line('flash %#x %s' % (command, [hex(word) for word in words]))
            if buffer_kind == 1:
                # The buffer is the driver's own.
                buffer = proc.read32(proc.read32(proc.read32(0x1115E0)) + 4)
        if command == 0xC02:
            proc.write(buffer, mem[offset : offset + length])
        elif command == 0xC03:
            # Writing can only clear bits.
            old = int.from_bytes(mem[offset : offset + length], 'little')
            new = int.from_bytes(proc.read(buffer, length), 'little')
            mem[offset : offset + length] = (old & new).to_bytes(length, 'little')
            if result:
                proc.write(result, b'\xff' * 4)
        elif command == 0xC04:
            sector = offset & ~0xFFFF
            mem[sector : sector + 0x10000] = b'\xff' * 0x10000
        elif command == 0xC07:
            if result:
                proc.write(result, pack32(0))
        elif command == 0xC01:
            text = 'flash chip question 0xc01 (chip table) answered with zeros'
            self.kernel.note('HARDWARE', text)
            proc.write(offset, b'\0' * 0x200)
        return 1


class Stub:
    """A device that is there but silent."""

    def __init__(self, kernel, path):
        self.kernel = kernel
        self.path = path

    def read(self, proc, thread, file, count):
        return self.kernel.block(thread, 'REPLY', 'read from ' + self.path)

    def write(self, proc, thread, file, data):
        self.kernel.trace_line('WRITE %s to %s: %s' % (proc.name, self.path, data[:80].hex()))
        return len(data), b''

    def devctl(self, proc, thread, file, command, data, length):
        self.kernel.note(
            'DEVICE',
            '%s special request %#x (%d bytes) on %s: answered with zeros'
            % (proc.name, command, length, self.path),
            once=('dc', proc.name, command, self.path),
        )
        return 0, b'\0' * (8 + max(length, 0))


def answer_upcheck(kernel, proc):
    """Gives taskmgr.exe the UPCHK answer of the system controller chip.

    Two pointers to its function 0x109ca8, which gets the boot steps, are turned to the code
    below. It calls that function and, right after boot step 5, also 0x109c0c, the handler for
    the answer of the chip. The answer at 0x6f000100 is all zeros.
    """
    code = (
        0xE92D4070,  # push {r4, r5, r6, lr}
        0xE1A04000,  # mov r4, r0
        0xE5946000,  # ldr r6, [r4]
        0xE5965010,  # ldr r5, [r6, #0x10]      boot step
        0xE59FC028,  # ldr ip, =0x109ca8
        0xE12FFF3C,  # blx ip
        0xE3550005,  # cmp r5, #5
        0x18BD8070,  # popne {r4, r5, r6, pc}
        0xE59F001C,  # ldr r0, =0x6f000100
        0xE5840000,  # str r0, [r4]
        0xE1A00004,  # mov r0, r4
        0xE59FC014,  # ldr ip, =0x109c0c
        0xE12FFF3C,  # blx ip
        0xE5846000,  # str r6, [r4]
        0xE3A00000,  # mov r0, #0
        0xE8BD8070,  # pop {r4, r5, r6, pc}
        0x109CA8,
        0x6F000100,
        0x109C0C,
    )
    proc.uc.mem_map(0x6F000000, 0x1000)
    proc.write(0x6F000000, pack32(*code))
    # File offsets of the two pointers
    pointers = (0x1460C, 0x146CC)
    offset, vaddr = next(
        (offset, vaddr)
        for offset, vaddr, filesz, _memsz, _flags in load_segments(proc.elf)
        if offset <= pointers[0] < offset + filesz
    )
    for pointer in pointers:
        addr = vaddr + pointer - offset
        assert proc.read32(addr) == 0x109CA8, hex(proc.read32(addr))
        proc.write(addr, pack32(0x6F000000))
    kernel.note(
        'STAND-IN', 'the answer of the system controller chip to taskmgr.exe (UPCHK) is given by us'
    )


def answer_units(kernel, proc):
    """Gives kingdom.exe the answer of the other units in the car to its 'who is there' question.

    The end of the function at 0x947448 is rewritten: it goes on to 0x947404, the function that
    handles the answer.
    """

    def branch(opcode, at, to):
        return opcode | ((to - at - 8) >> 2 & 0xFFFFFF)

    old = [proc.read32(0x947474 + 4 * i) for i in range(4)]
    code = [
        old[0],
        old[1],
        old[2],
        branch(0xEB000000, 0x94746C, 0x35F2E4),
        old[3],
        branch(0xEA000000, 0x947474, 0x947404),
    ]
    proc.write(0x947460, pack32(*code))
    kernel.note(
        'STAND-IN', 'the answer of the other units in the truck to kingdom.exe is given by us'
    )


def answer_checks(kernel):
    """Sets two bits that DomainControl.exe waits for during the boot sequence.

    Bit 0x20 means that vup.exe has checked for update media. Neither that nor bit 0x4000 comes
    without the drivers for USB and cards.
    """

    def set_bit(proc, bit, meaning):
        # The boot record lies on the stack of the main thread: step number at +0x10, received
        # bits at +0x38.
        for addr in range(0x50080C00, 0x50080E00, 4):
            if proc.read32(addr + 0x7C) == 39 and 0 < proc.read32(addr + 0x10) < 28:
                proc.write(addr + 0x38, pack32(proc.read32(addr + 0x38) | bit))
                text = 'DomainControl.exe: bit %#x (%s) set by us' % (bit, meaning)
                kernel.note('STAND-IN', text)
                return

    kernel.log_actions = (
        (
            'DomainControl.exe',
            '[Boot_Step][14]',
            lambda proc: set_bit(proc, 0x20, 'update media checked'),
        ),
        (
            'DomainControl.exe',
            '[Boot_Step][18]',
            lambda proc: set_bit(proc, 0x4000, 'late start condition'),
        ),
    )


def install_app(kernel, folder):
    """Installs a custom app for the Apps page (docs/custom-apps.md), in memory only."""

    def install(_proc=None):
        target = '/fs/sd0/p6/entune/UIE'
        kernel.dirs |= {
            '/fs/sd0/p6/entune',
            target,
            target + '/appdl',
            target + '/download',
            target + '/mainmenueapp',
        }
        for name in sorted(os.listdir(folder)):
            if os.path.isfile(folder + '/' + name):
                place = '/appdl/' if name == 'AppInfo.xml' else '/mainmenueapp/'
                with open(folder + '/' + name, 'rb') as file:
                    kernel.files[target + place + name] = file.read()
        text = 'files of %s put into /fs/sd0/p6/entune/UIE (memory only)' % folder
        kernel.note('CUSTOM APP', text)

    if kernel.overlay:
        # With the data of a real unit this is a normal start: nothing gets cleaned up.
        install()
    else:
        # With empty saved settings AppDownloader.exe cleans up first and would delete the files.
        # They arrive after that, when it logs its version.
        kernel.log_actions += (('AppDownloader.exe', 'write version[0.0.0]', install),)


def last_log_lines(kernel, count=40):
    """The last lines of the unit's own log, with repeated lines joined."""
    lines = []
    recent = []
    for seconds, name, _tid, text in kernel.log:
        # Source paths of Toyota's build PC
        text = re.sub(r'[A-Z]:/1301_J6_Master/\S*/', '', text).replace('\n', ' | ')
        if (name, text) in recent:
            for line in lines:
                if line[1:3] == [name, text]:
                    line[3] += 1
            continue
        lines.append([seconds, name, text, 1])
        recent = (recent + [(name, text)])[-400:]
    return '\n'.join(
        '%9.3f %s %s%s' % (seconds, name, text, '   (x%d)' % repeats if repeats > 1 else '')
        for seconds, name, text, repeats in lines[-count:]
    )
