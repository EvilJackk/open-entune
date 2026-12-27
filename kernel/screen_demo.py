"""Shows the picture of our own program guest/pcscreen under the unit's own kernel, with mouse and
keyboard.

    python screen_demo.py        opens a PC window; close it to stop
    python screen_demo.py test   no window: clicks by itself, saves out_screen/screen.png and a log
"""

import os
import subprocess
import sys
import time

# run.py reads these when it is imported.
os.environ.setdefault('TAG', '_screen')
os.environ.setdefault('PORT', '3390')
os.environ.setdefault('RAM', '256')
import run
from mkimage import run_command, show_message

UNIT_FILES = ['libc.so.3', 'ksh', 'pidin', 'ls', 'uname', 'sleep']


def build_image():
    run.build_startup()
    files = run.boot_files(UNIT_FILES)
    files.append(run.program_file('guest/pcscreen', run.HERE / 'guest/pcscreen'))
    script = show_message('boot script\n') + run_command(['/guest/pcscreen'], run.SHELL_ENV)
    run.write_image(files, script)


def start_unit(output):
    return subprocess.Popen(
        run.qemu_command(), stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT
    )


def show_window():
    os.environ['SHOW'] = 'gtk'
    start_unit(None).wait()


def test():
    log = run.LOGS / 'screen_demo.log'
    with open(log, 'wb') as output:
        unit = start_unit(output)
        try:
            time.sleep(5)
            for command in ('mouse_move -300 0', 'mouse_button 1', 'mouse_button 0'):
                run.monitor(command, 0.3)
            time.sleep(0.3)
            for command in ('mouse_move 195 10', 'mouse_button 1', 'mouse_button 0', 'sendkey a'):
                run.monitor(command, 0.3)
            time.sleep(0.5)
            picture = run.qemu_path(run.OUT / 'screen.png')
            print(run.monitor('screendump "%s" -f png' % picture, 0.3)[-200:])
            time.sleep(1)
        finally:
            unit.kill()
            unit.wait()
    print(log.read_text(errors='replace'))


def main():
    build_image()
    if 'test' in sys.argv[1:]:
        test()
    else:
        show_window()


if __name__ == '__main__':
    main()
