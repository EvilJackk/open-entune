"""Builds the programs for the head unit and the list of its known-good system files.

    python build.py

Everything goes to out/: one program for each entry of PROGRAMS, and files.txt with the size and
SHA-256 of every file in the unpacked firmware (version 0141)."""

import hashlib
import os
import re
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from elf import Elf
from entune_config import need

FIRMWARE = need('firmware')
ZIG = need('zig')
CFLAGS = [
    '-target',
    'arm-freestanding-eabi',
    '-mcpu=cortex_a15',
    '-marm',
    '-mfloat-abi=soft',
    '-O2',
    '-ffreestanding',
    '-fno-pic',
    '-fno-stack-protector',
    '-fno-sanitize=undefined',
    '-fno-unwind-tables',
    '-fno-asynchronous-unwind-tables',
    '-fomit-frame-pointer',
]
# The unit's kernel repairs every read at an odd address as a small fault, which made packing in
# dump 70 times slower. The later -mcpu replaces the one in CFLAGS.
STRICT_ALIGN = ['-mcpu=cortex_a15+strict_align']
LINK_FLAGS = [
    '-e',
    '_start',
    '--image-base=0x100000',
    '--dynamic-linker=/usr/lib/ldqnx.so.2',
    '--hash-style=sysv',
    '--no-rosegment',
    '--build-id=none',
    '--no-eh-frame-hdr',
    '-z',
    'norelro',
    '-z',
    'nognustack',
    '-z',
    'max-page-size=4096',
    '--strip-all',
]
ELF_FLAGS = 0x5000002  # the header flags of the unit's own programs

LIBC = ['libc.so.3']
# The same libraries in the same order as in the unit's own TimerEntryDrv.
MESSAGES = ['libacua.so', 'libmq.so.1', 'libcpp.so.4', 'libc.so.3']
PROGRAMS = {
    'src/entcheck.c': LIBC,
    'src/writetest.c': LIBC,
    'src/bootcopy.c': LIBC,
    'src/screenshot.c': LIBC,
    'src/notify.c': MESSAGES,
    'src/guide.c': MESSAGES,
    'src/menu.c': MESSAGES,
    'src/dump.c': MESSAGES,
    'src/install.c': MESSAGES,
    'src/toolbox.c': MESSAGES,
    # only for the PC tests
    'testsrc/fakestart.c': MESSAGES,
    'testsrc/convcheck.c': ['libstrCode.so', 'libcpp.so.4', 'libc.so.3'],
    'testsrc/unitwrite.c': MESSAGES,
}


def zig(*args):
    subprocess.run([ZIG, *args], check=True)


def compile_c(source, output, *flags):
    zig('cc', *CFLAGS, *flags, '-c', source, '-o', output)


def source_with_headers(path):
    """The text of a C file and of all headers it includes, also indirectly."""
    with open(path) as f:
        text = f.read()
    for header in re.findall(r'^#include "(.+)"', text, re.M):
        text += source_with_headers(os.path.join(os.path.dirname(path), header))
    return text


def library_functions(source):
    """The functions a program needs from the unit's libraries: declared with extern, and called."""
    text = re.sub(r'/\*.*?\*/', '', source_with_headers(source), flags=re.S)
    declared = set(re.findall(r'^extern .*?(\w+)\(', text, re.M))
    code = re.sub(r'^extern .*', '', text, flags=re.M)
    used = declared & set(re.findall(r'(\w+)\(', code))
    return sorted(used | {'_init_libc', 'exit'})  # these two are called by start.S


def library_path(library):
    folder = '/proc/boot/' if library == 'libc.so.3' else '/fs/sd0/'
    return FIRMWARE + folder + library


def make_stub_libraries(functions, libraries, folder):
    """Makes an empty library with only function names for each library of the unit.

    Stops if a function does not exist in any of the real ones."""
    exports = {library: Elf(library_path(library)).exports() for library in libraries}
    functions_of = {library: [] for library in libraries}
    for function in functions:
        found_in = [library for library in libraries if function in exports[library]]
        if not found_in:
            sys.exit('%s is in none of the libraries %s' % (function, ' '.join(libraries)))
        functions_of[found_in[-1]].append(function)

    stubs = []
    stub_source = os.path.join(folder, 'stub.c')
    stub_object = os.path.join(folder, 'stub.o')
    for number, library in enumerate(libraries):
        names = functions_of[library] or ['unused_%d' % number]
        with open(stub_source, 'w') as f:
            f.writelines('void %s(void){}\n' % name for name in names)
        compile_c(stub_source, stub_object, '-fno-builtin', '-w')
        stub = os.path.join(folder, 'stub%d.so' % number)
        zig('ld.lld', '-shared', '-soname', library, '--hash-style=sysv', stub_object, '-o', stub)
        stubs.append(stub)
    return stubs


def link(objects, stubs, program):
    zig('ld.lld', *objects, *stubs, '-o', program, *LINK_FLAGS)
    with open(program, 'r+b') as f:
        f.seek(0x24)
        f.write(struct.pack('<I', ELF_FLAGS))


def build_program(source, libraries, program, folder, *flags):
    """Compiles one C file and links it as a program for the unit. Other output goes to folder."""
    main_object = os.path.join(folder, os.path.basename(program) + '.o')
    start_object = os.path.join(folder, 'start.o')
    compile_c(source, main_object, '-Wall', '-Wextra', *flags)
    compile_c(os.path.join(HERE, 'src', 'start.S'), start_object)
    stubs = make_stub_libraries(library_functions(source), libraries, folder)
    link([start_object, main_object], stubs, program)
    needed = Elf(program).needed
    if needed != list(libraries):
        sys.exit('%s needs %s instead of %s' % (program, needed, libraries))
    print('%-10s %6d bytes' % (os.path.basename(program), os.path.getsize(program)))


def write_file_list(output):
    """One line per file of the firmware: SHA-256, size and path, sorted by path."""
    lines = {}
    for folder, _, names in os.walk(FIRMWARE):
        for name in names:
            path = os.path.join(folder, name)
            with open(path, 'rb') as f:
                data = f.read()
            unit_path = '/' + os.path.relpath(path, FIRMWARE).replace('\\', '/')
            digest = hashlib.sha256(data).hexdigest()
            lines[unit_path] = '%s %d %s\n' % (digest, len(data), unit_path)
    with open(output, 'w', newline='\n') as f:
        f.writelines(lines[path] for path in sorted(lines))
    print('%-10s %6d files' % (os.path.basename(output), len(lines)))


def main():
    os.chdir(HERE)
    os.makedirs('out', exist_ok=True)
    for source, libraries in PROGRAMS.items():
        name = os.path.splitext(os.path.basename(source))[0]
        flags = STRICT_ALIGN if name in ('dump', 'screenshot') else []
        build_program(source, libraries, 'out/' + name, 'out', *flags)
    write_file_list('out/files.txt')


if __name__ == '__main__':
    main()
