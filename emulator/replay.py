"""Plays recorded drawing calls of the unit's programs on the PC graphics card.

Desktop OpenGL has the same call names as the unit's OpenGL ES 1, so most calls need no change.
gfx.py makes the recordings, run_unit.py saves them. To draw the last picture of a recording:

    python replay.py drawing.pkl picture.png        also writes picture_on_black.png
"""

import ctypes
import os
import pickle
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import entune_config  # noqa: F401  (adds the folders "pylibs" of entune.ini to sys.path)

import glfw
import OpenGL

OpenGL.ERROR_CHECKING = False  # must be set before OpenGL.GL is loaded
from OpenGL import GL as gl
from PIL import Image

WIDTH, HEIGHT = 800, 480
# Size of the buffer that texture coordinates come from as long as a program has given none
SPARE_BUFFER = 65536
MIN_BUFFER = 8192

SAME_CALLS = {
    'glBlendFunc',
    'glClear',
    'glClearColor',
    'glColor4ub',
    'glDisable',
    'glDisableClientState',
    'glDrawArrays',
    'glEnable',
    'glEnableClientState',
    'glLoadIdentity',
    'glMatrixMode',
    'glPixelStorei',
    'glScalef',
    'glScissor',
    'glTexEnvi',
    'glTexParameteri',
    'glTexSubImage2D',
    'glTranslatef',
    'glViewport',
}
RENAMED_CALLS = {
    'glBlendFuncSeparateOES': 'glBlendFuncSeparate',
    'glOrthof': 'glOrtho',
}
POINTER_CALLS = {'glVertexPointer', 'glTexCoordPointer', 'glColorPointer'}
# Buffers are never deleted: a switched-on texture array may still point into one, and then the PC
# driver crashes.
IGNORED_CALLS = {'eglSwapBuffers', 'glDeleteBuffers'}
# Internal texture formats of OpenGL ES and what they are on the desktop
TEXTURE_FORMATS = {0x80E1: gl.GL_RGBA8, 0x1906: gl.GL_ALPHA8, 0x1908: gl.GL_RGBA8}


class Replay:
    """Draws the calls of one program into a framebuffer of its own, in a hidden window."""

    def __init__(self, share=None):
        self.window = hidden_window(share)
        self.visible = False  # whether the program shows its window on the unit
        self.calls = 0
        self.pictures = 0
        self.unknown = set()  # names of calls that draw() does not know
        # Numbers of textures and buffers: in the program -> on the PC
        self.textures = {0: 0}
        self.buffers = {0: 0}
        self.client_arrays = {}

        self.framebuffer = gl.glGenFramebuffers(1)
        self.texture = gl.glGenTextures(1)
        gl.glBindTexture(gl.GL_TEXTURE_2D, self.texture)
        gl.glTexImage2D(
            gl.GL_TEXTURE_2D,
            0,
            gl.GL_RGBA8,
            WIDTH,
            HEIGHT,
            0,
            gl.GL_RGBA,
            gl.GL_UNSIGNED_BYTE,
            None,
        )
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, gl.GL_NEAREST)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MAG_FILTER, gl.GL_NEAREST)
        gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, self.framebuffer)
        gl.glFramebufferTexture2D(
            gl.GL_FRAMEBUFFER, gl.GL_COLOR_ATTACHMENT0, gl.GL_TEXTURE_2D, self.texture, 0
        )
        gl.glEnable(gl.GL_TEXTURE_2D)
        gl.glBindTexture(gl.GL_TEXTURE_2D, 0)

        # The app player switches texture coordinates on before it gives any. The PC driver crashes
        # if there is no memory to read them from.
        spare = gl.glGenBuffers(1)
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, spare)
        gl.glBufferData(gl.GL_ARRAY_BUFFER, SPARE_BUFFER, b'\0' * SPARE_BUFFER, gl.GL_STATIC_DRAW)
        gl.glTexCoordPointer(2, gl.GL_FLOAT, 0, ctypes.c_void_p(0))
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, 0)

    def play(self, calls):
        """Draws all calls. Returns the unit time of every picture that was finished."""
        finished = []
        if calls:
            glfw.make_context_current(self.window)
            for call in calls:
                if self.draw(call):
                    finished.append(call[1])
            gl.glFlush()
        return finished

    def draw(self, call):
        """Draws one call, a tuple of name and arguments. Returns True if it finished a picture."""
        name, *args = call
        self.calls += 1
        if name in SAME_CALLS:
            getattr(gl, name)(*args)
        elif name in RENAMED_CALLS:
            getattr(gl, RENAMED_CALLS[name])(*args)
        elif name in POINTER_CALLS:
            size, kind, stride, offset = args
            getattr(gl, name)(size, kind, stride, ctypes.c_void_p(offset))
        elif name == 'client':
            self.set_client_array(*args)
        elif name == 'glBindTexture':
            target, texture = args
            gl.glBindTexture(target, self.pc_texture(texture))
        elif name == 'glDeleteTextures':
            for texture in args[0]:
                if texture and texture in self.textures:
                    gl.glDeleteTextures([self.textures.pop(texture)])
        elif name == 'glTexParameterf':
            target, parameter, value = args
            gl.glTexParameteri(target, parameter, int(value))
        elif name == 'glTexImage2D':
            target, level, texture_format, *rest = args
            texture_format = TEXTURE_FORMATS.get(texture_format, texture_format)
            gl.glTexImage2D(target, level, texture_format, *rest)
        elif name == 'pixels':
            _, width, height, pixels = args
            gl.glTexImage2D(
                gl.GL_TEXTURE_2D,
                0,
                gl.GL_RGBA8,
                width,
                height,
                0,
                gl.GL_BGRA,
                gl.GL_UNSIGNED_BYTE,
                pixels,
            )
        elif name == 'glBindBuffer':
            target, buffer = args
            gl.glBindBuffer(target, self.pc_buffer(buffer))
        elif name == 'glBufferData':
            # Padded: the app player leaves texture coordinates switched on while it draws lines.
            # The PC driver would read beyond the end of a small buffer and crash.
            target, size, content, usage = args
            size = max(size, MIN_BUFFER)
            gl.glBufferData(target, size, (content or b'').ljust(size, b'\0'), usage)
        elif name == 'visible':
            self.visible = bool(args[0])
        elif name not in IGNORED_CALLS:
            self.unknown.add(name)
        if name != 'eglSwapBuffers':
            return False
        self.pictures += 1
        return True

    def set_client_array(self, name, size, kind, stride, content):
        """Points that lie in the program's own memory instead of a buffer."""
        # OpenGL reads the points later, so the copy must stay alive.
        copy = self.client_arrays[name] = ctypes.create_string_buffer(content, len(content))
        bound = gl.glGetIntegerv(gl.GL_ARRAY_BUFFER_BINDING)
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, 0)
        getattr(gl, name)(size, kind, stride, ctypes.c_void_p(ctypes.addressof(copy)))
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, bound)

    def pc_texture(self, number):
        if number not in self.textures:
            self.textures[number] = int(gl.glGenTextures(1))
        return self.textures[number]

    def pc_buffer(self, number):
        if number not in self.buffers:
            self.buffers[number] = int(gl.glGenBuffers(1))
        return self.buffers[number]

    def picture(self):
        """What was drawn so far, as an RGBA picture."""
        glfw.make_context_current(self.window)
        gl.glBindFramebuffer(gl.GL_FRAMEBUFFER, self.framebuffer)
        gl.glPixelStorei(gl.GL_PACK_ALIGNMENT, 1)
        pixels = gl.glReadPixels(0, 0, WIDTH, HEIGHT, gl.GL_RGBA, gl.GL_UNSIGNED_BYTE)
        picture = Image.frombytes('RGBA', (WIDTH, HEIGHT), bytes(pixels))
        return picture.transpose(Image.FLIP_TOP_BOTTOM)


def hidden_window(share=None):
    """Makes a window only for its OpenGL context. It can share textures with another window."""
    glfw.init()
    glfw.window_hint(glfw.VISIBLE, 0)
    window = glfw.create_window(WIDTH, HEIGHT, 'hidden', None, share)
    glfw.make_context_current(window)
    return window


def on_black(*layers):
    """Puts RGBA pictures on a black background, the first one at the back."""
    picture = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 255))
    for layer in layers:
        picture.alpha_composite(layer)
    return picture


def main():
    recording, target = sys.argv[1:3]
    with open(recording, 'rb') as file:
        calls = pickle.load(file)
    replay = Replay()
    print(gl.glGetString(gl.GL_RENDERER).decode(), '|', gl.glGetString(gl.GL_VERSION).decode())
    replay.play(calls)
    print('calls', replay.calls, 'pictures finished', replay.pictures, end=' ')
    print('not handled', replay.unknown, 'glGetError', gl.glGetError())
    picture = replay.picture()
    picture.save(target)
    print(picture.getextrema(), len(picture.getcolors(1 << 20) or []))
    on_black(picture).convert('RGB').save(target.replace('.png', '_on_black.png'))


if __name__ == '__main__':
    main()
