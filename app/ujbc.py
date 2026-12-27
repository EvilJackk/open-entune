#!/usr/bin/env python3
"""Compiler, checker and disassembler for .ujbc files, the apps of the unit's app player.

  python ujbc.py build app.ui out.ujbc     compile an app, then check the result
  python ujbc.py check file.ujbc           check any file
  python ujbc.py dump file.ujbc            list everything in a file, with the code

The format and the .ui language are described in docs/app-format.md. Everything that was not
seen to work in the real player is refused.
"""

import os
import sys

from ui_compiler import compile_app
from ujbc_dump import dump
from ujbc_format import BOOL, INT, OBJ, OWNER, STR, VOID, AppError
from ujbc_reader import read
from ujbc_writer import Code, File, ustr

# The module is also used as a library, by the tests in this folder.
__all__ = [
    'BOOL',
    'INT',
    'OBJ',
    'OWNER',
    'STR',
    'VOID',
    'AppError',
    'Code',
    'File',
    'compile_app',
    'dump',
    'read',
    'ustr',
]


def build(source, target):
    with open(source, encoding='utf-8') as f:
        text = f.read()
    data, pictures = compile_app(text, source, os.path.dirname(source))
    with open(target, 'wb') as f:
        f.write(data)
    print('%s written, %d bytes, checked' % (target, len(data)))
    for name in pictures:
        print('must be in the same folder: ' + name)


def check(path):
    with open(path, 'rb') as f:
        app = read(f.read())
    print('good: %d transitions, %d instructions' % (len(app.transitions), len(app.instructions)))


def main(arguments):
    sys.stdout.reconfigure(encoding='utf-8')
    command, *paths = arguments or ['']
    try:
        if command == 'build' and len(paths) == 2:
            build(*paths)
        elif command == 'check' and len(paths) == 1:
            check(*paths)
        elif command == 'dump' and len(paths) == 1:
            with open(paths[0], 'rb') as f:
                print(dump(f.read()))
        else:
            print(__doc__)
            return 2
    except AppError as e:
        print('refused:', e)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
