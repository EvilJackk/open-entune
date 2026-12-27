"""Memory part of the process manager: mmap, shared and physical memory, stubs in libraries.

The methods mXX answer messages of type XX (hexadecimal), see qnx_messages.py.
"""

import ctypes
import mmap
import struct

from unicorn import UC_PROT_ALL

from elf import Elf
from qnx_defs import EBADF, EINVAL, ESRCH, LR, R0, Err, pack32
from qnx_messages import accept
from qnx_process import STUB_SVC

MAP_SHARED = 1
MAP_FIXED = 0x10
MAP_PHYS = 0x10000
MAP_ANON = 0x80000


class Blob:
    """Memory that several programs can map: shared memory objects and physical memory."""

    def __init__(self, name, size=0):
        self.name = name
        self.size = size
        self.mem = None
        # Address in the memory of this PC program
        self.address = None
        self.capacity = 0
        # Number of times it was mapped. It cannot move after that.
        self.users = 0

    def ensure(self, size):
        """Gives it room for size bytes."""
        if size <= self.capacity:
            return
        assert not self.users, 'shared memory %s has to grow while it is in use' % self.name
        capacity = max(0x10000, (size + 0xFFFF) & ~0xFFFF)
        mem = mmap.mmap(-1, capacity)
        if self.mem:
            mem[: self.capacity] = self.mem[:]
        self.mem = mem
        self.capacity = capacity
        self.address = ctypes.addressof(ctypes.c_char.from_buffer(mem))

    def read(self, offset, size):
        self.ensure(max(self.size, 1))
        return self.mem[offset : offset + size]


class Memory:
    def m40(self, proc, thread, conn, request):
        """MEM_MAP: mmap()"""
        fields = struct.unpack('<HHIQQIIiIQQ', request[:56])
        _type, _sub, _, addr, length, _prot, flags, fd, _preload, _align, offset = fields
        if not length:
            return Err(EINVAL)
        file = None
        if fd >= 0:
            file = proc.conns[fd].file if fd in proc.conns else None
            if file is None:
                return Err(EBADF)
        fixed = flags & MAP_FIXED
        physical = flags & MAP_PHYS and not flags & MAP_ANON
        if file is not None and file.kind == 'mem':
            physical = True

        # The part of a page before the wanted address
        shift = addr & 0xFFF if fixed else 0
        addr -= shift
        if physical:
            shift = offset & 0xFFF
        if physical or file is not None:
            offset -= shift
        size = (length + shift + 0xFFF) & ~0xFFF

        blob, blob_offset = None, 0
        if physical:
            blob, blob_offset = self.physical_memory(offset, size, proc)
        elif file is not None and file.kind == 'shm':
            blob, blob_offset = file.data, offset
            blob.ensure(max(blob.size, offset + size))
        elif flags & MAP_SHARED and file is None:
            blob = Blob('anonymous', size)
            blob.ensure(size)

        is_library = file is not None and blob is None and '.so' in file.path
        if fixed:
            self.unmap(proc, addr, size)
        else:
            kind = 'so' if is_library else 'shm'
            addr = proc.next_addr[kind]
            if is_library and size >= 0x10000:
                addr = (addr + 0xFFFF) & ~0xFFFF
            proc.next_addr[kind] = addr + size + 0x1000

        if blob is not None:
            blob.users += 1
            proc.uc.mem_map_ptr(addr, size, UC_PROT_ALL, blob.address + blob_offset)
        else:
            proc.uc.mem_map(addr, size)
        if file is not None:
            name = file.path
        elif physical:
            name = 'physical %#x' % offset
        else:
            name = 'anonymous'
        proc.maps.append([addr, size, name, blob, blob_offset])
        if file is not None and blob is None:
            proc.write(addr, self.file_data(file)[offset : offset + size])
            if is_library:
                self.library_mapped(proc, addr, offset, size, file.path)
        return 0, struct.pack('<QQQ', size, 0, addr + shift)

    def unmap(self, proc, addr, length):
        end = addr + length
        for mapping in list(proc.maps):
            start, size, name, blob, blob_offset = mapping
            if start >= end or addr >= start + size:
                continue
            low, high = max(addr, start), min(end, start + size)
            proc.uc.mem_unmap(low, high - low)
            proc.maps.remove(mapping)
            if low > start:
                proc.maps.append([start, low - start, name, blob, blob_offset])
            if high < start + size:
                rest = start + size - high
                proc.maps.append([high, rest, name, blob, blob_offset + high - start])

    def m41(self, proc, thread, conn, request):
        """MEM_CTRL: only munmap (0) has an effect"""
        sub = struct.unpack_from('<H', request, 2)[0]
        addr, length = struct.unpack_from('<QQ', request, 8)
        if sub == 0:
            self.unmap(proc, addr & ~0xFFF, (length + (addr & 0xFFF) + 0xFFF) & ~0xFFF)
        return 0, b''

    def m43(self, proc, thread, conn, request):
        """MEM_OFFSET: physical address of a page. Invented, but the same for every question."""
        addr, length = struct.unpack_from('<QQ', request, 8)
        addr &= 0xFFFFFFFF
        page = addr & ~0xFFF
        key = (proc.pid, page)
        if key not in self.fake_phys_pages:
            self.fake_phys_pages[key] = 0xC0000000 + len(self.fake_phys_pages) * 0x100000
        phys_addr = self.fake_phys_pages[key] + (addr - page)
        return 0, struct.pack('<IIQII', 0, 0, phys_addr, length & 0xFFFFFFFF, 0)

    # MEM_DEBUG_INFO
    m44 = accept

    def m47(self, proc, thread, conn, request):
        """The request inside it, for another program (mmap_peer, munmap_peer)"""
        target = self.procs.get(struct.unpack_from('<I', request, 4)[0])
        inner = request[16:]
        handler = getattr(self, 'm%x' % struct.unpack_from('<H', inner)[0], None)
        if not target or not handler:
            return Err(ESRCH)
        return handler(target, thread, conn, inner)

    def physical_memory(self, addr, size, proc):
        """The Blob and the offset in it for a physical address. Unknown chips get plain memory."""
        for start, block_size, blob in self.phys_blocks:
            if start <= addr and addr + size <= start + block_size:
                return blob, addr - start
        start = addr & ~0xFFFF
        block_size = (addr + size - start + 0xFFFF) & ~0xFFFF
        blob = Blob('physical %#x' % start, block_size)
        blob.ensure(block_size)
        self.phys_blocks.append((start, block_size, blob))
        self.note(
            'HARDWARE',
            '%s maps physical memory %#x size %#x (no such chip part here, plain memory given)'
            % (proc.name, addr, size),
        )
        return blob, addr - start

    # Stubs: functions of the unit's programs that are answered in Python

    def library_mapped(self, proc, base, offset, size, path):
        """Remembers a library that the loader has mapped and puts the wanted stubs into it."""
        if offset != 0:
            return
        name = path.rsplit('/', 1)[1]
        if name not in self.elfs:
            self.elfs[name] = Elf(self.host(path))
        elf = self.elfs[name]
        proc.libs.append((base, name, elf))
        for hook in self.library_hooks:
            hook(proc, name, base, elf)
        wanted = self.stub_filters.get(name)
        if wanted:
            for func, (addr, func_size, _info) in elf.exports().items():
                if func_size >= 8 and wanted(func) and addr + 8 <= size:
                    self.stub_out(proc, name, base + addr, func)

    def stub_out(self, proc, library, addr, func):
        """Replaces the function at an address by the method of the same name in self.gl."""
        proc.write(addr, self.stub_code(library, func))

    def stub_code(self, library, func):
        """Two ARM instructions that call the stub and return: svc, bx lr."""
        key = (library, func)
        if key not in self.stub_ids:
            self.stub_ids[key] = len(self.stub_functions)
            self.stub_functions.append(key)
        return pack32(0xEF000000 | STUB_SVC | self.stub_ids[key], 0xE12FFF1E)

    def call_stub(self, proc, thread, index, args):
        library, func = self.stub_functions[index]
        self.stub_calls[func] += 1
        result = 0
        if self.graphics:
            self.graphics.record(proc, func, args)
            handler = getattr(self.graphics, func, None)
            if handler:
                result = handler(proc, thread, *args)
            else:
                result = self.graphics.default(func)
        result = (result or 0) & 0xFFFFFFFF
        proc.uc.reg_write(R0, result)
        if self.trace_file and self.trace and func != 'flash_io':
            shown = ', '.join('%#x' % arg for arg in args[:4])
            caller = proc.uc.reg_read(LR)
            self.trace_line('DRAW %s %s(%s) = %#x from %#x' % (thread, func, shown, result, caller))
