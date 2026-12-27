"""Made-up storage for the fake unit: devices, memory by address, the boot flash, file systems.

test_dump.py uses it. Everything is made from numbers when it is read, so that a storage of 3.9 GB
needs no space on the PC, and is the same every time.
"""

import hashlib
import os
import random
import struct
import zlib

from emu_lib import LIBRARIES

SECTOR = 512
BLOCK = 65536
SYSTEM_PROGRAMS = ('navicore.exe', 'libacua.so', 'Sound.exe', 'diag.exe')
BOOT_FLASH, BOOT_FLASH_SIZE = 0x5C000000, 0x400000

_programs = None


def programs():
    """4 MB of typical content: the unit's own programs."""
    global _programs
    if _programs is None:
        content = b''
        for name in SYSTEM_PROGRAMS:
            with open(LIBRARIES + name, 'rb') as file:
                content += file.read()
        _programs = content[: 4 << 20]
    return _programs


def made_up(seed, size):
    """Content that cannot be packed. The same seed gives the same bytes."""
    return hashlib.shake_128(seed).digest(size)


def pieces_of(block, block_size, position, size):
    """Puts a range together from blocks. block(number) returns one of them."""
    first, end = position // block_size, (position + size + block_size - 1) // block_size
    content = b''.join(block(number) for number in range(first, end))
    start = position - first * block_size
    return content[start : start + size]


class Device:
    """A storage device: a mixture of empty areas, programs, and data that cannot be packed.

    used: how much of it is in use, in percent. content: these bytes instead of the mixture.
    """

    def __init__(self, sectors, seed=1, used=60, content=None):
        self.size = sectors * SECTOR
        self.seed = seed
        self.used = used
        self.content = content
        self.bad_sectors = set()
        self.changed = {}  # number of a block -> its new content
        self.reads = 0

    def block(self, number):
        if number in self.changed:
            return self.changed[number]
        if self.content is not None:
            return self.content[number * BLOCK : (number + 1) * BLOCK]
        # 16 blocks in a row, 1 MB, are of the same kind
        kind = zlib.crc32(struct.pack('<2I', self.seed, number >> 4))
        if kind % 100 >= self.used:
            return bytes(BLOCK) if kind & 256 else b'\xff' * BLOCK
        if kind & 512:
            place = zlib.crc32(struct.pack('<2I', self.seed + 7, number))
            start = place % (len(programs()) - BLOCK - 64) & ~3
            return struct.pack('<I', number) + programs()[start : start + BLOCK - 4]
        return made_up(struct.pack('<2I', self.seed, number), BLOCK)

    def read(self, position, size):
        size = max(0, min(size, self.size - position))
        return pieces_of(self.block, BLOCK, position, size)

    def is_bad(self, position, size):
        return any(
            position < (sector + 1) * SECTOR and position + size > sector * SECTOR
            for sector in self.bad_sectors
        )


def memory_block(number):
    if number % 3 == 0:
        return struct.pack('<I', number) * (BLOCK // 4)
    return (made_up(struct.pack('<I', number), 4096) + bytes(12288)) * 4


def memory_content(address, size):
    """What the fake unit has in its memory at a physical address."""
    return pieces_of(memory_block, BLOCK, address, size)


def boot_flash_content():
    used, last = 0x30000, 0x10000
    empty = b'\xff' * (BOOT_FLASH_SIZE - used - last)
    return made_up(b'nor', used) + empty + made_up(b'n2', last)


class FileOnDisk:
    """A large file of the fake unit, kept in a real one so that it does not fill the PC's memory.

    It can do what the fake unit needs from a bytearray: grow at the end, and be read in slices.
    """

    def __init__(self, folder):
        self.path = os.path.join(folder, str(len(os.listdir(folder))))
        self.file = open(self.path, 'w+b')
        self.size = 0

    def __len__(self):
        return self.size

    def __iadd__(self, content):
        self.file.seek(self.size)
        self.file.write(content)
        self.size += len(content)
        return self

    def __getitem__(self, key):
        start = key.start or 0
        self.file.seek(start)
        return self.file.read(max(0, min(key.stop, self.size) - start))


# A file system of the unit's kind (QNX6)

NO_BLOCK = 0xFFFFFFFF
FOLDER_MODE, LINK_MODE, FILE_MODE = 0o40755, 0o120777, 0o100644
POINTERS = 16  # block numbers in an inode
LONGEST_SHORT_NAME = 27  # longer names have a block of their own
QNX6_MAGIC = 0x68191122
# The area before the first block, with the first superblock. The second one is behind the blocks.
RESERVED, SUPERBLOCK = 0x3000, 0x2000


def qnx6_image(tree, block_size=1024, blocks=8000, serials=(7, 8)):
    """Makes a small file system from a dict: path -> bytes, None (a folder) or str (a link).

    serials: the numbers of the two superblocks. The one with the higher number counts.
    """
    return _Qnx6Image(block_size, blocks).build(tree, serials)


class _Qnx6Image:
    def __init__(self, block_size, blocks):
        self.block_size = block_size
        self.blocks = blocks
        self.image = bytearray(b'\xee' * RESERVED + bytes(blocks * block_size) + bytes(0x1000))
        self.next_block = 1
        self.long_names = []

    def build(self, tree, serials):
        paths = [''] + sorted(tree)
        numbers = {path: i + 1 for i, path in enumerate(paths)}
        inodes = b''
        for path in paths:
            content = tree.get(path)
            holes = ()
            if content is None:
                mode = FOLDER_MODE
                content = self._folder(path, numbers)
            elif isinstance(content, str):
                mode = LINK_MODE
                content = content.encode()
            else:
                mode = FILE_MODE
                holes = [i for i, block in enumerate(self._split(content)) if not any(block)]
            size, pointers, levels = self._store(content, holes)
            inodes += struct.pack(
                '<Q6I2H16IBB26x', size, 0, 0, 1, 2, 3, 4, mode, 0, *pointers, levels, 1
            )
        roots = {
            72: self._store(inodes),
            232: self._store(b''.join(self.long_names)),
            152: self._store(bytes(self.blocks // 8)),  # which blocks are free: not filled in
        }
        places = (SUPERBLOCK, self.blocks * self.block_size + RESERVED)
        for place, serial in zip(places, serials):
            self.image[place : place + 512] = self._superblock(serial, len(paths) + 4, roots)
        return bytes(self.image)

    def _split(self, content):
        size = self.block_size
        return [content[i : i + size] for i in range(0, len(content), size)]

    def _put(self, block):
        """Stores a block. After every fifth one is a gap, so that files lie in pieces."""
        number = self.next_block
        self.next_block += 2 if number % 5 == 0 else 1
        start = RESERVED + number * self.block_size
        self.image[start : start + len(block)] = block
        return number

    def _store(self, content, holes=()):
        """Stores a file. Returns size, block numbers, and the levels of pointer blocks between."""
        pointers = [
            NO_BLOCK if i in holes else self._put(block)
            for i, block in enumerate(self._split(content))
        ]
        per_block = self.block_size // 4
        levels = 0
        while len(pointers) > POINTERS:
            groups = [pointers[i : i + per_block] for i in range(0, len(pointers), per_block)]
            pointers = [self._put(self._pointer_block(group, per_block)) for group in groups]
            levels += 1
        return len(content), pointers + [NO_BLOCK] * (POINTERS - len(pointers)), levels

    @staticmethod
    def _pointer_block(group, per_block):
        return struct.pack('<%dI' % per_block, *group, *[NO_BLOCK] * (per_block - len(group)))

    def _folder(self, path, numbers):
        above = path.rpartition('/')[0]
        content = self._entry(numbers[path], '.') + self._entry(numbers[above], '..') + bytes(32)
        for inner, number in numbers.items():
            folder, _, name = inner.rpartition('/')
            if inner and folder == path:
                content += self._entry(number, name)
        return content

    def _entry(self, number, name):
        name = name.encode()
        if len(name) <= LONGEST_SHORT_NAME:
            return struct.pack('<IB27s', number, len(name), name)
        block = struct.pack('<H', len(name)) + name.ljust(self.block_size - 2, b'\0')
        self.long_names.append(block)
        return struct.pack('<IB3xII', number, 255, len(self.long_names) - 1, 0).ljust(32, b'\0')

    def _superblock(self, serial, inode_count, roots):
        block = bytearray(512)
        free = self.blocks - self.next_block
        struct.pack_into('<2IQ', block, 0, QNX6_MAGIC, 0, serial)
        struct.pack_into('<2H', block, 28, 3, 0)  # version
        numbers = (self.block_size, inode_count, 4, self.blocks, free, 64)
        struct.pack_into('<6I', block, 48, *numbers)
        for place, (size, pointers, levels) in roots.items():
            struct.pack_into('<Q16IBB6x', block, place, size, *pointers, levels, 0)
        struct.pack_into('<I', block, 4, _checksum(block[8:]))
        return block


def _checksum(content):
    """CRC-32 with the highest bit first, as QNX6 uses it."""
    value = 0
    for byte in content:
        value ^= byte << 24
        for _ in range(8):
            value = (value << 1 ^ 0x04C11DB7 if value >> 31 else value << 1) & 0xFFFFFFFF
    return value


def partition_table(*partitions):
    """A boot sector with up to four partitions, each (type, first sector, count of sectors)."""
    entries = b''.join(struct.pack('<B3xB3x2I', 0, *partition) for partition in partitions)
    return bytes(446) + entries.ljust(64, b'\0') + b'\x55\xaa'


def example_disk():
    """A storage with two file systems, the second one in an extended partition.

    Returns the image and the trees of files that are in it.
    """
    rnd = random.Random(5)
    first_tree = {
        '/a.txt': b'hello',
        '/dir': None,
        '/dir/sub': None,
        '/dir/sub/big.bin': rnd.randbytes(5000000),
        '/dir/a very long file name that needs its own block.txt': b'long',
        '/dir/hole': bytes(5000) + b'x' * 3000 + bytes(70000) + b'end',
        '/empty': b'',
        '/link': 'dir/sub/big.bin',
    }
    second_tree = {'/n%03d.bin' % i: bytes([i % 251]) * i * 7 for i in range(400)}
    first = _whole_sectors(qnx6_image(first_tree))
    second = _whole_sectors(qnx6_image(second_tree, blocks=3000, serials=(9, 8)))

    qnx, extended, gap = 0xB1, 5, 32
    first_size, second_size = len(first) // SECTOR, len(second) // SECTOR
    image = b''.join(
        [
            partition_table(
                (qnx, gap, first_size), (extended, gap + first_size, gap + second_size)
            ).ljust(gap * SECTOR, b'\0'),
            first,
            partition_table((qnx, gap, second_size)).ljust(gap * SECTOR, b'\0'),
            second,
        ]
    )
    used = 1 + first_size + 63 + 32 + second_size
    sectors = (used + BLOCK - 1) // BLOCK * BLOCK + 4096
    return image.ljust(sectors * SECTOR, b'\0'), [first_tree, second_tree]


def _whole_sectors(content):
    return content.ljust((len(content) + SECTOR - 1) // SECTOR * SECTOR, b'\0')
