"""Writes HfoSnnk.ti, the file that makes the unit run start.sh from a USB drive.

    python start_file.py FOLDER

The unit looks for a file with this name on every USB drive. Its own program "decode" flips every bit
of the file, and the unit then runs the result as a shell script with full rights.
See docs/writing-programs.md."""

import os
import sys

NAME = 'HfoSnnk.ti'
SCRIPT = b'sh /fs/U0/start.sh\n'  # /fs/U0 is the USB drive


def write_start_file(folder):
    with open(os.path.join(folder, NAME), 'wb') as file:
        file.write(bytes(byte ^ 0xFF for byte in SCRIPT))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write_start_file(sys.argv[1])
