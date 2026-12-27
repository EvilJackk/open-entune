"""Reads .ujbc files strictly: whatever was not seen to work in the unit's player is refused."""

from collections import namedtuple

from ujbc_checker import check_code
from ujbc_format import (
    BOOL,
    ELEMENT_NAMES,
    ELEMENTS,
    EVENTS,
    INT,
    OBJ,
    OWNER,
    PART_ELEMENTS,
    PART_HANDLERS,
    PART_SCRIPT,
    SECTION_CODE,
    SECTION_FUNCTIONS,
    SECTION_ORDER,
    SECTION_START,
    SECTION_STATE_VARIABLES,
    SECTION_STRINGS,
    SECTION_TRANSITIONS,
    SECTION_VARIABLES,
    STR,
    VOID,
    AppError,
)

# A position where the player starts to run code: what it is for, the types that must be on the
# stack at its end, and whether it may change variables.
Entry = namedtuple('Entry', 'offset name result may_store')

Function = namedtuple('Function', 'result parameters')
Transition = namedtuple('Transition', 'variable value elements delay script handlers')
Element = namedtuple('Element', 'kind parent attributes code events')
Handler = namedtuple('Handler', 'component event first_variable code')


class App:
    """The content of a .ujbc file."""

    def __init__(self):
        self.strings = []
        self.variables = []  # types of all variables, in the order of their numbers
        self.state_count = 0  # the first ones are the state variables
        self.functions = []
        self.transitions = []
        self.start = 0
        self.code = b''
        self.entries = []
        self.instructions = {}  # offset: Instruction, only code that can be reached


def read(data):
    """Reads and checks a file. Raises AppError if anything is wrong with it."""
    app = AppReader(data).read_app()
    check_code(app)
    return app


class Reader:
    """Reads the basic values of the format."""

    def __init__(self, data):
        self.data = data
        self.position = 0

    def fail(self, text):
        raise AppError('offset %#x: %s' % (self.position, text))

    def byte(self):
        if self.position >= len(self.data):
            self.fail('file ends too early')
        self.position += 1
        return self.data[self.position - 1]

    def bytes(self, count):
        if self.position + count > len(self.data):
            self.fail('file ends too early')
        self.position += count
        return self.data[self.position - count : self.position]

    def number(self, limit=1 << 28):
        """Reads a number in groups of 7 bits, highest group first, at most 4 bytes."""
        n = 0
        for i in range(4):
            byte = self.byte()
            n = n << 7 | byte & 0x7F
            if i == 0 and byte == 0x80:
                self.fail('number with a useless leading byte')
            if byte < 0x80:
                break
        else:
            self.fail('number too long')
        if n > limit:
            self.fail('number %d too big (limit %d)' % (n, limit))
        return n

    def string(self):
        size = self.byte() << 8 | self.byte()
        try:
            text = self.bytes(size).decode('utf-8')
        except UnicodeDecodeError:
            self.fail('string is not UTF-8')
        if any(ord(c) > 0xFFFF or c == '\0' for c in text):
            self.fail('string with a character that the player cannot store')
        return text


class AppReader(Reader):
    """Reads the sections of a file into an App."""

    def __init__(self, data):
        super().__init__(data)
        self.app = App()

    def read_app(self):
        self.header()
        self.sections()
        if self.byte() != 0:
            self.fail('more than one part')
        if self.position != len(self.data):
            self.fail('%d bytes behind the end' % (len(self.data) - self.position))
        if not self.app.start:
            self.fail('no start code')
        self.check_for_duplicate_transitions()
        return self.app

    def header(self):
        if self.bytes(4) != b'ujbc':
            self.position = 0
            self.fail('not a ujbc file')
        if self.byte() != 3:
            self.fail('version is not 3')
        if self.bytes(3) != b'\0\0\0':
            self.fail('version bytes 2 to 4 are not 0')
        if self.string() != OWNER:
            self.fail('owner text is not the one the player wants')
        if self.byte() != 1:
            self.fail('first part is not a normal app part (1)')

    def sections(self):
        app = self.app
        last = -1
        while True:
            section = self.byte()
            if section == 0:
                return
            if section not in SECTION_ORDER:
                self.fail('section %#x is unknown or untested' % section)
            if SECTION_ORDER.index(section) <= last:
                self.fail('section %#x is in the wrong order' % section)
            last = SECTION_ORDER.index(section)

            if section == SECTION_STRINGS:
                for _ in range(self.number(4096)):
                    app.strings.append(self.string())
            elif section == SECTION_CODE:
                app.code = self.bytes(self.number(1 << 20))
                if not app.code or app.code[0] != 0:
                    self.fail('code block must begin with a RET (00)')
            elif section == SECTION_STATE_VARIABLES:
                app.state_count = len(self.variables(200, 'state variables'))
            elif section == SECTION_VARIABLES:
                self.variables(4096, 'variables')
            elif section == SECTION_FUNCTIONS:
                for i in range(self.number(255)):
                    app.functions.append(self.function(i))
            elif section == SECTION_TRANSITIONS:
                for i in range(self.number(4096)):
                    app.transitions.append(self.transition('transition %d' % i))
            elif section == SECTION_START:
                app.start = self.entry('start', [])

    def variables(self, limit, what):
        """Reads a list of types and numbers them as the next variables of the app."""
        new = []
        for _ in range(self.number(limit)):
            type = self.byte()
            if type not in (INT, STR, BOOL, OBJ):
                self.fail('%s: variable type %#x not supported' % (what, type))
            self.app.variables.append(type)
            new.append(type)
        return new

    def no_local_variables(self, what):
        if self.number():
            self.fail('%s with local variables: untested' % what)

    def entry(self, name, result, may_be_missing=False, may_store=True):
        """Reads an offset in the code block."""
        offset = self.number()
        if offset == 0:
            if may_be_missing:
                return 0
            self.fail('code offset 0')
        if offset >= len(self.app.code):
            self.fail('code offset %#x is outside the code block' % offset)
        self.app.entries.append(Entry(offset, name, result, may_store))
        return offset

    def function(self, index):
        result = self.byte()
        if result not in (INT, STR, BOOL, OBJ, VOID):
            self.fail('function type %#x' % result)
        parameters = self.variables(32, 'parameters')
        self.variables(64, 'local variables')
        self.entry('function %d' % index, [] if result == VOID else [result])
        return Function(result, parameters)

    def transition(self, where):
        variable = self.number()
        if variable >= self.app.state_count:
            self.fail('transition for variable %d, which is not a state variable' % variable)
        value = self.value(self.app.variables[variable])
        elements = []
        delay = script = 0
        handlers = []
        last = 0
        while True:
            part = self.byte()
            if part == 0:
                return Transition(variable, value, elements, delay, script, handlers)
            if part not in (PART_ELEMENTS, PART_SCRIPT, PART_HANDLERS):
                self.fail('part %d of a transition is unknown or untested' % part)
            if part <= last:
                self.fail('part %d of a transition is in the wrong order' % part)
            last = part
            if part == PART_ELEMENTS:
                elements = self.elements(where)
            elif part == PART_SCRIPT:
                delay = self.entry(where + ' delay', [INT], may_be_missing=True, may_store=False)
                self.no_local_variables('script')
                script = self.entry(where + ' script', [], may_be_missing=True)
            elif part == PART_HANDLERS:
                for _ in range(self.number(32)):
                    handlers.append(self.handler(where))

    def value(self, type):
        """Reads the value of a state variable that starts a transition."""
        if type == INT:
            size = self.byte()
            if size not in (1, 2, 3, 4):
                self.fail('number length %d' % size)
            return int.from_bytes(self.bytes(size), 'big', signed=True)
        if type == STR:
            return self.string_reference()
        if type == BOOL:
            value = self.byte()
            if value > 1:
                self.fail('bool %d' % value)
            return bool(value)
        self.fail('object state variable')

    def string_reference(self):
        index = self.number()
        if index >= len(self.app.strings):
            self.fail('string %d missing' % index)
        return self.app.strings[index]

    def elements(self, where):
        count = self.number(2000)
        if not count:
            self.fail('empty element list')
        return [self.element(i, '%s, element %d' % (where, i)) for i in range(count)]

    def element(self, index, where):
        number = self.byte()
        if number not in ELEMENT_NAMES:
            self.fail('element type %d is unknown or untested' % number)
        kind = ELEMENT_NAMES[number]
        distance = self.number()
        mask = self.number()
        if distance > index:
            self.fail('element parent before the list')
        attributes = self.attributes(kind, mask)
        code = 0
        if mask:
            code = self.entry(
                where + ' attributes', [type for _, type in attributes], may_store=False
            )
        events = {}
        for _ in range(self.number(15)):
            event = self.byte()
            if event not in EVENTS or event in events:
                self.fail('event %d' % event)
            if self.number():
                self.fail('event with a key: untested')
            self.no_local_variables('event')
            events[event] = self.entry('%s event %s' % (where, EVENTS[event]), [])
        parent = index - distance if distance else None
        return Element(kind, parent, [name for name, _ in attributes], code, events)

    def attributes(self, kind, mask):
        """Returns the (name, type) of every attribute in the mask."""
        _, possible = ELEMENTS[kind]
        if mask >> len(possible):
            self.fail('attribute mask %#x of a %s' % (mask, kind))
        attributes = [possible[bit] for bit in range(len(possible)) if mask >> bit & 1]
        names = {name for name, _ in attributes}
        if kind == 'box' and names & {'rx', 'ry'}:
            self.fail('round corners: the player draws nothing')
        if kind == 'image' and (
            names & {'alpha', 'swidth', 'sheight'} or not names >= {'width', 'height'}
        ):
            self.fail('image: only with width and height, without alpha or scaling (untested)')
        return attributes

    def handler(self, where):
        component = self.string_reference()
        event = self.number(255)
        # This code pushes the component, so it must not change anything.
        self.entry(where + ' handler object', [OBJ], may_store=False)
        first_variable = len(self.app.variables)
        self.variables(16, 'parameters')
        self.no_local_variables('handler')
        code = self.entry('%s handler %d' % (where, event), [])
        return Handler(component, event, first_variable, code)

    def check_for_duplicate_transitions(self):
        seen = set()
        for transition in self.app.transitions:
            key = (transition.variable, repr(transition.value))
            if key in seen:
                raise AppError(
                    'two transitions for variable %d value %r'
                    % (transition.variable, transition.value)
                )
            seen.add(key)
