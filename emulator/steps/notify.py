"""Step file for run_unit.py -x: runs the program notify (programs/out) on the emulated unit and
prints its report and what kingdom.exe logged. Saves no pictures."""

from steps.helpers import DOWN, HELLO, UP, start_notify


def run(unit):
    unit.graphics.touch(DOWN, 180, 348)
    unit.graphics.touch(UP, 180, 348)
    first_line = len(unit.log)
    notify = start_notify(unit, HELLO)
    unit.run(60, unit_seconds=(unit.time_ns - unit.start_ns) / 1e9 + 4)
    print('notify ended with', notify.exit_reason)
    print(bytes(unit.data('/tmp/r.txt') or b'').decode('latin1'))
    lines = [
        '%9.3f %s/%d %s' % line
        for line in unit.log[first_line:]
        if line[1].startswith('kingdom') and 'EXTMDL' not in line[3]
    ]
    print('\n'.join(lines)[:3000])
