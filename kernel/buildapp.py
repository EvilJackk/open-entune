"""Compiles a program for the emulated unit, the same way as programs/build.py.

    python buildapp.py guest/pcscreen.c [library...]

The program goes to guest/ without a suffix. Without a library it is linked to libc.so.3."""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'programs'))
from build import LIBC, build_program


def main():
    source = pathlib.Path(sys.argv[1])
    folder = HERE / 'guest/build'
    folder.mkdir(exist_ok=True)
    build_program(source, sys.argv[2:] or LIBC, HERE / 'guest' / source.stem, folder)


if __name__ == '__main__':
    main()
