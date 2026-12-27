"""Stubs for the drawing libraries of the unit (EGL, OpenGL ES, screen), and touch and key input.

install() puts them into a kernel. Nothing is drawn here: the calls are answered so that the
programs go on, and those of kingdom.exe (the menus) and UIEPExec.exe (the app player) are recorded
with their data for replay.py.

A stub is a method of GL with the name of the C function. It gets the calling program, the thread
and the registers r0 to r5; further arguments are on the stack.
"""

import struct

from qnx_defs import LR, PC, R12, pack32, signed32

WIDTH, HEIGHT = 800, 480

EGL_NONE = 0x3038
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_ARRAY_BUFFER = 0x8892

# Properties of the screen library
BUFFER_SIZE = 5
FORMAT = 14
POINTER = 34
POSITION = 35
RENDER_BUFFERS = 37
SIZE = 40
SOURCE_POSITION = 41
SOURCE_SIZE = 42
STRIDE = 44
USAGE = 48
VISIBLE = 51
# Properties that are a pair of numbers
PAIRS = {BUFFER_SIZE, POSITION, SIZE, SOURCE_POSITION, SOURCE_SIZE, 49, 52, 58}

# Numbers of kingdom.exe and of the programs that send it messages
KINGDOM = 0x1F0
VEHICLE = 0x368
COMMUNICATION = 0x210

# Addresses in kingdom.exe: its entry for the library function _sys_RcvMsg, the pointer that this
# entry jumps to, and the switch for the black fade between pages
RCVMSG = 0x1083A4
RCVMSG_POINTER = 0x11AF510
FADE_SWITCH = 0x11AF91C

# Recorded calls with their number of arguments
FLOAT_CALLS = {'glScalef': 3, 'glTranslatef': 3, 'glOrthof': 6, 'glClearColor': 4}
INT_CALLS = {
    'glMatrixMode': 1,
    'glLoadIdentity': 0,
    'glClear': 1,
    'glEnable': 1,
    'glDisable': 1,
    'glEnableClientState': 1,
    'glDisableClientState': 1,
    'glScissor': 4,
    'glViewport': 4,
    'glDrawArrays': 3,
    'glPixelStorei': 2,
    'glBlendFunc': 2,
    'glColor4ub': 4,
    'glTexParameteri': 3,
    'glTexEnvi': 3,
    'glVertexPointer': 4,
    'glTexCoordPointer': 4,
    'glColorPointer': 4,
    'glBlendFuncSeparateOES': 4,
    'glBindTexture': 2,
    'glBindBuffer': 2,
}
ARRAY_CALLS = ('glVertexPointer', 'glTexCoordPointer', 'glColorPointer')

# Bytes per number: GL_FLOAT, GL_FIXED, GL_SHORT, GL_UNSIGNED_BYTE, GL_BYTE
TYPE_SIZE = {0x1406: 4, 0x140C: 4, 0x1402: 2, 0x1401: 1, 0x1400: 1}
# Bytes per pixel by type (5-6-5, 4-4-4-4, 5-5-5-1), else by format (alpha, luminance,
# luminance with alpha, RGB). Everything else has 4.
PIXEL_TYPE_SIZE = {0x8363: 2, 0x8033: 2, 0x8034: 2}
PIXEL_FORMAT_SIZE = {0x1906: 1, 0x1909: 1, 0x190A: 2, 0x1907: 3}


def as_float(word):
    return struct.unpack('<f', pack32(word))[0]


class Recording:
    """What is recorded of one drawing program, with the state needed to record it."""

    def __init__(self):
        # The recorded calls; None: nothing is recorded
        self.recorded = None
        self.bound = 0
        self.align = 4
        self.array_buffer = 0
        # Arrays in the program's own memory, by call: its arguments
        self.client_arrays = {}


class GL(Recording):
    """The stubs. As a Side it holds the recording of kingdom.exe."""

    def __init__(self, kernel):
        super().__init__()
        self.kernel = kernel
        # The Side of the app player, or None
        self.player = None

        self.last_handle = 0x51000000
        self.last_name = 0
        # Memory given to the programs, by (pid, purpose)
        self.memory = {}
        # The drawing setup that each program asked for, by pid
        self.wanted_config = {}

        # Objects of the screen library: {property: tuple of numbers}
        self.screen_objects = {}
        # Framebuffers that a program may have drawn into since they were recorded
        self.dirty = set()
        # EGL image -> pixmap, and (pid, texture) -> buffer of the pixmap
        self.images = {}
        self.texture_buffers = {}

        # Messages for kingdom.exe
        self.inbox = []
        # (proc, thread, registers) of kingdom.exe when it last asked for a message
        self.waiting_thread = None

    def default(self, func):
        """Answer for a function without a stub: EGL_TRUE or 0"""
        return 1 if func.startswith('egl') else 0

    def note_first(self, proc, text):
        once = (proc.pid, text)
        self.kernel.note('DRAWING', '%s first calls %s' % (proc.name, text), once=once)

    def new_handle(self):
        self.last_handle += 0x100
        return self.last_handle

    def program_memory(self, proc, purpose, size):
        key = (proc.pid, purpose)
        if key not in self.memory:
            self.memory[key] = proc.allocate(size)
        return self.memory[key]

    def text(self, proc, text):
        key = (proc.pid, text)
        if key not in self.memory:
            addr = self.program_memory(proc, text, 0x1000)
            proc.write(addr, text.encode() + b'\0')
        return self.memory[key]

    # EGL

    def eglGetDisplay(self, proc, thread, *_):
        self.note_first(proc, 'eglGetDisplay')
        return 1

    def eglInitialize(self, proc, thread, display, major, minor, *_):
        self.note_first(proc, 'eglInitialize')
        if major:
            proc.write(major, pack32(1))
        if minor:
            proc.write(minor, pack32(4))
        return 1

    def eglChooseConfig(self, proc, thread, display, attributes, configs, size, *_):
        count = proc.read32(proc.stack_pointer())
        wanted = self.wanted_config.setdefault(proc.pid, {})
        for i in range(40):
            if not attributes or proc.read32(attributes + 8 * i) == EGL_NONE:
                break
            wanted[proc.read32(attributes + 8 * i)] = proc.read32(attributes + 8 * i + 4)
        shown = {hex(name): value for name, value in wanted.items()}
        text = '%s asks for a drawing setup with %s' % (proc.name, shown)
        self.kernel.note('DRAWING', text)
        return self.one_config(proc, configs, size, count)

    def eglGetConfigs(self, proc, thread, display, configs, size, count, *_):
        return self.one_config(proc, configs, size, count)

    def one_config(self, proc, configs, size, count):
        if configs and size:
            proc.write(configs, pack32(1))
        if count:
            proc.write(count, pack32(1))
        return 1

    def eglGetConfigAttrib(self, proc, thread, display, config, attribute, value, *_):
        defaults = {
            0x3020: 32,  # EGL_BUFFER_SIZE
            0x3021: 8,  # EGL_ALPHA_SIZE
            0x3022: 8,  # EGL_BLUE_SIZE
            0x3023: 8,  # EGL_GREEN_SIZE
            0x3024: 8,  # EGL_RED_SIZE
            0x3028: 1,  # EGL_CONFIG_ID
            0x302A: 4096,  # EGL_MAX_PBUFFER_HEIGHT
            0x302C: 4096,  # EGL_MAX_PBUFFER_WIDTH
            0x302E: 9,  # EGL_NATIVE_VISUAL_ID
            0x3033: 5,  # EGL_SURFACE_TYPE
            0x3040: 0x45,  # EGL_RENDERABLE_TYPE
        }
        # The only setup has exactly what the program asked for.
        wanted = self.wanted_config.get(proc.pid, {})
        if value:
            proc.write(value, pack32(wanted.get(attribute, defaults.get(attribute, 0))))
        return 1

    def eglCreateContext(self, proc, thread, *_):
        self.note_first(proc, 'eglCreateContext')
        return self.new_handle()

    def eglCreateWindowSurface(self, proc, thread, *_):
        self.note_first(proc, 'eglCreateWindowSurface')
        return self.new_handle()

    def eglCreatePbufferSurface(self, proc, thread, *_):
        return self.new_handle()

    def eglCreateSyncKHR(self, proc, thread, *_):
        return self.new_handle()

    def eglClientWaitSyncKHR(self, proc, thread, *_):
        return 0x30F6  # EGL_CONDITION_SATISFIED

    def eglGetError(self, proc, thread, *_):
        return 0x3000  # EGL_SUCCESS

    def eglQuerySurface(self, proc, thread, display, surface, attribute, value, *_):
        if value:
            size = {0x3057: WIDTH, 0x3056: HEIGHT}.get(attribute, 0)
            proc.write(value, pack32(size))
        return 1

    def eglQueryString(self, proc, thread, *_):
        return self.text(proc, 'EGL_KHR_image EGL_KHR_fence_sync')

    def eglSwapBuffers(self, proc, thread, *_):
        self.note_first(proc, 'eglSwapBuffers (a picture is finished)')
        return 1

    def eglGetProcAddress(self, proc, thread, name_addr, *_):
        name = proc.cstring(name_addr)
        key = (proc.pid, 'function ' + name)
        if key not in self.memory:
            addr = self.program_memory(proc, 'function ' + name, 0x1000)
            self.kernel.stub_out(proc, 'eglGetProcAddress', addr, name)
        return self.memory[key]

    def eglCreateImageKHR(self, proc, thread, display, context, target, pixmap, *_):
        image = self.new_handle()
        self.images[image] = pixmap
        return image

    # OpenGL ES

    def _gen_names(self, proc, thread, count, names, *_):
        for i in range(min(count, 256)):
            self.last_name += 1
            proc.write(names + 4 * i, pack32(self.last_name))
        return 0

    glGenTextures = glGenBuffers = _gen_names
    glGenFramebuffers = glGenFramebuffersOES = _gen_names
    glGenRenderbuffers = glGenRenderbuffersOES = _gen_names

    def glGetError(self, proc, thread, *_):
        return 0

    def glGetString(self, proc, thread, name, *_):
        strings = {
            0x1F00: 'Imagination Technologies',
            0x1F01: 'PowerVR SGX 544',
            0x1F02: 'OpenGL ES-CM 1.1',
            0x1F03: 'GL_OES_framebuffer_object GL_OES_EGL_image GL_OES_mapbuffer '
            'GL_OES_draw_texture',
        }
        return self.text(proc, strings.get(name, ''))

    def glGetIntegerv(self, proc, thread, name, values, *_):
        known = {
            0x0D33: (4096,),  # GL_MAX_TEXTURE_SIZE
            0x0BA2: (0, 0, WIDTH, HEIGHT),  # GL_VIEWPORT
            0x0C10: (0, 0, WIDTH, HEIGHT),  # GL_SCISSOR_BOX
        }
        if values:
            proc.write(values, pack32(*known.get(name, (0,))))
        return 0

    def glCheckFramebufferStatus(self, proc, thread, *_):
        return 0x8CD5  # GL_FRAMEBUFFER_COMPLETE

    glCheckFramebufferStatusOES = glCheckFramebufferStatus

    def glCreateShader(self, proc, thread, *_):
        self.last_name += 1
        return self.last_name

    glCreateProgram = glCreateShader

    def glGetShaderiv(self, proc, thread, shader, name, value, *_):
        if value:
            proc.write(value, pack32(1))
        return 0

    glGetProgramiv = glGetShaderiv

    def glMapBufferOES(self, proc, thread, *_):
        return self.program_memory(proc, 'mapped buffer', 0x400000)

    def glEGLImageTargetTexture2DOES(self, proc, thread, target, image, *_):
        """A framebuffer shared by processor and graphics chip becomes a texture."""
        pixmap = self.screen_objects.get(self.images.get(image), {})
        self.texture_buffers[(proc.pid, self.bound)] = pixmap.get(RENDER_BUFFERS, (0,))[0]
        return 0

    # The screen library (window server). Objects keep the properties that the programs set, so
    # that the framebuffer of a texture can be found later.

    def _create_object(self, proc, thread, out, *_):
        handle = self.new_handle()
        self.screen_objects[handle] = {}
        if out:
            proc.write(out, pack32(handle))
        return 0

    screen_create_window = screen_create_window_type = _create_object
    screen_create_pixmap = screen_create_buffer = _create_object
    screen_create_event = screen_create_session = screen_create_group = _create_object

    def screen_create_context(self, proc, thread, out, *_):
        self.note_first(proc, 'screen_create_context')
        return self._create_object(proc, thread, out)

    def _set_numbers(self, proc, thread, handle, name, values, *_):
        if values:
            pair = struct.unpack('<2I', proc.read(values, 8))
            self.screen_objects.setdefault(handle, {})[name] = pair if name in PAIRS else pair[:1]
        return 0

    screen_set_window_property_iv = _set_numbers
    screen_set_buffer_property_iv = _set_numbers
    screen_set_pixmap_property_iv = _set_numbers

    def _set_pointer(self, proc, thread, handle, name, value, *_):
        if value:
            self.screen_objects.setdefault(handle, {})[name] = (proc.read32(value),)
        return 0

    screen_set_window_property_pv = _set_pointer
    screen_set_buffer_property_pv = _set_pointer
    screen_set_pixmap_property_pv = _set_pointer

    def _get_numbers(self, proc, thread, handle, name, values, *_):
        defaults = {
            SIZE: (WIDTH, HEIGHT),
            BUFFER_SIZE: (WIDTH, HEIGHT),
            52: (WIDTH, HEIGHT),
            58: (WIDTH, HEIGHT),
            POSITION: (0, 0),
            59: (1,),
            FORMAT: (5,),
            STRIDE: (WIDTH * 4,),
            USAGE: (0x20,),
            63: (0,),
        }
        numbers = self.screen_objects.get(handle, {}).get(name) or defaults.get(name, (0,))
        self.note_first(proc, 'screen property %d' % name)
        if values:
            proc.write(values, pack32(*numbers))
        return 0

    screen_get_context_property_iv = screen_get_display_property_iv = _get_numbers
    screen_get_window_property_iv = screen_get_pixmap_property_iv = _get_numbers
    screen_get_buffer_property_iv = screen_get_event_property_iv = _get_numbers

    def _get_pointer(self, proc, thread, handle, name, value, *_):
        pointer = self.screen_objects.get(handle, {}).get(name)
        self.note_first(proc, 'screen pointer property %d' % name)
        if pointer is None:
            if name == POINTER:
                addr = self.program_memory(proc, ('buffer', handle), WIDTH * HEIGHT * 4)
            else:
                addr = self.new_handle()
            pointer = self.screen_objects.setdefault(handle, {})[name] = (addr,)
        elif name == POINTER:
            # The program asks again for a buffer it knows: it is going to draw into it.
            self.dirty.add(pointer[0])
        if value:
            proc.write(value, pack32(*pointer))
        return 0

    screen_get_context_property_pv = screen_get_display_property_pv = _get_pointer
    screen_get_window_property_pv = screen_get_pixmap_property_pv = _get_pointer
    screen_get_buffer_property_pv = _get_pointer

    def screen_attach_pixmap_buffer(self, proc, thread, pixmap, buffer, *_):
        self.screen_objects.setdefault(pixmap, {})[RENDER_BUFFERS] = (buffer,)
        return 0

    def screen_attach_window_buffers(self, proc, thread, window, count, buffers, *_):
        handles = (
            struct.unpack('<%dI' % count, proc.read(buffers, 4 * count)) if count < 9 else (0,)
        )
        self.screen_objects.setdefault(window, {})[RENDER_BUFFERS] = handles
        return 0

    # Input: messages in the form in which vehicle.exe or communication.exe would send them. They
    # are handed over at the point where kingdom.exe takes its next message (_sys_RcvMsg).

    def post(self, sender, number, data):
        header = struct.pack('<IHHHHI', 0, sender, KINGDOM, number, len(data), 0)
        self.inbox.append(header + data)

    def touch(self, event, x, y):
        """event: 2 = down, 1 = held, 4 = up"""
        self.post(VEHICLE, 0x210, struct.pack('<I6H', 12, event, 0, x, y, 0, 0))

    def button(self, at, down):
        """at: (byte, bit) of the key in the message"""
        keys = bytearray(8)
        keys[at[0]] = (1 << at[1]) if down else 0
        self.post(VEHICLE, 0x211, struct.pack('<I', 8) + bytes(keys))

    def camera(self, on):
        """The reversing camera signal: 1 = start, 0 = stop, 'type' = a plain camera is there.

        The real unit gets 'type' once after the start, and then the caution page comes. The
        message is function 5C to 25 with code 0xFB (start and stop) or 0xFA (type).
        """
        code = (0xFA, 1) if on == 'type' else (0xFB, int(on))
        self.post(COMMUNICATION, 0xF010, bytes((0, 6, 0xFF, 0x0F, 0x5C, 0x25) + code))
        self.kernel.trace_line('STEP camera %s' % on)

    def wake(self):
        """Hands over new messages when kingdom.exe sleeps in _sys_RcvMsg.

        Ends the sleep and puts the thread back to where it called the function. It calls again,
        and rcvmsg() gives it the message.
        """
        if not (self.waiting_thread and self.inbox):
            return
        proc, thread, registers = self.waiting_thread
        if thread.state != 'RECEIVE' or proc.exit_reason is not None:
            return
        if thread.cancel:
            thread.cancel()
        if proc.current is not thread:
            if proc.current is not None:
                proc.current.context = proc.uc.context_save()
            proc.write(proc.cpupage, pack32(thread.tls))
        proc.current = thread
        proc.uc.context_restore(registers)
        self.kernel.finish(thread, None)
        thread.pc = RCVMSG

    def rcvmsg(self, proc, thread, receiver, size, buffer, *_):
        """In front of _sys_RcvMsg in kingdom.exe."""
        if receiver == KINGDOM:
            self.waiting_thread = (proc, thread, proc.uc.context_save())
            # The signal for the end of the fade never comes here, so the fade is switched off.
            proc.write(FADE_SWITCH, b'\0')
        if receiver == KINGDOM and self.inbox:
            message = self.inbox.pop(0)
            proc.write(buffer, message)
            text = 'message 0x210 given to kingdom.exe: ' + message[16:].hex(' ')
            self.kernel.note('TOUCH', text)
            proc.uc.reg_write(PC, proc.uc.reg_read(LR))
            return len(message)
        # Go on to the real function, as the replaced code did.
        proc.uc.reg_write(R12, RCVMSG_POINTER)
        proc.uc.reg_write(PC, proc.read32(RCVMSG_POINTER))
        return receiver

    # Recording

    def record(self, proc, func, args):
        """Adds a call to the recording of its program, as (function, arguments or data)."""
        if self.recorded is None or func == 'flash_io':
            return
        if proc.name == 'kingdom.exe':
            side = self
        elif self.player and proc.name == 'UIEPExec.exe':
            side = self.player
        else:
            return

        def arguments(count):
            sp = proc.stack_pointer()
            on_stack = tuple(proc.read32(sp + 4 * i) for i in range(count - 4))
            return tuple(args[:4])[:count] + on_stack

        if func == 'glBindTexture':
            side.bound = args[1]
        elif func == 'glPixelStorei' and args[0] == GL_UNPACK_ALIGNMENT:
            side.align = args[1]
        elif func == 'glBindBuffer' and args[0] == GL_ARRAY_BUFFER:
            side.array_buffer = args[1]
        elif func in ARRAY_CALLS:
            side.client_arrays.pop(func, None)
            if not side.array_buffer and args[3] > 0x10000:
                # Points in the program's own memory, not in a buffer: read when they are drawn.
                side.client_arrays[func] = tuple(args[:4])
                return
        elif func == 'glDrawArrays':
            self.record_client_arrays(proc, side, args[1] + args[2])
            self.record_framebuffer(proc, side)

        rec = side.recorded
        now = (self.kernel.time_ns - self.kernel.start_ns) / 1e9
        if func in FLOAT_CALLS:
            rec.append((func, *[as_float(word) for word in arguments(FLOAT_CALLS[func])]))
        elif func == 'glTexParameterf':
            rec.append((func, args[0], args[1], as_float(args[2])))
        elif func in INT_CALLS:
            rec.append((func, *[signed32(word) for word in arguments(INT_CALLS[func])]))
        elif func == 'glBufferData':
            target, size, addr, usage = args[:4]
            rec.append((func, target, size, proc.read(addr, size) if addr else None, usage))
        elif func in ('glTexImage2D', 'glTexSubImage2D'):
            *numbers, pixels = arguments(9)
            width, height = numbers[3:5] if func == 'glTexImage2D' else numbers[4:6]
            pixel_format, pixel_type = numbers[6:8]
            pixel_size = PIXEL_TYPE_SIZE.get(pixel_type) or PIXEL_FORMAT_SIZE.get(pixel_format, 4)
            row = (width * pixel_size + side.align - 1) // side.align * side.align
            rec.append((func, *numbers, proc.read(pixels, row * height) if pixels else None))
        elif func in ('glDeleteTextures', 'glDeleteBuffers'):
            rec.append((func, [proc.read32(args[1] + 4 * i) for i in range(args[0])]))
        elif func == 'eglSwapBuffers':
            rec.append((func, now))
        elif func == 'screen_set_window_property_iv' and args[1] == VISIBLE:
            rec.append(('visible', proc.read32(args[2]), now))

    def record_client_arrays(self, proc, side, count):
        for func, (size, kind, stride, addr) in side.client_arrays.items():
            stride = stride or size * TYPE_SIZE[kind]
            side.recorded.append(
                ('client', func, size, kind, stride, proc.read(addr, stride * count))
            )

    def record_framebuffer(self, proc, side):
        """The pixels of the bound texture, when it is a framebuffer that has changed."""
        buffer = self.screen_objects.get(self.texture_buffers.get((proc.pid, side.bound)), {})
        addr = buffer.get(POINTER, (0,))[0]
        if addr in self.dirty:
            self.dirty.discard(addr)
            width = buffer[STRIDE][0] // 4
            height = buffer[BUFFER_SIZE][1]
            pixels = proc.read(addr, width * height * 4)
            side.recorded.append(('pixels', side.bound, width, height, pixels))


def install(kernel):
    kernel.graphics = GL(kernel)
    for library, prefix in (
        ('libEGL.so.1', 'egl'),
        ('libGLESv1_CM.so.1', 'gl'),
        ('libGLESv2.so.1', 'gl'),
        ('libscreen.so.1', 'screen_'),
    ):
        kernel.stub_filters[library] = lambda func, prefix=prefix: func.startswith(prefix)
