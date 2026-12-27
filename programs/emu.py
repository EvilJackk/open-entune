"""A small fake head unit: runs one ARM program in Unicorn with the unit's own C library and loader,
and answers its kernel calls in Python.

The tests build on it. Alone it runs a program that needs no files and prints every kernel call:

    python emu.py out/entcheck [arguments]
"""

import os
import struct
import sys
from collections import namedtuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from entune_config import need  # also adds the folder that holds unicorn, if it is set there
from elf import PT_LOAD, Elf

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_INTR,
    UC_HOOK_MEM_INVALID,
    UC_MODE_ARM,
    Uc,
    UcError,
)
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_C13_C0_3,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_A15,
)

FIRMWARE = need('firmware')

# Where things lie in memory. The program itself is loaded at the address it was linked for.
LIBC = 0x01000000
STACK, STACK_SIZE = 0x07F00000, 0x100000
THREAD_DATA = STACK + STACK_SIZE - 0x1000  # QNX's thread local storage, at the end of the stack
SYSTEM_PAGE = 0x0A000000
CPU_PAGE = 0x0A010000
FIRST_MAPPING = 0x20000000

PROCESS_ID, THREAD_ID = 1234, 1
# The thread's number as the library's locks see it (the top bit must be clear)
LOCK_OWNER = PROCESS_ID << 16 | THREAD_ID + 1

PT_PHDR = 6
SOFTWARE_INTERRUPT = 2  # Unicorn's number for the svc instruction
ZERO_FLAG = 0x40000000

# Error numbers as QNX has them. Some differ from the ones on the PC.
EPERM, ENOENT, EIO, ENXIO, EBADF, EAGAIN, EBUSY, EEXIST = 1, 2, 5, 6, 9, 11, 16, 17
ENOTTY, ENOSPC, ESPIPE, EROFS, EOVERFLOW, ENOSYS, ETIMEDOUT = 25, 28, 29, 30, 79, 89, 260

# Flags of an open request. Here READ is 1, WRITE 2 and both 3, not 0, 1 and 2 as in open().
READ, WRITE, CREATE, TRUNCATE, EXCLUSIVE, LARGE_FILE = 1, 2, 0x100, 0x200, 0x400, 0x8000
DELETE = 3  # subtype of an open request that deletes the file

PROT_READ, PROT_WRITE = 0x100, 0x200

STATVFS, STATVFS_SIZE = 0x40A8020D, 0xA8  # the request for a file system's size

SCREEN = (1, 2)  # the connections for printf and error output
CHARACTER_DEVICE, REGULAR_FILE, DIRECTORY = 0o020666, 0o100777, 0o040555

# Returned instead of a result by the handlers of kernel calls and messages
Failure = namedtuple('Failure', 'errno')

# A file of the fake unit whose content is read from this PC when it is first used
HostFile = namedtuple('HostFile', 'path')

OpenRequest = namedtuple('OpenRequest', 'path flags subtype file_type')


def words(*values):
    """The values as 32-bit words, the way they lie in memory."""
    return struct.pack('<%dI' % len(values), *[value & 0xFFFFFFFF for value in values])


def parse_open(message):
    """The interesting fields of an open or delete request."""
    subtype, file_type = struct.unpack_from('<HI', message, 2)
    flags = struct.unpack_from('<I', message, 0x14)[0]
    length = struct.unpack_from('<H', message, 0x22)[0]
    path = message[0x28 : 0x28 + length].split(b'\0')[0].decode('latin1')
    return OpenRequest('/' + path.lstrip('/'), flags, subtype, file_type)


def requested_size(message):
    """The number of bytes a read or write request is about."""
    return struct.unpack_from('<I', message, 4)[0]


def stat_reply(size, mode):
    """struct stat for a file. The programs look at the size only."""
    inode, blocks = 5, size // 512
    return struct.pack(
        '<QQ8I4IQ', inode, size, 1, 1, 0, 0, 0, 0, 0, mode, 1, 512, blocks, 512, blocks
    )


def statvfs_reply(size, free):
    """The answer to STATVFS for a file system with so many bytes, and so many free for use."""
    # The unit's file systems have blocks of 1024 or 512 bytes
    block = 1024 if size % 2048 == 0 else 512
    numbers = (16384, block, size // block, free // block + 9, free // block, 1000, 900, 800)
    status = struct.pack('<2I6Q', *numbers) + b'qnx6'
    return 0, words(0, 0, STATVFS_SIZE, 0) + status.ljust(STATVFS_SIZE, b'\0')


class Machine:
    """The processor and its memory, with the program and the C library loaded."""

    def __init__(self, program, arguments, environment, verbose):
        self.verbose = verbose
        self.exit = None  # how the program ended: 'exit <code>', 'crash' ...
        self.log = []  # what went wrong
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        self._enable_floating_point()

        self.program = Elf(program)
        self.libc = Elf(FIRMWARE + '/proc/boot/libc.so.3')
        self.libc_names = {
            address: name for name, (address, size, _) in self.libc.exports().items() if size
        }
        self._load(self.program, 0)
        self._load(self.libc, LIBC)
        self.uc.mem_map(STACK, STACK_SIZE)
        self.uc.mem_map(SYSTEM_PAGE, 0x10000)
        self.uc.mem_map(CPU_PAGE, 0x1000)
        self.next_mapping = FIRST_MAPPING
        self.stack_pointer = self._prepare_stack(arguments, environment)

        self.uc.hook_add(UC_HOOK_INTR, self._on_interrupt)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self._on_bad_address)

    def _enable_floating_point(self):
        access = self.uc.reg_read(UC_ARM_REG_C1_C0_2)
        self.uc.reg_write(UC_ARM_REG_C1_C0_2, access | 0xF << 20)
        self.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)

    def _load(self, elf, base):
        for segment in elf.ph:
            if segment.type != PT_LOAD:
                continue
            start = (base + segment.vaddr) & ~0xFFF
            end = (base + segment.vaddr + segment.mem_size + 0xFFF) & ~0xFFF
            self.uc.mem_map(start, end - start)
            content = elf.b[segment.offset : segment.offset + segment.file_size]
            self.uc.mem_write(base + segment.vaddr, content)

    def _prepare_stack(self, arguments, environment):
        """Puts arguments, environment and the loader's table (auxv) where the start code looks."""
        top = THREAD_DATA
        pointers = []
        for text in list(arguments) + list(environment):
            top -= len(text) + 1
            self.write(top, text.encode() + b'\0')
            pointers.append(top)
        top &= ~7
        headers = next(s.vaddr for s in self.program.ph if s.type == PT_PHDR)
        # Pairs of AT_ number and value: PHDR, PHENT, PHNUM, PAGESZ, BASE, FLAGS, ENTRY, NULL
        auxv = [3, headers, 4, 32, 5, len(self.program.ph), 6, 4096]
        auxv += [7, LIBC, 8, 0, 9, self.program.entry, 0, 0]
        count = len(arguments)
        table = [count] + pointers[:count] + [0] + pointers[count:] + [0] + auxv
        stack_pointer = (top - 4 * len(table)) & ~7
        self.write(stack_pointer, words(*table))
        return stack_pointer

    def write(self, address, content):
        self.uc.mem_write(address, bytes(content))

    def read(self, address, size):
        return bytes(self.uc.mem_read(address, size))

    def read_word(self, address):
        return struct.unpack('<I', self.read(address, 4))[0]

    def new_mapping(self, size):
        """Reserves whole pages for a mapping. Returns the address and the size in full pages."""
        size = (size + 0xFFF) & ~0xFFF
        address = self.next_mapping
        self.next_mapping += size + 0x1000
        return address, size

    def where(self, address):
        """An address as text: the function in the C library, or just the address in the program."""
        offset = address - LIBC
        if not 0 <= offset < 0x80000:
            return 'prog:%#x' % address
        start = max((a for a in self.libc_names if a <= offset), default=0)
        return 'libc:%s+%#x' % (self.libc_names.get(start, '?'), offset - start)

    def stop(self, exit, reason=None):
        """Ends the program."""
        if reason:
            self.log.append(reason)
        self.exit = exit
        self.uc.emu_stop()

    def _on_bad_address(self, uc, access, address, size, value, _):
        self.log.append(
            'BAD MEMORY access %d address %#x at %s called from %s'
            % (
                access,
                address,
                self.where(uc.reg_read(UC_ARM_REG_PC)),
                self.where(uc.reg_read(UC_ARM_REG_LR)),
            )
        )
        self.exit = 'crash'
        return False

    def _on_interrupt(self, uc, interrupt, _):
        """The program made a kernel call: the number is in r12, the arguments are in r0 to r5."""
        pc = uc.reg_read(UC_ARM_REG_PC)
        if interrupt != SOFTWARE_INTERRUPT:
            self.stop('exception', 'EXCEPTION %d at %s' % (interrupt, self.where(pc)))
            return
        number = uc.reg_read(UC_ARM_REG_R12)
        registers = (
            UC_ARM_REG_R0,
            UC_ARM_REG_R1,
            UC_ARM_REG_R2,
            UC_ARM_REG_R3,
            UC_ARM_REG_R4,
            UC_ARM_REG_R5,
        )
        arguments = [uc.reg_read(register) for register in registers]
        if self.verbose:
            caller = self.where(uc.reg_read(UC_ARM_REG_LR))
            print('svc', number, self.where(pc), [hex(a) for a in arguments], 'from', caller)
        handler = self.kernel_call_handler(number)
        if not handler:
            self.stop(
                'unhandled',
                'UNHANDLED kernel call %d at %s arguments %s'
                % (number, self.where(pc), [hex(a) for a in arguments]),
            )
            return
        result = handler(*arguments)
        if isinstance(result, Failure):
            # The library's error path is the instruction after the one for success
            uc.reg_write(UC_ARM_REG_R0, result.errno)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_PC) + 4)
        else:
            uc.reg_write(UC_ARM_REG_R0, (result or 0) & 0xFFFFFFFF)

    def run(self, seconds=60):
        """Runs the program to its end, or until this much time has passed on the PC."""
        self.uc.reg_write(UC_ARM_REG_CPSR, 0x10)  # user mode
        self.uc.reg_write(UC_ARM_REG_SP, self.stack_pointer)
        self.uc.reg_write(UC_ARM_REG_R0, 0)
        try:
            # The loader is part of the C library. It starts the program.
            self.uc.emu_start(LIBC + self.libc.entry, 0, timeout=seconds * 1000000)
        except UcError as error:
            place = self.where(self.uc.reg_read(UC_ARM_REG_PC))
            self.log.append('EMULATOR %s at %s' % (error, place))
            self.exit = self.exit or 'crash'
        if self.exit is None:
            self.log.append('stopped at ' + self.where(self.uc.reg_read(UC_ARM_REG_PC)))
        return self


class Unit(Machine):
    """The fake unit's kernel and its files, as far as the programs need them.

    Kernel call number n is answered by the method call_<name>, a message to one of the unit's
    servers by answer_<name>. Tests replace single methods to simulate a fault.
    """

    KERNEL_CALLS = {
        7: 'cpupage_get',
        8: 'cpupage_set',
        11: 'msg_send',
        12: 'msg_send',  # the same without being a cancellation point
        20: 'msg_send_pulse',
        29: 'signal_action',
        39: 'connect_attach',
        40: 'connect_detach',
        41: 'connect_server_info',
        42: 'connect_client_info',
        47: 'thread_destroy',
        65: 'clock_time',
        74: 'timer_alarm',
        75: 'timer_timeout',
        80: 'mutex_lock',
        81: 'mutex_unlock',
        88: 'sched_get',
        89: 'sched_set',
        # Not kernel calls: two helpers for things that need a privileged instruction
        0xFE000000: 'clock_cycles',
        0xFF000000: 'compare_and_swap',
    }
    # Calls without any effect here: nop, signal return and mask, connection flags, thread control,
    # interrupt wait, creating and destroying locks, waking waiters, yield
    IGNORED_CALLS = {0, 27, 30, 43, 52, 58, 78, 79, 83, 90}

    MESSAGES = {
        0x000: 'system_setting',
        0x019: 'sync_all',
        0x040: 'map',
        0x041: 'unmap',
        0x044: 'debug_info',
        0x100: 'open',
        0x101: 'read',
        0x102: 'write',
        0x104: 'stat',
        0x106: 'devctl',
        0x109: 'seek',
        0x110: 'set_size',
        0x116: 'close',
        0x119: 'sync',
    }

    priority = 150  # the programs are started at 100 to 150
    alarm_seconds = 0  # the program's own time limit

    def __init__(
        self, program, arguments, files, verbose=False, environment=('PATH=/proc/boot:/bin',)
    ):
        super().__init__(program, arguments, environment, verbose)
        self.files = files  # path -> content (bytes or HostFile)
        self.output = b''  # everything the program printed
        self.time = 1_700_000_000 * 10**9  # in nanoseconds
        self.signal_handlers = {}
        self.connections = {}  # number (the same as a file descriptor) -> what it leads to
        self.next_connection = 3
        self.opened = []  # every OpenRequest for a file
        self.deleted = []
        self.synced = []
        self._prepare_thread_data()
        self._prepare_system_page()

    def _prepare_thread_data(self):
        self.uc.reg_write(UC_ARM_REG_C13_C0_3, THREAD_DATA)
        self.write(CPU_PAGE, words(THREAD_DATA))
        error_pointer = THREAD_DATA + 0xC
        self.write(
            THREAD_DATA,
            words(0, 0, error_pointer, 0, 0, PROCESS_ID, THREAD_ID, LOCK_OWNER, STACK),
        )

    def _prepare_system_page(self):
        """A system page with 24 sections, each in its own area and empty but for two values."""

        def section(number):
            return 0x400 + number * 0x200

        self.write(SYSTEM_PAGE, struct.pack('<4H', 0x100, 0x4000, 0, 2))
        for number in range(24):
            self.write(SYSTEM_PAGE + 8 + 4 * number, struct.pack('<2H', section(number), 0x200))
        page_size, cycles_per_second = 4096, 10**9  # clock_cycles counts nanoseconds
        self.write(SYSTEM_PAGE + section(4) + 8, words(page_size))
        self.write(SYSTEM_PAGE + section(6), struct.pack('<Q', cycles_per_second))

    def kernel_call_handler(self, number):
        if number in self.IGNORED_CALLS:
            return self.nothing_to_do
        return getattr(self, 'call_' + self.KERNEL_CALLS.get(number, '?'), None)

    def nothing_to_do(self, *_):
        return 0

    def run_signal_handler(self, number):
        """Lets the program go on in its handler for this signal, as the kernel does.

        The kernel call during which the signal arrives must return the number: it becomes the
        handler's argument.
        """
        self.uc.reg_write(UC_ARM_REG_PC, self.signal_handlers[number])
        return number

    def path_of(self, connection):
        """The path of the open file behind a connection, None if it is something else."""
        return self.connections.get(connection, {}).get('path')

    # Kernel calls: processor and clock

    def call_cpupage_get(self, index, *_):
        if index == 0xFFFFFFFF:
            return CPU_PAGE
        if index == 2:
            return SYSTEM_PAGE
        return self.read_word(CPU_PAGE + 4 * index)

    def call_cpupage_set(self, index, value, *_):
        if index < 8:
            self.write(CPU_PAGE + 4 * index, words(value))

    def call_clock_time(self, clock, new, old, *_):
        self.time += 1000000
        if old:
            self.write(old, struct.pack('<Q', self.time))

    def call_clock_cycles(self, *_):
        self.time += 1000
        self.uc.reg_write(UC_ARM_REG_R1, self.time >> 32)
        return self.time & 0xFFFFFFFF

    def call_compare_and_swap(self, address, old, new, *_):
        """Swaps, or says through the Z flag that the program has to try again."""
        value = self.read_word(address)
        flags = self.uc.reg_read(UC_ARM_REG_CPSR) & ~ZERO_FLAG
        if value == old:
            self.write(address, words(new))
            flags |= ZERO_FLAG
        self.uc.reg_write(UC_ARM_REG_CPSR, flags)
        return value

    # Kernel calls: the program's only thread, its signals and priority

    def call_thread_destroy(self, thread, priority, status, *_):
        self.stop('exit %d' % status)

    def call_signal_action(self, process, stub, signal, new, old, _):
        handler = self.read_word(new) if new else None  # first: new and old can be the same buffer
        if old:
            self.write(old, words(self.signal_handlers.get(signal, 0), 0, 0, 0))
        if new:
            self.signal_handlers[signal] = handler

    def call_timer_alarm(self, clock, new, old, *_):
        if new:
            self.alarm_seconds = struct.unpack('<Q', self.read(new, 8))[0] / 1e9
        if old:
            self.write(old, bytes(16))

    def call_timer_timeout(self, *_):
        return 0

    def call_sched_get(self, process, thread, parameters, *_):
        self.write(parameters, words(self.priority, self.priority) + bytes(32))
        return 2  # round robin

    def call_sched_set(self, process, thread, policy, parameters, *_):
        self.priority = self.read_word(parameters)
        return 0

    def call_mutex_lock(self, mutex, *_):
        count = self.read_word(mutex)
        self.write(mutex, words(count & 0xFFFFFF if count != 0xFFFFFFFF else 0, LOCK_OWNER))
        return 0

    def call_mutex_unlock(self, mutex, *_):
        self.write(mutex + 4, words(0))
        return 0

    # Kernel calls: connections and messages

    def call_connect_attach(self, node, process, channel, index, flags, _):
        connection = self.next_connection
        self.next_connection += 1
        self.connections[connection] = {'process': process}
        return connection

    def call_connect_detach(self, connection, *_):
        self.connections.pop(connection, None)
        return 0

    def call_connect_server_info(self, process, connection, info, *_):
        self.write(info, bytes(48))
        return connection

    def call_connect_client_info(self, client, info, *_):
        self.write(info, bytes(64))
        return 0

    def _parts(self, pointer, count):
        """The (address, size) pieces of a message. A negative count is the size of the only one."""
        if count & 0x80000000:
            return [(pointer, 0x100000000 - count)]
        return [struct.unpack('<2I', self.read(pointer + 8 * i, 8)) for i in range(count)]

    def call_msg_send(self, connection, send, send_count, reply, reply_count, _):
        message = b''.join(
            self.read(address, size) for address, size in self._parts(send, send_count) if size
        )
        buffers = self._parts(reply, reply_count) if reply else []
        kind, subtype = struct.unpack_from('<2H', message)
        if self.verbose:
            print(
                '   message %#x on %#x size %d' % (kind, connection, len(message)),
                message[:64].hex(),
                'reply',
                [(hex(address), size) for address, size in buffers],
            )
        handler = getattr(self, 'answer_' + self.MESSAGES.get(kind, '?'), None)
        if not handler:
            self.stop(
                'unhandled',
                'UNHANDLED message %#x subtype %#x on %#x: %s'
                % (kind, subtype, connection, message[:96].hex()),
            )
            return 0
        answer = handler(connection, message)
        if isinstance(answer, Failure):
            return answer
        status, content = answer
        for address, size in buffers:
            if size and content:
                self.write(address, content[:size])
                content = content[size:]
        return status

    # Messages: each method gets the connection and the message, and returns (status, reply)

    def answer_system_setting(self, connection, message):
        names = {
            2: 'localhost',
            3: '6.5.0',
            4: '2014/02/12-15:46:21EST',
            5: 'TI-DRA74X-EVM',
            11: 'QNX',
        }
        number = struct.unpack_from('<I', message, 8)[0]
        text = names.get(number, '').encode() + b'\0'
        return 0, message[:12] + words(1) + struct.pack('<Q', len(text)) + text

    def answer_sync_all(self, connection, message):
        return 0, b''

    def answer_map(self, connection, message):
        size = struct.unpack_from('<Q', message, 16)[0]
        address, size = self.new_mapping(size)
        self.uc.mem_map(address, size)
        return 0, struct.pack('<QQQ', size, 0, address)

    def file_content(self, path):
        content = self.files[path]
        if isinstance(content, HostFile):
            with open(content.path, 'rb') as file:
                content = self.files[path] = file.read()
        return content

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path
        self.opened.append(request)
        if self.verbose:
            print('      open', path, 'flags', hex(request.flags), 'subtype', request.subtype)
        if request.subtype == DELETE:
            if path not in self.files:
                return Failure(ENOENT)
            self.deleted.append(path)
            del self.files[path]
            return 0, b''
        if request.flags & CREATE:
            if request.flags & EXCLUSIVE and path in self.files:
                return Failure(EEXIST)
            self.files.setdefault(path, b'')
        if path not in self.files:
            return Failure(ENOENT)
        if request.flags & TRUNCATE:
            self.files[path] = b''
        self.connections[connection] = {'path': path, 'position': 0, 'flags': request.flags}
        return 0, b''

    def answer_read(self, connection, message):
        file = self.connections[connection]
        start = file['position']
        content = self.file_content(file['path'])[start : start + requested_size(message)]
        file['position'] += len(content)
        return len(content), content

    def answer_write(self, connection, message):
        size = requested_size(message)
        content = message[16 : 16 + size]
        if connection in SCREEN:
            self.output += content
            return size, b''
        file = self.connections[connection]
        assert file['flags'] & WRITE, 'write to a file opened read-only'
        self.files[file['path']] = self.files[file['path']][: file['position']] + content
        file['position'] += size
        return size, b''

    def answer_stat(self, connection, message):
        if connection in (0, 1, 2):
            return 0, stat_reply(0, CHARACTER_DEVICE)
        size = len(self.file_content(self.connections[connection]['path']))
        return 0, stat_reply(size, REGULAR_FILE)

    def answer_seek(self, connection, message):
        if connection in (0, 1, 2):
            return Failure(ESPIPE)
        file = self.connections[connection]
        origin = struct.unpack_from('<H', message, 4)[0]
        offset = struct.unpack_from('<q', message, 8)[0]
        if origin == 0:
            base = 0
        elif origin == 1:
            base = file['position']
        else:
            base = len(self.file_content(file['path']))
        file['position'] = base + offset
        return 0, struct.pack('<Q', file['position'])

    def answer_devctl(self, connection, message):
        return Failure(ENOTTY)

    def answer_close(self, connection, message):
        return 0, b''

    def answer_sync(self, connection, message):
        self.synced.append(self.connections[connection]['path'])
        return 0, b''


if __name__ == '__main__':
    unit = Unit(sys.argv[1], sys.argv[1:], {}, verbose=True).run()
    print('exit', unit.exit, 'log', unit.log)
