"""Runs every instruction and built-in function that the compiler uses in the unit's real player.

    python test_opcodes.py

One app runs small pieces of code. Each writes its result to the player's log as "name = result".
Results that nobody can know in advance, such as text widths, are only shown ("read:")."""

import sys

import ujbc
from player import Player
from ujbc import BOOL, INT, OBJ, STR, VOID, File

UNKNOWN = '?'

# Instructions without a method in ujbc.Code
NULL = 0x05
DROP_INT, DROP_STR, DROP_BOOL, DROP_OBJ = 0x08, 0x09, 0x0A, 0x0C
SUB = 0x11
NOT = 0x25
IS_NULL = 0x26
JUMP = 0x61
JUMP_IF_FALSE = 0x62
# Wide forms: the index comes from the stack. The type is added to store and load.
WIDE_STORE = 0x58
WIDE_STRING = 0x70
WIDE_LOAD = 0x78


def divide(a, b):
    """Division as in the player: rounds towards 0."""
    return int(a / b)


ARITHMETIC = [
    (0x10, 'add', lambda a, b: a + b),
    (0x11, 'sub', lambda a, b: a - b),
    (0x12, 'mul', lambda a, b: a * b),
    (0x13, 'div', divide),
    (0x14, 'mod', lambda a, b: a - b * divide(a, b)),
    (0x15, 'min', min),
    (0x16, 'max', max),
]
COMPARISONS = [
    (0x20, 'equal', lambda a, b: a == b),
    (0x21, 'less', lambda a, b: a < b),
    (0x22, 'greater', lambda a, b: a > b),
]
LOGIC = [
    (0x23, 'and', lambda a, b: a and b),
    (0x24, 'or', lambda a, b: a or b),
]

# State variables of the test app. A change can start a transition.
STATE_INT, STATE_STR, STATE_BOOL = 0, 1, 2
STATE_TYPES = [INT, STR, BOOL]
# Its other variables. The last three are not used.
VAR_INT, VAR_STR, VAR_BOOL, VAR_OBJ = 3, 4, 5, 6
VAR_TYPES = [INT, STR, BOOL, OBJ, INT, STR, BOOL]
# Parameters and variables of its functions: they are numbered after all others.
SUBTRACT_A, SUBTRACT_B, SUBTRACT_RESULT, DOUBLE_TEXT = 10, 11, 12, 13
# A file beside the app
NOTE, NOTE_TEXT = 'note.txt', 'a note \u00b0'
# Its functions
SUBTRACT, DOUBLE, TRACE, IS_TRUE = 1, 2, 3, 4


class TestApp:
    def __init__(self):
        self.file = File()
        self.file.svars = STATE_TYPES
        self.file.vars = VAR_TYPES
        self.code = self.file.code
        self.expected = {}  # name: line in the log

    def string(self, text):
        self.code.str(self.file.sidx(text))

    def trace(self, text):
        self.string(text)
        self.code.fun('trace')

    def result(self, name, value, type=INT):
        """Logs the value on top of the stack. value is what it should be."""
        self.code.tostr(type)
        self.string(name + ' = ')
        self.code.fun('strcat', 2)
        self.code.fun('trace')
        if type == BOOL:
            value = int(value)
        self.expected[name] = '%s = %s' % (name, value)

    def build(self):
        self.file.init = self.code.here()
        self.constants()
        self.operators()
        self.objects()
        self.variables()
        self.wide_variables()
        self.jumps()
        self.drops()
        self.string_functions()
        self.other_functions()
        self.own_functions()
        self.native_methods()
        self.files()
        self.state_changes()
        self.code.ret()
        self.define_functions()
        self.define_transitions()
        return self.file.build()

    def constants(self):
        for value in (0, 1, -1, 127, -128, 128, -129, 65536, -65536, 2147483647, -2147483648):
            self.code.int(value)
            self.result('push %d' % value, value)

    def operators(self):
        code = self.code
        for opcode, name, function in ARITHMETIC:
            for a, b in ((17, 5), (-17, 5), (17, -5)):
                code.int(b)
                code.int(a)
                code.op(opcode)
                self.result('%s %d %d' % (name, a, b), function(a, b))
        for opcode, name, function in COMPARISONS:
            for a, b in ((1, 2), (2, 1), (2, 2)):
                code.int(b)
                code.int(a)
                code.op(opcode)
                self.result('%s %d %d' % (name, a, b), function(a, b), BOOL)
        for opcode, name, function in LOGIC:
            for a in (False, True):
                for b in (False, True):
                    code.bool(b)
                    code.bool(a)
                    code.op(opcode)
                    self.result('%s %d %d' % (name, a, b), function(a, b), BOOL)
        for a in (False, True):
            code.bool(a)
            code.op(NOT)
            self.result('not %d' % a, not a, BOOL)

    def objects(self):
        code = self.code
        code.op(NULL)
        code.op(IS_NULL)
        self.result('isnull null', True, BOOL)
        self.string('toy_NavFunction')
        code.fun('createInstance')
        code.store(VAR_OBJ, OBJ)
        code.load(VAR_OBJ, OBJ)
        code.op(IS_NULL)
        self.result('isnull object', False, BOOL)

    def variables(self):
        code = self.code
        code.int(77)
        code.store(VAR_INT, INT)
        code.load(VAR_INT, INT)
        self.result('int variable', 77)
        self.string('abc')
        code.store(VAR_STR, STR)
        code.load(VAR_STR, STR)
        self.result('string variable', 'abc', STR)
        code.bool(True)
        code.store(VAR_BOOL, BOOL)
        code.load(VAR_BOOL, BOOL)
        self.result('bool variable', True, BOOL)

    def wide_variables(self):
        """The instructions for more than 256 variables or strings."""
        code = self.code

        def store_and_load(variable, type):
            code.int(variable)
            code.op(WIDE_STORE | type)
            code.int(variable)
            code.op(WIDE_LOAD | type)

        code.int(5)
        store_and_load(VAR_INT, INT)
        self.result('int variable, wide form', 5)
        self.string('wide')
        store_and_load(VAR_STR, STR)
        self.result('string variable, wide form', 'wide', STR)
        code.bool(False)
        store_and_load(VAR_BOOL, BOOL)
        self.result('bool variable, wide form', False, BOOL)
        code.load(VAR_OBJ, OBJ)
        store_and_load(VAR_OBJ, OBJ)
        code.op(IS_NULL)
        self.result('object variable, wide form, isnull', False, BOOL)
        code.int(self.file.sidx('by wide index'))
        code.op(WIDE_STRING)
        self.result('string, wide form', 'by wide index', STR)

    def jumps(self):
        self.jump('after jump', 1)
        for condition in (False, True):
            self.jump_if_false('jump if false, %d' % condition, condition)
        for condition in (False, True):
            self.jump_if_false('long jump if false, %d' % condition, condition, distance=40)
        self.jump('after long jump', 2, distance=40)

    def jump(self, name, value, distance=0):
        code = self.code
        target = code.new()
        code.jump(JUMP, target)
        self.filler(distance)
        self.trace('NOT JUMPED')
        code.label(target)
        code.int(value)
        self.result(name, value)

    def jump_if_false(self, name, condition, distance=0):
        """The variable gets 10 or 11 before the jump and 99 if the code goes on without a jump."""
        code = self.code
        target = code.new()
        code.int(int(condition) + 10)
        code.store(VAR_INT, INT)
        code.bool(condition)
        code.jump(JUMP_IF_FALSE, target)
        self.filler(distance)
        code.int(99)
        code.store(VAR_INT, INT)
        code.label(target)
        code.load(VAR_INT, INT)
        self.result(name, 99 if condition else 10)

    def filler(self, count):
        """Code without effect. With 40 of these a jump needs its long form."""
        for i in range(count):
            self.code.int(1000 + i)
            self.code.op(DROP_INT)

    def drops(self):
        code = self.code
        code.int(4)
        code.int(3)
        code.op(DROP_INT)
        self.result('pop int', 4)
        code.int(5)
        self.string('x')
        code.op(DROP_STR)
        self.result('pop string', 5)
        code.int(6)
        code.bool(True)
        code.op(DROP_BOOL)
        self.result('pop bool', 6)
        code.int(7)
        code.op(NULL)
        code.op(DROP_OBJ)
        self.result('pop object', 7)

    def string_functions(self):
        code = self.code
        self.string('c')
        self.string('b')
        self.string('a')
        code.fun('strcat', 3)
        self.result('strcat a b c', 'abc', STR)
        self.string('b')
        self.string('a')
        code.fun('strequal')
        self.result('strequal a b', False, BOOL)
        self.string('a')
        self.string('a')
        code.fun('strequal')
        self.result('strequal a a', True, BOOL)
        self.string('h\u00e9llo')
        code.fun('strlen')
        self.result('strlen', 5)
        for first, last in ((1, 3), (0, 5), (2, 2), (3, 99)):
            code.int(last)
            code.int(first)
            self.string('Tacoma')
            code.fun('substring')
            self.result('substring Tacoma %d %d' % (first, last), UNKNOWN, STR)
        for text in ('42', '-7', '12x', 'x', '', ' 5', '0x10', '99999999999'):
            self.string(text)
            code.fun('strtoint')
            self.result('strtoint %r' % text, UNKNOWN)

    def other_functions(self):
        code = self.code
        for _ in range(6):
            code.int(10)
            code.fun('rand')
            self.result('rand 10', UNKNOWN)
        code.fun('time')
        self.result('time', UNKNOWN)
        code.int(1)
        code.fun('rand')
        self.result('rand 1', 16807)
        for style in (0, 1, 2):
            self.string('')
            code.int(0)
            code.int(style)
            self.string('Hello')
            code.fun('textwidth')
            self.result('textwidth Hello style %d' % style, UNKNOWN)
            self.string('')
            code.int(0)
            code.int(style)
            code.fun('textheight')
            self.result('textheight style %d' % style, UNKNOWN)

    def own_functions(self):
        code = self.code
        code.int(20)
        code.int(10)
        code.call(SUBTRACT, 2, INT)
        self.result('own function 10 20', -10)
        self.string('q')
        code.call(DOUBLE, 1, STR)
        self.result('own string function', 'qq', STR)
        code.call(TRACE, 0, VOID)
        code.call(IS_TRUE, 0, BOOL)
        self.result('own bool function', True, BOOL)

    def native_methods(self):
        code = self.code
        self.string('toy_INavFunction')
        code.load(VAR_OBJ, OBJ)
        code.fun('getInterface')
        code.op(IS_NULL)
        self.result('getInterface, isnull', False, BOOL)
        code.int(2)
        code.load(VAR_OBJ, OBJ)
        code.method(1, 1, INT)
        self.result('toy_NavFunction 1 (beep 2)', UNKNOWN)

    def files(self):
        code = self.code
        self.string('ux_File')
        code.fun('createInstance')
        code.store(VAR_OBJ, OBJ)
        for name, is_missing in ((NOTE, False), ('missing.txt', True), ('/open_entune/1/2', True)):
            self.string(name)
            code.load(VAR_OBJ, OBJ)
            code.method(5, 1, OBJ)
            code.op(IS_NULL)
            self.result('ux_File 5 %s, isnull' % name, is_missing, BOOL)
        self.string(NOTE)
        code.load(VAR_OBJ, OBJ)
        code.method(5, 1, OBJ)
        code.method(0, 0, STR)
        self.result('uie_Bytes 0', NOTE_TEXT, STR)

    def state_changes(self):
        """Each of these starts a transition of define_transitions()."""
        code = self.code
        self.string('two')
        code.store(STATE_STR, STR)
        code.bool(True)
        code.store(STATE_BOOL, BOOL)
        code.int(-300)
        code.store(STATE_INT, INT)
        code.int(70000)
        code.store(STATE_INT, INT)

    def define_functions(self):
        code = self.code
        subtract = code.here()
        code.load(SUBTRACT_B, INT)
        code.load(SUBTRACT_A, INT)
        code.op(SUB)
        code.store(SUBTRACT_RESULT, INT)
        code.load(SUBTRACT_RESULT, INT)
        code.ret()

        double = code.here()
        code.load(DOUBLE_TEXT, STR)
        code.load(DOUBLE_TEXT, STR)
        code.fun('strcat', 2)
        code.ret()

        trace = code.here()
        self.trace('own void function')
        code.ret()

        is_true = code.here()
        code.bool(True)
        code.ret()

        nothing = code.here()
        code.ret()

        # Result type, types of the parameters, types of the variables, code
        self.file.funcs = [
            (VOID, [], [], nothing),
            (INT, [INT, INT], [INT], subtract),
            (STR, [STR], [], double),
            (VOID, [], [], trace),
            (BOOL, [], [], is_true),
        ]

    def define_transitions(self):
        for variable, value, text in (
            (STATE_STR, 'two', 'transition string'),
            (STATE_BOOL, True, 'transition bool'),
            (STATE_INT, -300, 'transition -300'),
            (STATE_INT, 70000, 'transition 70000'),
        ):
            script = self.code.here()
            self.trace(text)
            self.code.ret()
            self.file.trans.append((variable, value, self.file.body(script=script)))


def main():
    test = TestApp()
    app = test.build()
    ujbc.read(app)  # the compiler's own checker must accept it, too
    player = Player()
    player.add_file(NOTE, NOTE_TEXT.encode())
    player.start(app, 2)

    errors = player.errors()
    for line in errors:
        print('PLAYER ERROR', line)
    right = wrong = 0
    seen = set()
    for line in player.traces():
        name = line.partition(' = ')[0]
        seen.add(name)
        expected = test.expected.get(name)
        if expected is None:
            print('   ', line)
        elif expected == '%s = %s' % (name, UNKNOWN):
            print('  read:', line)
        elif expected == line:
            right += 1
        else:
            wrong += 1
            print('  WRONG', line, 'expected', expected)
    missing = [name for name in test.expected if name not in seen]
    failed = bool(errors or wrong or missing)
    print('ERRORS' if failed else 'ALL GOOD')
    print('as expected %d, wrong %d, missing %s' % (right, wrong, missing))
    print('instructions run:', ' '.join('%02x' % number for number in sorted(player.instructions)))
    print('functions run:', ' '.join('%02x' % number for number in sorted(player.functions)))
    return failed


if __name__ == '__main__':
    sys.exit(main())
