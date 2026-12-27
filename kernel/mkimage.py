"""Builds a QNX 6 image file system (IFS) in memory: build() for the image, and run_command() and
show_message() for the records of its boot script."""

import struct

# The kernel must be loaded at 0x80028000, and startup.c expects the image at 0x80010000.
KERNEL_OFFSET = 0x18000
KERNEL_PATH = 'proc/boot/procnto-smp-instr'
SCRIPT_PATH = 'proc/boot/.script'

HEADER_SIZE = 0x5C
FILE_TIME = 1700000000
# Inode flags of the kernel: already placed for its address, and the program that boots
PROCESSED_BOOT_PROGRAM = 0xA0000000

FOLDER_MODE = 0o40755
FILE_MODE = 0o100000
LINK_MODE = 0o120777


def align(number, step):
    return (number + step - 1) & ~(step - 1)


def cstring(text):
    return text.encode() + b'\0'


def script_record(kind, body):
    size = align(4 + len(body), 4)
    return (struct.pack('<HBB', size, kind, 0) + body).ljust(size, b'\0')


def run_command(argv, env, priority=10):
    """Boot script record: run a program and wait for its end."""
    body = bytes([0xFF, 0, 0, 0, 0, priority, len(argv), len(env)])
    return script_record(0, body + b''.join(cstring(text) for text in [argv[0], *argv, *env]))


def show_message(text):
    """Boot script record: print a text."""
    return script_record(3, cstring(text))


def parent_folders(paths):
    folders = set()
    for path in paths:
        parts = path.split('/')[:-1]
        for count in range(1, len(parts) + 1):
            folders.add('/'.join(parts[:count]))
    return sorted(folders)


def directory_entry(inode, mode, body):
    size = align(24 + len(body), 4)
    entry = struct.pack('<HHIIIII', size, 0, inode, mode, 0, 0, FILE_TIME) + body
    return entry.ljust(size, b'\0')


def make_directory(folders, files, links, offsets):
    """The directory of the image. files: list of (path, data, mode), offsets: path -> position."""
    entries = []
    for folder in ['', *folders]:
        entries.append(directory_entry(len(entries) + 1, FOLDER_MODE, cstring(folder)))
    for path, data, mode in files:
        inode = len(entries) + 1
        if path == KERNEL_PATH:
            inode |= PROCESSED_BOOT_PROGRAM
        body = struct.pack('<II', offsets.get(path, 0), len(data)) + cstring(path)
        entries.append(directory_entry(inode, FILE_MODE | mode, body))
    for path, target in links:
        body = struct.pack('<HH', len(path) + 1, len(target)) + cstring(path) + cstring(target)
        entries.append(directory_entry(len(entries) + 1, LINK_MODE, body))
    return b''.join(entries) + b'\0' * 4


def place_files(files, start):
    """Positions for all files: small ones in front of the kernel, the rest behind it."""
    offsets = {KERNEL_PATH: KERNEL_OFFSET}
    kernel_size = len(files[0][1])
    position = start
    for path, data, _ in files[1:]:
        if position <= KERNEL_OFFSET < position + len(data):
            position = align(KERNEL_OFFSET + kernel_size, 4096)
        offsets[path] = position
        position = align(position + len(data), 4096)
        if path == SCRIPT_PATH and position > KERNEL_OFFSET:
            raise SystemExit('directory too big for the gap in front of the kernel')
    return offsets


def make_header(total_size, directory_size, kernel_inode):
    return (
        struct.pack('<7sB', b'imagefs', 4)
        + struct.pack('<III', total_size, HEADER_SIZE + directory_size, HEADER_SIZE)
        + struct.pack('<4I', kernel_inode | PROCESSED_BOOT_PROGRAM, 0, 0, 0)
        + struct.pack('<II', kernel_inode + 1, 0)  # the boot script
        # spare words. startup.c takes the position of the kernel from the first one.
        + struct.pack('<10I', KERNEL_OFFSET, *[0] * 9)
        + struct.pack('<II', 0, 0)
    )


def build(kernel, files, links, script):
    """Returns the image.

    files: list of (path, data, mode)
    links: list of (path, target)
    script: records of the boot script"""
    folders = parent_folders(
        [KERNEL_PATH] + [path for path, _, _ in files] + [path for path, _ in links]
    )
    files = [(KERNEL_PATH, kernel, 0o755), (SCRIPT_PATH, script + b'\0' * 4, 0o644), *files]
    # The size of the directory does not depend on the positions.
    directory_size = len(make_directory(folders, files, links, {}))
    offsets = place_files(files, align(HEADER_SIZE + directory_size, 4096))
    directory = make_directory(folders, files, links, offsets)
    end = max(offsets[path] + len(data) for path, data, _ in files)
    total_size = align(end, 4096) + 4096
    kernel_inode = len(folders) + 2  # the folders and the root come first

    image = bytearray(total_size)
    header = make_header(total_size, directory_size, kernel_inode)
    image[: HEADER_SIZE + directory_size] = header + directory
    for path, data, _ in files:
        image[offsets[path] : offsets[path] + len(data)] = data
    # The last word makes the sum of all words 0.
    checksum = -sum(struct.unpack('<%dI' % (total_size // 4), image)) & 0xFFFFFFFF
    struct.pack_into('<I', image, total_size - 4, checksum)
    return bytes(image)
