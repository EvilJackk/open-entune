"""Step file for run_unit.py -x: touches the screen and saves pictures as the variable STEPS says.

    set STEPS=wait 2; key P; save apps; touch 130,307; compare apps screen1/layer_b0000000.png
    python run_unit.py -truck COPY -all -no io-pkt -u 34 -x steps/scripted.py

    wait SECONDS            lets the unit run (unit time)
    key H                   presses a button: H Home, A Audio, P Apps, I Info, U Setup, T Phone
    touch X,Y               a short tap
    swipe X,Y,X2,Y2
    down X,Y  move X,Y  up X,Y
    camera 1 | 0            reverse gear selected | no longer selected
    camera type             "a plain camera is there": the truck reports it once after the start,
                            then the caution page comes
    notify TEXT             starts our program notify
    save NAME               saves NAME.png
    savem NAME, savep NAME  only the menus | only the app (without data of the truck in it)
    compare NAME FILE       compares a saved picture with a real one, a FILE in the -truck folder

Pictures go to the current folder, with -truck that is "private"."""

import os

import numpy as np
from PIL import Image

from replay import on_black
from steps.helpers import (
    APPS,
    AUDIO,
    DOWN,
    HELD,
    HOME,
    INFO,
    PHONE,
    SETUP,
    UP,
    Screen,
    start_notify,
)

BUTTONS = {'H': HOME, 'A': AUDIO, 'P': APPS, 'I': INFO, 'U': SETUP, 'T': PHONE}
TOUCHES = {'down': DOWN, 'move': HELD, 'up': UP}


class Script:
    def __init__(self, unit):
        self.unit = unit
        self.screen = Screen(unit)
        self.pictures = {}

    def do(self, command, *args):
        screen = self.screen
        if command == 'wait':
            screen.go(float(args[0]))
        elif command == 'key':
            screen.press(BUTTONS[args[0]])
        elif command == 'touch':
            x, y = numbers(args[0])
            screen.touch(DOWN, x, y)
            screen.go(0.12)
            screen.touch(UP, x, y)
            screen.go(1.5)
        elif command == 'swipe':
            self.swipe(*numbers(args[0]))
        elif command in TOUCHES:
            screen.touch(TOUCHES[command], *numbers(args[0]))
            screen.go(0.3)
        elif command == 'camera':
            self.unit.graphics.camera('type' if args[0] == 'type' else int(args[0]))
            self.unit.graphics.wake()
            screen.go(1.5)
        elif command == 'notify':
            start_notify(self.unit, ' '.join(args) or 'Hello from the unit on the PC.')
            screen.go(3)
        elif command == 'save':
            self.save(args[0], screen.picture())
        elif command == 'savem':
            self.save(args[0], on_black(screen.menus.picture()))
        elif command == 'savep':
            self.save(args[0], on_black(screen.player.picture()))
        elif command == 'compare':
            name, real = args
            compare(name, self.pictures[name], self.unit.copy_folder + '/' + real)

    def swipe(self, x0, y0, x1, y1):
        self.screen.touch(DOWN, x0, y0)
        self.screen.go(0.03)
        for i in range(1, 9):
            self.screen.touch(HELD, x0 + (x1 - x0) * i // 8, y0 + (y1 - y0) * i // 8)
            self.screen.go(0.02)
        self.screen.touch(UP, x1, y1)
        self.screen.go(1.5)

    def save(self, name, picture):
        self.pictures[name] = picture.convert('RGB')
        self.pictures[name].save(name + '.png')
        menus, player = self.screen.menus, self.screen.player
        print(
            '%9.3f saved %s.png, %d pictures so far, app layer %s (%d pictures)'
            % (
                self.screen.now(),
                name,
                menus.pictures,
                'on' if player.visible else 'off',
                player.pictures,
            ),
            flush=True,
        )


def numbers(text):
    return [int(number) for number in text.split(',')]


def compare(name, picture, real_path):
    """Prints how much a picture differs from a real one. Saves diff_NAME.png, 8 times brighter."""
    real = Image.open(real_path).convert('RGB')
    difference = np.abs(np.array(picture).astype(int) - np.array(real).astype(int)).max(2)
    print('COMPARE %s with %s:' % (name, real_path[-30:]))
    for limit in (0, 2, 8, 32):
        count = int((difference > limit).sum())
        percent = 100 * count / difference.size
        print('  pixels different by more than %d: %d (%.2f %%)' % (limit, count, percent))
    print('  mean difference %.3f' % difference.mean())
    ys, xs = np.nonzero(difference > 8)
    if len(xs):
        area = (xs.min(), xs.max(), ys.min(), ys.max())
        print('  those by more than 8 lie in x %d to %d, y %d to %d' % area, flush=True)
    brighter = np.clip(difference * 8, 0, 255).astype('uint8')
    Image.fromarray(brighter).save('diff_%s.png' % name)


def run(unit):
    script = Script(unit)
    script.screen.draw()
    for step in os.environ.get('STEPS', '').split(';'):
        if step.strip():
            script.do(*step.split())
    print('drawing calls not replayed:', sorted(script.screen.menus.unknown))
