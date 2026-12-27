"""Touches and keys for run_unit.py -w test, -w app and -w MINUTES, where nobody has to click.

A plan is a list of (seconds since Home appeared, action, arguments of the action). Window.do() in
live.py carries the actions out. Positions are pixels of the 800 x 480 screen."""

import itertools
import random

from steps.helpers import APPS, AUDIO, DOWN, HELD, HOME, INFO, PHONE, SETUP, UP


def tap(seconds, x, y):
    return [(seconds, 'touch', DOWN, x, y), (seconds + 0.15, 'touch', UP, x, y)]


def press(seconds, button):
    return [(seconds, 'button', button, 1), (seconds + 0.2, 'button', button, 0)]


# -w test
TEST_PLAN = [
    *tap(1.0, 180, 348),  # nothing is there on the Home page
    (2.5, 'save'),
    *tap(2.6, 738, 32),  # the gear: Setup
    (4.5, 'save'),
    *tap(4.6, 103, 165),  # General
    (6.5, 'save'),
    *press(6.6, HOME),
    (8.5, 'save'),
    *press(8.6, AUDIO),
    (11.0, 'save'),
    (11.1, 'notify'),
    (14.5, 'save'),
    (15.0, 'end'),
]

# -w app: opens the app Hello Tacoma and goes back to Home
APP_PLAN = [
    *tap(1.0, 180, 348),
    *press(2.0, APPS),
    *tap(4.5, 180, 362),  # OK in the hint about apps on the phone
    *tap(6.5, 697, 440),  # right arrow
    (8.5, 'save'),
    *tap(8.6, 497, 165),  # the app's icon
    (11.0, 'save'),
    *tap(11.1, 630, 370),  # OK in the question about the phone's data plan
    (12.5, 'save'),
    (12.6, 'touch', DOWN, 200, 300),  # presses "Count up" and slides off the button
    (12.8, 'touch', HELD, 400, 330),
    (13.0, 'save'),
    (13.1, 'touch', UP, 400, 330),
    *press(13.5, HOME),
    (15.5, 'save'),
    (16.0, 'end'),
]

# -w test or -w app with the data of a truck and an app. The Apps page has another order there.
TRUCK_APP_PLAN = [
    *press(1.0, APPS),
    *tap(4.0, 697, 440),
    (6.5, 'save'),
    *tap(6.6, 301, 165),  # the app's icon
    (9.5, 'save'),
    *tap(9.6, 630, 370),  # OK in the question about the phone's data plan
    *tap(11.5, 200, 260),  # Count up
    *tap(12.5, 200, 260),
    (13.5, 'save'),
    *tap(13.6, 200, 390),  # Second page
    (16.0, 'save'),
    *tap(16.1, 400, 390),  # Back
    (18.0, 'camera', 1),
    (20.0, 'save'),
    (20.1, 'camera', 0),
    *press(23.0, HOME),
    (25.5, 'save'),
    (26.0, 'end'),
]

# The buttons of the Apps page and its right arrow
APPS_PAGE = [
    (301, 165),
    (498, 165),
    (696, 165),
    (103, 326),
    (301, 326),
    (498, 326),
    (696, 326),
    (696, 440),
]


def apps_page_plan(minutes):
    """-w MINUTES: opens everything on the Apps page again and again."""
    plan = []
    seconds = 1.0
    other_buttons = itertools.cycle((HOME, AUDIO, SETUP, PHONE))
    while seconds < minutes * 60 - 12:
        for x, y in APPS_PAGE:
            plan += press(seconds, APPS)
            plan += tap(seconds + 2, x, y)
            plan += tap(seconds + 4.5, 400, 240)
            plan += tap(seconds + 6, 738, 32)  # the back arrow of most pages
            plan += press(seconds + 7.5, next(other_buttons))
            plan.append((seconds + 9.5, 'memory'))
            seconds += 9.7
    plan += press(seconds, HOME)
    return plan + [(minutes * 60 - 3, 'save'), (minutes * 60, 'end')]


def random_app_plan(minutes, seed=1):
    """-w MINUTES with -truck and -app: opens the app and does random things in and around it."""
    rng = random.Random(seed)
    end = minutes * 60
    plan = press(1, APPS) + tap(4, 697, 440) + tap(6.6, 301, 165) + tap(9.6, 630, 370)
    seconds = 12
    steps = 0
    while seconds < end - 15:
        steps += 1
        chance = rng.random()
        if chance < 0.70:
            # Count up, Set to 0, Second page, Back, or anywhere
            anywhere = (rng.randrange(800), rng.randrange(480))
            places = ((200, 260), (590, 260), (200, 390), (400, 390), anywhere)
            plan += tap(seconds, *rng.choice(places))
            seconds += rng.uniform(0.2, 1.2)
        elif chance < 0.78:
            x, y = rng.randrange(100, 700), rng.randrange(80, 400)
            plan.append((seconds, 'touch', DOWN, x, y))
            for i in range(1, 8):
                plan.append((seconds + 0.03 * i, 'touch', HELD, min(799, x + 9 * i), y))
            plan.append((seconds + 0.3, 'touch', UP, min(799, x + 63), y))
            seconds += 0.8
        elif chance < 0.84:
            plan.append((seconds, 'camera', 1))
            plan.append((seconds + rng.uniform(0.5, 2), 'camera', 0))
            seconds += 4
        elif chance < 0.87:
            plan.append((seconds, 'notify'))
            plan += tap(seconds + 4, 600, 350)  # OK
            seconds += 5
        else:
            # Another page of the unit, then back into the app
            plan += press(seconds, rng.choice((HOME, AUDIO, SETUP, PHONE, INFO)))
            plan += press(seconds + 2.5, APPS)
            plan += tap(seconds + 5, 697, 440)
            plan += tap(seconds + 7, 301, 165)
            plan += tap(seconds + 9.5, 630, 370)
            seconds += 11
        if steps % 12 == 0:
            plan.append((seconds, 'memory'))
            seconds += 0.2
    plan += press(end - 12, APPS) + tap(end - 9.5, 697, 440) + tap(end - 7.5, 301, 165)
    plan += [(end - 3, 'save'), (end - 1, 'memory'), (end, 'end')]
    return sorted(plan, key=lambda event: event[0])


def choose_plan(unit, mode):
    """The plan for a value of the option -w. An empty one if the user has the mouse."""
    app_on_truck = unit.app and unit.overlay
    if mode in ('test', 'app'):
        if app_on_truck:
            return list(TRUCK_APP_PLAN)
        return list(APP_PLAN if mode == 'app' else TEST_PLAN)
    if mode[:1].isdigit():
        return (random_app_plan if app_on_truck else apps_page_plan)(float(mode))
    return []
