"""Builds hook.c into out/hook.dll (or .so) with Zig when it is missing or older than the source.

qnx.py calls hook() when it is loaded."""

import os
import platform
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from entune_config import need


def hook():
    """Returns the path of the library, built if necessary."""
    windows = os.name == 'nt'
    source = os.path.join(HERE, 'hook.c')
    library = os.path.join(HERE, 'out', 'hook.dll' if windows else 'hook.so')
    if not os.path.exists(library) or os.path.getmtime(library) < os.path.getmtime(source):
        os.makedirs(os.path.dirname(library), exist_ok=True)
        if windows:
            arm = platform.machine().lower() in ('arm64', 'aarch64')
            options = ['-target', 'aarch64-windows-gnu' if arm else 'x86_64-windows-gnu']
        else:
            options = ['-fPIC', '-D__declspec(x)=']
        command = [need('zig'), 'cc', *options, '-O2', '-shared', '-o', library, source]
        subprocess.run(command, check=True)
    return library


if __name__ == '__main__':
    print(hook())
