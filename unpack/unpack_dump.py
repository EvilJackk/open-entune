"""Checks, joins and unpacks the full copy of a unit made by programs/src/dump.c.

  python unpack_dump.py <folder with the .prt files> <output folder> [--check] [--no-files]

  --check     only check the parts and write nothing, no output folder needed
  --no-files  make the images, but do not take the single files out of them

Output:
  <item>.img           one for every storage device
  <item>/              one file for every memory area, and the framebuffers as PNG
  files/<partition>/   the files of the main storage

THE COPY AND EVERYTHING MADE FROM IT IS PRIVATE: phone book, call list, places, serial numbers,
keys. Never publish it.
"""

import hashlib
import os
import re
import struct
import sys
import time
import zlib
from collections import namedtuple
from concurrent.futures import ProcessPoolExecutor
from itertools import repeat

try:
    from lz4.block import decompress as _lz4
except ImportError:
    _lz4 = None

PART = 16 << 20  # bytes of the unit in one .prt file
BLOCK = 65536  # a part is packed in blocks of this size
FILLER = b'\xef\xbe\xad\xde'  # stands for what could not be read

# The formats of dump.c.
# Start of a part: magic, item, part number, pass, length, number of blocks, address (low, high),
# clock, "last part" flag, number of unreadable places, 0
HEAD = struct.Struct('<8s16s10I')
# End of a part: magic, size without this end, unreadable places, MD5 of the content, of the file
TAIL = struct.Struct('<8sII16s16s')
# Start of a memory area: magic, kind, address, size, error, name
BOX = struct.Struct('<8sIIII40s')

# The framebuffers in memory, as the unit's own screen program maps them: 800 x 480, 4 bytes per
# pixel.
FRAMEBUFFERS = (
    0xB0000000,
    0xB0180000,
    0xB11C0000,
    0xB1340000,
    0xB14C0000,
    0xB1640000,
    0xB26A0000,
    0xB2820000,
)
SCREEN_WIDTH = 800
SCREEN_HEIGHT = 480


def lz4(data, size):
    if _lz4:
        return _lz4(data, uncompressed_size=size)
    return lz4_plain(data, size)


def lz4_plain(data, size):
    """Unpacks the LZ4 block format without any extra package."""
    out = bytearray()
    i = 0

    def length(short):
        """Lengths of 15 and more go on in the next bytes, as long as these are 255."""
        nonlocal i
        total = short
        if short == 15:
            while True:
                byte = data[i]
                i += 1
                total += byte
                if byte != 255:
                    break
        return total

    while True:
        token = data[i]
        i += 1
        count = length(token >> 4)
        out += data[i : i + count]
        i += count
        if i >= len(data):
            break
        distance = data[i] | data[i + 1] << 8
        i += 2
        count = length(token & 15) + 4
        if not 0 < distance <= len(out):
            raise ValueError('bad distance')
        start = len(out) - distance
        if distance >= count:
            out += out[start : start + count]
        else:
            # The copy overlaps its own output, so the last bytes repeat.
            out += (bytes(out[start:]) * (count // distance + 1))[:count]
    if len(out) != size:
        raise ValueError('wrong length')
    return bytes(out)


def unpack_blocks(data, length):
    """Unpacks the blocks between the head and the tail of a part."""
    out = bytearray()
    i = 0
    for start in range(0, length, BLOCK):
        size = min(BLOCK, length - start)
        (word,) = struct.unpack_from('<I', data, i)
        i += 4
        kind, packed_size = word >> 24, word & 0xFFFFFF
        packed = data[i : i + packed_size]
        i += packed_size
        if kind == 0:
            if packed_size != size:
                raise ValueError('block with a wrong size')
            out += packed
        elif kind == 1:
            out += lz4(packed, size)
        elif kind == 2:  # one word that fills the block
            out += packed * (size // 4)
        else:
            raise ValueError('block kind %d' % kind)
    if i != len(data) or len(out) != length:
        raise ValueError('wrong length')
    return bytes(out)


def read_part(path, want_data=True):
    """Returns (error or None, header as a dictionary, content)."""
    with open(path, 'rb') as f:
        data = f.read()
    if len(data) < HEAD.size + TAIL.size:
        return 'not complete', None, None
    magic, item, number, pass_, length, blocks, low, high, clock, last, bad, _ = HEAD.unpack_from(
        data
    )
    end_magic, size, _, content_md5, file_md5 = TAIL.unpack_from(data, len(data) - TAIL.size)
    if magic != b'ENTDUMP1' or end_magic != b'ENTDEND1' or size != len(data) - TAIL.size:
        return 'not complete', None, None
    header = {
        'item': item.rstrip(b'\0').decode('latin1'),
        'no': number,
        'pas': pass_,
        'len': length,
        'at': low | high << 32,
        'clock': clock,
        'last': last,
        'bad': bad,
        'md5': content_md5.hex(),
        'stored': len(data),
    }
    if hashlib.md5(data[:size]).digest() != file_md5:
        return 'damaged on the drive', header, None
    if length > PART or blocks != (length + BLOCK - 1) // BLOCK:
        return 'strange header', header, None
    try:
        content = unpack_blocks(data[HEAD.size : size], length)
    except Exception as e:
        return 'cannot be unpacked: %r' % e, header, None
    if hashlib.md5(content).digest() != content_md5:
        return 'content does not match its checksum', header, None
    return None, header, content if want_data else None


def unpack_part(path, image):
    """Checks a part and writes it to its position in the image, if one is given."""
    error, header, content = read_part(path)
    if not error and image:
        with open(image, 'r+b') as f:
            f.seek(header['at'])
            f.write(content)
    return path, error, header


# QNX6 file system, read only. Layout as in fs/qnx6 of the Linux kernel and QNX's own headers.

QNX6_MAGIC = b'\x22\x11\x19\x68'
FIRST_SUPERBLOCK = 0x2000
FIRST_BLOCK = 0x3000
HOLE = 0xFFFFFFFF  # pointer of a block that is not stored because it is empty
POINTERS = 16

FILE_TYPE = 0xF000
FOLDER = 0x4000
REGULAR_FILE = 0x8000
SYMBOLIC_LINK = 0xA000

# Tree of an inode or a table: size in bytes, 16 block pointers, number of levels in between
Tree = namedtuple('Tree', 'size pointers levels')
Superblock = namedtuple('Superblock', 'serial block_size block_count inodes long_names')
Inode = namedtuple('Inode', 'mode size mtime tree')


def make_crc_table():
    table = []
    for value in range(256):
        value <<= 24
        for _ in range(8):
            value = value << 1 ^ (0x04C11DB7 if value & 0x80000000 else 0)
        table.append(value & 0xFFFFFFFF)
    return table


CRC_TABLE = make_crc_table()


def crc32_msb(data):
    """CRC-32 with the highest bit first and 0 at the start."""
    crc = 0
    for byte in data:
        crc = (crc << 8) & 0xFFFFFFFF ^ CRC_TABLE[crc >> 24 ^ byte]
    return crc


class Qnx6:
    def __init__(self, f, start, size):
        """f is the image, start and size are those of the partition in bytes."""
        self.f = f
        self.start = start
        self.size = size
        self.notes = []  # problems with single files
        self.tables = {}  # recently used pointer blocks

        # Two superblocks take turns as snapshots. The one with the higher serial number is valid.
        first = self.read_superblock(FIRST_SUPERBLOCK)
        if first:
            second = self.read_superblock(first.block_count * first.block_size + FIRST_BLOCK)
        else:
            second = self.read_superblock(size - 0x1000)
        found = [(name, s) for name, s in (('first', first), ('second', second)) if s]
        if not found:
            raise ValueError('no valid QNX6 superblock')
        self.used, self.superblock = max(found, key=lambda pair: pair[1].serial)
        self.serials = [superblock.serial for _, superblock in found]
        self.block_size = self.superblock.block_size

    def read(self, offset, size):
        self.f.seek(self.start + offset)
        return self.f.read(size)

    def read_blocks(self, number, count=1):
        first = FIRST_BLOCK // self.block_size
        return self.read((number + first) * self.block_size, count * self.block_size)

    def read_superblock(self, offset):
        """Returns None if there is no valid one."""
        if offset < 0 or offset + 512 > self.size:
            return None
        data = self.read(offset, 512)
        if len(data) < 512 or data[:4] != QNX6_MAGIC:
            return None
        if struct.unpack_from('<I', data, 4)[0] != crc32_msb(data[8:512]):
            return None

        def tree(at):
            (size,) = struct.unpack_from('<Q', data, at)
            return Tree(size, struct.unpack_from('<16I', data, at + 8), data[at + 72])

        (serial,) = struct.unpack_from('<Q', data, 8)
        block_size, _, _, block_count = struct.unpack_from('<4I', data, 48)
        # Between the two trees is the one of the bitmap of used blocks, at 152.
        return Superblock(serial, block_size, block_count, tree(72), tree(232))

    def pointer_table(self, number):
        table = self.tables.get(number)
        if table is None:
            if len(self.tables) > 64:
                self.tables.clear()
            table = struct.unpack('<%dI' % (self.block_size // 4), self.read_blocks(number))
            self.tables[number] = table
        return table

    def find_block(self, tree, index):
        """Returns the number of a block of a tree, HOLE if it is not stored."""
        step = (self.block_size // 4) ** tree.levels  # blocks behind one pointer
        if index // step >= POINTERS:
            raise ValueError('file larger than its tree')
        pointers = tree.pointers
        for level in range(tree.levels + 1):
            number = pointers[index // step]
            if number == HOLE:
                return HOLE
            if number >= self.superblock.block_count:
                raise ValueError('pointer outside')
            if level < tree.levels:
                pointers = self.pointer_table(number)
                index %= step
                step //= self.block_size // 4
        return number

    def data(self, tree, start=0, length=None):
        """Returns the content of a tree, or a piece of it."""
        available = tree.size - start
        length = available if length is None else min(length, available)
        if tree.levels > 5:
            raise ValueError('too many levels')
        if length <= 0:
            return b''
        first = start // self.block_size
        end = (start + length + self.block_size - 1) // self.block_size
        runs = []  # [number of the first block, how many follow each other]
        for index in range(first, end):
            number = self.find_block(tree, index)
            if number != HOLE and runs and sum(runs[-1]) == number and runs[-1][0] != HOLE:
                runs[-1][1] += 1
            else:
                runs.append([number, 1])
        content = b''.join(
            bytes(count * self.block_size) if number == HOLE else self.read_blocks(number, count)
            for number, count in runs
        )
        offset = start % self.block_size
        return content[offset : offset + length]

    def inode(self, number):
        data = self.data(self.superblock.inodes, (number - 1) * 128, 128)
        if len(data) < 128:
            raise ValueError('inode %d outside' % number)
        size, _, _, _, mtime, _, _, mode, _ = struct.unpack_from('<Q6I2H', data)
        tree = Tree(size, struct.unpack_from('<16I', data, 36), data[100])
        return Inode(mode, size, mtime, tree)

    def list_folder(self, inode):
        """Yields (name, inode number) for everything in a folder."""
        data = self.data(inode.tree)
        for i in range(0, len(data) - 31, 32):
            number, length = struct.unpack_from('<IB', data, i)
            if not number or not length:
                continue
            if length <= 27:
                name = data[i + 5 : i + 5 + length]
            else:
                # Longer names have a block of their own.
                (index,) = struct.unpack_from('<I', data, i + 8)
                block = self.data(
                    self.superblock.long_names, index * self.block_size, self.block_size
                )
                (length,) = struct.unpack_from('<H', block)
                name = block[2 : 2 + min(length, 510)]
            name = name.split(b'\0')[0].decode('utf-8', 'replace')
            if name not in ('.', '..', ''):
                yield name, number

    def walk(self, number=1, path='', seen=None):
        """Yields (path, inode) for everything below a folder. Inode 1 is the root."""
        seen = set() if seen is None else seen
        if number in seen:
            return
        seen.add(number)
        try:
            entries = list(self.list_folder(self.inode(number)))
        except Exception as e:
            self.notes.append('folder %s: %s' % (path or '/', e))
            return
        for name, child in entries:
            child_path = path + '/' + name
            try:
                inode = self.inode(child)
            except Exception as e:
                self.notes.append('%s: %s' % (child_path, e))
                continue
            yield child_path, inode
            if inode.mode & FILE_TYPE == FOLDER:
                yield from self.walk(child, child_path, seen)


# Partitions and files

EXTENDED = (5, 15)  # types of a partition that holds a chain of others


def read_partition_table(f, sector):
    """Returns the four (type, start, count) of a table, in sectors. None if there is no table."""
    f.seek(sector * 512)
    data = f.read(512)
    if data[510:512] != b'\x55\xaa':
        return None
    table = []
    for at in range(446, 510, 16):
        start, count = struct.unpack_from('<2I', data, at + 8)
        table.append((data[at + 4], start, count))
    return table


def partitions(f, size):
    """Returns the (name as on the unit, start, length) of all partitions, in bytes."""
    found = []
    extended = None
    for kind, start, count in read_partition_table(f, 0) or []:
        if kind in EXTENDED:
            extended = start
        elif kind and count:
            found.append((kind, start, count))

    # Every table of the chain holds one partition and the position of the next table.
    sector = extended
    for _ in range(32):
        if sector is None or sector * 512 + 512 > size:
            break
        following = None
        for kind, start, count in (read_partition_table(f, sector) or [])[:2]:
            if kind in EXTENDED and count:
                following = extended + start
            elif kind and count:
                found.append((kind, sector + start, count))
        sector = following

    named = []
    seen = {}
    for kind, start, count in found:
        number = seen.get(kind, 0)
        seen[kind] = number + 1
        name = 't%d.%d' % (kind, number) if number else 't%d' % kind
        named.append((name, start * 512, count * 512))
    return named


def safe_path(path):
    """Replaces what Windows does not allow in file names."""
    names = [re.sub(r'[<>:"\\|?*\x00-\x1f]', '_', name) for name in path.strip('/').split('/')]
    return '/'.join(name.rstrip('. ') or '_' for name in names)


def extract_disk(image, out):
    """Takes the files out of all partitions of an image. Returns the lines of a report."""
    report = []
    size = os.path.getsize(image)
    with open(image, 'rb') as f:
        for name, start, length in partitions(f, size) or [('whole', 0, size)]:
            title = '%s: start %d, %d MB' % (name, start, length >> 20)
            try:
                file_system = Qnx6(f, start, min(length, size - start))
            except ValueError as e:
                report.append('%s: %s' % (title, e))
                continue
            result = extract_files(file_system, out, name)
            report.append(
                '%s, QNX6 with %d byte blocks, snapshots %s, %s used: %s'
                % (
                    title,
                    file_system.block_size,
                    file_system.serials,
                    file_system.used,
                    result,
                )
            )
            report += ['   ' + note for note in file_system.notes[:20]]
    return report


def extract_files(file_system, out, name):
    """Writes the files to the folder <name> and a list of them to <name>_list.txt."""
    folder = os.path.join(out, name)
    os.makedirs(folder, exist_ok=True)
    files = links = total = lost = 0
    lines = []
    for path, inode in file_system.walk():
        date = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(inode.mtime))
        line = '%06o %10d %s %s' % (inode.mode, inode.size, date, path)
        target = os.path.join(folder, safe_path(path))
        kind = inode.mode & FILE_TYPE
        try:
            if kind == FOLDER:
                os.makedirs(target, exist_ok=True)
            elif kind == REGULAR_FILE:
                extract_file(file_system, inode, target)
                files += 1
                total += inode.size
            elif kind == SYMBOLIC_LINK:
                links += 1
                line += ' -> ' + file_system.data(inode.tree).split(b'\0')[0].decode('latin1')
        except Exception as e:
            lost += 1
            file_system.notes.append('%s: %s' % (path, e))
        lines.append(line)
    write_lines(os.path.join(out, name + '_list.txt'), lines)
    return '%d files with %d MB, %d links, %d not readable' % (files, total >> 20, links, lost)


def extract_file(file_system, inode, target):
    os.makedirs(os.path.dirname(target), exist_ok=True)
    step = 4 << 20
    with open(target, 'wb') as f:
        for start in range(0, inode.size, step):
            f.write(file_system.data(inode.tree, start, step))


def write_lines(path, lines):
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


# Memory areas


def write_png(path, width, height, bgra):
    rows = bytearray()
    for start in range(0, width * height * 4, width * 4):
        row = bytes(bgra[start : start + width * 4])
        rgb = bytearray(3 * width)
        rgb[0::3] = row[2::4]
        rgb[1::3] = row[1::4]
        rgb[2::3] = row[0::4]
        rows += b'\0' + rgb

    def chunk(kind, data):
        checksum = zlib.crc32(kind + data)
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', checksum)

    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n')
        f.write(chunk(b'IHDR', struct.pack('>2I5B', width, height, 8, 2, 0, 0, 0)))
        f.write(chunk(b'IDAT', zlib.compress(bytes(rows), 6)))
        f.write(chunk(b'IEND', b''))


def write_framebuffers(out, address, data):
    """Writes the framebuffers in a memory area as pictures, unless they are empty."""
    size = SCREEN_WIDTH * SCREEN_HEIGHT * 4
    for framebuffer in FRAMEBUFFERS:
        start = framebuffer - address
        if start < 0 or start + size > len(data):
            continue
        pixels = data[start : start + size]
        if any(pixels):
            path = os.path.join(out, 'layer_%08x.png' % framebuffer)
            write_png(path, SCREEN_WIDTH, SCREEN_HEIGHT, pixels)


def extract_box(data, out):
    """Writes the memory areas of an item, and a list of them. Returns a line for the report."""
    os.makedirs(out, exist_ok=True)
    saved = missing = 0
    lines = []
    i = 0
    while i + BOX.size <= len(data):
        magic, kind, address, size, error, name = BOX.unpack_from(data, i)
        i += BOX.size
        if magic != b'ENTBOX01':
            lines.append('lost the thread at %d' % i)
            break
        content = data[i : i + size]
        i += size
        kind = chr(kind)
        name = name.split(b'\0')[0].decode('latin1')
        if error:
            error -= error >> 31 << 32  # it is a signed number
            lines.append('%s %s %x: missing (%d)' % (kind, name, address, error))
            missing += 1
            continue
        if kind == 'S':
            # Shared memory has a name and no address. The field holds its real size instead.
            content = content[:address]
            file_name = 'shm_' + safe_path(name).replace('/', '_') + '.bin'
        else:
            file_name = '%s_%08x.bin' % (name, address)
        with open(os.path.join(out, file_name), 'wb') as f:
            f.write(content)
        saved += 1
        lines.append('%s %s %x %d bytes -> %s' % (kind, name, address, len(content), file_name))
        if kind == 'P':  # physical memory
            write_framebuffers(out, address, content)
    write_lines(os.path.join(out, 'contents.txt'), lines)
    return '%d memory areas saved, %d missing' % (saved, missing)


# The whole copy


def check_parts(pool, folder, names):
    """Checks all files. Returns {(item, number): (path, header)} and the bad (name, error)."""
    good = {}
    bad = []
    paths = [os.path.join(folder, name) for name in names]
    for path, error, header in pool.map(unpack_part, paths, repeat(None), chunksize=4):
        if error:
            bad.append((os.path.basename(path), error))
            continue
        key = (header['item'], header['no'])
        # A part can be there several times. The copy of the latest pass counts.
        if key not in good or good[key][1]['pas'] < header['pas']:
            good[key] = (path, header)
    return good, bad


def report_bad_parts(good, bad):
    """Returns True if there is another, good copy of all of them."""
    complete = True
    for name, error in bad:
        item, number, _ = name[:-4].rsplit('_', 2)
        if (item, int(number)) in good:
            print('%s: %s, another copy of this part is good' % (name, error))
        else:
            print('%s: %s  <-- MISSING PART' % (name, error))
            complete = False
    return complete


def report_item(item, parts, gaps):
    """Prints a summary of an item. Returns True if it is complete."""
    headers = [header for _, header in parts.values()]
    unreadable = sum(header['bad'] for header in headers)
    print(
        '%s: %d parts, %d MB, stored %d MB, %d copied a second time, %d unreadable places%s'
        % (
            item,
            len(parts),
            image_size(parts) >> 20,
            sum(header['stored'] for header in headers) >> 20,
            sum(header['pas'] > 1 for header in headers),
            unreadable,
            ', MISSING PARTS %s' % gaps if gaps else '',
        )
    )
    _, end = parts[max(parts)]
    if end['len'] == PART and not end['last']:
        print('   the last part is a full one: the end may be missing')
        return False
    return not gaps and not unreadable


def image_size(parts):
    return max(header['at'] + header['len'] for _, header in parts.values())


def join_image(pool, parts, gaps, image):
    """Writes the image of a storage device. Returns True if all parts could be written."""
    with open(image, 'wb') as f:
        f.truncate(image_size(parts))
        for number in gaps:  # filled with a mark, so that nobody takes them for empty space
            f.seek(number * PART)
            f.write(FILLER * (PART // 4))
    complete = True
    paths = [path for path, _ in parts.values()]
    for path, error, _ in pool.map(unpack_part, paths, repeat(image), chunksize=2):
        if error:
            print('   ', path, error)
            complete = False
    return complete


def main(folder, out, check=False, files=True, workers=None):
    """Returns True if the copy has no gaps."""
    names = sorted(n for n in os.listdir(folder) if re.fullmatch(r'\w+_\d{4}_\d+\.prt', n))
    if not names:
        print('no parts in', folder)
        return False
    if not check:
        os.makedirs(out, exist_ok=True)
    with ProcessPoolExecutor(workers or min(12, os.cpu_count() or 4)) as pool:
        good, bad = check_parts(pool, folder, names)
        complete = report_bad_parts(good, bad)
        items = {}
        for (item, number), part in good.items():
            items.setdefault(item, {})[number] = part
        for item, parts in sorted(items.items()):
            gaps = [number for number in range(max(parts)) if number not in parts]
            if not report_item(item, parts, gaps):
                complete = False
            if check:
                continue
            # Only an item with memory areas marks its last part.
            if any(header['last'] for _, header in parts.values()):
                if not gaps:
                    data = b''.join(read_part(path)[2] for _, (path, _) in sorted(parts.items()))
                    print('  ', extract_box(data, os.path.join(out, item)))
                continue
            image = os.path.join(out, item + '.img')
            if not join_image(pool, parts, gaps, image):
                complete = False
            if files and item == 'disk':
                for line in extract_disk(image, os.path.join(out, 'files')):
                    print('  ', line)
    if not os.path.exists(os.path.join(folder, 'all_done')):
        print('The copy program did not reach its end: there is no all_done')
        complete = False
    if complete:
        print('RESULT: complete and correct')
    else:
        print(
            'RESULT: NOT COMPLETE, see above. On the drive delete the bad .prt files, '
            'copy/all_done and started*.txt, then plug it into the truck again: '
            'only what is missing is copied'
        )
    print('Reminder: this copy is private. Do not publish it.')
    return complete


if __name__ == '__main__':
    options = [a for a in sys.argv[1:] if a.startswith('--')]
    folders = [a for a in sys.argv[1:] if not a.startswith('--')]
    only_check = '--check' in options
    if not folders or (len(folders) < 2 and not only_check):
        print(__doc__)
        sys.exit(2)
    target = folders[1] if len(folders) > 1 else '.'
    sys.exit(0 if main(folders[0], target, only_check, '--no-files' not in options) else 1)
