"""Runs the unit's own boot sequence on the PC: mq, then taskmgr.exe, which starts the rest.

    python run_unit.py -all -no io-pkt -n 5 -w      the unit in a window, as start_unit.bat does
    python run_unit.py -h                           all options

Writes to the current folder: trace.txt (what happened), drawing.pkl and drawing_player.pkl (the
drawing calls that no window or step file has used up, for draw_recording.py)."""

import argparse
import importlib.util
import os
import pickle
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import entune_config  # noqa: F401  (adds the folders "pylibs" of entune.ini to sys.path)

import gfx
from memory_limit import limit_memory
from qnx_defs import KERNEL_CALL_NAMES
from truck import TruckUnit, private
from unit import ENV, Unit, answer_checks, answer_upcheck, install_app, last_log_lines

# Programs that may start in any case, by a part of their path
BASE_PROGRAMS = ['ArtMsg_Server', 'dumper', 'TimerEntry', 'DomainControl']


def parse_options():
    parser = argparse.ArgumentParser(
        description="Starts the unit's own programs on the PC.", allow_abbrev=False
    )
    parser.add_argument(
        'programs',
        nargs='*',
        default=['UIEPMng', 'UIEPExec', 'kingdom'],
        help='programs that may start, by a part of their path (default: UIEPMng UIEPExec kingdom)',
    )
    parser.add_argument('-all', action='store_true', help='all programs may start')
    parser.add_argument(
        '-no', metavar='A,B', default='', help='programs that may not start, separated by commas'
    )
    parser.add_argument(
        '-w',
        metavar='MODE',
        nargs='?',
        const='window',
        help='show the screen in a window. MODE "test": clicks by itself and ends; "app": opens '
        'the custom app by itself and ends; a number: clicks by itself for so many minutes',
    )
    parser.add_argument('-app', metavar='FOLDER', help='AppInfo.xml and files of a custom app')
    parser.add_argument(
        '-truck',
        metavar='FOLDER',
        help='unpacked full copy of a truck: its files, settings and memory. '
        'All output goes to the folder "private"',
    )
    parser.add_argument(
        '-clock',
        metavar='TIME',
        help='with -truck: UTC time at the start, for example "2026-01-31 12:00" '
        "(default: the PC's clock)",
    )
    parser.add_argument('-pre', metavar='FILE', help='step file to run before the boot goes on')
    parser.add_argument('-x', metavar='FILE', help='step file to run at the end, see steps/')
    parser.add_argument(
        '-t', metavar='SECONDS', type=float, default=60, help='stop after so much PC time'
    )
    parser.add_argument(
        '-u', metavar='SECONDS', type=float, default=60, help='stop after so much unit time'
    )
    parser.add_argument(
        '-n', metavar='LINES', type=int, default=60, help="how many of the unit's log lines to show"
    )
    parser.add_argument('-v', action='store_true', help='trace every kernel call')
    return parser.parse_intermixed_args()


def load_steps(path):
    """Loads a step file as a module. Its function run(unit) does the work."""
    spec = importlib.util.spec_from_file_location('step_file', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def create_unit(options, trace):
    unit = TruckUnit(options.truck, trace) if options.truck else Unit(trace)
    if options.v:
        unit.trace = lambda proc: True
    unit.app = options.app
    record_drawing(unit)
    if options.truck:
        unit.gps(options.clock)

    # These two crash without their hardware. Only the thread that crashes is stopped.
    unit.freeze = ('RadioApp', 'navicore')
    forbidden = options.no.split(',') if options.no else []
    allowed = BASE_PROGRAMS + options.programs

    def may_start(path, args):
        if any(name in path for name in forbidden):
            return False
        return options.all or any(name in path for name in allowed)

    unit.allow = may_start
    return unit


def record_drawing(unit):
    """Catches the drawing calls of kingdom.exe (the menus) and of UIEPExec.exe (the app player)."""
    gfx.install(unit)
    unit.graphics.flash_io = unit.flash.io
    unit.graphics.recorded = []
    unit.graphics.player = gfx.Recording()
    unit.graphics.player.recorded = []


def start_boot(unit):
    """Starts the first programs and gives the answers of the hardware that is missing here."""
    unit.spawn('/proc/boot/mq', ['mq'], ENV, 10)
    unit.run(5)
    unit.spawn('/fs/sd0/shmemallocator', ['shmemallocator'], ENV, 10)
    unit.run(5, unit_seconds=1)
    taskmgr = unit.spawn('/fs/sd0/taskmgr.exe', ['taskmgr.exe'], ENV, 150)
    answer_upcheck(unit, taskmgr)
    answer_checks(unit)


def save_recordings(unit):
    for name, calls in (
        ('drawing.pkl', unit.graphics.recorded),
        ('drawing_player.pkl', unit.graphics.player.recorded),
    ):
        with open(name, 'wb') as file:
            pickle.dump(calls, file)


def print_report(unit, why, log_lines):
    print(
        'pictures finished by kingdom.exe at unit time',
        [round(call[1], 3) for call in unit.graphics.recorded if call[0] == 'eglSwapBuffers'],
    )
    print('stopped because:', why, ' unit time %.2f s' % ((unit.time_ns - unit.start_ns) / 1e9))
    print(unit.table())
    print(last_log_lines(unit, log_lines))
    for proc in unit.procs.values():
        calls = [
            '%s:%d' % (KERNEL_CALL_NAMES.get(n, n), count) for n, count in proc.calls.most_common(6)
        ]
        print(
            '%-20s %-10s %8.1f M instructions %6.2f s  %s'
            % (
                proc.name,
                proc.exit_reason or 'alive',
                proc.instructions / 1e6,
                proc.cpu_seconds,
                ' '.join(calls),
            )
        )
    print(
        'kernel calls %d, instructions %.1f M, in the core and kernel calls %.2f s'
        % (unit.call_count, unit.counter.count / 1e6, unit.cpu_seconds)
    )
    print('drawing calls', sum(unit.stub_calls.values()), unit.stub_calls.most_common(40))


def main():
    limit_memory(8)
    options = parse_options()
    steps_before = load_steps(options.pre) if options.pre else None
    steps_after = load_steps(options.x) if options.x else None
    if options.truck:
        options.truck = os.path.abspath(options.truck)
        if options.app:
            options.app = os.path.abspath(options.app)
        private()  # changes to the folder "private"

    with open('trace.txt', 'w', encoding='utf-8', errors='replace') as trace:
        unit = create_unit(options, trace)
        started = time.time()
        start_boot(unit)
        if options.app:
            install_app(unit, options.app)
        if steps_before:
            steps_before.run(unit)
        if options.w:
            import live  # opens a window, so only when one is wanted

            why = live.show(unit, options.w)
        else:
            why = unit.run(options.t, unit_seconds=options.u)
        if steps_after:
            steps_after.run(unit)
        save_recordings(unit)
        print_report(unit, why, options.n)
        print('whole run %.2f s' % (time.time() - started))


if __name__ == '__main__':
    main()
