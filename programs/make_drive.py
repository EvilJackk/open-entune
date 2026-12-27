"""Puts everything for the app Toolbox into one folder. Its content belongs on the USB drive.

    python build.py
    python make_drive.py FOLDER"""

import os
import shutil
import subprocess
import sys

from start_file import write_start_file

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
APP = ('Toolbox', REPO + '/app/toolbox/toolbox.ui')
# From where: the files, and their folder on the drive
FILES = (
    ('usb/toolbox/start.sh', ''),
    ('usb/toolbox/run.sh', ''),
    ('usb/toolbox/session.sh', 'programs'),
    ('usb/dump/list.txt', 'programs'),
    ('out/files.txt', 'programs'),
    ('out/toolbox', 'programs'),
    ('out/install', 'programs'),
    ('out/dump', 'programs'),
    ('out/entcheck', 'programs'),
    ('out/screenshot', 'programs'),
)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    folder = os.path.abspath(sys.argv[1])
    for name, place in FILES:
        source = os.path.join(HERE, name)
        if not os.path.exists(source):
            sys.exit('%s is missing. Run build.py first.' % name)
        target = os.path.join(folder, place)
        os.makedirs(target, exist_ok=True)
        shutil.copyfile(source, os.path.join(target, os.path.basename(name)))
    write_start_file(folder)
    make_app = os.path.join(REPO, 'emulator', 'make_app.py')
    subprocess.run([sys.executable, make_app, *APP, os.path.join(folder, 'app')], check=True)


if __name__ == '__main__':
    main()
