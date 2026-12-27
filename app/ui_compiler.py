"""Compiler for the .ui language: turns the source of an app into a .ujbc file.

The player works out the look of a page only once, when a state variable gets a value that has a
transition. So every page has two equal transitions, for the values 2k and 2k + 1. To draw the page
again with new values, the app switches from one to the other.
"""

from ui_parser import (
    Constant,
    FunctionCall,
    Join,
    Not,
    Operation,
    Parser,
    ToString,
    UnitState,
    Variable,
)
from ujbc_format import (
    ADD,
    BOOL,
    DIVIDE,
    ELEMENTS,
    EQUAL,
    EVENT_POINTER,
    EVENT_SELECT,
    INT,
    IS_NULL,
    JUMP,
    JUMP_IF_FALSE,
    MODULO,
    MULTIPLY,
    NOT,
    OBJ,
    POP,
    STR,
    SUBTRACT,
    TYPE_NAMES,
    VOID,
    AppError,
)
from ujbc_reader import read
from ujbc_writer import Element, File, Handler

# State variables. One for every timer follows.
PAGE = 0
APP_STARTED = 1
WATCHDOG = 2
FIRST_TIMER = 3

# Functions. One for every page follows, then the subs.
REFRESH = 0
FIRST_PAGE = 1

# Methods of the unit's component toy_NavSystem
GET_STATE = 1
SEND_EVENT = 3
SET_DISPLAY_STATE = 6
RESET_WATCHDOG = 11
# Methods of toy_NavFunction
BEEP = 1
MESSAGE_BOX = 5
# Method of ux_File, and one of the uie_Bytes that it returns
READ_FILE = 5
BYTES_AS_STRING = 0
# Events of toy_NavSystem that the app gets
UNIT_EVENT = 0
APP_OPENED = 2

# "send" asks for a file with this name. It is outside the app's folder, so the player opens nothing
# and writes "invalid path /open_entune/..." into the unit's log, where our programs find it.
SEND_PATH = '/open_entune/'

# The unit restarts the player after 20 seconds without a sign of life.
WATCHDOG_MILLISECONDS = 5000

TRANSPARENT = Constant(INT, 0)
WHITE = Constant(INT, 0xFFFFFFFF)
BUTTON_BLUE = Constant(INT, 0xFF2040C0)
PRESSED_FILL = Constant(INT, 0xFFE0E0E0)
PRESSED_COLOR = Constant(INT, 0xFF000000)
NORMAL_SIZE = Constant(INT, 0)


def compile_app(source, name='app', folder=None):
    """Compiles and checks an app. Returns the file and the names of the pictures it needs.

    name is for error messages, folder is where the pictures are.
    """
    program = Parser(source, name, folder).parse()
    data = Compiler(program, name).compile()
    read(data)
    return data, program.pictures


class Compiler:
    def __init__(self, program, name):
        self.program = program
        self.name = name
        self.line = 0
        self.file = File()
        self.code = self.file.code
        self.timers = [timer for page in program.pages.values() for timer in page.timers]
        self.button_count = 0

        self.function_numbers = {}
        for function in [*program.pages, *program.subs]:
            self.function_numbers[function] = FIRST_PAGE + len(self.function_numbers)
        self.number_variables()

    def fail(self, text):
        raise AppError('%s line %d: %s' % (self.name, self.line, text))

    def number_variables(self):
        """Declares the variables and gives all of them their numbers, in the order of the file."""
        self.nav_system = Variable(OBJ)
        self.nav_function = Variable(OBJ)
        self.file_service = Variable(OBJ)
        self.file_content = Variable(OBJ)
        self.pressed_button = Variable(INT)  # number of the button under the finger, 0 for none
        self.random_seed = Variable(INT)
        normal = [self.nav_system, self.nav_function, self.pressed_button, self.random_seed]
        if self.program.uses_files:
            normal += [self.file_service, self.file_content]
        normal += [variable for variable, _ in self.program.variables]
        self.file.svars = [INT] * (FIRST_TIMER + len(self.timers))
        self.file.vars = [variable.type for variable in normal]

        parameters = [p for sub in self.program.subs.values() for p in sub.parameters]
        # The handler of UNIT_EVENT comes first, see unit_transitions().
        parameters += self.program.event_parameters
        for index, variable in enumerate(normal + parameters, len(self.file.svars)):
            variable.index = index

    def compile(self):
        file = self.file
        code = self.code
        pages = list(self.program.pages.values())

        file.funcs.append((VOID, [], [], self.refresh_function()))
        for number, page in enumerate(pages):
            file.funcs.append((VOID, [], [], self.page_function(number, page)))
        for sub in self.program.subs.values():
            label = code.here()
            self.run(sub.body)
            code.ret()
            file.funcs.append((VOID, [p.type for p in sub.parameters], [], label))

        for number, page in enumerate(pages):
            body = file.body([self.page_element(element) for element in page.elements])
            file.trans += [(PAGE, value, body) for value in self.page_values(number)]
            for timer in page.timers:
                self.timer_transitions(timer)
        self.unit_transitions()
        file.init = self.start_code()
        return file.build()

    # Small pieces of code

    def set_number(self, variable, value):
        self.code.int(value)
        self.code.store(variable, INT)

    def toggle(self, variable):
        """Changes a state variable from 1 to 2 or back, which starts its other transition."""
        code = self.code
        code.load(variable, INT)
        code.int(3)
        code.op(SUBTRACT)
        code.store(variable, INT)

    def refresh(self):
        self.code.call(REFRESH, 0, VOID)

    def call_nav_system(self, method, argument_count, result):
        self.code.load(self.nav_system.index, OBJ)
        self.code.method(method, argument_count, result)

    def call_nav_function(self, method, argument_count):
        """Calls a method of the component for sounds and boxes. The result is not needed."""
        self.code.load(self.nav_function.index, OBJ)
        self.code.method(method, argument_count, INT)
        self.code.op(POP | INT)

    def read_file(self):
        """Reads the file whose name is on the stack. file_content is no object if that fails."""
        self.code.load(self.file_service.index, OBJ)
        self.code.method(READ_FILE, 1, OBJ)
        self.code.store(self.file_content.index, OBJ)

    # Expressions

    def push(self, value):
        """Writes the code that puts the value of an expression on the stack."""
        code = self.code
        if isinstance(value, Constant):
            if value.type == STR:
                code.str(self.file.sidx(value.value))
            elif value.type == BOOL:
                code.bool(value.value)
            else:
                code.int(value.value)
        elif isinstance(value, Variable):
            code.load(value.index, value.type)
        elif isinstance(value, Operation):
            self.push(value.right)
            self.push(value.left)
            code.op(value.opcode)
        elif isinstance(value, Not):
            self.push(value.value)
            code.op(NOT)
        elif isinstance(value, ToString):
            self.push(value.value)
            code.tostr(value.value.type)
        elif isinstance(value, Join):
            for part in reversed(value.parts):
                self.push(part)
            code.fun('strcat', len(value.parts))
        elif isinstance(value, FunctionCall):
            for argument in reversed(value.arguments):
                self.push(argument)
            code.fun(value.name)
        elif isinstance(value, UnitState):
            code.int(value.number)
            self.call_nav_system(GET_STATE, 1, INT)

    # Statements

    def run(self, statements):
        """Writes the code of statements. Every kind of statement has its own method."""
        for statement in statements:
            self.line = statement.line
            method = getattr(self, 'do_' + statement.word)
            method(*statement.arguments)

    def do_set(self, variable, value):
        self.push(value)
        self.code.store(variable.index, variable.type)

    def do_log(self, text):
        self.push(text)
        self.code.fun('trace')

    def do_beep(self, number):
        self.code.int(number)
        self.call_nav_function(BEEP, 1)

    def do_message(self, text):
        """Shows the unit's own message box with an OK button."""
        self.code.int(1)
        self.push(text)
        self.call_nav_function(MESSAGE_BOX, 2)

    def do_refresh(self):
        self.refresh()

    def do_close(self):
        """Hides the app. The unit goes back to its Apps page."""
        self.code.int(0)
        self.call_nav_system(SET_DISPLAY_STATE, 1, INT)
        self.code.op(POP | INT)

    def do_random(self, variable, lowest, highest):
        code = self.code
        # The player's function returns the next number of a sequence from the one before.
        code.load(self.random_seed.index, INT)
        code.fun('rand')
        code.store(self.random_seed.index, INT)
        # lowest + seed % (highest - lowest + 1)
        code.int(highest - lowest + 1)
        code.load(self.random_seed.index, INT)
        code.op(MODULO)
        code.int(lowest)
        code.op(ADD)
        code.store(variable.index, INT)

    def do_read(self, variable, name):
        """The variable gets the text of a file beside the app, or "" if it cannot be read."""
        code = self.code
        failed, end = code.new(), code.new()
        code.str(self.file.sidx(name))
        self.read_file()
        code.load(self.file_content.index, OBJ)
        code.op(IS_NULL)
        code.op(NOT)
        code.jump(JUMP_IF_FALSE, failed)
        code.load(self.file_content.index, OBJ)
        code.method(BYTES_AS_STRING, 0, STR)
        code.store(variable.index, STR)
        code.jump(JUMP, end)
        code.label(failed)
        code.str(self.file.sidx(''))
        code.store(variable.index, STR)
        code.label(end)

    def do_send(self, text):
        """Leaves a line in the unit's log for a program that runs beside the app."""
        self.push(text)
        self.code.str(self.file.sidx(SEND_PATH))
        self.code.fun('strcat', 2)
        self.read_file()

    def do_go(self, page):
        if page not in self.program.pages:
            self.fail('page %r does not exist' % page)
        self.code.call(self.function_numbers[page], 0, VOID)

    def do_call(self, name, arguments):
        if name not in self.program.subs:
            self.fail('sub %r does not exist' % name)
        wanted = [parameter.type for parameter in self.program.subs[name].parameters]
        if [argument.type for argument in arguments] != wanted:
            self.fail('%s needs (%s)' % (name, ', '.join(TYPE_NAMES[type] for type in wanted)))
        for argument in reversed(arguments):
            self.push(argument)
        self.code.call(self.function_numbers[name], len(arguments), VOID)

    def do_if(self, condition, then, otherwise):
        code = self.code
        else_label, end_label = code.new(), code.new()
        self.push(condition)
        code.jump(JUMP_IF_FALSE, else_label)
        self.run(then)
        if otherwise:
            code.jump(JUMP, end_label)
        code.label(else_label)
        self.run(otherwise)
        code.label(end_label)

    def script(self, statements, repeat_timer=None):
        """Writes the code for an event. The page is drawn again if a value may have changed."""
        label = self.code.here()
        self.run(statements)
        words = [statement.word for statement in statements]
        may_change = any(word in ('set', 'call', 'if', 'random', 'read') for word in words)
        if may_change and words[-1] not in ('go', 'refresh'):
            self.refresh()
        if repeat_timer is not None:
            self.repeat_timer(repeat_timer)
        self.code.ret()
        return label

    # Functions

    def page_values(self, number):
        """The two values of the state variable PAGE that show a page."""
        return 2 + 2 * number, 3 + 2 * number

    def refresh_function(self):
        """Switches to the other value of the current page: page + 1 - 2 * (page % 2)"""
        code = self.code
        label = code.here()
        code.int(2)
        code.load(PAGE, INT)
        code.op(MODULO)
        code.int(2)
        code.op(MULTIPLY)
        code.int(1)
        code.op(SUBTRACT)
        code.load(PAGE, INT)
        code.op(ADD)
        code.store(PAGE, INT)
        code.ret()
        return label

    def page_function(self, number, page):
        """Goes to a page: stops the timers of the others, runs "enter", shows it."""
        code = self.code
        label = code.here()
        self.set_number(self.pressed_button.index, 0)
        for timer in self.timers:
            if timer not in page.timers:
                self.set_number(FIRST_TIMER + timer.number, 0)
        self.run(page.enter)

        # Take the value that the state variable does not have yet, else nothing would happen.
        first, second = self.page_values(number)
        other_value, shown = code.new(), code.new()
        code.int(first)
        code.load(PAGE, INT)
        code.op(EQUAL)
        code.jump(JUMP_IF_FALSE, other_value)
        self.set_number(PAGE, second)
        code.jump(JUMP, shown)
        code.label(other_value)
        self.set_number(PAGE, first)
        code.label(shown)

        for timer in page.timers:
            self.set_number(FIRST_TIMER + timer.number, 1)
        code.ret()
        return label

    # Elements

    def element(self, kind, events=(), children=(), **attributes):
        """Attributes are expressions, or functions that write the code for the value."""
        label = self.code.here()
        mask = 0
        _, possible = ELEMENTS[kind]
        for bit, (name, _) in enumerate(possible):
            if name in attributes:
                mask |= 1 << bit
                value = attributes.pop(name)
                if callable(value):
                    value()
                else:
                    self.push(value)
        assert not attributes, attributes
        self.code.ret()
        return Element(kind, mask, label, dict(events), children)

    def page_element(self, element):
        self.line = element.line
        look = element.look
        place = dict(zip(('x', 'y', 'width', 'height'), element.position))
        if element.kind == 'image':
            return self.element(
                'image', url=element.value, sx=look['left'], sy=look['top'], **place
            )
        if element.kind == 'box':
            return self.element(
                'box', **{'line': TRANSPARENT, 'fill': TRANSPARENT, **look}, **place
            )
        if element.kind == 'touch':
            events = {EVENT_SELECT: self.script(element.body)}
            return self.element('box', events, line=TRANSPARENT, fill=TRANSPARENT, **place)
        if element.kind == 'button':
            return self.button(element, place)
        attributes = {'text': element.value, 'color': look.get('color', WHITE), **place}
        if 'back' in look:
            attributes['back'] = look['back']
        if 'size' in look:
            attributes['style'] = look['size']
        return self.element('label' if element.kind == 'text' else 'text', **attributes)

    def button(self, element, place):
        """A box with a centered label in it. While it is pressed it is light with dark letters,
        or it has the color given with "press"."""
        look = element.look
        size = look.get('size', NORMAL_SIZE)
        self.button_count += 1
        button = self.button_count

        def fill():
            pressed = look.get('press', PRESSED_FILL)
            self.push_if_pressed(button, pressed, look.get('fill', BUTTON_BLUE))

        def color():
            normal = look.get('color', WHITE)
            self.push_if_pressed(button, normal if 'press' in look else PRESSED_COLOR, normal)

        def x():
            self.push_centered(place['width'], 'textwidth', size, element.value)

        def y():
            self.push_centered(place['height'], 'textheight', size)

        pointer_event = self.pointer_event(button)
        events = {EVENT_SELECT: self.script(element.body), EVENT_POINTER: pointer_event}
        label = self.element('label', text=element.value, x=x, y=y, color=color, style=size)
        return self.element('box', events, [label], line=TRANSPARENT, fill=fill, **place)

    def pointer_event(self, button):
        """Event 0: finger down, 1: up, 2: back on the button, 3: left it."""
        code = self.code
        released = code.new()
        label = code.here()
        code.int(2)
        code.int(0)
        code.fun('eventInt')
        code.op(MODULO)
        code.int(0)
        code.op(EQUAL)
        code.jump(JUMP_IF_FALSE, released)
        self.set_number(self.pressed_button.index, button)
        self.refresh()
        code.ret()
        code.label(released)
        self.set_number(self.pressed_button.index, 0)
        self.refresh()
        code.ret()
        return label

    def push_if_pressed(self, button, pressed, normal):
        code = self.code
        not_pressed, end = code.new(), code.new()
        code.load(self.pressed_button.index, INT)
        code.int(button)
        code.op(EQUAL)
        code.jump(JUMP_IF_FALSE, not_pressed)
        self.push(pressed)
        code.jump(JUMP, end)
        code.label(not_pressed)
        self.push(normal)
        code.label(end)

    def push_centered(self, space, function, size, *text):
        """(space - width or height of the text) / 2"""
        code = self.code
        code.int(2)
        # Arguments of both functions: [text,] style, size, face. Style is the letter size here.
        code.str(self.file.sidx(''))
        code.int(0)
        self.push(size)
        for value in text:
            self.push(value)
        code.fun(function)
        self.push(space)
        code.op(SUBTRACT)
        code.op(DIVIDE)

    # Timers

    def delay_code(self, milliseconds):
        label = self.code.here()
        self.code.int(milliseconds)
        self.code.ret()
        return label

    def timer_transitions(self, timer):
        variable = FIRST_TIMER + timer.number
        delay = self.delay_code(timer.milliseconds)
        script = self.script(timer.body, variable if timer.repeat else None)
        body = self.file.body(script=script, delay=delay)
        self.file.trans.append((variable, 1, body))
        if timer.repeat:
            self.file.trans.append((variable, 2, body))

    def repeat_timer(self, variable):
        """Starts the timer again, unless its page was left and the timer stopped."""
        code = self.code
        stopped = code.new()
        code.int(0)
        code.load(variable, INT)
        code.op(EQUAL)
        code.op(NOT)
        code.jump(JUMP_IF_FALSE, stopped)
        self.toggle(variable)
        code.label(stopped)

    # Talking to the unit

    def unit_transitions(self):
        """The handlers for events of the unit, and the sign of life."""
        code = self.code
        file = self.file
        instance = code.here()
        code.str(file.sidx('toy_INavSystem'))
        code.load(self.nav_system.index, OBJ)
        code.fun('getInterface')
        code.ret()

        on_event = self.program.on_event or []
        needs_refresh = any(statement.word != 'log' for statement in on_event)
        event_code = self.handler_code(on_event, needs_refresh)
        # The unit waits for a finished picture after every "opened", so this one always refreshes.
        opened_code = self.handler_code(self.program.on_open or [], True)
        handlers = [
            Handler('toy_NavSystem', UNIT_EVENT, instance, [INT, INT, INT, STR], event_code),
            Handler('toy_NavSystem', APP_OPENED, instance, [STR, STR, INT, OBJ, OBJ], opened_code),
        ]
        file.trans.append((APP_STARTED, 1, file.body(handlers=handlers)))

        delay = self.delay_code(WATCHDOG_MILLISECONDS)
        script = code.here()
        self.call_nav_system(RESET_WATCHDOG, 0, VOID)
        self.toggle(WATCHDOG)
        code.ret()
        file.trans += [(WATCHDOG, value, file.body(script=script, delay=delay)) for value in (1, 2)]

    def handler_code(self, statements, needs_refresh):
        label = self.code.here()
        self.run(statements)
        if needs_refresh:
            self.refresh()
        self.code.ret()
        return label

    def start_code(self):
        code = self.code
        file = self.file
        label = code.here()
        self.do_log(Constant(STR, 'app start: ' + self.program.title))
        self.create_instance('toy_NavSystem', self.nav_system)
        if self.program.uses_sound:
            self.create_instance('toy_NavFunction', self.nav_function)
        if self.program.uses_files:
            self.create_instance('ux_File', self.file_service)
        for variable, value in self.program.variables:
            self.do_set(variable, value)

        # The random numbers start with 1 + time() % 1000000.
        code.int(1)
        code.int(1000000)
        code.fun('time')
        code.op(MODULO)
        code.op(ADD)
        code.store(self.random_seed.index, INT)

        self.set_number(APP_STARTED, 1)
        code.call(FIRST_PAGE, 0, VOID)
        self.set_number(WATCHDOG, 1)

        # Tell the unit that the app is ready: event 0, 0, 0, "". Without it the icon stays dark.
        code.str(file.sidx(''))
        code.int(0)
        code.int(0)
        code.int(0)
        self.call_nav_system(SEND_EVENT, 4, INT)
        code.op(POP | INT)
        code.ret()
        return label

    def create_instance(self, component, variable):
        self.code.str(self.file.sidx(component))
        self.code.fun('createInstance')
        self.code.store(variable.index, OBJ)
