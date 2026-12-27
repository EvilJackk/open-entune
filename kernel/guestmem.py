"""Reads and writes the memory of the emulated unit at full speed, by opening the QEMU process.
Windows only, needs no admin rights.

    memory = GuestMemory(pid, ram_mb)
    memory.read(address, size)
    memory.write(address, data)

An address is a physical address in the emulated unit."""

import ctypes
from ctypes import wintypes

RAM = 0x80000000
# 32 MB of the QEMU board that nothing uses: shared by a program on the PC and one in the unit
SHARED = 0x14000000
FRAMEBUFFER = 0x18000000

PROCESS_ACCESS = 0x438  # query information, read, write, and operate on memory
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000


class MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ('base', ctypes.c_void_p),
        ('allocation', ctypes.c_void_p),
        ('allocation_protect', wintypes.DWORD),
        ('partition', wintypes.WORD),
        ('size', ctypes.c_size_t),
        ('state', wintypes.DWORD),
        ('protect', wintypes.DWORD),
        ('type', wintypes.DWORD),
    ]


kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.OpenProcess.restype = ctypes.c_void_p
kernel32.VirtualQueryEx.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
]
kernel32.ReadProcessMemory.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
]
kernel32.WriteProcessMemory.argtypes = kernel32.ReadProcessMemory.argtypes


class GuestMemory:
    def __init__(self, pid, ram_mb):
        self.process = kernel32.OpenProcess(PROCESS_ACCESS, False, pid)
        self.areas = []  # (address in the unit, size, address in the QEMU process)
        self.find_areas(ram_mb << 20)

    def find_areas(self, ram_size):
        """Main memory is recognized by the image in it, the other areas by their size."""
        for base, size in self.allocations():
            if size >= ram_size and self.read_process(base + 0x10000, 7) == b'imagefs':
                self.areas.append((RAM, ram_size, base))
            elif size == 8 << 20:
                self.areas.append((FRAMEBUFFER, size, base))
            elif size == 32 << 20:
                self.areas.append((SHARED, size, base))

    def allocations(self):
        """Base and size of every private allocation of the QEMU process."""
        found = {}
        info = MemoryBasicInformation()
        address = 0
        while kernel32.VirtualQueryEx(
            self.process, address, ctypes.byref(info), ctypes.sizeof(info)
        ):
            if info.state == MEM_COMMIT and info.type == MEM_PRIVATE:
                allocation = found.setdefault(info.allocation, [info.base, 0])
                allocation[1] += info.size
            address = (info.base or 0) + info.size
        return found.values()

    def read_process(self, address, size):
        buffer = ctypes.create_string_buffer(size)
        if kernel32.ReadProcessMemory(self.process, address, buffer, size, None):
            return buffer.raw
        return b''

    def process_address(self, address):
        for start, size, base in self.areas:
            if start <= address < start + size:
                return base + address - start
        raise KeyError(hex(address))

    def read(self, address, size):
        return self.read_process(self.process_address(address), size)

    def write(self, address, data):
        base = self.process_address(address)
        if not kernel32.WriteProcessMemory(self.process, base, data, len(data), None):
            raise OSError(ctypes.get_last_error())
