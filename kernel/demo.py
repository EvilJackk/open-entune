"""Shows everything the emulated unit can do so far, in about two and a half minutes.

python demo.py          pictures and logs go to out_demo and logs
python demo.py window   the same with a PC window, which stays open until you close it"""

import os
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
OWN_PROGRAMS = HERE.parent / 'programs/out'

# Files of the unit that are swapped. The two patched ones answer for chips that QEMU does not have.
REPLACE = {
    'proc/boot/shutdown': 'tests/fake_shutdown.sh',
    'fs/sd0/taskmgr.exe': 'guest/patched/taskmgr.exe',
    'fs/sd0/peripheral.exe': 'guest/patched/peripheral.exe',
}
# pclink.py, run.py and the scripts below read these.
os.environ.update(
    TAG='_demo',
    PORT='3396',
    REPLACE=' '.join('%s=%s' % entry for entry in REPLACE.items()),
)
import run
from pclink import Unit

PREPARE = [
    ['patch_taskmgr.py'],
    ['patch_peripheral.py'],
    ['buildapp.py', 'guest/pclink.c'],
    ['buildapp.py', 'guest/pcscreen.c'],
    ['buildapp.py', 'guest/speed.c'],
]

BOOT_SEQUENCE_SECONDS = 45
# The kinds of messages in the unit's own log that report the boot steps
START_MESSAGES = 0x8282


def title(text):
    print('\n== ' + text)


def show_kernel(unit):
    title(
        "the unit's own kernel with 2 processors, ready %.1f s after switching on "
        '(180 MB of files included)' % unit.boot_seconds
    )
    print(unit.run('uname -a; pidin info'))


def copy_and_start_program(unit):
    title('copy a program from the PC into the running unit and start it')
    print(unit.push('guest/speed', '/dev/shmem/speed'), 'bytes')
    print(unit.run('/dev/shmem/speed'))


def use_message_library(unit):
    title("the unit's message library with real shared memory")
    for name in ('fakestart', 'entcheck', 'files.txt'):
        unit.push(OWN_PROGRAMS / name, '/dev/shmem/' + name)
    count_and_clean = 'ls /tmp/SHM | wc -l; rm -f /tmp/SHM/* /dev/shmem/ARTMSG*'
    print(unit.run('/dev/shmem/fakestart; ' + count_and_clean))


def check_files(unit):
    title('our file checker, 430 files of the unit')
    start = time.time()
    check = '/dev/shmem/entcheck /dev/shmem/files.txt /dev/shmem/report.txt'
    report = unit.run(check + '; grep -v ^OK /dev/shmem/report.txt', 240)
    print(report, '%.0f s' % (time.time() - start))


def run_boot_sequence(unit):
    title(
        "the unit's own boot sequence, with silent fakes for missing devices and our patched "
        'copies of taskmgr.exe and peripheral.exe'
    )
    log = '/dev/shmem/boot_sequence.txt'
    unit.run('cd /fs/sd0; on -p 150 taskmgr.exe > %s 2>&1 &' % log)
    start = time.time()
    while time.time() - start < BOOT_SEQUENCE_SECONDS:
        run.switch_unit_log_on(unit.memory, START_MESSAGES)
        time.sleep(0.02)
    messages = unit.pull(log)
    (run.LOGS / 'demo_chain.txt').write_bytes(messages)
    steps = sorted(set(re.findall(rb'Boot_Step\]\[([0-9]+)\]', messages)))
    print('boot steps reached:', b' '.join(steps).decode() or 'none seen')

    lines = unit.run('/proc/boot/pidin -F "%a %n"').splitlines()[1:]
    programs = sorted({line.split()[1].split('/')[-1] for line in lines if 'fs/sd0' in line})
    print(len(programs), 'programs of the unit are running:', ' '.join(programs))


def use_mouse_and_keyboard(unit):
    title('picture, mouse and keyboard')
    unit.run('/guest/pcscreen > /dev/shmem/clicks.txt 2>&1 &')
    time.sleep(2)
    for command in ('mouse_move 215 10', 'mouse_button 1', 'mouse_button 0', 'sendkey a'):
        run.monitor(command, 0.3)
    time.sleep(1)
    picture = run.OUT / 'screen.png'
    unit.picture(picture)
    time.sleep(0.5)
    print(unit.run('cat /dev/shmem/clicks.txt'), 'picture:', picture)


def main():
    os.chdir(HERE)
    window = 'window' in sys.argv
    for command in PREPARE:
        subprocess.run([sys.executable, *command], check=True, stdout=subprocess.DEVNULL)

    fake_devices = (HERE / 'tests/fake_devices.sh').read_text()
    unit = Unit(full=True, show=window, extra_script='\n' + fake_devices)
    try:
        show_kernel(unit)
        copy_and_start_program(unit)
        use_message_library(unit)
        check_files(unit)
        run_boot_sequence(unit)
        use_mouse_and_keyboard(unit)
        if window:
            unit.process.wait()
    finally:
        unit.stop()


if __name__ == '__main__':
    main()
