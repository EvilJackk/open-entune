"""Shows what broken app files do in the unit's real player, without our checker in front of it.

    python test_broken_files.py                     all cases, each in a fresh start of the unit
    python test_broken_files.py "junk"              one case, see make_cases()
    python test_broken_files.py ["junk"] --later    looks again 40 seconds later
    python test_broken_files.py "junk" --restart 60
        with all programs of the unit running, for 60 s of unit time: does the unit restart, does
        the player come back?

A case fails if the player program ends. The good file must also run without an error.
Needs hello_tacoma/main.ujbc: python ujbc.py build hello_tacoma/hello.ui hello_tacoma/main.ujbc"""

import argparse
import collections
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from player import Player  # also adds the folder of the emulator to sys.path
from memory_limit import limit_memory
from ujbc import INT, OBJ, OWNER, File, ustr

GOOD_APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hello_tacoma', 'main.ujbc')
HEADER = b'ujbc\3\0\0\0' + ustr(OWNER) + b'\1'


def trace(app, text):
    app.code.str(app.sidx(text))
    app.code.fun('trace')


def app_with(write_code):
    """An app whose start code is written by write_code(app)."""
    app = File()
    app.svars = [INT]
    app.vars = [INT, OBJ]
    app.init = app.code.here()
    write_code(app)
    app.code.ret()
    return app.build()


def between_traces(instructions):
    """An app that traces "before", runs some raw instructions and traces "after"."""

    def write_code(app):
        trace(app, 'before')
        app.code.op(*instructions)
        trace(app, 'after')

    return app_with(write_code)


def no_ready(app):
    trace(app, 'no ready')


def endless_loop(app):
    trace(app, 'before')
    app.code.int(1)
    app.code.op(0x08)  # drop the number
    app.code.op(0x61, 0xFB)  # jump 5 bytes back


def endless_transitions(app):
    """State 1 has a transition to state 2 and the other way round."""
    code = app.code
    code.int(1)
    code.store(0, INT)
    code.ret()
    go_to_2 = code.here()
    code.int(2)
    code.store(0, INT)
    code.ret()
    go_to_1 = code.here()
    code.int(1)
    code.store(0, INT)
    app.trans = [(0, 1, app.body(script=go_to_2)), (0, 2, app.body(script=go_to_1))]


def make_cases():
    with open(GOOD_APP, 'rb') as file:
        good = file.read()
    return {
        'good': good,
        'no file': None,
        'empty': b'',
        'junk': bytes(range(256)) * 20,
        'cut in the middle': good[:900],
        'cut near the end': good[:-20],
        'wrong owner': good.replace(b'Copyright', b'copyright', 1),
        'huge text count': HEADER + b'\x0a\xff\xff\xff\x7f' + b'\0' * 50,
        'huge code block': HEADER + b'\x10\xff\xff\xff\x7f' + b'\0' * 50,
        # true, 1, add
        'type error in start code': between_traces(b'\x03\x02\x01\x10'),
        'unknown instruction': between_traces(b'\x2d\x07'),
        # add, drop
        'empty stack': between_traces(b'\x10\x08'),
        # text number 200, trace
        'text number too big': between_traces(b'\x60\xc8\xaf\x18\x01'),
        # 0x100000, jump
        'jump far outside': between_traces(b'\x01\x00\x10\x00\x00\x71'),
        'endless loop': app_with(endless_loop),
        'endless transitions': app_with(endless_transitions),
        'no ready': app_with(no_ready),
    }


def describe(player):
    return 'state %d, exit %s' % (player.state(), player.proc.exit_reason)


def run_case(name, later):
    """Runs one case with only the player's own programs. Returns True if it failed."""
    app = make_cases()[name]
    player = Player()
    player.start(app, 0.2)
    player.run(3, pc_seconds=20)

    traces = player.traces()
    if len(traces) > 3:
        traces[3:] = ['... %d' % len(traces)]
    sent = ['%#x' % number for number in player.sent]
    errors = [text.split('): ', 1)[-1][:110] for _, _, text in player.errors()]
    print(
        '%-26s %s | texts %s | to manager %s | errors %s'
        % (name, describe(player), traces, sent[:6], errors[:3])
    )
    failed = name == 'good' and bool(errors)
    if later:
        player.run(40, pc_seconds=100)
        sent = collections.Counter('%#x' % number for number in player.sent)
        print('%-26s 40 s later: %s, to manager %s' % ('', describe(player), dict(sent)))

    lines = [str(line) for line in player.unit_log() if 'UIEP' in str(line)]
    for line in [line for line in lines if re.search('[Rr]estart|fail|kill|[Ee]rror', line)][-4:]:
        print('        ', line[:200])
    return failed or player.proc.exit_reason is not None


def run_in_new_process(name, later):
    """Returns the output of run_case() and whether the case failed."""
    command = [sys.executable, '-W', 'ignore', __file__, name] + ['--later'] * later
    result = subprocess.run(command, capture_output=True, text=True)
    output = result.stdout.rstrip()
    if not output:
        errors = [line for line in result.stderr.splitlines() if 'WARN' not in line]
        output = '%-26s test program ended with code %s %s' % (
            name,
            result.returncode,
            errors[-1:],
        )
    return output, result.returncode != 0


def run_all_cases(later):
    limit_memory(8)  # for all processes together
    names = list(make_cases())
    failed = []
    # Four at a time: more fill the PC's memory.
    with ThreadPoolExecutor(4) as pool:
        results = pool.map(run_in_new_process, names, [later] * len(names))
        for name, (output, case_failed) in zip(names, results):
            print(output, flush=True)
            if case_failed:
                failed.append(name)
    print('FAILED: ' + ', '.join(failed) if failed else 'PASSED')
    return bool(failed)


def run_with_whole_unit(name, seconds):
    """Runs one case while nothing is stopped. Returns True if no player is left at the end."""
    player = Player(needed=None)
    unit = player.unit

    def player_pids():
        return {proc.pid for proc in unit.procs.values() if proc.name == 'UIEPExec.exe'}

    old_pids = player_pids()
    old_log_lines, old_notes = len(unit.log), len(unit.notes)
    started = time.time()
    player.start(make_cases()[name], 0.5)
    for _ in range(seconds // 10):
        player.run(10, pc_seconds=90)
        alive = [proc for proc in unit.procs.values() if proc.exit_reason is None]
        sent = collections.Counter('%#x' % number for number in player.sent)
        print(
            '%s: unit time %.0f, PC %.0f s, programs alive %d, new players %s, '
            'first player exit %s, sent %s'
            % (
                name,
                player.now(),
                time.time() - started,
                len(alive),
                sorted(player_pids() - old_pids),
                player.proc.exit_reason,
                dict(sent),
            ),
            flush=True,
        )
        if time.time() - started > 400:
            break

    for note in unit.notes[old_notes:]:
        if re.search('EXIT|CRASH|RESET|START|KILL|SIGNAL|reset|reboot|ended', str(note)):
            print('  ', str(note)[:200])
    for line in unit.log[old_log_lines:]:
        if re.search('eset|eboot|[Ee]art[Bb]eat|EARTBEAT|atchdog|WDT|estart|not respon', str(line)):
            print('  log', str(line)[:220])
    return 'UIEPExec.exe' not in [proc.name for proc in alive]


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('case', nargs='?')
    parser.add_argument('--later', action='store_true')
    parser.add_argument('--restart', metavar='SECONDS', type=int)
    options = parser.parse_args()
    if options.restart and not options.case:
        parser.error('--restart needs a case')
    if options.restart:
        return run_with_whole_unit(options.case, options.restart)
    if options.case:
        return run_case(options.case, options.later)
    return run_all_cases(options.later)


if __name__ == '__main__':
    sys.exit(main())
