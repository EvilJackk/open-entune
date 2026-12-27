"""Checks the code of an app by following every path through it.

The player has no protection of its own: after a type error it goes on with wrong values, and an
endless loop never gives up the processor. So on every path the types on the stack must match and
the code must come to an end. That is why no jump may go back and no function may call itself.
"""

import struct
from collections import namedtuple

from ujbc_format import (
    BOOL,
    BUILTINS,
    CALL_BUILTIN,
    CALL_FUNCTION,
    CALL_METHOD,
    DIVIDE,
    INT,
    JUMP,
    JUMP_IF_FALSE,
    LOAD,
    METHODS,
    MODULO,
    OBJ,
    OPERATIONS,
    POP,
    PUSH_INT8,
    PUSH_INT32,
    PUSH_STRING,
    RET,
    STORE,
    STR,
    TO_STRING,
    TYPE_NAMES,
    UNTESTED_BUILTINS,
    VOID,
    WIDE,
    AppError,
    types,
)

MAX_STACK = 200

CALLS = {CALL_FUNCTION: 'call', CALL_BUILTIN: 'function', CALL_METHOD: 'method'}

Instruction = namedtuple('Instruction', 'length name kind operands')

# An entry of the simulated stack. constant is the value if it is a known number, else None.
Value = namedtuple('Value', 'type constant')


def check_code(app):
    """Fills app.instructions. Raises AppError if the code could fail or never end."""
    stored = {entry.name: set() for entry in app.entries}  # state variables the code changes
    called = {entry.name: set() for entry in app.entries}  # functions the code calls
    for entry in app.entries:
        walker = Walker(app, entry)
        walker.follow_all_paths()
        stored[entry.name] |= walker.stored
        called[entry.name] |= walker.called
    check_recursion(app, called)
    check_endless_transitions(app, stored, called)


def check_recursion(app, called):
    """No function may reach itself, because its variables exist only once."""
    calls = {i: called['function %d' % i] for i in range(len(app.functions))}
    function = find_cycle(calls)
    if function is not None:
        raise AppError('function %d calls itself' % function)


def check_endless_transitions(app, stored, called):
    """No state variable may start its own transition again without a delay in between."""

    def all_stored(entry):
        """State variables that the code changes, directly or in a function."""
        result = set(stored.get(entry, ()))
        for function in called.get(entry, ()):
            result |= all_stored('function %d' % function)
        return result

    starts = {variable: set() for variable in range(app.state_count)}
    for i, transition in enumerate(app.transitions):
        if not transition.delay:
            starts[transition.variable] |= all_stored('transition %d script' % i)
    variable = find_cycle(starts)
    if variable is not None:
        raise AppError(
            'state variable %d can start its own transitions without a delay (endless)' % variable
        )


def find_cycle(graph):
    """Returns a node that can reach itself, or None. graph is {node: set of next nodes}."""

    def visit(node, path):
        if node in path:
            return node
        for following in graph[node]:
            found = visit(following, path + (node,))
            if found is not None:
                return found
        return None

    for node in graph:
        found = visit(node, ())
        if found is not None:
            return found
    return None


def decode(code, offset):
    """Returns the Instruction at an offset."""
    opcode = code[offset]

    def operand(size):
        if offset + size >= len(code):
            raise AppError('code %#x: instruction runs over the end' % offset)
        return code[offset + 1 : offset + 1 + size]

    if opcode == RET:
        return Instruction(1, 'ret', 'ret', ())
    if opcode == PUSH_INT32:
        return Instruction(5, 'push', 'int', struct.unpack('>i', operand(4)))
    if opcode == PUSH_INT8:
        return Instruction(2, 'push', 'int', struct.unpack('b', operand(1)))
    if opcode in OPERATIONS:
        return Instruction(1, OPERATIONS[opcode][0], 'operation', (opcode,))
    if opcode == PUSH_STRING:
        return Instruction(2, 'string', 'string', (operand(1)[0],))
    if opcode in (JUMP, JUMP_IF_FALSE):
        (distance,) = struct.unpack('b', operand(1))
        name = 'jump' if opcode == JUMP else 'jump if false'
        return Instruction(2, name, 'jump', (opcode, offset + 2 + distance))
    if opcode == PUSH_STRING | WIDE:
        return Instruction(1, 'string', 'wide', (opcode,))
    if opcode == JUMP | WIDE:
        return Instruction(1, 'jump', 'wide', (opcode,))
    if opcode == JUMP_IF_FALSE | WIDE:
        return Instruction(1, 'jump if false', 'wide', (opcode,))

    family, type = opcode & 0xF8, opcode & 7
    if type in (INT, STR, BOOL, OBJ):
        if family == POP:
            return Instruction(1, 'pop ' + TYPE_NAMES[type], 'pop', (type,))
        if family == TO_STRING and type in (INT, BOOL):
            return Instruction(1, 'tostring ' + TYPE_NAMES[type], 'tostring', (type,))
        if family in (STORE, LOAD):
            name = ('store ' if family == STORE else 'load ') + TYPE_NAMES[type]
            return Instruction(2, name, 'variable', (family, type, operand(1)[0]))
        if family in (STORE | WIDE, LOAD | WIDE):
            name = ('store ' if family == STORE | WIDE else 'load ') + TYPE_NAMES[type]
            return Instruction(1, name, 'wide', (opcode,))
    if family in CALLS and type in (INT, STR, BOOL, OBJ, VOID):
        number, argument_count = operand(2)
        name = CALLS[family] + ' ' + TYPE_NAMES[type]
        return Instruction(3, name, 'call', (family, type, number, argument_count))
    raise AppError('code %#x: instruction %#04x is unknown or untested' % (offset, opcode))


class Walker:
    """Runs the code of one entry with types instead of values, on all possible paths."""

    def __init__(self, app, entry):
        self.app = app
        self.entry = entry
        self.stored = set()  # state variables that the code changes
        self.called = set()  # functions that the code calls
        # The instruction being checked, and the stack before it:
        self.offset = entry.offset
        self.instruction = None
        self.stack = []

    def follow_all_paths(self):
        stacks = {}  # offset: the stack there, as far as it is the same on all paths
        todo = [(self.entry.offset, ())]
        while todo:
            offset, stack = todo.pop()
            if offset in stacks:
                merged = self.merge(offset, stacks[offset], stack)
                if merged == stacks[offset]:
                    continue
                stack = merged
            if not 0 <= offset < len(self.app.code):
                raise AppError('%s: code leaves the block' % self.entry.name)
            stacks[offset] = stack
            self.offset = offset
            self.stack = list(stack)
            self.instruction = decode(self.app.code, offset)
            self.app.instructions[offset] = self.instruction
            following = self.step()
            if len(self.stack) > MAX_STACK:
                self.fail('stack too deep')
            todo += [(next_offset, tuple(self.stack)) for next_offset in following]

    def merge(self, offset, a, b):
        """Joins the stacks of two paths. A constant stays known only if both have the same."""
        if [value.type for value in a] != [value.type for value in b]:
            raise AppError(
                '%s, code %#x: two paths arrive with a different stack' % (self.entry.name, offset)
            )
        return tuple(x if x == y else Value(x.type, None) for x, y in zip(a, b))

    def fail(self, text):
        raise AppError(
            '%s, code %#x (%s): %s' % (self.entry.name, self.offset, self.instruction.name, text)
        )

    def push(self, type, constant=None):
        self.stack.append(Value(type, constant))

    def pop(self, type):
        """Takes a value of this type from the stack. Returns its constant, None if not known."""
        if not self.stack:
            self.fail('stack empty')
        value = self.stack.pop()
        if value.type != type:
            self.fail('stack holds another type than ' + TYPE_NAMES[type])
        return value.constant

    def step(self):
        """Checks one instruction. Returns the offsets where the code can go on."""
        kind = self.instruction.kind
        operands = self.instruction.operands
        following = self.offset + self.instruction.length
        if kind == 'ret':
            self.check_result()
            return []
        if kind == 'jump':
            opcode, target = operands
            return self.jump(opcode, target)
        if kind == 'wide':
            return self.wide(*operands)
        if kind == 'int':
            self.push(INT, operands[0])
        elif kind == 'operation':
            self.operation(*operands)
        elif kind == 'string':
            self.string(*operands)
        elif kind == 'pop':
            self.pop(operands[0])
        elif kind == 'tostring':
            self.pop(operands[0])
            self.push(STR)
        elif kind == 'variable':
            self.variable(*operands)
        elif kind == 'call':
            self.call(*operands)
        return [following]

    def check_result(self):
        found = [value.type for value in self.stack]
        if found != self.entry.result:
            self.fail(
                'stack at the end is (%s), must be (%s)'
                % tuple(', '.join(TYPE_NAMES[t] for t in x) for x in (found, self.entry.result))
            )

    def operation(self, opcode):
        _, taken, pushed = OPERATIONS[opcode]
        for type in types(taken):
            constant = self.pop(type)
            if opcode in (DIVIDE, MODULO) and constant == 0:
                self.fail('division by 0')
        for type in types(pushed):
            self.push(type)

    def string(self, index):
        if not 0 <= index < len(self.app.strings):
            self.fail('string %d missing' % index)
        self.push(STR)

    def jump(self, opcode, target):
        following = []
        if opcode == JUMP_IF_FALSE:
            self.pop(BOOL)
            following.append(self.offset + self.instruction.length)
        if target <= self.offset:
            self.fail('jump back (a loop): not allowed')
        return following + [target]

    def wide(self, opcode):
        """The operand comes from the stack. It must be a constant, else nothing can be checked."""
        following = self.offset + self.instruction.length
        operand = self.pop(INT)
        if operand is None:
            self.fail('wide form needs a constant before it')
        opcode &= ~WIDE
        if opcode == PUSH_STRING:
            self.string(operand)
        elif opcode in (JUMP, JUMP_IF_FALSE):
            if operand <= 0:
                self.fail('jump back (a loop): not allowed')
            target = following + operand
            targets = self.jump(opcode, target)
            # The disassembler prints the name, and only here the target is known.
            name = self.instruction.name + ' to %#x' % target
            self.app.instructions[self.offset] = self.instruction._replace(name=name)
            return targets
        else:
            self.variable(opcode & 0xF8, opcode & 7, operand)
        return [following]

    def variable(self, family, type, index):
        variables = self.app.variables
        if not 0 <= index < len(variables):
            self.fail('variable %d missing' % index)
        if variables[index] != type:
            self.fail('variable %d is a %s' % (index, TYPE_NAMES[variables[index]]))
        if family == LOAD:
            self.push(type)
            return
        self.pop(type)
        if not self.entry.may_store:
            self.fail('an attribute must not change a variable')
        if index < self.app.state_count:
            self.stored.add(index)

    def call(self, family, result, number, argument_count):
        if family == CALL_FUNCTION:
            self.function(result, number, argument_count)
        elif family == CALL_BUILTIN:
            self.builtin(result, number, argument_count)
        else:
            self.method(result, number, argument_count)
        if result != VOID:
            self.push(result)

    def function(self, result, number, argument_count):
        if number >= len(self.app.functions):
            self.fail('function %d missing' % number)
        function = self.app.functions[number]
        if argument_count != len(function.parameters) or result != function.result:
            self.fail('function %d has other arguments or another result' % number)
        for type in function.parameters:
            self.pop(type)
        self.called.add(number)

    def builtin(self, result, number, argument_count):
        if number not in BUILTINS:
            name = UNTESTED_BUILTINS.get(number, ('?',))[0]
            self.fail('function %#x (%s) is unknown or untested' % (number, name))
        name, arguments, expected_result = BUILTINS[number]
        if arguments == 's*':
            arguments = [STR] * max(argument_count, 1)
        else:
            arguments = types(arguments)
        if argument_count != len(arguments) or result != types(expected_result)[0]:
            self.fail('%s with wrong arguments' % name)
        for type in arguments:
            self.pop(type)

    def method(self, result, number, argument_count):
        self.pop(OBJ)
        if len(self.stack) < argument_count:
            self.fail('stack empty')
        arguments = [self.stack.pop().type for _ in range(argument_count)]
        known = METHODS.get(number, ())
        if not any(arguments == types(a) and [result] == types(r) for a, r in known):
            self.fail('method %d with these arguments is untested' % number)
