"""The fake unit of emu.py, extended for programs that use the unit's own libraries.

The unit's loader takes the real libacua.so, libmq.so.1 and libcpp.so.4 from the firmware folder.
What they need from the kernel is answered here: shared memory, named semaphores, memory at
physical addresses and time limits.

    python emu_lib.py out/notify [arguments]     runs a program and prints every kernel call
"""

import ctypes
import mmap
import struct
import sys
from collections import namedtuple

from unicorn import UC_PROT_READ, UC_PROT_WRITE, UcError

from emu import (
    CREATE,
    ENOENT,
    EPERM,
    ETIMEDOUT,
    FIRMWARE,
    PROT_WRITE,
    REGULAR_FILE,
    Failure,
    HostFile,
    Unit,
    parse_open,
    stat_reply,
)

LIBRARIES = FIRMWARE + '/fs/sd0/'

SEMAPHORE = 8  # file type in an open request
SEMAPHORE_MODE = 0o050777

MAP_FIXED, MAP_PHYSICAL = 0x10, 0x10000
ABSOLUTE_TIME, SLEEP = 0x80000000, 0x1000  # flags of call_timer_timeout

# One mapping of a file, of shared memory or of a physical address (then the name is the address)
Mapping = namedtuple('Mapping', 'name address size offset flags protection')


class SharedMemory:
    """Memory that several mappings show at the same time: all of them see the same bytes."""

    CAPACITY = 0x210000

    def __init__(self, content=b''):
        self.size = len(content)
        self.memory = mmap.mmap(-1, self.CAPACITY)
        self.memory[: self.size] = bytes(content)
        self.address = ctypes.addressof(ctypes.c_char.from_buffer(self.memory))

    def __getitem__(self, key):
        return self.memory[key]

    def __setitem__(self, key, value):
        self.memory[key] = value

    def content(self):
        return self.memory[: self.size]


class LibUnit(Unit):
    IGNORED_CALLS = Unit.IGNORED_CALLS | {1}  # trace events

    def __init__(self, program, arguments, files, shared=None, semaphores=None, verbose=False):
        libraries = {
            '/fs/sd0/' + name: HostFile(LIBRARIES + name)
            for name in ('libacua.so', 'libmq.so.1', 'libcpp.so.4', 'libstrCode.so')
        }
        super().__init__(
            program,
            arguments,
            {**libraries, **files},
            verbose,
            environment=('PATH=/proc/boot:/bin', 'LD_LIBRARY_PATH=/proc/boot:/:/fs/sd0'),
        )
        # Both can be given from outside, to see what one program leaves for the next
        self.shared = shared if shared is not None else {}  # path -> SharedMemory
        self.semaphores = semaphores if semaphores is not None else {}  # path -> count
        self.semaphore_log = []  # ('wait' or 'post' or 'timeout', path)
        self.created = []  # shared memory and semaphores the program made: must stay empty
        self.physical = {}  # physical address -> SharedMemory
        self.refused = set()  # physical addresses that cannot be mapped
        self.mappings = []
        self.time_limit = None  # for the next call that waits, in nanoseconds
        self.waited_ms = 0  # how long the last wait took that ran into its time limit

    def call_timer_timeout(self, clock, flags, notify, new, old, _):
        """Sets a time limit for the next call. With the flag SLEEP it is a plain sleep."""
        time = struct.unpack('<Q', self.read(new, 8))[0]
        if flags & SLEEP:
            self.time += time
        elif flags & ABSOLUTE_TIME:
            self.time_limit = max(0, time - self.time)
        else:
            self.time_limit = time
        return 0

    def answer_open(self, connection, message):
        request = parse_open(message)
        path = request.path
        if request.file_type == SEMAPHORE:
            if path not in self.semaphores:
                if not request.flags & CREATE:
                    return Failure(ENOENT)
                self.created.append(path)
                self.semaphores[path] = 1
            self.connections[connection] = {'semaphore': path}
            return 0, b''
        if path.startswith(('/dev/shmem/', '/tmp/SHM/')):
            if self.verbose:
                print('      open shared memory', path, hex(request.flags))
            if path not in self.shared:
                if not request.flags & CREATE:
                    return Failure(ENOENT)
                self.created.append(path)
                self.shared[path] = SharedMemory()
            self.connections[connection] = {'name': path, 'shared': self.shared[path]}
            return 0, b''
        return super().answer_open(connection, message)

    def answer_stat(self, connection, message):
        target = self.connections.get(connection, {})
        if 'shared' in target:
            return 0, stat_reply(target['shared'].size, REGULAR_FILE)
        if 'semaphore' in target:
            return 0, stat_reply(0, SEMAPHORE_MODE)
        return super().answer_stat(connection, message)

    def answer_read(self, connection, message):
        """Reading from a named semaphore means waiting for it."""
        path = self.connections.get(connection, {}).get('semaphore')
        if not path:
            return super().answer_read(connection, message)
        if self.semaphores[path] > 0:
            self.semaphores[path] -= 1
            self.semaphore_log.append(('wait', path))
            return 0, b''
        if self.time_limit is None:
            self.stop('blocked on ' + path)
            return 0, b''
        self.time += self.time_limit
        self.waited_ms = self.time_limit / 1e6
        self.time_limit = None
        self.semaphore_log.append(('timeout', path))
        return Failure(ETIMEDOUT)

    def answer_write(self, connection, message):
        """Writing to a named semaphore means giving it back."""
        path = self.connections.get(connection, {}).get('semaphore')
        if not path:
            return super().answer_write(connection, message)
        self.semaphores[path] += 1
        self.semaphore_log.append(('post', path))
        return 0, b''

    def answer_set_size(self, connection, message):
        """Comes twice: to cut the memory at an offset, then to reserve the size from there."""
        offset, size = struct.unpack_from('<QQ', message, 8)
        shared = self.connections[connection]['shared']
        shared.size = max(shared.size, offset + size)
        return 0, bytes(8)

    def answer_unmap(self, connection, message):
        return 0, b''

    def answer_debug_info(self, connection, message):
        return 0, b''

    def answer_map(self, connection, message):
        address, size, protection, flags, file, _, _, offset = struct.unpack_from(
            '<QQIIiIQQ', message, 8
        )
        if self.verbose:
            print(
                '      map address %#x size %#x protection %#x flags %#x file %d offset %#x'
                % (address, size, protection, flags, file, offset)
            )
        # A fixed address can lie inside a page: then the whole page is mapped
        in_page = address & 0xFFF if flags & MAP_FIXED else 0
        physical = flags & MAP_PHYSICAL and file < 0
        if file >= 0 or physical:
            offset -= in_page
        size += in_page
        if flags & MAP_FIXED:
            address -= in_page
            size = (size + 0xFFF) & ~0xFFF
        else:
            address, size = self.new_mapping(size)

        reply = 0, struct.pack('<QQQ', size, 0, address + in_page)
        target = self.connections.get(file, {}) if file >= 0 else {}
        if 'shared' in target:
            assert offset == 0
            self._map_shared(
                target['shared'], 0, Mapping(target['name'], address, size, 0, flags, protection)
            )
            return reply
        if physical:
            if offset in self.refused:
                return Failure(EPERM)
            for start, memory in self.physical.items():
                if start <= offset < start + memory.size:
                    self._map_shared(
                        memory,
                        offset - start,
                        Mapping(hex(offset), address, size, offset, flags, protection),
                    )
                    return reply

        try:
            self.uc.mem_map(address, size)
        except UcError:
            pass  # there is a mapping already: its content is replaced
        content = b''
        if 'path' in target:
            content = self.file_content(target['path'])[offset : offset + size]
            self.mappings.append(Mapping(target['path'], address, size, offset, flags, protection))
        self.write(address, content.ljust(size, b'\0'))
        return reply

    def _map_shared(self, memory, start, mapping):
        """Shows shared memory in the program. Read-only is read-only: a stray write is a crash."""
        assert start + mapping.size <= memory.CAPACITY
        access = UC_PROT_READ
        if mapping.protection & PROT_WRITE:
            access |= UC_PROT_WRITE
        self.uc.mem_map_ptr(mapping.address, mapping.size, access, memory.address + start)
        self.mappings.append(mapping)


if __name__ == '__main__':
    unit = LibUnit(sys.argv[1], sys.argv[1:], {}, verbose=True).run()
    print('exit', unit.exit, 'log', unit.log, unit.output)
