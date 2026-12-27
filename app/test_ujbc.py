"""Tests of the app compiler and checker. They need only Python: python test_ujbc.py"""

import os
import random
import sys

from ujbc import BOOL, INT, OBJ, STR, AppError, File, compile_app, dump, read
from ujbc_format import (
    ADD,
    CALL_BUILTIN,
    DIVIDE,
    JUMP,
    JUMP_IF_FALSE,
    LOAD,
    POP,
    PUSH_STRING,
    VOID,
)

HERE = os.path.dirname(os.path.abspath(__file__))
APPS = ('hello_tacoma/hello.ui', 'tests/all.ui')

passed = failed = 0


def check(name, condition):
    global passed, failed
    if condition:
        passed += 1
    else:
        failed += 1
        print('FAILED', name)


def check_refused(name, word, function, *arguments):
    """The call must raise AppError with this word in the message."""
    try:
        function(*arguments)
    except AppError as e:
        check('%s: %s' % (name, e), word in str(e))
    else:
        check(name + ' (was accepted)', False)


def compile_text(source):
    data, _ = compile_app(source, 'test', 'tests')
    return data


def compile_file(path):
    with open(path, encoding='utf-8') as f:
        data, _ = compile_app(f.read(), path, os.path.dirname(path))
    return data


# Sources

CLOSE_BUTTON = ['touch 0, 0, 9, 9', 'close', 'end']


def app(*lines):
    return '\n'.join(['app "T"', 'var n int = 0', 'var q string = ""', *lines]) + '\n'


def page(*lines, before=()):
    """An app with one good page that contains these lines."""
    return app(*before, 'page p', 'text 0, 0, "x"', *lines, *CLOSE_BUTTON, 'end')


def enter(*lines, before=()):
    """An app with one page that runs these lines when it opens."""
    return page('enter', *lines, 'end', before=before)


ENDLESS_SUB = ['sub s()', 'call s()', 'end']

# What the compiler must refuse: name, source, word in the message.
BAD_SOURCES = [
    ('no app line', 'page p\nend\n', 'first line'),
    ('no page', app(), 'no page'),
    ('unknown page', page('button 0, 0, 9, 9, "a"', 'go z', 'end'), 'does not exist'),
    ('string to int', enter('n = "a"'), 'must be'),
    ('int to string', enter('q = n'), 'must be'),
    ('bool to int', enter('n = driving()'), 'must be'),
    ('divide by 0', enter('n = 5 / 0'), 'division'),
    ('divide by a variable', enter('n = 5 / n'), 'division'),
    ('go in enter', enter('go p'), 'enter'),
    ('go in enter by a sub', enter('call s()', before=['sub s()', 'go p', 'end']), 'enter'),
    ('sub calls itself', page(before=ENDLESS_SUB), 'itself'),
    (
        'subs call each other',
        page(before=['sub s()', 'call u()', 'end', 'sub u()', 'call s()', 'end']),
        'itself',
    ),
    (
        'touch calls an endless sub',
        page('touch 0, 0, 9, 9', 'call s()', 'end', before=ENDLESS_SUB),
        'itself',
    ),
    ('timer too fast', page('every 10', 'end'), 'time'),
    ('end missing', app('page p'), 'missing'),
    ('unknown word', page('circle 1, 2'), 'not known'),
    ('name used twice', page(before=['var n int = 1']), 'already'),
    ('two texts', page('text 0, 0, "x" "y"'), 'expected'),
    ('short color', page('box 0, 0, 9, 9 fill #ff'), 'value'),
    ('emoji', page('text 0, 0, "\U0001f600"'), 'letter'),
    ('open quotes', page('text 0, 0, "abc'), 'cannot read'),
    ('variable after a page', page() + 'var z int = 1\n', 'before'),
    ('change a parameter', page(before=['sub s(k int)', 'k = 1', 'end']), 'changed'),
    ('wrong argument', enter('call s("a")', before=['sub s(k int)', 'end']), 'needs'),
    ('read into a number', enter('read n, "a.txt"'), 'string variable'),
    (
        'read into a parameter',
        page(before=['sub s(k string)', 'read k, "a.txt"', 'end']),
        'string variable',
    ),
    ('read a file elsewhere', enter('read q, "../a.txt"'), 'file name'),
    ('read a program', enter('read q, "main.ujbc"'), 'file name'),
    ('send without a value', enter('send'), 'value'),
    ('press without a color', page('button 0, 0, 9, 9, "a" press', 'end'), 'value'),
    ('press on a text', page('text 0, 0, "a" press #ffffff'), 'not possible'),
    ('no close', app('page p', 'text 0, 0, "x"', 'end'), 'way out'),
    ('close only in a timer', app('page p', 'every 1000', 'close', 'end', 'end'), 'way out'),
    ('picture missing', page('image 0, 0, 9, 9, "nothere.png"'), 'not beside'),
    ('picture in another folder', page('image 0, 0, 9, 9, "../a.png"'), 'picture name'),
    ('picture too small', page('image 0, 0, 500, 9, "truck.png"'), 'does not fit'),
    ('grey picture', page('image 0, 0, 9, 9, "grey.png"'), '8 bit'),
]


def test_sources():
    for path in APPS:
        data = compile_file(path)
        read(data)
        dump(data)
        check(path, len(data) > 1000)
    for name, source, word in BAD_SOURCES:
        check_refused(name, word, compile_text, source)


def test_files():
    """Only an app that uses files gets the component for them."""
    check('no files', b'ux_File' not in compile_text(enter('n = 1')))
    reads = read(compile_text(enter('read q, "a.txt"')))
    check('read', {'ux_File', 'a.txt'} <= set(reads.strings))
    sends = read(compile_text(enter('send n')))
    check('send', {'ux_File', '/open_entune/'} <= set(sends.strings))


def test_large_app():
    """More than 256 texts and variables need the long forms of the instructions."""
    count = 400
    lines = ['app "Big"']
    lines += ['var v%d int = %d' % (i, i) for i in range(count)]
    lines += ['page p']
    lines += ['text 0, %d, "text %d " + v%d' % (i, i, i) for i in range(count)]
    lines += ['button 0, 0, 9, 9, "b"', 'close', 'if v1 == 1']
    lines += ['v%d = v%d + 1' % (i, i) for i in range(count)]
    lines += ['end', 'end', 'end']
    large = read(compile_text('\n'.join(lines)))
    has_wide_form = any(i.kind == 'wide' for i in large.instructions.values())
    check('large app', len(large.strings) > count and has_wide_form)


# Compiled files


def test_broken_files():
    good = compile_file('hello_tacoma/hello.ui')
    check_refused('empty', 'early', read, b'')
    check_refused('one byte more', 'behind the end', read, good + b'\0')
    check_refused('version', 'version', read, b'ujbc\4' + good[5:])
    check_refused('owner', 'owner', read, good.replace(b'Copyright', b'copyright', 1))
    for size in range(len(good)):
        check_refused('cut after %d bytes' % size, '', read, good[:size])


def test_damaged_files():
    """Random damage may be accepted or refused, but must never cause another error."""
    good = compile_file('hello_tacoma/hello.ui')
    random.seed(2)
    count = 20000
    accepted = 0
    for _ in range(count):
        damaged = bytearray(good)
        for _ in range(random.choice((1, 1, 2, 5))):
            damaged[random.randrange(len(damaged))] = random.randrange(256)
        try:
            read(bytes(damaged))
            accepted += 1
        except AppError:
            pass
    print(
        'damaged files that are still valid (changed numbers, letters, colors): %d of %d'
        % (accepted, count)
    )


# Code. The app has these variables: 0 int, 1 string, 2 bool, 3 object.
VARIABLES = [INT, STR, BOOL, OBJ]

# What the checker must refuse: name, calls of the methods of ujbc.Code, word in the message.
BAD_CODE = [
    ('stack empty', [('op', ADD), ('ret',)], 'empty'),
    ('type mismatch', [('bool', True), ('int', 1), ('op', ADD), ('ret',)], 'another type'),
    ('value left on the stack', [('int', 1), ('ret',)], 'at the end'),
    ('no end', [('int', 1)], 'leaves'),
    ('unknown instruction', [('op', 0x27), ('ret',)], 'unknown'),
    ('untested function', [('op', CALL_BUILTIN | VOID, 0x07, 0), ('ret',)], 'unload'),
    (
        'untested function with an argument',
        [('str', 0), ('op', CALL_BUILTIN | STR, 0x05, 1), ('ret',)],
        'string5',
    ),
    ('string missing', [('op', PUSH_STRING, 9), ('op', POP | STR), ('ret',)], 'missing'),
    ('variable missing', [('op', LOAD | INT, 9), ('op', POP | INT), ('ret',)], 'missing'),
    ('variable type', [('op', LOAD | INT, 1), ('op', POP | INT), ('ret',)], 'is a'),
    (
        'unknown method',
        [('load', 3, OBJ), ('method', 9, 0, INT), ('op', POP | INT), ('ret',)],
        'untested',
    ),
    (
        'method with a wrong argument',
        [('bool', True), ('load', 3, OBJ), ('method', 6, 1, INT), ('op', POP | INT), ('ret',)],
        'untested',
    ),
    (
        'divide by 0',
        [('int', 0), ('int', 1), ('op', DIVIDE), ('op', POP | INT), ('ret',)],
        'division',
    ),
    ('loop', [('op', JUMP, 0xFE)], 'loop'),
    (
        'two paths with different stacks',
        [('bool', True), ('jump', JUMP_IF_FALSE, 99), ('int', 1), ('label', 99), ('ret',)],
        'different stack',
    ),
]


def app_with_code(calls):
    file = File()
    file.vars = VARIABLES
    file.sidx('a string')
    file.init = file.code.here()
    for method, *arguments in calls:
        getattr(file.code, method)(*arguments)
    return file.build()


def app_with_endless_transitions():
    """Each of two transitions sets the state variable to the value of the other one."""
    file = File()
    file.svars = [INT]
    code = file.code
    for value, other in ((1, 2), (2, 1)):
        script = code.here()
        code.int(other)
        code.store(0, INT)
        code.ret()
        file.trans.append((0, value, file.body(script=script)))
    file.init = code.here()
    code.ret()
    return file.build()


def test_code():
    read(app_with_code([('ret',)]))
    for name, calls, word in BAD_CODE:
        check_refused(name, word, read, app_with_code(calls))
    check_refused('endless transitions', 'endless', read, app_with_endless_transitions())


def main():
    os.chdir(HERE)
    test_sources()
    test_files()
    test_large_app()
    test_broken_files()
    test_damaged_files()
    test_code()
    print('tests passed %d, failed %d' % (passed, failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
