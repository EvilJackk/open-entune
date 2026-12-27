"""The .ujbc file format, version 3: types, sections, elements, instructions and functions.

There is no public description of it. All of this was worked out from the unit's player,
UIEPExec.exe (docs/app-format.md). Only what was seen to work in the real player is allowed here.
"""

# The player compares this text and refuses a file without it.
OWNER = 'Copyright UIEvolution Inc.'

# Arrays exist in the format, but nothing here writes or accepts them.
INT, STR, BOOL, ARR, OBJ, VOID = 0, 1, 2, 3, 4, 7
TYPE_NAMES = {
    INT: 'int',
    STR: 'string',
    BOOL: 'bool',
    ARR: 'array',
    OBJ: 'object',
    VOID: 'void',
}


class AppError(Exception):
    """The source or the compiled file is refused."""


def types(letters):
    """Turns a signature such as 'sii' into a list of types."""
    return [{'i': INT, 's': STR, 'b': BOOL, 'o': OBJ, 'v': VOID}[letter] for letter in letters]


# Sections of the app part, in the order in which they must appear.
SECTION_STRINGS = 0x0A
SECTION_CODE = 0x10
SECTION_STATE_VARIABLES = 0x04
SECTION_VARIABLES = 0x05
SECTION_FUNCTIONS = 0x06
SECTION_TRANSITIONS = 0x09
SECTION_START = 0x08
SECTION_ORDER = [
    SECTION_STRINGS,
    SECTION_CODE,
    SECTION_STATE_VARIABLES,
    SECTION_VARIABLES,
    SECTION_FUNCTIONS,
    SECTION_TRANSITIONS,
    SECTION_START,
]

# Parts of a transition, in ascending order.
PART_ELEMENTS = 1
PART_SCRIPT = 4
PART_HANDLERS = 5


def _attributes(text):
    """'x y text:s' becomes [('x', INT), ('y', INT), ('text', STR)]."""
    pairs = [word.partition(':') for word in text.split()]
    return [(name, types(letter or 'i')[0]) for name, _, letter in pairs]


# Name of an element: its number and its attributes in the order of the bits in the attribute mask.
# sx, sy, swidth and sheight are the position and size of the part taken from a picture.
ELEMENTS = {
    'label': (0, _attributes('text:s x y color back style size face:s')),
    'image': (1, _attributes('url:s sx sy x y width height alpha swidth sheight')),
    'box': (2, _attributes('x y width height line fill clip:b rx ry')),
    'text': (9, _attributes('text:s x y width height color back style size face:s')),
}
ELEMENT_NAMES = {number: name for name, (number, _) in ELEMENTS.items()}

EVENT_SELECT = 0
EVENT_POINTER = 14
EVENTS = {EVENT_SELECT: 'select', 12: 'key down', 13: 'key up', EVENT_POINTER: 'pointer'}

# Instructions. The player is a stack machine.
RET = 0x00
PUSH_INT32 = 0x01
PUSH_INT8 = 0x02
TRUE = 0x03
FALSE = 0x04
NULL = 0x05
ADD = 0x10
SUBTRACT = 0x11
MULTIPLY = 0x12
DIVIDE = 0x13
MODULO = 0x14
MIN = 0x15
MAX = 0x16
EQUAL = 0x20
LESS = 0x21
GREATER = 0x22
AND = 0x23
OR = 0x24
NOT = 0x25
IS_NULL = 0x26
PUSH_STRING = 0x60
JUMP = 0x61
JUMP_IF_FALSE = 0x62

# These carry a type in the lower three bits.
POP = 0x08
TO_STRING = 0x18
STORE = 0x48
LOAD = 0x68
CALL_FUNCTION = 0x88
CALL_BUILTIN = 0xA8
CALL_METHOD = 0xE8

# Added to PUSH_STRING, JUMP, JUMP_IF_FALSE, STORE and LOAD: the operand comes from the stack.
WIDE = 0x10

# Instructions without an operand: name, types taken from the stack (top first), type pushed.
OPERATIONS = {
    TRUE: ('true', '', 'b'),
    FALSE: ('false', '', 'b'),
    NULL: ('null', '', 'o'),
    ADD: ('add', 'ii', 'i'),
    SUBTRACT: ('sub', 'ii', 'i'),
    MULTIPLY: ('mul', 'ii', 'i'),
    DIVIDE: ('div', 'ii', 'i'),
    MODULO: ('mod', 'ii', 'i'),
    MIN: ('min', 'ii', 'i'),
    MAX: ('max', 'ii', 'i'),
    EQUAL: ('equal', 'ii', 'b'),
    LESS: ('less', 'ii', 'b'),
    GREATER: ('greater', 'ii', 'b'),
    AND: ('and', 'bb', 'b'),
    OR: ('or', 'bb', 'b'),
    NOT: ('not', 'b', 'b'),
    IS_NULL: ('isnull', 'o', 'b'),
}

# Built-in functions: name, arguments, result. The first argument is on top of the stack.
# 's*' stands for one or more strings.
BUILTINS = {
    0x00: ('strcat', 's*', 's'),
    0x01: ('strequal', 'ss', 'b'),
    0x02: ('strlen', 's', 'i'),
    0x03: ('time', '', 'i'),
    0x04: ('rand', 'i', 'i'),
    0x0D: ('substring', 'sii', 's'),
    0x0E: ('strtoint', 's', 'i'),
    0x11: ('textwidth', 'siis', 'i'),
    0x12: ('textheight', 'iis', 'i'),
    0x18: ('trace', 's', 'v'),
    0x49: ('eventInt', 'i', 'i'),
    0x4A: ('eventString', 'i', 's'),
    0x55: ('createInstance', 's', 'o'),
    0x58: ('getInterface', 'os', 'o'),
}

# Found by reading the player, but never run. The checker refuses them.
UNTESTED_BUILTINS = {
    0x05: ('string5', 's', 's'),
    0x06: ('link', 's', 'v'),
    0x07: ('unload', '', 'v'),
    0x08: ('clear_link', 's', 'v'),
    0x0A: ('raise', 's', 'v'),
    0x0B: ('return', '', 'v'),
    0x0C: ('prefetch', 's', 'v'),
    0x0F: ('attrInt', 'i', 'i'),
    0x10: ('attrString', 'i', 's'),
    0x14: ('capability', 'i', 'b'),
    0x15: ('browseTo', 's', 'v'),
    0x16: ('phoneTo', 's', 'v'),
    0x17: ('freeCache', 's', 'v'),
    0x24: ('hostCall', 'i', 'b'),
    0x25: ('clock', '', 'i'),
    0x4B: ('eventBool', 'i', 'b'),
    0x54: ('extensionThere', 's', 'b'),
}

# Methods of the unit's own components: arguments and result. The components share the numbers.
#   toy_NavSystem:   1 read a state, 2 read data, 3 send an event ("ready"),
#                    6 set the display state (0 closes the app), 7 read it, 11 reset the watchdog
#   toy_NavFunction: 1 beep, 5 message box
#   ux_File:         5 read a file, the result is a uie_Bytes, or no object
#   uie_Bytes:       0 its content as a string
METHODS = {
    0: [('', 's')],
    1: [('i', 'i')],
    2: [('i', 's')],
    3: [('iiis', 'i')],
    5: [('si', 'i'), ('s', 'o')],
    6: [('i', 'i')],
    7: [('', 'i')],
    11: [('', 'v')],
}
