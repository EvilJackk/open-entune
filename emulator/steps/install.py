"""Installs a custom app with our program install, restarts the unit, uses the app, removes it and
restarts again.

Needs a full copy of a unit: without its settings every start is a cold start, at which the unit
deletes all apps. Saves install_*.png and remove_*.png in the folder private. After make_app.py:

    python -W ignore run_unit.py -truck COPY -all -no io-pkt -n 5 -t 250 -u 16 -x steps/install.py
"""

import os

import run_unit
from steps.helpers import APPS, HOME, Screen
from truck import TruckUnit
from unit import ENV

from entune_config import REPO

YES = (218, 348)
NEXT_PAGE = (697, 440)
ICON = (301, 165)
OK_IN_DATA_PLAN_BOX = (630, 370)
COUNT_UP = (200, 260)
APP_FOLDER = os.environ.get('APP', REPO + '/emulator/my_app')
STICK = (('/tmp/stick', REPO + '/programs/out'), ('/tmp/app', APP_FOLDER))


def restart(old):
    """The unit is switched off and on: only its storage, settings and flash chip stay."""
    unit = TruckUnit(old.copy_folder, old.trace_file)
    unit.allow, unit.freeze, unit.app = old.allow, old.freeze, None
    unit.files = {path: old.files[path] for path in old.files if path.startswith('/fs/sd0/')}
    unit.dirs |= {path for path in old.dirs if path.startswith('/fs/sd0/')}
    unit.links.update((p, old.links[p]) for p in old.links if p.startswith('/fs/sd0/'))
    unit.gone = set(old.gone)
    unit.phys_blocks[0][2].mem[:] = old.phys_blocks[0][2].mem[:]
    unit.flash.blob.mem[:] = old.flash.blob.mem[:]
    run_unit.record_drawing(unit)
    run_unit.start_boot(unit)
    unit.run(250, unit_seconds=16)
    return unit


def run_install(unit, screen, name, *arguments):
    """Starts install as the USB drive does, answers its question with Yes and prints its report."""
    unit.mounts[:0] = STICK
    program = unit.spawn(
        '/tmp/stick/install',
        ['install', '/tmp/report.txt', '/tmp/app', '/tmp/started1.txt', *arguments],
        ENV,
        10,
    )
    screen.go(8)
    screen.snap(name + '_1_question')
    screen.tap(*YES, 6)
    screen.snap(name + '_2_result')
    print('install ended with', program.exit_reason)
    print(bytes(unit.data('/tmp/report.txt') or b'').decode('latin1'))
    folder = '/fs/sd0/p6/entune/UIE'
    print({f: unit.listdir(folder + '/' + f) for f in ('appdl', 'mainmenueapp')})


def open_apps_page(screen, name):
    screen.key(APPS, 2.5)
    screen.tap(*NEXT_PAGE, 2)
    screen.snap(name)


def run(unit):
    screen = Screen(unit)
    run_install(unit, screen, 'install')

    unit = restart(unit)
    screen = Screen(unit)
    open_apps_page(screen, 'install_3_icon')
    screen.tap(*ICON, 3)
    screen.tap(*OK_IN_DATA_PLAN_BOX, 1.5)
    screen.tap(*COUNT_UP, 1)
    screen.snap('install_4_app')
    screen.key(HOME, 2)
    run_install(unit, screen, 'remove')

    unit = restart(unit)
    open_apps_page(Screen(unit), 'remove_3_no_icon')
