"""Opens the custom app Hello Tacoma from its icon, uses it and closes it.

Saves app_*.png and the animation app.gif (docs/images). Run it from emulator/out/demo:

    python -W ignore ../../run_unit.py -app ../../my_app -all -no io-pkt -n 5 -t 250 -u 34 ^
        -x ../../steps/demo_app.py
"""

import os

from PIL import Image, ImageDraw

from steps.helpers import APPS, DOWN, UP, Screen

GIF_SIZE = (560, 336)
# The app's own colors. They get a place in the palette, so that small areas keep them.
APP_COLORS = [
    (240, 120, 0),
    (255, 208, 0),
    (200, 16, 46),
    (32, 112, 64),
    (32, 64, 192),
    (107, 140, 255),
    (128, 104, 0),
    (120, 60, 0),
]


class Animation:
    """Pictures of the screen with a finger drawn on them."""

    def __init__(self, screen):
        self.screen = screen
        self.finger = (400, 300)
        self.frames = []  # (picture, milliseconds)

    def add_frame(self, milliseconds, pressed=False):
        # Drawn at double size and scaled down, for smooth edges
        overlay = Image.new('RGBA', (1600, 960), (0, 0, 0, 0))
        x, y = self.finger[0] * 2, self.finger[1] * 2
        radius = 34 if pressed else 44
        ImageDraw.Draw(overlay).ellipse(
            (x - radius, y - radius, x + radius, y + radius),
            fill=(255, 255, 255, 150 if pressed else 60),
            outline=(255, 255, 255, 230),
            width=5,
        )
        picture = self.screen.picture()
        picture.alpha_composite(overlay.resize((800, 480), Image.LANCZOS))
        self.frames.append((picture.convert('RGB'), milliseconds))

    def move_finger(self, x, y, steps=5):
        x0, y0 = self.finger
        for i in range(1, steps + 1):
            self.finger = (x0 + (x - x0) * i // steps, y0 + (y - y0) * i // steps)
            self.add_frame(50)

    def press(self, x, y, wait=1.2):
        """Moves the finger there, presses, lets go and waits for the unit's answer."""
        self.move_finger(x, y)
        self.screen.touch(DOWN, x, y)
        self.screen.go(0.15)
        self.add_frame(180, pressed=True)
        self.screen.touch(UP, x, y)
        self.screen.go(wait)

    def save(self, name):
        pictures = [picture.resize(GIF_SIZE, Image.LANCZOS) for picture, _ in self.frames]
        width, height = GIF_SIZE

        # One palette for all frames, made from four of them and a row with the app's colors
        sample = Image.new('RGB', (width, height * 5))
        for i in range(4):
            sample.paste(pictures[i * len(pictures) // 4], (0, height * i))
        for i, color in enumerate(APP_COLORS):
            sample.paste(color, (70 * i, height * 4, 70 * i + 70, height * 5))
        palette = sample.quantize(128, dither=Image.NONE)

        first, *others = [p.quantize(palette=palette, dither=Image.NONE) for p in pictures]
        first.save(
            name,
            save_all=True,
            append_images=others,
            duration=[milliseconds for _, milliseconds in self.frames],
            loop=0,
            optimize=True,
        )
        print(name, len(pictures), 'frames', os.path.getsize(name) // 1024, 'KB')


def run(unit):
    screen = Screen(unit)
    animation = Animation(screen)
    screen.go(1)
    screen.key(APPS, 2.5)
    screen.tap(180, 362, 2)  # OK in the unit's hint about apps on the phone
    animation.add_frame(900)

    animation.press(697, 440, 2)  # right arrow: the second page has the icon
    animation.add_frame(900)
    screen.snap('app_1_icon')
    animation.press(497, 165, 3)  # the icon
    # OK in the unit's question about the phone's data plan, left out of the GIF
    screen.tap(630, 370, 1.5)
    animation.add_frame(1000)
    screen.snap('app_2_open')

    for _ in range(3):
        animation.press(200, 260, 0.6)  # Count up
        animation.add_frame(350)
    screen.snap('app_3_count')

    animation.press(200, 390, 1)  # Second page
    animation.add_frame(700)
    screen.snap('app_4_second_page')
    for _ in range(3):
        screen.go(1)
        animation.add_frame(800)
    animation.press(400, 390, 1)  # Back
    animation.add_frame(1100)
    screen.snap('app_5_back')
    animation.press(590, 390, 2)  # Close
    animation.add_frame(1500)
    screen.snap('app_6_closed')
    animation.save('app.gif')
