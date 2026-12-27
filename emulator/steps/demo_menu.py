"""Runs the programs notify and menu (programs/out) on the emulated unit and answers their messages.

Saves box_*.png. Run it from emulator/out/demo:

    python -W ignore ../../run_unit.py -all -no io-pkt -n 5 -t 280 -u 34 -x ../../steps/demo_menu.py
"""

from steps.helpers import HELLO, Screen, start_notify
from unit import ENV

OK = (628, 348)
YES = (218, 348)
NO = (578, 348)


def run(unit):
    screen = Screen(unit)
    screen.go(1)
    notify = start_notify(unit, HELLO)
    screen.go(4)
    screen.snap('box_1_message')
    screen.tap(*OK, 2)
    print('notify ended with', notify.exit_reason)

    menu = unit.spawn(
        '/tmp/stick/menu', ['menu', '/tmp/m.txt', '/tmp/stick/files.txt', '/tmp/log'], ENV, 10
    )
    screen.go(4)
    screen.snap('box_2_ready')
    screen.tap(*OK, 3)
    screen.snap('box_3_question_1')
    screen.tap(*NO, 4)
    screen.snap('box_4_question_2')
    screen.tap(*NO, 4)
    screen.snap('box_5_question_3')
    screen.tap(*NO, 4)
    screen.snap('box_6_finish')
    screen.tap(*YES, 4)
    screen.snap('box_7_end')
    screen.tap(*OK, 3)
    print('menu ended with', menu.exit_reason)
    print(bytes(unit.data('/tmp/m.txt') or b'').decode('latin1'))
