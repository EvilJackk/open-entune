"""Parser of the .ui language (docs/app-format.md): turns the source of an app into a Program.

Everything that can be refused without writing code is refused here, with the line number.
"""

import os
import re
import struct
from collections import namedtuple

from ujbc_format import (
    ADD,
    AND,
    BOOL,
    DIVIDE,
    EQUAL,
    GREATER,
    INT,
    LESS,
    MAX,
    MIN,
    MODULO,
    MULTIPLY,
    OR,
    STR,
    SUBTRACT,
    TYPE_NAMES,
    AppError,
)

MAX_PAGES = 60
MAX_TIMERS = 40
MAX_BUTTONS = 60
MAX_PICTURE_SIZE = 800

TOKEN = re.compile(
    r"""\s*(?:
        (?P<string>  "(?:[^"\\]|\\.)*" )
      | (?P<color>   \#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6})\b )
      | (?P<comment> \#|// )
      | (?P<number>  \d+ )
      | (?P<name>    [A-Za-z_]\w* )
      | (?P<sign>    ==|!=|<=|>=|[-+*/%<>=(),] )
    )""",
    re.VERBOSE,
)
ESCAPES = {'n': '\n', '"': '"', '\\': '\\'}

TYPES = {'int': INT, 'string': STR, 'bool': BOOL}
LETTER_SIZES = {'normal': 0, 'small': 1, 'large': 2}

# Functions of the language: name in the player, argument types, result type.
FUNCTIONS = {
    'len': ('strlen', [STR], INT),
    'time': ('time', [], INT),
    'number': ('strtoint', [STR], INT),
    'part': ('substring', [STR, INT, INT], STR),
}
# These two are instructions, not functions, in the player.
MIN_MAX = {'min': MIN, 'max': MAX}

RESERVED_WORDS = set(
    'app var sub page on end '
    'box image text para button touch enter every after '
    'fill line clip size color back press normal small large '
    'if else go call refresh close message log beep random read send '
    'and or not true false driving str len time number part min max'.split()
)

PRIORITIES = {
    'or': 1,
    'and': 2,
    '==': 4,
    '!=': 4,
    '<': 4,
    '>': 4,
    '<=': 4,
    '>=': 4,
    '+': 5,
    '-': 5,
    '*': 6,
    '/': 6,
    '%': 6,
}
NOT_PRIORITY = 3
MINUS_PRIORITY = 6

ARITHMETIC = {'+': ADD, '-': SUBTRACT, '*': MULTIPLY, '/': DIVIDE, '%': MODULO}
# Operator: instruction, and whether the result has to be negated.
COMPARISONS = {
    '==': (EQUAL, False),
    '!=': (EQUAL, True),
    '<': (LESS, False),
    '>=': (LESS, True),
    '>': (GREATER, False),
    '<=': (GREATER, True),
}

# Expressions. A Variable is one, too.
Constant = namedtuple('Constant', 'type value')
Operation = namedtuple('Operation', 'type opcode left right')
Not = namedtuple('Not', 'type value')
ToString = namedtuple('ToString', 'type value')
Join = namedtuple('Join', 'type parts')
FunctionCall = namedtuple('FunctionCall', 'type name arguments')
UnitState = namedtuple('UnitState', 'type number')

# word is the first word of the line, 'set' for an assignment.
Statement = namedtuple('Statement', 'line word arguments')

# Something to see or touch on a page. position is a list of 2 or 4 expressions, look holds the
# attributes named in the source, body the statements of a button or touch area.
Element = namedtuple('Element', 'line kind position value look body', defaults=(None, {}, ()))
Timer = namedtuple('Timer', 'number repeat milliseconds body')


class Variable:
    def __init__(self, type, is_parameter=False):
        self.type = type
        self.is_parameter = is_parameter  # cannot be changed
        self.index = None  # number in the compiled app, assigned by the compiler


class Sub:
    def __init__(self, parameters, body):
        self.parameters = parameters
        self.body = body


class Page:
    def __init__(self):
        self.elements = []
        self.enter = []
        self.timers = []


class Program:
    """A parsed app."""

    def __init__(self):
        self.title = None
        self.variables = []  # (Variable, Constant), in the order of the source
        self.subs = {}
        self.pages = {}
        self.on_open = None
        self.on_event = None
        self.event_parameters = []
        self.pictures = []  # file names
        self.uses_sound = False
        self.uses_files = False


def as_string(value):
    """Converts an expression to a string if it is not one already."""
    return value if value.type == STR else ToString(STR, value)


class Parser:
    def __init__(self, source, name, folder):
        """folder is where the pictures of the app are."""
        self.name = name
        self.folder = folder or '.'
        self.program = Program()
        self.variables = {}  # all that can be used at the current position, by name
        self.line = 0
        self.lines = []  # (line number, tokens), without empty lines
        for self.line, text in enumerate(source.splitlines(), 1):
            tokens = self.tokenize(text.rstrip())
            if tokens:
                self.lines.append((self.line, tokens))
        self.next_line = 0
        self.tokens = []  # the current line
        self.next_token = 0

    def fail(self, text):
        raise AppError('%s line %d: %s' % (self.name, self.line, text))

    # Tokens

    def tokenize(self, text):
        """Returns the (kind, value) of all tokens in a line."""
        tokens = []
        position = 0
        while position < len(text):
            match = TOKEN.match(text, position)
            if not match:
                self.fail('cannot read %r' % text[position:].strip()[:20])
            position = match.end()
            kind = match.lastgroup
            token = match[kind]
            if kind == 'comment':
                break
            if kind == 'string':
                tokens.append(('string', self.unescape(token[1:-1])))
            elif kind == 'color':
                value = int(token[1:], 16)
                if len(token) == 7:
                    value |= 0xFF000000  # not transparent
                tokens.append(('number', value))
            elif kind == 'number':
                if int(token) > 0x7FFFFFFF:
                    self.fail('number too big')
                tokens.append(('number', int(token)))
            else:
                tokens.append((kind, token))
        return tokens

    def unescape(self, text):
        def replace(match):
            if match[1] not in ESCAPES:
                self.fail('unknown \\%s in a text' % match[1])
            return ESCAPES[match[1]]

        text = re.sub(r'\\(.)', replace, text)
        if any(ord(c) > 0xFFFF or ord(c) < 32 and c != '\n' for c in text):
            self.fail('letter that the player cannot show')
        return text

    def start_line(self):
        """Goes to the next line and takes its first word. Returns None if it is no word."""
        if self.next_line >= len(self.lines):
            self.fail('"end" is missing')
        self.line, self.tokens = self.lines[self.next_line]
        self.next_line += 1
        self.next_token = 1
        kind, value = self.tokens[0]
        return value if kind == 'name' else None

    def end_line(self):
        if not self.at_line_end():
            self.fail('unexpected %r at the end of the line' % (self.peek()[1],))

    def at_line_end(self):
        return self.next_token >= len(self.tokens)

    def peek(self):
        if self.at_line_end():
            return None, None
        return self.tokens[self.next_token]

    def take(self, kind, wanted=None):
        """Takes the next token, which must be of this kind and have this value, if one is given."""
        found, value = self.peek()
        if found != kind or wanted is not None and value != wanted:
            what = wanted or ('text in quotes' if kind == 'string' else kind)
            self.fail('%s expected' % what + (', not %r' % value if value is not None else ''))
        self.next_token += 1
        return value

    def take_if_sign(self, sign):
        if self.peek() != ('sign', sign):
            return False
        self.next_token += 1
        return True

    def take_type(self):
        name = self.take('name')
        if name not in TYPES:
            self.fail('type int, string or bool expected')
        return TYPES[name]

    def take_new_name(self):
        name = self.take('name')
        if (
            name in RESERVED_WORDS
            or name in self.variables
            or name in self.program.pages
            or name in self.program.subs
        ):
            self.fail('name %r is already used' % name)
        return name

    # Expressions

    def expression(self, priority=0):
        """Reads values as long as the operators between them bind stronger than priority."""
        left = self.value()
        while True:
            kind, operator = self.peek()
            if kind not in ('sign', 'name') or PRIORITIES.get(operator, 0) <= priority:
                return left
            self.next_token += 1
            right = self.expression(PRIORITIES[operator])
            left = self.combine(operator, left, right)

    def value(self):
        kind, value = self.peek()
        if kind is None:
            self.fail('value expected')
        self.next_token += 1
        if kind == 'number':
            return Constant(INT, value)
        if kind == 'string':
            return Constant(STR, value)
        if (kind, value) == ('sign', '('):
            inner = self.expression()
            self.take('sign', ')')
            return inner
        if (kind, value) == ('sign', '-'):
            return self.negative()
        if kind == 'name':
            if value == 'not':
                inner = self.expression(NOT_PRIORITY)
                if inner.type != BOOL:
                    self.fail('"not" needs a bool')
                return Not(BOOL, inner)
            if value in ('true', 'false'):
                return Constant(BOOL, value == 'true')
            if value == 'driving':
                self.take('sign', '(')
                self.take('sign', ')')
                return Operation(BOOL, EQUAL, UnitState(INT, 1), Constant(INT, 1))
            if value == 'str' or value in FUNCTIONS or value in MIN_MAX:
                self.take('sign', '(')
                return self.function_call(value, self.arguments())
            if value in self.variables:
                return self.variables[value]
        self.fail('%r is unknown here' % value)

    def negative(self):
        value = self.expression(MINUS_PRIORITY)
        if value.type != INT:
            self.fail('"-" needs a number')
        if isinstance(value, Constant):
            return Constant(INT, -value.value)
        return Operation(INT, SUBTRACT, Constant(INT, 0), value)

    def arguments(self):
        """Reads the arguments of a call and the closing bracket."""
        arguments = []
        while not self.take_if_sign(')'):
            arguments.append(self.expression())
            if self.peek() != ('sign', ')'):
                self.take('sign', ',')
        return arguments

    def function_call(self, name, arguments):
        if name == 'str':
            if len(arguments) != 1:
                self.fail('str(value) needs one value')
            return ToString(STR, arguments[0])
        if name in MIN_MAX:
            wanted = [INT, INT]
        else:
            player_name, wanted, result = FUNCTIONS[name]
        if [argument.type for argument in arguments] != wanted:
            self.fail('%s needs (%s)' % (name, ', '.join(TYPE_NAMES[type] for type in wanted)))
        if name in MIN_MAX:
            return Operation(INT, MIN_MAX[name], *arguments)
        return FunctionCall(result, player_name, arguments)

    def combine(self, operator, left, right):
        found = (left.type, right.type)
        if operator == '+' and STR in found:
            parts = []
            for value in (left, right):
                parts += value.parts if isinstance(value, Join) else [as_string(value)]
            return Join(STR, parts)
        if operator in ('and', 'or'):
            if found != (BOOL, BOOL):
                self.fail('"%s" needs two bools' % operator)
            return Operation(BOOL, AND if operator == 'and' else OR, left, right)
        if operator in ('==', '!=') and found == (STR, STR):
            equal = FunctionCall(BOOL, 'strequal', [left, right])
            return equal if operator == '==' else Not(BOOL, equal)
        if found != (INT, INT):
            names = tuple(TYPE_NAMES[type] for type in found)
            self.fail('"%s" cannot join %s and %s' % (operator, *names))
        if operator in COMPARISONS:
            opcode, negate = COMPARISONS[operator]
            result = Operation(BOOL, opcode, left, right)
            return Not(BOOL, result) if negate else result
        # The value of a variable is not known here, it could be 0.
        if operator in ('/', '%') and not (isinstance(right, Constant) and right.value != 0):
            self.fail('division only by a constant that is not 0')
        return Operation(INT, ARITHMETIC[operator], left, right)

    def expression_of_type(self, type, what):
        value = self.expression()
        if value.type != type:
            self.fail('%s must be %s, not %s' % (what, TYPE_NAMES[type], TYPE_NAMES[value.type]))
        return value

    # Statements

    def block(self, stops=('end',)):
        """Reads statements up to a line with one of the stop words. Returns them and the word."""
        statements = []
        while True:
            word = self.start_line()
            if word in stops:
                self.end_line()
                return statements, word
            statements.append(self.statement(word))

    def body(self):
        statements, _ = self.block()
        return statements

    def statement(self, word):
        line = self.line
        if word == 'if':
            return Statement(line, 'if', self.if_blocks())
        if word in ('refresh', 'close'):
            arguments = ()
        elif word == 'go':
            arguments = (self.take('name'),)
        elif word == 'message':
            self.program.uses_sound = True
            arguments = (self.expression_of_type(STR, 'the message'),)
        elif word == 'log':
            arguments = (as_string(self.expression()),)
        elif word == 'beep':
            self.program.uses_sound = True
            number = self.take('number')
            if not 1 <= number <= 5:
                self.fail('beep needs a number from 1 to 5')
            arguments = (number,)
        elif word == 'random':
            arguments = self.random_arguments()
        elif word == 'read':
            self.program.uses_files = True
            arguments = self.read_arguments()
        elif word == 'send':
            self.program.uses_files = True
            arguments = (as_string(self.expression()),)
        elif word == 'call':
            name = self.take('name')
            self.take('sign', '(')
            arguments = (name, self.arguments())
        elif word in self.variables:
            variable = self.variables[word]
            if variable.is_parameter:
                self.fail('%s cannot be changed' % word)
            self.take('sign', '=')
            arguments = (variable, self.expression_of_type(variable.type, word))
            word = 'set'
        else:
            self.fail('unknown statement %r' % (word or self.tokens[0][1],))
        self.end_line()
        return Statement(line, word, arguments)

    def if_blocks(self):
        condition = self.expression_of_type(BOOL, 'the condition')
        self.end_line()
        then, stop = self.block(('else', 'end'))
        otherwise = self.body() if stop == 'else' else []
        return condition, then, otherwise

    def random_arguments(self):
        variable = self.variables.get(self.take('name'))
        if not variable or variable.type != INT or variable.is_parameter:
            self.fail('random needs an int variable')
        self.take('sign', ',')
        lowest = self.take('number')
        self.take('sign', ',')
        highest = self.take('number')
        if not 0 <= lowest < highest < 100000:
            self.fail('random needs a lower and a higher number, from 0 to 99999')
        return variable, lowest, highest

    def read_arguments(self):
        variable = self.variables.get(self.take('name'))
        if not variable or variable.type != STR or variable.is_parameter:
            self.fail('read needs a string variable')
        self.take('sign', ',')
        name = self.take('string')
        if not re.fullmatch(r'[A-Za-z0-9_]{1,40}\.txt', name):
            self.fail('file name: only letters, digits and _, then .txt')
        return variable, name

    # The parts of an app

    def parse(self):
        program = self.program
        while self.next_line < len(self.lines):
            word = self.start_line()
            if program.title is None and word != 'app':
                self.fail('the first line must be: app "name"')
            if word == 'app':
                if program.title is not None:
                    self.fail('"app" can be there only once')
                program.title = self.take('string')
                self.end_line()
            elif word == 'var':
                self.variable()
            elif word == 'sub':
                self.sub()
            elif word == 'page':
                name = self.take_new_name()
                self.end_line()
                program.pages[name] = Page()
                self.page(program.pages[name])
            elif word == 'on':
                self.hook()
            else:
                self.fail('not known here: %r' % (word or self.tokens[0][1],))
        self.check_program()
        return program

    def variable(self):
        if self.program.pages or self.program.subs:
            self.fail('variables must come before subs and pages')
        name = self.take_new_name()
        type = self.take_type()
        self.take('sign', '=')
        value = self.expression_of_type(type, name)
        if not isinstance(value, Constant):
            self.fail('the first value must be a constant')
        self.end_line()
        self.variables[name] = Variable(type)
        self.program.variables.append((self.variables[name], value))

    def sub(self):
        name = self.take_new_name()
        self.take('sign', '(')
        parameters = {}
        while not self.take_if_sign(')'):
            parameter = self.take_new_name()
            if parameter in parameters:
                self.fail('parameter %r is there twice' % parameter)
            parameters[parameter] = Variable(self.take_type(), is_parameter=True)
            if self.peek() != ('sign', ')'):
                self.take('sign', ',')
        self.end_line()
        body = self.body_with_parameters(parameters)
        self.program.subs[name] = Sub(list(parameters.values()), body)

    def body_with_parameters(self, parameters):
        outer = self.variables
        self.variables = {**outer, **parameters}
        body = self.body()
        self.variables = outer
        return body

    def hook(self):
        """Reads 'on open' or 'on event'."""
        program = self.program
        event = self.take('name')
        if event == 'open' and program.on_open is None:
            self.end_line()
            program.on_open = self.body()
        elif event == 'event' and program.on_event is None:
            self.end_line()
            parameters = {
                'event': Variable(INT, is_parameter=True),
                'a': Variable(INT, is_parameter=True),
                'b': Variable(INT, is_parameter=True),
                'info': Variable(STR, is_parameter=True),
            }
            program.event_parameters = list(parameters.values())
            program.on_event = self.body_with_parameters(parameters)
        else:
            self.fail('only "on open" and "on event" are possible, once each')

    # Pages

    def page(self, page):
        while True:
            word = self.start_line()
            if word == 'end':
                self.end_line()
                return
            if word == 'enter':
                if page.enter:
                    self.fail('"enter" can be there only once')
                self.end_line()
                page.enter = self.body()
            elif word in ('every', 'after'):
                milliseconds = self.take('number')
                if not 100 <= milliseconds <= 86400000:
                    self.fail('the time must be from 100 to 86400000 ms')
                self.end_line()
                number = sum(len(other.timers) for other in self.program.pages.values())
                page.timers.append(Timer(number, word == 'every', milliseconds, self.body()))
            else:
                page.elements.append(self.element(word))

    def element(self, word):
        line = self.line
        if word == 'image':
            return self.image()
        if word == 'box':
            position = self.position(4)
            return Element(line, word, position, look=self.look('fill', 'line', 'clip'))
        if word in ('text', 'para'):
            position = self.position(2 if word == 'text' else 4)
            self.take('sign', ',')
            value = as_string(self.expression())
            return Element(line, word, position, value, self.look('size', 'color', 'back'))
        if word == 'button':
            position = self.position(4)
            self.take('sign', ',')
            value = as_string(self.expression())
            look = self.look('fill', 'color', 'size', 'press')
            return Element(line, word, position, value, look, self.body())
        if word == 'touch':
            position = self.position(4)
            self.end_line()
            return Element(line, word, position, body=self.body())
        self.fail('not known in a page: %r' % (word or self.tokens[0][1],))

    def position(self, count):
        values = []
        for i in range(count):
            if i:
                self.take('sign', ',')
            values.append(self.expression_of_type(INT, 'position or size'))
        return values

    def look(self, *possible):
        """Reads the attributes at the end of a line. Returns {name: expression}."""
        look = {}
        while not self.at_line_end():
            word = self.take('name')
            if word not in possible or word in look:
                self.fail('%r is not possible here' % word)
            if word == 'clip':
                look[word] = Constant(BOOL, True)
            elif word == 'size':
                size = self.take('name')
                if size not in LETTER_SIZES:
                    self.fail('size must be small, normal or large')
                look[word] = Constant(INT, LETTER_SIZES[size])
            else:
                look[word] = self.expression_of_type(INT, word)
        return look

    def image(self):
        """image x, y, width, height, "name.png" [, left, top of the part of the picture]"""
        line = self.line
        position = self.position(2)
        self.take('sign', ',')
        width = self.take('number')
        self.take('sign', ',')
        height = self.take('number')
        self.take('sign', ',')
        name = self.take('string')
        left = top = 0
        if not self.at_line_end():
            self.take('sign', ',')
            left = self.take('number')
            self.take('sign', ',')
            top = self.take('number')
        self.end_line()
        self.check_picture(name, left, top, width, height)
        position += [Constant(INT, width), Constant(INT, height)]
        look = {'left': Constant(INT, left), 'top': Constant(INT, top)}
        return Element(line, 'image', position, Constant(STR, name), look)

    def check_picture(self, name, left, top, width, height):
        """Accepts only what the player was seen to show: PNG, 8 bit RGB or RGBA, not interlaced."""
        if not re.fullmatch(r'[A-Za-z0-9_]{1,40}\.png', name):
            self.fail('picture name: only letters, digits and _, then .png')
        try:
            with open(os.path.join(self.folder, name), 'rb') as f:
                data = f.read()
        except OSError:
            self.fail('picture %s is not beside the source' % name)
        color_types = (2, 6)  # RGB, RGBA
        if (
            data[:16] != b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR'
            or data[-8:-4] != b'IEND'
            or data[24] != 8
            or data[25] not in color_types
            or data[28] != 0
        ):
            self.fail('picture %s: PNG with 8 bit RGB or RGBA, not interlaced, is needed' % name)
        full_width, full_height = struct.unpack('>II', data[16:24])
        if full_width > MAX_PICTURE_SIZE or full_height > MAX_PICTURE_SIZE:
            self.fail('picture %s is too big' % name)
        if width == 0 or height == 0 or left + width > full_width or top + height > full_height:
            self.fail(
                'picture %s is %d x %d, the part does not fit' % (name, full_width, full_height)
            )
        if name not in self.program.pictures:
            self.program.pictures.append(name)

    # Rules for the whole app

    def check_program(self):
        pages = self.program.pages.values()
        if not pages:
            self.fail('no page')
        if len(pages) > MAX_PAGES:
            self.fail('too many pages')
        if sum(len(page.timers) for page in pages) > MAX_TIMERS:
            self.fail('too many timers')
        elements = [element for page in pages for element in page.elements]
        if sum(element.kind == 'button' for element in elements) > MAX_BUTTONS:
            self.fail('too many buttons')
        for page in pages:
            if self.uses(page.enter, 'go'):
                self.line = page.enter[0].line
                self.fail(
                    '"go" inside "enter" is not allowed (pages could call each other forever)'
                )
        if not any(self.uses(element.body, 'close') for element in elements):
            self.fail('no button or touch area with "close": the app must offer a way out')

    def uses(self, statements, word, seen=()):
        """Tells if a statement appears in a body, also inside "if" and in the subs it calls."""
        subs = self.program.subs
        for statement in statements:
            if statement.word == word:
                return True
            if statement.word == 'if':
                _, then, otherwise = statement.arguments
                if self.uses(then + otherwise, word, seen):
                    return True
            elif statement.word == 'call':
                name, _ = statement.arguments
                if name in subs and name not in seen:
                    if self.uses(subs[name].body, word, seen + (name,)):
                        return True
        return False
