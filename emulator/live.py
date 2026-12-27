"""Shows the unit's screen in a window, for run_unit.py -w. The mouse is the touch panel.

    H Home, A Audio, P Apps, I Info, U Setup, T Phone     the buttons beside the screen
    N    starts our program notify, which shows a message box
    R    reversing camera on or off (its picture comes from hardware that is not here)
    S    saves the menus as window.png
    Esc  ends

With -w test, -w app or -w MINUTES a plan (plans.py) runs by itself and saves live_N.png.
"""

import collections
import ctypes
import time

import glfw
from OpenGL import GL as gl

from plans import choose_plan
from replay import HEIGHT, WIDTH, Replay, on_black
from steps.helpers import (
    APPS,
    AUDIO,
    DOWN,
    HELD,
    HELLO,
    HOME,
    INFO,
    PHONE,
    SETUP,
    UP,
    start_notify,
)

KEYS = {
    glfw.KEY_H: HOME,
    glfw.KEY_A: AUDIO,
    glfw.KEY_P: APPS,
    glfw.KEY_I: INFO,
    glfw.KEY_U: SETUP,
    glfw.KEY_T: PHONE,
}

# What the unit has done at a certain moment. busy: PC seconds spent in the emulator
Progress = collections.namedtuple('Progress', 'pc_time unit_time busy instructions pictures')


class Window:
    """The window, painted from two hidden layers: the menus in front, the app player behind."""

    def __init__(self, unit, keep_recording=False):
        self.unit = unit
        self.recording = []  # the drawing calls of the menus, for draw_recording.py
        self.keep_recording = keep_recording
        glfw.init()
        glfw.window_hint(glfw.RESIZABLE, 0)
        title = 'Entune unit on the PC: starting, about 15 seconds until Home ...'
        self.window = glfw.create_window(WIDTH, HEIGHT, title, None, None)
        glfw.make_context_current(self.window)
        glfw.swap_interval(0)
        glfw.set_mouse_button_callback(self.window, self.on_mouse_button)
        glfw.set_cursor_pos_callback(self.window, self.on_mouse_move)
        glfw.set_key_callback(self.window, self.on_key)
        self.player = Replay(share=self.window)
        self.menus = Replay(share=self.window)

        self.mouse = None  # last known position
        self.mouse_down = False
        self.held_message = None
        self.camera_on = False

        self.started = time.time()
        self.busy = 0.0
        self.last_picture = 0.0  # unit time when the menus finished it
        self.home = None  # Progress when the Home page appeared, None until then
        self.at_touch = None  # Progress at the last touch of a plan
        self.at_picture = None  # Progress at the last new picture of the menus
        self.saved = 0

    def now(self):
        return (self.unit.time_ns - self.unit.start_ns) / 1e9

    def progress(self):
        return Progress(
            time.time(), self.now(), self.busy, self.unit.counter.count, self.menus.pictures
        )

    def log(self, text):
        print('%9.3f %s' % (self.now(), text), flush=True)

    def touch(self, event, x, y):
        x = min(max(int(x), 0), WIDTH - 1)
        y = min(max(int(y), 0), HEIGHT - 1)
        self.unit.graphics.touch(event, x, y)
        self.unit.graphics.wake()
        if event != HELD:
            self.log('touch %s at %d,%d' % ('down' if event == DOWN else 'up', x, y))

    def press_button(self, button, pressed):
        self.unit.graphics.button(button, pressed)
        self.unit.graphics.wake()

    def set_camera(self, on):
        # The unit opens its transparent camera page.
        self.unit.graphics.camera(on)
        self.unit.graphics.wake()
        self.log('reversing camera %s' % ('start' if on else 'stop'))

    def notify(self):
        start_notify(self.unit, HELLO)
        self.log('program notify started')

    def on_mouse_button(self, window, button, action, modifiers):
        if button == glfw.MOUSE_BUTTON_LEFT:
            self.mouse_down = action == glfw.PRESS
            # The position of the click itself: the mouse may have moved on by now.
            position = self.mouse or glfw.get_cursor_pos(window)
            self.touch(DOWN if self.mouse_down else UP, *position)

    def on_mouse_move(self, window, x, y):
        self.mouse = (x, y)
        if self.mouse_down:
            inbox = self.unit.graphics.inbox
            if inbox and inbox[-1] is self.held_message:
                inbox.pop()  # not taken by the unit yet: only the newest position counts
            self.touch(HELD, x, y)
            self.held_message = inbox[-1] if inbox else None

    def on_key(self, window, key, scancode, action, modifiers):
        if key == glfw.KEY_ESCAPE:
            glfw.set_window_should_close(window, 1)
        elif key == glfw.KEY_S and action != glfw.RELEASE:
            self.menus.picture().save('window.png')
        elif key == glfw.KEY_N and action == glfw.PRESS:
            self.notify()
        elif key == glfw.KEY_R and action == glfw.PRESS:
            self.camera_on = not self.camera_on
            self.set_camera(self.camera_on)
        elif key in KEYS and action != glfw.REPEAT:
            self.press_button(KEYS[key], action)

    def draw(self):
        """Draws what the programs have recorded. Returns True if the window needs a new picture."""
        recorder = self.unit.graphics
        menu_calls, recorder.recorded = recorder.recorded, []
        player_calls, recorder.player.recorded = recorder.player.recorded, []
        if self.keep_recording:
            self.recording += menu_calls

        was_visible = self.player.visible
        new_player_picture = self.player.play(player_calls) and self.player.visible
        finished = self.menus.play(menu_calls)
        for unit_time in finished:
            on_pc = time.time() - self.started
            print('%9.3f new picture, %.1f s on the PC' % (unit_time, on_pc), flush=True)
        if finished:
            if self.at_picture is None:
                # With its first picture the truck reports once that it has a plain camera. Without
                # that the unit ignores the signal of the reversing camera.
                self.unit.graphics.camera('type')
                self.unit.graphics.wake()
            self.last_picture = finished[-1]
            self.at_picture = self.progress()
        return finished or new_player_picture or self.player.visible != was_visible

    def check_home(self):
        """Home is there when nothing was drawn for 0.4 s after the second picture."""
        if self.menus.pictures >= 2 and self.now() > self.last_picture + 0.4:
            self.home = self.progress()
            glfw.set_window_title(
                self.window,
                'Entune unit on the PC (mouse = touch; H Home, P Apps, A Audio, U Setup, '
                'N notify, R reverse on/off, Esc end)',
            )
            print(
                'Home screen is there, %.1f s on the PC, unit time %.1f s'
                % (self.home.pc_time - self.started, self.home.unit_time),
                flush=True,
            )

    def paint(self):
        """Paints black, then the app player if it is visible, then the menus, blended by alpha."""
        glfw.make_context_current(self.window)
        gl.glViewport(0, 0, WIDTH, HEIGHT)
        gl.glClearColor(0, 0, 0, 1)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT)
        gl.glEnable(gl.GL_TEXTURE_2D)
        gl.glEnable(gl.GL_BLEND)
        gl.glBlendFunc(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA)
        for layer in self.visible_layers():
            gl.glBindTexture(gl.GL_TEXTURE_2D, layer.texture)
            gl.glBegin(gl.GL_QUADS)
            for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                gl.glTexCoord2f((x + 1) / 2, (y + 1) / 2)
                gl.glVertex2f(x, y)
            gl.glEnd()
        glfw.swap_buffers(self.window)

    def visible_layers(self):
        return [self.player, self.menus] if self.player.visible else [self.menus]

    def save_picture(self):
        if self.at_touch and self.at_picture.pictures > self.at_touch.pictures:
            first, last = self.at_touch, self.at_picture
            print(
                'touch to last new picture: %.0f ms on the wall, %.0f ms of work, '
                '%.2f M instructions, %d pictures'
                % (
                    (last.pc_time - first.pc_time) * 1e3,
                    (last.busy - first.busy) * 1e3,
                    (last.instructions - first.instructions) / 1e6,
                    last.pictures - first.pictures,
                ),
                flush=True,
            )
        self.saved += 1
        name = 'live_%d.png' % self.saved
        on_black(*[layer.picture() for layer in self.visible_layers()]).convert('RGB').save(name)
        print('saved', name, flush=True)

    def print_memory(self):
        ended = [proc.name for proc in self.unit.procs.values() if proc.exit_reason]
        print(
            'memory %d MB after %d s, crashed or ended programs: %s'
            % (memory_used(), time.time() - self.home.pc_time, ended),
            flush=True,
        )

    def print_summary(self):
        now = self.progress()
        seconds = now.pc_time - self.home.pc_time
        print(
            'since Home: %.1f s on the wall, unit time %.1f s, busy %.1f %%, %.1f M instructions'
            % (
                seconds,
                now.unit_time - self.home.unit_time,
                100 * (now.busy - self.home.busy) / seconds,
                (now.instructions - self.home.instructions) / 1e6,
            ),
            flush=True,
        )

    def advance_unit(self):
        if self.home is None:
            self.unit.run(0.05)  # the boot runs as fast as it can
        else:
            # Afterwards unit time follows the clock on the wall.
            started = time.time()
            target = self.home.unit_time + started - self.home.pc_time
            self.unit.run(0.05, unit_seconds=target)
            self.busy += time.time() - started

    def do(self, action, *args):
        """One step of a plan."""
        if action == 'touch':
            self.at_touch = self.progress()
            self.touch(*args)
        elif action == 'button':
            button, pressed = args
            self.press_button(button, pressed)
            self.log('button %s %s' % (button, 'down' if pressed else 'up'))
        elif action == 'camera':
            self.set_camera(*args)
        elif action == 'notify':
            self.notify()
        elif action == 'save':
            self.save_picture()
        elif action == 'memory':
            self.print_memory()

    def loop(self, plan):
        """Runs the unit until the window is closed or the plan ends."""
        while not glfw.window_should_close(self.window) and not self.unit.stop:
            glfw.poll_events()
            self.advance_unit()
            changed = self.draw()
            if self.home is None:
                self.check_home()
            if changed:
                self.paint()
            elif self.home:
                time.sleep(0.004)
            if self.home and plan and time.time() - self.home.pc_time > plan[0][0]:
                _, action, *args = plan.pop(0)
                if action == 'end':
                    break
                self.do(action, *args)


def memory_used():
    """Memory in use by this process in MB (working set)."""
    counters = (ctypes.c_size_t * 10)()  # PROCESS_MEMORY_COUNTERS
    get_current_process = ctypes.windll.kernel32.GetCurrentProcess
    get_current_process.restype = ctypes.c_void_p
    ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(get_current_process()), counters, ctypes.sizeof(counters)
    )
    return counters[2] >> 20


def show(unit, mode):
    """Shows the unit until the window is closed. mode is the value of run_unit.py -w."""
    window = Window(unit, keep_recording=mode in ('test', 'app'))
    window.loop(choose_plan(unit, mode))
    if window.home:
        window.print_summary()
    unit.graphics.recorded = window.recording
    print('drawing calls not replayed:', sorted(window.menus.unknown), flush=True)
    glfw.terminate()
    return 'window closed'
