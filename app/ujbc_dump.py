"""Lists the content of a .ujbc file as text, with the code disassembled."""

from ujbc_format import BUILTINS, CALL_BUILTIN, CALL_FUNCTION, CALL_METHOD, EVENTS, TYPE_NAMES
from ujbc_reader import read


def dump(data):
    app = read(data)
    lines = [
        '%d bytes, %d texts, %d state variables, %d variables, %d functions, %d transitions, '
        '%d bytes of code'
        % (
            len(data),
            len(app.strings),
            app.state_count,
            len(app.variables) - app.state_count,
            len(app.functions),
            len(app.transitions),
            len(app.code),
        )
    ]
    for i, text in enumerate(app.strings):
        lines.append('text %d %r' % (i, text))
    for i, type in enumerate(app.variables):
        state = ' (state)' if i < app.state_count else ''
        lines.append('variable %d %s%s' % (i, TYPE_NAMES[type], state))
    lines += list_code(app)
    for transition in app.transitions:
        lines += list_transition(transition)
    lines.append('start code %#x' % app.start)
    return '\n'.join(lines)


def list_code(app):
    lines = []
    titles = {}
    for entry in app.entries:
        titles.setdefault(entry.offset, []).append(entry.name)
    for offset, instruction in sorted(app.instructions.items()):
        for title in titles.get(offset, ()):
            lines.append('  -- ' + title)
        code = app.code[offset : offset + instruction.length]
        operand = format_operand(app, instruction)
        lines.append('  %04x  %-16s %s %s' % (offset, code.hex(' '), instruction.name, operand))
    return lines


def format_operand(app, instruction):
    kind = instruction.kind
    operands = instruction.operands
    if kind == 'int':
        value = operands[0]
        if abs(value) > 0xFFFF:
            return '%d (%#010x)' % (value, value & 0xFFFFFFFF)
        return '%d' % value
    if kind == 'string':
        index = operands[0]
        return '%d %r' % (index, app.strings[index])
    if kind == 'jump':
        _, target = operands
        return 'to %#x' % target
    if kind == 'variable':
        _, _, index = operands
        return '%d' % index
    if kind == 'call':
        family, _, number, argument_count = operands
        if family == CALL_FUNCTION:
            name = 'function %d' % number
        elif family == CALL_BUILTIN:
            name, _, _ = BUILTINS[number]
        elif family == CALL_METHOD:
            name = 'number %d' % number
        return '%s, %d arguments' % (name, argument_count)
    return ''


def list_transition(transition):
    lines = [
        'when variable %d becomes %r: script %#x delay %#x'
        % (transition.variable, transition.value, transition.script, transition.delay)
    ]
    for i, element in enumerate(transition.elements):
        events = {EVENTS[event]: hex(code) for event, code in element.events.items()}
        lines.append(
            '  element %d %s in %s attributes [%s] code %#x events %s'
            % (i, element.kind, element.parent, ' '.join(element.attributes), element.code, events)
        )
    for handler in transition.handlers:
        lines.append(
            '  handler for %s event %d, variables from %d, code %#x'
            % (handler.component, handler.event, handler.first_variable, handler.code)
        )
    return lines
