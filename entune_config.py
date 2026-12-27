"""Where this PC keeps the things that are not part of the repo: the unpacked firmware, files read
from your own unit, and the tools.

Every value comes from the first of these that has it:
  1. an environment variable ENTUNE_<NAME>, for example ENTUNE_FIRMWARE
  2. the file entune.ini next to this one (copy entune.example.ini, git ignores it)
  3. a default, for the tools only

Used by all scripts:  from entune_config import need, have
  need('firmware')  -> the folder or file. Exits with a clear message if it is not set or not there
  have('unit_map')  -> the same, but '' instead of the message
Run  python entune_config.py  to see what is found, or  python entune_config.py NAME  for one value.
"""

import configparser
import os
import shutil
import sys

REPO = os.path.dirname(os.path.abspath(__file__)).replace('\\', '/')
NAMES = {
    'firmware': 'the unpacked firmware of the unit (folders bin, etc, fs/sd0, proc/boot ...)',
    'unit_files': 'files read from your own running unit: '
    'files/, tree/, file_lists.txt, dev_list.txt, mem.txt',
    'unit_boot': 'the /proc/boot folder of your own running unit (made by programs/src/bootcopy.c)',
    'unit_map': 'optional: a copy of the map card',
    'unit_copy': 'optional: a full copy of the unit, '
    'unpacked by unpack/unpack_dump.py (private data!)',
    'copy_time': 'optional: UTC time at which the full copy was made, "2026-01-31 12:00:00"',
    'zig': 'the Zig compiler (default: the Python package ziglang, else zig from PATH)',
    'qemu': 'qemu-system-arm, only for kernel/ (default: from PATH)',
    'pylibs': 'optional: more folders with Python packages, separated by ;',
}
NOT_A_PATH = ('copy_time', 'pylibs')

_ini = configparser.ConfigParser(interpolation=None)
_ini.read(os.path.join(REPO, 'entune.ini'), encoding='utf-8')


def _find_zig():
    try:
        import ziglang
    except ImportError:
        return shutil.which('zig') or ''
    program = 'zig.exe' if os.name == 'nt' else 'zig'
    return os.path.join(os.path.dirname(ziglang.__file__), program)


def value(name):
    """Returns the setting, as an absolute path if it is one. It may not exist."""
    setting = os.environ.get('ENTUNE_' + name.upper())
    if not setting:
        setting = _ini.get('entune', name, fallback='').strip()
    if not setting and name == 'zig':
        setting = _find_zig()
    if not setting and name == 'qemu':
        setting = shutil.which('qemu-system-arm') or ''
    if setting and name not in NOT_A_PATH:
        path = os.path.join(REPO, os.path.expanduser(setting))
        setting = os.path.abspath(path).replace('\\', '/')
    return setting


def have(name):
    setting = value(name)
    if setting and (name in NOT_A_PATH or os.path.exists(setting)):
        return setting
    return ''


def need(name):
    setting = have(name)
    if not setting:
        missing = value(name)
        sys.exit(
            '"%s" is %s.\nIt is %s.\n'
            'Set it in entune.ini (see entune.example.ini) '
            'or in the environment variable ENTUNE_%s.'
            % (
                name,
                'set, but not there: ' + missing if missing else 'not set',
                NAMES[name],
                name.upper(),
            )
        )
    return setting


def _add_python_folders():
    """Puts the folders of "pylibs" on sys.path, right behind the folder of the script."""
    folders = [folder.strip() for folder in value('pylibs').split(';') if folder.strip()]
    for folder in reversed(folders):
        path = os.path.abspath(os.path.join(REPO, folder))
        if path not in sys.path:
            sys.path.insert(1, path)


def main():
    if len(sys.argv) > 1:
        # Only the value, for the .bat files.
        print(have(sys.argv[1]))
        return
    for name, description in NAMES.items():
        if have(name):
            state = 'found'
        elif value(name):
            state = 'NOT THERE'
        else:
            state = 'not set'
        print('%-11s %-9s %s' % (name, state, description))


_add_python_folders()

if __name__ == '__main__':
    main()
