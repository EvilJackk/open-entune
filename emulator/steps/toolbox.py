"""Uses the app Toolbox as an owner would: plugs in the USB drive, answers the questions, restarts,
opens the app, taps every button and takes the app off the unit again.

The scripts on the drive run in the unit's own shell, and the programs on it are the real ones, with
two exceptions that are played by scripts: the screenshot, because /bin/screen does not run in the
emulator, and the end of a full copy, because there is no storage chip to copy.
Saves toolbox_*.png in the folder private.

Needs a full copy of a unit, see steps/install.py. DRIVE is the folder from
programs/make_drive.py. FIRST is the drive of an app that is put on the unit before:

    DRIVE=... FIRST=... python -W ignore run_unit.py -truck COPY -all -no io-pkt -n 5 -t 250 \\
        -u 16 -x steps/toolbox.py
"""

import os
import re

from steps.helpers import APPS, HOME, Screen
from steps.install import ICON, NEXT_PAGE, OK_IN_DATA_PLAN_BOX, YES, restart
from unit import ENV

USB, STATUS = '/fs/U0', '/tmp/open_entune/status.txt'
OK_IN_MESSAGE = (630, 348)
# In the app
FULL_COPY, HEALTH_CHECK, CHECK_FILES, SCREENSHOT = (200, 99), (600, 99), (200, 187), (600, 187)
SAVE_LOG, RECORD_TAPS, UNIT_INFO, REMOVE_APP = (200, 275), (600, 275), (200, 363), (600, 363)
START = OK = (200, 428)
CLOSE = (740, 25)
STOP = BACK = (600, 428)

# The free space of the emulated drive is too small for a new copy, so one was begun before.
BEGUN_COPY = USB + '/copy/disk_0046_1.prt'

# Plays screenshot. $1 is the report, $2 the picture without its ending, $3 the seconds to wait.
PLAYED_SCREENSHOT = """#!/bin/sh
echo played > $1
sleep $3
cp /fs/U0/app/icon_n.BMP $2.bmp
"""
# Plays dump from the first line to the last. $1 is the report, $3 the folder for the copy.
PLAYED_COPY = """#!/bin/sh
echo PLAN: 3884 MB of storage to copy, 0 MB on the drive already > $1
sleep 3
echo PROGRESS at 1: 1500 MB to go, about 6 minutes >> $1
sleep 4
echo PROGRESS at 2: looking again at part 100 of 200 >> $1
sleep 4
echo CHECK at 3: reading the copy back >> $1
sleep 4
echo done > $3/all_done
"""


class Drive:
    """The USB drive. What the unit writes stays on it."""

    def __init__(self, folder):
        self.files = {}
        for place, _, names in os.walk(folder):
            for name in names:
                path = os.path.join(place, name)
                with open(path, 'rb') as file:
                    self.files[os.path.relpath(path, folder).replace('\\', '/')] = file.read()

    def plug_in(self, unit):
        unit.dirs.add(USB)
        for name, content in self.files.items():
            unit.files[USB + '/' + name] = content
            parts = name.split('/')
            for end in range(1, len(parts)):
                unit.dirs.add(USB + '/' + '/'.join(parts[:end]))
        unit.spawn('/bin/sh', ['sh', USB + '/start.sh'], ENV, 10)

    def unplug(self, unit):
        paths = [path for path in unit.files if path.startswith(USB + '/')]
        self.files = {path[len(USB) + 1 :]: bytes(unit.files.pop(path)) for path in paths}
        unit.dirs -= {path for path in unit.dirs if path.startswith(USB)}

    def show_reports(self):
        for name in sorted(self.files):
            if name.endswith('.txt') and b'list.txt' not in name.encode() and '/' not in name:
                print('---', name)
                print(self.files[name].decode('latin1'))


class Owner:
    def __init__(self, unit, drive):
        self.unit = unit
        self.drive = drive
        self.screen = Screen(unit)

    def status(self):
        return bytes(self.unit.files.get(STATUS, b'')).decode()

    def wait_for(self, what, seconds):
        """Waits until what() is true and tells how long it took."""
        start = self.screen.now()
        while not what() and self.screen.now() - start < seconds:
            self.screen.go(1)
        good = 'yes' if what() else 'NO'
        print('   waited %.0f s: %s' % (self.screen.now() - start, good), self.status().strip())

    def wait_for_job(self, seconds=60):
        self.wait_for(lambda: re.match(r'TBOX01 \d+ \d+ \d 2', self.status()), seconds)
        self.screen.go(2)

    def plug_in(self):
        print('PLUG IN')
        self.drive.plug_in(self.unit)

    def unplug(self):
        print('UNPLUG')
        self.drive.unplug(self.unit)

    def answer(self, name, place, seconds):
        self.screen.go(seconds)
        self.screen.snap(name)
        self.screen.tap(*place, 1)

    def restart(self):
        print('RESTART')
        self.unit = restart(self.unit)
        self.screen = Screen(self.unit)

    def open_app(self, name):
        self.screen.key(APPS, 2.5)
        self.screen.tap(*NEXT_PAGE, 2)
        self.screen.snap(name)
        self.screen.tap(*ICON, 3)

    def do(self, tool, name, asks=False, seconds=60):
        self.screen.tap(*tool, 1)
        if asks:
            self.screen.snap(name + '_1_ask')
            self.screen.tap(*START, 1)
        self.wait_for_job(seconds)
        self.screen.snap(name + '_2_result')
        self.screen.tap(*OK, 2)


def run(unit):
    first = Drive(os.environ['FIRST'])
    owner = Owner(unit, first)
    owner.plug_in()
    owner.answer('toolbox_01_first_app', YES, 16)
    owner.answer('toolbox_02_first_app_installed', OK_IN_MESSAGE, 4)
    owner.unplug()
    first.show_reports()

    owner.restart()
    owner.drive = Drive(os.environ['DRIVE'])
    owner.plug_in()
    owner.answer('toolbox_03_remove_first', YES, 16)
    owner.answer('toolbox_04_install', YES, 4)
    owner.answer('toolbox_05_installed', OK_IN_MESSAGE, 4)
    owner.unplug()
    owner.drive.show_reports()

    owner.restart()
    owner.open_app('toolbox_06_icon')
    owner.answer('toolbox_07_first_start', OK_IN_DATA_PLAN_BOX, 0)
    owner.screen.go(5)
    owner.screen.snap('toolbox_08_no_drive')
    owner.screen.tap(*HEALTH_CHECK)
    owner.screen.snap('toolbox_09_plug_in')

    owner.plug_in()
    owner.wait_for(owner.status, 60)
    owner.screen.go(4)
    owner.screen.snap('toolbox_10_ready')
    owner.do(HEALTH_CHECK, 'toolbox_11_health')
    owner.do(UNIT_INFO, 'toolbox_12_info')
    owner.do(CHECK_FILES, 'toolbox_13_files', seconds=120)
    owner.do(SAVE_LOG, 'toolbox_14_log', asks=True)
    take_screenshot(owner)
    record_taps(owner)
    copy(owner)

    print('THE DRIVE IS PULLED DURING A JOB')
    owner.screen.tap(*RECORD_TAPS)
    owner.screen.tap(*START, 4)
    owner.unplug()
    owner.wait_for(lambda: not owner.status(), 30)
    owner.screen.go(12)
    owner.screen.snap('toolbox_19_drive_pulled')
    owner.screen.tap(*OK)
    owner.plug_in()
    owner.wait_for(owner.status, 60)
    owner.screen.go(4)
    owner.screen.snap('toolbox_20_plugged_in_again')

    owner.screen.tap(*REMOVE_APP)
    owner.screen.snap('toolbox_21_remove_1_ask')
    owner.screen.tap(*START, 2)
    owner.screen.snap('toolbox_21_remove_2')
    owner.answer('toolbox_21_remove_3_message', OK_IN_MESSAGE, 6)
    owner.screen.go(4)
    owner.screen.snap('toolbox_21_remove_4')
    owner.screen.tap(*CLOSE, 2)
    owner.screen.tap(*ICON, 4)
    owner.screen.snap('toolbox_21_remove_5_icon_tapped')
    owner.screen.key(HOME, 2)
    owner.unplug()
    owner.screen.go(8)
    owner.drive.show_reports()
    owner.restart()
    owner.screen.key(APPS, 2.5)
    owner.screen.tap(*NEXT_PAGE, 2)
    owner.screen.snap('toolbox_22_no_icon')


def take_screenshot(owner):
    owner.unit.files[USB + '/programs/screenshot'] = PLAYED_SCREENSHOT.encode()
    owner.screen.tap(*SCREENSHOT)
    owner.screen.snap('toolbox_15_screenshot_1_ask')
    owner.screen.tap(*START, 3)
    owner.screen.snap('toolbox_15_screenshot_2_wait')
    owner.screen.key(HOME, 2)
    owner.screen.snap('toolbox_15_screenshot_3_other_page')
    owner.wait_for_job()
    owner.open_app('toolbox_15_screenshot_4_apps_page')
    owner.screen.go(3)
    owner.screen.snap('toolbox_15_screenshot_5_result')
    owner.screen.tap(*OK, 2)


def record_taps(owner):
    owner.screen.tap(*RECORD_TAPS)
    owner.screen.snap('toolbox_16_taps_1_ask')
    owner.screen.tap(*START, 4)
    owner.screen.key(HOME, 2)
    owner.screen.key(APPS, 2)
    owner.open_app('toolbox_16_taps_2_apps_page')
    owner.screen.go(3)
    owner.screen.snap('toolbox_16_taps_3_recording')
    owner.screen.tap(*STOP, 1)
    owner.wait_for_job()
    owner.screen.snap('toolbox_16_taps_4_result')
    owner.screen.tap(*OK, 2)


def copy(owner):
    owner.unit.dirs.add(USB + '/copy')
    owner.unit.files[BEGUN_COPY] = b''
    owner.screen.tap(*FULL_COPY)
    owner.screen.snap('toolbox_17_copy_1_ask')
    owner.screen.tap(*START, 20)
    owner.screen.snap('toolbox_17_copy_2_dump')
    owner.screen.tap(*STOP, 0.3)
    owner.screen.snap('toolbox_17_copy_3_stopping')
    owner.wait_for_job(120)
    owner.screen.snap('toolbox_17_copy_4_stopped')
    owner.screen.tap(*OK, 2)
    print({path: len(owner.unit.files[path]) for path in owner.unit.files if '/copy' in path})

    real = owner.unit.files[USB + '/programs/dump']
    owner.unit.files[USB + '/programs/dump'] = PLAYED_COPY.encode()
    owner.screen.tap(*FULL_COPY)
    owner.screen.tap(*START, 4)
    for number in range(4):
        owner.screen.snap('toolbox_18_copy_%d' % number)
        owner.screen.go(4)
    owner.screen.snap('toolbox_18_copy_4_result')
    owner.screen.tap(*OK, 2)
    owner.unit.files[USB + '/programs/dump'] = real
