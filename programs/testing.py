"""What the test_*.py files have in common: running the cases side by side and reporting them.

Every test file takes the same arguments: nothing for all cases, or parts of case names (or their
numbers, from 0) for some of them. Then the report of a program whose case failed is shown, too.
"""

import hashlib
import os
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor

LONGEST_REASON = 1500


def run_cases(names, run_case, arguments=(), workers=None, fresh_process=False):
    """Runs the cases and prints one line for each that failed, then a summary.

    run_case(number) returns a list of problems and the report the program wrote. It has to be a
    function of the test file, because every worker process imports that file again.
    fresh_process: each case gets its own process, so that its memory is free again afterwards.
    Returns the exit code for the test file: 0, or 1 if a case failed.
    """
    chosen = [number for number in range(len(names)) if _is_chosen(number, names, arguments)]
    if not chosen:
        sys.exit('No case is called ' + ' or '.join(arguments))
    workers = min(workers or max(2, os.cpu_count() - 2), len(chosen))
    failed = 0
    with ProcessPoolExecutor(workers, max_tasks_per_child=1 if fresh_process else None) as pool:
        jobs = [(number, pool.submit(_run_guarded, run_case, number)) for number in chosen]
        for number, job in jobs:
            problems, report = job.result()
            if not problems:
                continue
            failed += 1
            reasons = [' '.join(str(problem).split())[:LONGEST_REASON] for problem in problems]
            print('FAIL %s: %s' % (names[number], '; '.join(reasons)), flush=True)
            if arguments and report:
                print('    ' + report.rstrip().replace('\n', '\n    '), flush=True)
    print('%d of %d passed' % (len(chosen) - failed, len(chosen)))
    return 1 if failed else 0


def _is_chosen(number, names, arguments):
    if not arguments:
        return True
    return any(
        number == int(argument) if argument.isdigit() else argument in names[number]
        for argument in arguments
    )


def _run_guarded(run_case, number):
    """An exception in a case, such as a failed assertion in the fake unit, is a problem as well."""
    try:
        return run_case(number)
    except (Exception, SystemExit) as error:
        place = traceback.extract_tb(error.__traceback__)[-1]
        where = '%s line %d' % (os.path.basename(place.filename), place.lineno)
        return ['%s in %s: %s' % (type(error).__name__, where, error)], ''


def find_cases(names):
    """The functions called test_... among the names of a test file: case name -> function."""
    return {
        name[len('test_') :].replace('_', ' '): value
        for name, value in names.items()
        if name.startswith('test_')
    }


def wrong_exit(unit, code):
    """A problem, if the program did not end with this exit code."""
    problems = []
    if unit.exit != 'exit %d' % code:
        problems.append('ended with %s %s, expected exit %d' % (unit.exit, unit.log, code))
    if b'utex' in unit.output:
        problems.append('the library reports a lock error: %s' % unit.output)
    return problems


def missing_texts(report, texts):
    return ['missing text: ' + text for text in texts if text not in report]


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def list_line(path, content):
    """A line of the file list that entcheck and menu read: SHA-256, size and path."""
    return '%s %d %s\n' % (sha256(content), len(content), path)


def shares(items, size_of, count):
    """Splits a list into parts of about the same total size, for as many processes."""
    parts = [[] for _ in range(count)]
    sizes = [0] * count
    for item in sorted(items, key=size_of, reverse=True):
        smallest = sizes.index(min(sizes))
        parts[smallest].append(item)
        sizes[smallest] += size_of(item)
    return [part for part in parts if part]
