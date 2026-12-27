"""What the step files and live.py share: the unit's buttons, touch events, starting our programs,
and a hidden screen that can be touched and photographed.

A step file is a Python file with a function run(unit). run_unit.py -x calls it after the boot,
run_unit.py -pre before taskmgr.exe has run."""

from entune_config import REPO
from replay import Replay, on_black
from unit import ENV

# Touch events as the touch chip reports them
DOWN, HELD, UP = 2, 1, 4
# Buttons beside the screen: byte and bit in message 0x211
HOME = (4, 3)
AUDIO = (1, 2)
APPS = (4, 4)
INFO = (2, 4)
SETUP = (2, 3)
PHONE = (1, 1)

HELLO = 'Hello from the emulator. A small program from this repo sent this message.'


def start_notify(unit, text):
    """Starts our program notify, which shows a message box. Its report goes to /tmp/r.txt.

    The folder programs/out appears in the unit as /tmp/stick."""
    if not any(mount[0] == '/tmp/stick' for mount in unit.mounts):
        unit.mounts.insert(0, ('/tmp/stick', REPO + '/programs/out'))
    return unit.spawn('/tmp/stick/notify', ['notify', '/tmp/r.txt', text], ENV, 10)


class Screen:
    """The unit's screen without a visible window. All times are seconds of unit time.

    There are two layers as in the unit: the menus in front, the app player behind."""

    def __init__(self, unit):
        self.unit = unit
        self.menus = Replay()
        self.player = Replay()

    def now(self):
        return (self.unit.time_ns - self.unit.start_ns) / 1e9

    def draw(self):
        """Draws what the programs have recorded since the last time."""
        recorder = self.unit.graphics
        menu_calls, recorder.recorded = recorder.recorded, []
        player_calls, recorder.player.recorded = recorder.player.recorded, []
        self.menus.play(menu_calls)
        self.player.play(player_calls)

    def go(self, seconds):
        """Lets the unit run."""
        self.unit.run(120, unit_seconds=self.now() + seconds)
        self.draw()

    def touch(self, event, x, y):
        self.unit.graphics.touch(event, x, y)
        self.unit.graphics.wake()

    def tap(self, x, y, after=1.5):
        self.unit.trace_line('STEP tap %d,%d' % (x, y))
        print('%8.3f tap %d,%d' % (self.now(), x, y))
        self.touch(DOWN, x, y)
        self.go(0.15)
        self.touch(UP, x, y)
        self.go(after)

    def key(self, button, after=1.5):
        self.unit.trace_line('STEP key %s' % (button,))
        print('%8.3f key %s' % (self.now(), button))
        self.press(button, after)

    def press(self, button, after=1.5):
        self.unit.graphics.button(button, 1)
        self.unit.graphics.wake()
        self.go(0.15)
        self.unit.graphics.button(button, 0)
        self.unit.graphics.wake()
        self.go(after)

    def picture(self):
        """Both layers as an RGBA picture."""
        self.draw()
        if self.player.visible:
            return on_black(self.player.picture(), self.menus.picture())
        return on_black(self.menus.picture())

    def snap(self, name, layers=False):
        """Saves a picture as name.png. With layers also name_menu.png and name_player.png."""
        self.picture().convert('RGB').save(name + '.png')
        state = 'visible' if self.player.visible else 'hidden'
        print('%8.3f picture %s.png, player window %s' % (self.now(), name, state))
        if layers:
            menus = self.menus.picture()
            menus.save(name + '_menu.png')
            self.player.picture().save(name + '_player.png')
            alpha = menus.getchannel('A')
            transparent = alpha.histogram()[0] / (alpha.width * alpha.height)
            print('   menu layer: alpha %d to %d,' % alpha.getextrema(), end=' ')
            print('transparent part %.3f' % transparent)
