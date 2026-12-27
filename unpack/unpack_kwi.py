"""Unpacks the system image in a firmware file of the unit (*.kwi, from your own map card or
update USB drive).

  python unpack_kwi.py <file.kwi> <empty output folder>   write the files, the .kwi is not changed
  python unpack_kwi.py <file.kwi> <folder> --check        compare with files that are there already

The .kwi holds one plain QNX image file system ("imagefs"). Its directory gives the name, position
and size of every file. The result is the folder for "firmware" in entune.ini. The files belong to
Toyota and its suppliers: keep them to yourself.
"""

import mmap
import os
import struct
import sys

SIGNATURE = b'imagefs'


def read_directory(data, base):
    """Yields (kind, path, value) for every entry of the image at base.

    value is (offset in the image, size) for a file, the target for a link, None for a folder.
    """
    _, _, _, directory_end, directory_start = struct.unpack_from('<7sBIII', data, base)
    position = base + directory_start
    while position < base + directory_end:
        size, _, _, mode, _, _, _ = struct.unpack_from('<HHIIIII', data, position)
        if size == 0:
            break
        body = data[position + 24 : position + size]
        file_type = mode & 0xF000
        if file_type == 0x8000:
            yield 'file', c_string(body[8:]), struct.unpack_from('<II', body)
        elif file_type == 0xA000:
            start, length = struct.unpack_from('<HH', body)
            target = body[4 + start : 4 + start + length].rstrip(b'\0').decode()
            yield 'link', c_string(body[4:]), target
        elif file_type == 0x4000:
            yield 'folder', c_string(body), None
        position += size


def c_string(data):
    return data.split(b'\0')[0].decode()


def count_files(data, base):
    """Counts the files that lie inside the data. Returns 0 if there is no image at base."""
    count = 0
    try:
        for kind, _, value in read_directory(data, base):
            if kind == 'file' and base + sum(value) <= len(data):
                count += 1
    except (struct.error, UnicodeDecodeError):
        return 0
    return count


def find_image(data):
    """Returns the number of files and the position of the image.

    The signature may also appear as text in another place. The image with the most files wins.
    """
    best = (0, -1)
    base = data.find(SIGNATURE)
    while base >= 0:
        best = max(best, (count_files(data, base), base))
        base = data.find(SIGNATURE, base + 1)
    return best


def output_path(root, name):
    path = os.path.realpath(os.path.join(root, name))
    if path != root and not path.startswith(root + os.sep):
        sys.exit('strange name in the image: ' + name)
    return path


def is_same(path, content):
    if not os.path.exists(path):
        return False
    with open(path, 'rb') as f:
        return f.read() == content


def main(kwi, folder, check):
    with open(kwi, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        count, base = find_image(data)
        if not count:
            sys.exit('no image file system found in ' + kwi)
        root = os.path.realpath(folder)
        if not check and os.path.isdir(root) and os.listdir(root):
            sys.exit('the output folder is not empty')
        files = same = links = 0
        for kind, name, value in read_directory(data, base):
            path = output_path(root, name)
            if kind == 'folder' and not check:
                os.makedirs(path, exist_ok=True)
            elif kind == 'link':
                links += 1
            elif kind == 'file':
                files += 1
                offset, size = value
                content = data[base + offset : base + offset + size]
                if check:
                    same += is_same(path, content)
                else:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, 'wb') as out:
                        out.write(content)

    print('image at %#x, %d files' % (base, files), end='')
    if check:
        print(', %d the same, %d different or missing' % (same, files - same))
    else:
        print(' written to ' + folder)
    if links:
        print(
            '%d links (short library names such as libc.so) are left out, nothing here needs them'
            % links
        )
    if check and same != files:
        sys.exit(1)


if __name__ == '__main__':
    arguments = [a for a in sys.argv[1:] if a != '--check']
    if len(arguments) != 2:
        sys.exit(__doc__)
    main(arguments[0], arguments[1], '--check' in sys.argv)
