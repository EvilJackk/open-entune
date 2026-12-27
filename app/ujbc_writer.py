"""Writes .ujbc files: Code collects instructions, File puts a whole app together."""

import struct
from collections import namedtuple

from ujbc_format import (
    BUILTINS,
    CALL_BUILTIN,
    CALL_FUNCTION,
    CALL_METHOD,
    ELEMENTS,
    FALSE,
    JUMP,
    JUMP_IF_FALSE,
    LOAD,
    OWNER,
    PART_ELEMENTS,
    PART_HANDLERS,
    PART_SCRIPT,
    PUSH_INT8,
    PUSH_INT32,
    PUSH_STRING,
    RET,
    SECTION_CODE,
    SECTION_FUNCTIONS,
    SECTION_START,
    SECTION_STATE_VARIABLES,
    SECTION_STRINGS,
    SECTION_TRANSITIONS,
    SECTION_VARIABLES,
    STORE,
    STR,
    TO_STRING,
    TRUE,
    WIDE,
    types,
)

BUILTIN_NUMBERS = {name: number for number, (name, _, _) in BUILTINS.items()}

Jump = namedtuple('Jump', 'opcode label')
Label = namedtuple('Label', 'number')

# code is the label of the instructions that push the attributes, events is {event number: label}.
Element = namedtuple('Element', 'kind mask code events children')

# What a transition does. script and delay are labels, 0 stands for none.
Body = namedtuple('Body', 'elements script delay handlers')

# Code for an event of a component. instance is the label of the code that pushes the component.
Handler = namedtuple('Handler', 'component event instance parameters code')


def varint(n):
    """Encodes a number in groups of 7 bits, highest group first."""
    assert 0 <= n < 1 << 28
    groups = [n & 0x7F]
    n >>= 7
    while n:
        groups.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes(reversed(groups))


def ustr(text):
    """Encodes a string: a length of 2 bytes, then UTF-8."""
    data = text.encode('utf-8')
    assert len(data) < 65536
    return struct.pack('>H', len(data)) + data


class Code:
    """Collects instructions. Jumps go to labels and become long by themselves when needed.

    Operands are taken from the top of the stack, the first (left) one first. So they have to be
    pushed in reverse order, the last one first.
    """

    def __init__(self):
        # The code starts with a RET, because offset 0 means "none" in many places of the file.
        self.pieces = [bytes([RET])]  # bytes, Jump or Label
        self.label_count = 0
        self.offsets = {}  # label number: offset, filled by assemble()

    def new(self):
        """Returns a new label. It still has to be placed with label()."""
        self.label_count += 1
        return self.label_count

    def label(self, label):
        """Places a label at the current position."""
        self.pieces.append(Label(label))

    def here(self):
        """Returns a new label that stands at the current position."""
        label = self.new()
        self.label(label)
        return label

    def op(self, *values):
        """Appends raw bytes."""
        self.pieces.append(bytes(values))

    def jump(self, opcode, label):
        assert opcode in (JUMP, JUMP_IF_FALSE)
        self.pieces.append(Jump(opcode, label))

    def int(self, value):
        value &= 0xFFFFFFFF
        if value >> 31:
            value -= 1 << 32
        if -128 <= value < 128:
            self.op(PUSH_INT8, value & 0xFF)
        else:
            self.op(PUSH_INT32, *struct.pack('>i', value))

    def bool(self, value):
        self.op(TRUE if value else FALSE)

    def _indexed(self, opcode, index):
        if index < 256:
            self.op(opcode, index)
        else:
            self.int(index)
            self.op(opcode | WIDE)

    def str(self, index):
        """Pushes a string, given by its number in the string table (see File.sidx)."""
        self._indexed(PUSH_STRING, index)

    def load(self, index, type):
        self._indexed(LOAD | type, index)

    def store(self, index, type):
        self._indexed(STORE | type, index)

    def call(self, index, argument_count, result):
        """Calls a function of the app."""
        assert index < 256
        self.op(CALL_FUNCTION | result, index, argument_count)

    def fun(self, name, argument_count=None):
        """Calls a built-in function of the player. Only strcat needs argument_count."""
        number = BUILTIN_NUMBERS[name]
        _, arguments, result = BUILTINS[number]
        if argument_count is None:
            argument_count = len(arguments)
        self.op(CALL_BUILTIN | types(result)[0], number, argument_count)

    def method(self, number, argument_count, result):
        """Calls a method of the object on top of the stack."""
        self.op(CALL_METHOD | result, number, argument_count)

    def tostr(self, type):
        if type != STR:
            self.op(TO_STRING | type)

    def ret(self):
        self.op(RET)

    def _place(self, long_jumps):
        """Fills self.offsets. Returns {index of a jump in self.pieces: offset behind the jump}."""
        offset = 0
        jump_ends = {}
        for i, piece in enumerate(self.pieces):
            if isinstance(piece, Label):
                self.offsets[piece.number] = offset
            elif isinstance(piece, Jump):
                offset += 6 if i in long_jumps else 2
                jump_ends[i] = offset
            else:
                offset += len(piece)
        return jump_ends

    def assemble(self):
        """Returns the finished code. The labels then have their offsets in self.offsets."""
        long_jumps = set()
        while True:
            jump_ends = self._place(long_jumps)
            distances = {
                i: self.offsets[self.pieces[i].label] - end for i, end in jump_ends.items()
            }
            too_far = {i for i, distance in distances.items() if not -128 <= distance < 128}
            if too_far <= long_jumps:
                break
            long_jumps |= too_far

        out = bytearray()
        for i, piece in enumerate(self.pieces):
            if isinstance(piece, Jump):
                if i in long_jumps:
                    out += bytes([PUSH_INT32]) + struct.pack('>i', distances[i])
                    out.append(piece.opcode | WIDE)
                else:
                    out += bytes([piece.opcode, distances[i] & 0xFF])
            elif not isinstance(piece, Label):
                out += piece
        return bytes(out)


class File:
    """Everything of one app. All positions in the code are labels of self.code, 0 means none."""

    def __init__(self):
        self.code = Code()
        self.strings = []
        # Types of the variables. They are numbered through: state variables, normal variables,
        # then parameters and local variables of the functions, then parameters of the handlers.
        self.svars = []
        self.vars = []
        self.funcs = []  # (result type, parameter types, local variable types, label)
        self.trans = []  # (state variable, value, body)
        self.init = 0  # label of the start code

    def sidx(self, text):
        """Returns the number of a string in the string table and adds it if it is new."""
        if text not in self.strings:
            self.strings.append(text)
        return self.strings.index(text)

    def body(self, elements=(), script=0, delay=0, handlers=()):
        """Returns the third value of an entry of self.trans."""
        return Body(elements, script, delay, handlers)

    def build(self):
        """Returns the finished file."""
        # The string table comes first in the file, so it must be complete before anything else.
        for _, value, _ in self.trans:
            if isinstance(value, str):
                self.sidx(value)
        for _, _, body in self.trans:
            for handler in body.handlers:
                self.sidx(handler.component)
        code = self.code.assemble()

        out = b'ujbc\3\0\0\0' + ustr(OWNER) + b'\1'
        if self.strings:
            out += self._section(SECTION_STRINGS, [ustr(text) for text in self.strings])
        out += bytes([SECTION_CODE]) + varint(len(code)) + code
        if self.svars:
            out += bytes([SECTION_STATE_VARIABLES]) + self._type_list(self.svars)
        if self.vars:
            out += bytes([SECTION_VARIABLES]) + self._type_list(self.vars)
        if self.funcs:
            out += self._section(SECTION_FUNCTIONS, [self._function(*f) for f in self.funcs])
        if self.trans:
            out += self._section(SECTION_TRANSITIONS, [self._transition(*t) for t in self.trans])
        if self.init:
            out += bytes([SECTION_START]) + self._offset(self.init)
        return out + b'\0\0'

    def _section(self, number, items):
        return bytes([number]) + varint(len(items)) + b''.join(items)

    def _type_list(self, type_list):
        return varint(len(type_list)) + bytes(type_list)

    def _offset(self, label):
        return varint(self.code.offsets[label] if label else 0)

    def _function(self, result, parameters, local_variables, label):
        return (
            bytes([result])
            + self._type_list(parameters)
            + self._type_list(local_variables)
            + self._offset(label)
        )

    def _transition(self, variable, value, body):
        out = varint(variable) + self._value(value)
        if body.elements:
            out += self._section(PART_ELEMENTS, self._element_list(body.elements))
        if body.script or body.delay:
            # The 0 in the middle is the number of local variables.
            out += (
                bytes([PART_SCRIPT]) + self._offset(body.delay) + b'\0' + self._offset(body.script)
            )
        if body.handlers:
            out += self._section(PART_HANDLERS, [self._handler(h) for h in body.handlers])
        return out + b'\0'

    def _value(self, value):
        if isinstance(value, bool):
            return bytes([value])
        if isinstance(value, int):
            size = 1 if -128 <= value < 128 else 2 if -32768 <= value < 32768 else 4
            return bytes([size]) + value.to_bytes(size, 'big', signed=True)
        return varint(self.sidx(value))

    def _element_list(self, elements):
        """Returns the element tree as a flat list, every parent before its children."""
        records = []

        def add(element, parent):
            index = len(records)
            number, _ = ELEMENTS[element.kind]
            record = bytes([number])
            # The distance back to the parent, 0 for an element without one.
            record += varint(0 if parent is None else index - parent)
            record += varint(element.mask)
            if element.mask:
                record += self._offset(element.code)
            record += varint(len(element.events))
            for event, label in sorted(element.events.items()):
                # The two zeros: any key, no local variables.
                record += bytes([event, 0, 0]) + self._offset(label)
            records.append(record)
            for child in element.children:
                add(child, index)

        for element in elements:
            add(element, None)
        return records

    def _handler(self, handler):
        return (
            varint(self.sidx(handler.component))
            + varint(handler.event)
            + self._offset(handler.instance)
            + self._type_list(handler.parameters)
            + b'\0'  # no local variables
            + self._offset(handler.code)
        )
