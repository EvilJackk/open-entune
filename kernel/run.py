"""Boots the unit's own QNX 6.5 kernel in QEMU and runs a shell script in it.

    python run.py [small|full] [seconds] [script] [QEMU options...]

small  a shell and a few tools (default)
full   every file of the unit that we have, and the programs from programs/out

Without a script it lists files and processes. The output of the unit goes to the console and to
logs/boot.log. The other scripts here use this file as a module.

Settings come from environment variables:
    CPUS     number of processors, 1 or 2 (default 2)
    RAM      memory of the unit in MB (default 512)
    PORT     TCP port of the QEMU monitor (default 3370)
    SHOW     QEMU display, for example gtk (default none)
    TAG      added to the name of the output folder and of the log, so that runs do not collide
    REPLACE  files of the unit to swap: "path=file path=file ..."
    FLASH    contents of the 4 MB flash chip (default: empty)
    LOG      switches kinds of messages on in the unit's own log, as a hex number"""

import os
import pathlib
import socket
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path[:0] = [str(REPO), str(REPO / 'programs')]
import fixdata
import mkimage
from build import compile_c, zig
from entune_config import need
from guestmem import GuestMemory

sys.stdout.reconfigure(errors='replace')

FIRMWARE = pathlib.Path(need('firmware'))
UNIT_FILES = pathlib.Path(need('unit_files'))
UNIT_BOOT = pathlib.Path(need('unit_boot'))
QEMU = need('qemu')

TAG = os.environ.get('TAG', '')
CPUS = int(os.environ.get('CPUS', '2'))
PORT = int(os.environ.get('PORT', '3370'))
RAM = int(os.environ.get('RAM', '512'))
REPLACE = dict(entry.split('=') for entry in os.environ.get('REPLACE', '').split())

OUT = HERE / ('out' + TAG)
LOGS = HERE / 'logs'
OUT.mkdir(exist_ok=True)
LOGS.mkdir(exist_ok=True)

SCRIPT_PATH = 'proc/boot/test.sh'
SHELL_ENV = [
    'PATH=:/proc/boot:/bin:/usr/bin',
    'LD_LIBRARY_PATH=:/proc/boot:/lib:/usr/lib:/lib/dll:/fs/sd0',
]
SMALL_SET = ['libc.so.3', 'uname', 'ls', 'cat', 'ksh', 'pidin', 'sleep']
OWN_PROGRAMS = [
    'entcheck',
    'writetest',
    'notify',
    'guide',
    'menu',
    'fakestart',
    'unitwrite',
    'convcheck',
    'files.txt',
]
DEFAULT_SCRIPT = 'uname -a; ls -l /proc/boot; pidin\n'

# Physical address of the unit's own message log
UNIT_LOG = 0x9FE20020


def build_startup():
    """Compiles src/ into startup.elf, the program that prepares the board and enters the kernel."""
    objects = []
    for source in ('start.S', 'callouts.S', 'startup.c'):
        output = OUT / (source + '.o')
        flags = ['-fno-builtin', '-DRAM_MB=%d' % RAM, '-DCPUS=%d' % CPUS]
        compile_c(HERE / 'src' / source, output, *flags)
        objects.append(output)
    zig('ld.lld', '-T', HERE / 'src/startup.ld', '-o', OUT / 'startup.elf', *objects)


def program_file(path, source):
    """An entry for mkimage.build(): the file source, as an executable at this path."""
    return path, source.read_bytes(), 0o755


def script_file(text):
    return SCRIPT_PATH, text.replace('\r', '').encode(), 0o755


def boot_files(names):
    """Single files from /proc/boot of the unit."""
    found = []
    for name in names:
        for folder in (FIRMWARE / 'proc/boot', UNIT_BOOT):
            if (folder / name).is_file():
                found.append(program_file('proc/boot/' + name, folder / name))
                break
        else:
            raise SystemExit('missing ' + name)
    return found


def all_files():
    """Every file of the unit that we have, at its own path, except the ones in REPLACE."""
    sources = {}
    for file in UNIT_BOOT.iterdir():
        if file.is_file() and not file.name.startswith('procnto'):
            sources['proc/boot/' + file.name] = file
    for file in FIRMWARE.rglob('*'):
        if file.is_file():
            sources[file.relative_to(FIRMWARE).as_posix()] = file
    # the unit's main disk, mounted at /
    for folder in (UNIT_FILES / 'files', UNIT_FILES / 'tree'):
        for file in folder.rglob('*'):
            path = file.relative_to(folder).as_posix()
            if file.is_file() and not path.startswith('etc/ssh') and path != 'usr/lib/ldqnx.so.2':
                sources.setdefault(path, file)
    return [
        program_file(path, source)
        for path, source in sorted(sources.items())
        if path not in REPLACE
    ]


def replacement_files():
    return [program_file(path, HERE / source) for path, source in REPLACE.items()]


def guest_programs():
    """The programs that buildapp.py made from guest/*.c."""
    return [
        program_file('guest/' + file.name, file)
        for file in (HERE / 'guest').iterdir()
        if file.is_file() and not file.suffix
    ]


def write_image(files, boot_script):
    """Writes image.bin with the unit's kernel and these files. Returns its size."""
    kernel, _ = fixdata.clean((UNIT_BOOT / 'procnto-smp-instr').read_bytes())
    links = [('usr/lib/ldqnx.so.2', '/proc/boot/libc.so.3')]
    image = mkimage.build(kernel, files, links, boot_script)
    (OUT / 'image.bin').write_bytes(image)
    return len(image)


def run_shell_script():
    """Boot script that runs the file from script_file()."""
    return mkimage.run_command(['ksh', '/' + SCRIPT_PATH], SHELL_ENV)


def qemu_path(path):
    return str(path).replace('\\', '/')


def flash_contents():
    """The file that stands for the unit's 4 MB flash chip. Empty if there is no copy of a chip."""
    file = pathlib.Path(os.environ.get('FLASH', OUT / 'flash.bin'))
    if not file.exists():
        file.write_bytes(b'\xff' * (4 << 20))
    return file


def qemu_command(options=()):
    loader = 'loader,file=%s,addr=%#x,force-raw=on'
    return [
        QEMU,
        *('-M', 'vexpress-a15,secure=off,virtualization=off'),
        *('-smp', str(CPUS)),
        *('-m', str(RAM)),
        *('-display', os.environ.get('SHOW', 'none')),
        *('-monitor', 'tcp:127.0.0.1:%d,server=on,wait=off' % PORT),
        *('-serial', 'stdio'),
        *('-kernel', str(OUT / 'startup.elf')),
        *('-device', loader % (qemu_path(OUT / 'image.bin'), 0x80010000)),
        *('-device', loader % (qemu_path(flash_contents()), 0x15C00000)),
        *options,
    ]


def monitor(command, wait=1.0):
    """Sends a command to the QEMU monitor. Returns what it prints until it is silent."""
    answer = b''
    with socket.create_connection(('127.0.0.1', PORT), 3) as connection:
        connection.settimeout(wait)
        connection.sendall(command.encode() + b'\n')
        try:
            while True:
                answer += connection.recv(65536)
        except OSError:
            pass
    return answer.decode('latin1')


def switch_unit_log_on(memory, kinds):
    """Switches these kinds of messages on in the unit's own log. Has to be repeated all the time,
    because the unit's start-up code resets the switches."""
    memory.write(UNIT_LOG + 0x54, kinds.to_bytes(4, 'little') * 3)
    memory.write(UNIT_LOG + 0x37, b'\1')


def keep_unit_log_on(qemu, kinds):
    time.sleep(1.5)
    memory = GuestMemory(qemu.pid, RAM)
    while qemu.poll() is None:
        try:
            switch_unit_log_on(memory, kinds)
        except OSError:
            return
        time.sleep(0.02)


def boot(seconds, options=()):
    """Runs QEMU for this time. Returns what the unit printed."""
    qemu = subprocess.Popen(
        qemu_command(options),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if os.environ.get('LOG'):
        kinds = int(os.environ['LOG'], 16)
        threading.Thread(target=keep_unit_log_on, args=(qemu, kinds), daemon=True).start()
    try:
        output, _ = qemu.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        if RAM >= 512:  # then the unit's own message log is in memory
            monitor('pmemsave 0x9fe00000 0x200000 "%s"' % qemu_path(OUT / 'log_memory.bin'))
        qemu.kill()
        output, _ = qemu.communicate()
    (LOGS / (TAG + 'boot.log')).write_bytes(output)
    return output.decode('latin1')


def main():
    args = sys.argv[1:]
    kind = args[0] if args else 'small'
    seconds = float(args[1]) if len(args) > 1 else 8
    script = pathlib.Path(args[2]).read_text() if len(args) > 2 else DEFAULT_SCRIPT

    build_startup()
    boot_script = mkimage.show_message('Hello from the boot script\n') + run_shell_script()
    print('swapped files:', os.environ.get('REPLACE') or "none (all programs are the unit's own)")
    start = time.time()
    if kind == 'full':
        files = all_files()
    else:
        files = boot_files(SMALL_SET)
    files.append(script_file(script))
    files += guest_programs()
    if kind == 'full':
        files += [program_file('guest/' + n, REPO / 'programs/out' / n) for n in OWN_PROGRAMS]
        files += replacement_files()
    size = write_image(files, boot_script)
    print('image bytes', size, 'built in %.1f s' % (time.time() - start))
    print(boot(seconds, args[3:]))


if __name__ == '__main__':
    main()
