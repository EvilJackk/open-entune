"""Uses an app for a long time in the unit's real player: touches, page changes, timer ticks and
the messages that show and hide it.

    python test_long_run.py FILE.ujbc EVENTS [SEED [X0,Y0,X1,Y1]]

The last argument is an area that is never touched, for example the Close button: a closed app gets
no more touches. Fails if the player logs an error or ends. Also shows the player's memory use."""

import argparse
import glob
import os
import random
import sys
import time

from player import SHOW, Player
from qnx_defs import pack32

# Functions of UIEPExec.exe that manage its own 16 MB of memory
MALLOC = 0x12F9BC
FREE = 0x12F9DC
# The buttons of the app Hello Tacoma, tried more often than other positions
BUTTONS = [(200, 250), (600, 250), (200, 390)]


class LongRun:
    def __init__(self, app_path, seed, forbidden):
        self.random = random.Random(seed)
        self.forbidden = forbidden
        self.errors = []
        self.log_lines = 0
        self.blocks = 0  # memory blocks in use, compared with the start
        self.player = Player()
        folder = os.path.dirname(os.path.abspath(app_path))
        for path in glob.glob(folder + '/*.png'):
            with open(path, 'rb') as file:
                self.player.add_file(os.path.basename(path), file.read())
        with open(app_path, 'rb') as file:
            self.player.start(file.read(), 1)
        self.player.listen(MALLOC, self.on_malloc)
        self.player.listen(FREE, self.on_free, 0)

    def on_malloc(self):
        self.blocks += 1

    def on_free(self, pointer):
        if pointer:
            self.blocks -= 1

    def position(self):
        """A random position outside the forbidden area."""
        while True:
            x, y = self.random.randrange(800), self.random.randrange(480)
            if not self.forbidden:
                return x, y
            x0, y0, x1, y1 = self.forbidden
            if not (x0 <= x <= x1 and y0 <= y <= y1):
                return x, y

    def do_something(self):
        player = self.player
        chance = self.random.random()
        if chance < 0.75:
            position = self.random.choice([*BUTTONS, self.position(), self.position()])
            player.tap(*position, 0.05, 0.05)
        elif chance < 0.85:
            player.down(*self.position())
            player.run(0.02)
            for _ in range(4):
                player.move(*self.position())
                player.run(0.02)
            player.up(*self.position())
            player.run(0.05)
        elif chance < 0.9:
            player.send(0x8817, b'\0' * 16)
            player.run(0.1)
        elif chance < 0.95:
            player.send(SHOW, pack32(self.random.randrange(2)))
            player.run(0.1)
        else:
            player.run(1.2)

    def read_log(self):
        for line in self.player.log:
            _, level, text = line
            if 1 <= level <= 4 or 'EXCEPT' in text or 'error' in text.lower():
                self.errors.append(line)
        self.log_lines += len(self.player.log)
        self.player.log.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('app', metavar='FILE.ujbc')
    parser.add_argument('events', type=int)
    parser.add_argument('seed', type=int, nargs='?', default=1)
    parser.add_argument('forbidden', metavar='X0,Y0,X1,Y1', nargs='?')
    options = parser.parse_args()
    forbidden = options.forbidden and [int(number) for number in options.forbidden.split(',')]

    test = LongRun(options.app, options.seed, forbidden)
    started = time.time()
    player = test.player
    print('start state', player.state())
    for event in range(options.events):
        test.do_something()
        test.read_log()
        if event % max(options.events // 10, 1) == 0 or event == options.events - 1:
            print(
                '%5d events, unit time %.0f s, PC %.0f s, state %d, player instructions %d, '
                'errors %d, exit %s, own memory %+d blocks since the start'
                % (
                    event + 1,
                    player.now(),
                    time.time() - started,
                    player.state(),
                    sum(player.instructions.values()),
                    len(test.errors),
                    player.proc.exit_reason,
                    test.blocks,
                ),
                flush=True,
            )
    for line in test.errors[:5]:
        print('error', line)
    failed = bool(test.errors or player.proc.exit_reason)
    print('FAILED' if failed else 'PASSED', '- log lines read:', test.log_lines)
    return failed


if __name__ == '__main__':
    sys.exit(main())
