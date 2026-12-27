"""Emulates enough of QNX 6.5 to run the head unit's own ARM programs on a PC.

Kernel runs several programs at once, with the unit's own loader and libraries. Unicorn runs the
ARM code. The kernel calls and the process manager (memory, paths, files, start of programs) are
answered in Python, by parts of the class in these files:

  qnx_sched.py     unit time, which thread runs, waiting
  qnx_calls.py     kernel calls: clock, timers, threads, signals, interrupts, locks
  qnx_messages.py  kernel calls: channels, messages, pulses, message queues
  qnx_memory.py    process manager: memory, and stubs for library functions
  qnx_files.py     process manager: paths, files, named semaphores
  qnx_procmgr.py   process manager: start, copy and end programs
  qnx_process.py   Proc and Thread: one program with its memory and its CPU
  qnx_defs.py      constants

unit.py adds what is special about the head unit.
"""

import bisect
import collections
import ctypes
import os
import sys

# elf.py is in this folder and entune_config.py in the one above. entune_config knows where Unicorn
# is, so it comes before everything that needs Unicorn.
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE).replace('\\', '/')
sys.path[:0] = [HERE, REPO]

from elf import Elf
from entune_config import need
from qnx_calls import KernelCalls
from qnx_files import Files
from qnx_memory import Memory
from qnx_messages import Messages
from qnx_process import UCLIB, Slice
from qnx_procmgr import Programs
from qnx_sched import SLICE, Scheduler

# trace.txt grows to about this size at most.
TRACE_LIMIT = 300e6


class Kernel(Scheduler, KernelCalls, Messages, Memory, Files, Programs):
    # Methods for stubs, see gfx.py
    graphics = None

    # Changes of the file tree: with overlay, files of the PC folders can be deleted, renamed and
    # linked too (in memory only).
    overlay = False

    # Programs where a crash stops only the thread that crashed
    freeze = ()

    # allow(path, args) says whether a program may start. None: all may.
    allow = None

    # Prints notes on the screen
    verbose = True

    def __init__(self, log=None):
        # Unit time in nanoseconds: now, and at the start
        self.time_ns = 1_700_000_000 * 10**9
        self.start_ns = self.time_ns
        # What the unit's real-time clock shows, minus time_ns
        self.clock_offset = 0
        self.counter = Slice()
        self.counter.limit = SLICE
        self.counter.stop = ctypes.cast(UCLIB.uc_emu_stop, ctypes.c_void_p).value
        # Value of the instruction counter up to which time_ns was moved on
        self.ticked_count = 0

        self.procs = {}
        self.next_pid = 2
        self.ready_seq = 0
        # Set when a thread became ready that may have a higher priority than the running one
        self.reschedule = False
        # The last kernel call ended the turn of the thread
        self.stopped_in_call = False
        # The CPU that is running now
        self.running = None
        # Set to True to end run(); why it ended is in self.why
        self.stop = False
        self.why = None
        # Heap of (time, number, kind, ...)
        self.timer_queue = []
        self.timer_seq = 0
        # Waiters by lock, see lock_key()
        self.lock_queues = {}

        self.message_queues = {}
        # Numbers of connections on the server side, by (client pid, chid)
        self.scoids = {}

        # Paths that programs serve, longest first
        self.servers = []
        self.last_link_id = 0
        self.prefixes = []
        # (path on the unit, folder on the PC)
        self.mounts = []
        # Files and folders made by the unit, by path
        self.files = {}
        self.dirs = set()
        self.shared_memory = {}
        self.sems = {}
        self.cwd = '/fs/sd0'

        # (address, size, Blob)
        self.phys_blocks = []
        self.fake_phys_pages = {}

        self.libc = Elf(need('firmware') + '/proc/boot/libc.so.3')
        # Libraries by name, and their function addresses for symbol_at()
        self.elfs = {}
        self.symbols = {}
        # hook(proc, name, base, elf) is called for every library that a program loads.
        self.library_hooks = []
        # Library name: function that says which of its functions get a stub
        self.stub_filters = {}
        self.stub_ids = {}
        self.stub_functions = []

        self.trace_file = log
        self.trace_size = 0
        # trace(proc) says whether the calls of a program go into the trace. None: no calls.
        self.trace = None
        # (number, time, kind, text)
        self.notes = []
        self.noted = set()

        # Counters for the report: kernel calls, seconds in Unicorn, calls of each stub
        self.call_count = 0
        self.cpu_seconds = 0.0
        self.stub_calls = collections.Counter()

    def trace_line(self, text):
        """Writes a line into the trace."""
        if self.trace_file and self.trace_size < TRACE_LIMIT:
            self.trace_size += len(text) + 12
            self.trace_file.write('%.6f %s\n' % ((self.time_ns - self.start_ns) / 1e9, text))

    def note(self, kind, text, once=None):
        """Reports something worth knowing, each text (or each key in once) only one time."""
        key = once or (kind, text)
        if key in self.noted:
            return
        self.noted.add(key)
        seconds = (self.time_ns - self.start_ns) / 1e9
        self.notes.append((len(self.notes) + 1, seconds, kind, text))
        self.trace_line('NOTE %s %s' % (kind, text))
        if self.verbose:
            print('%9.3f  %-13s %s' % (seconds, kind, text), flush=True)

    def symbol_at(self, library, elf, offset):
        """An address in a library as 'function+offset', or the bare number."""
        if library not in self.symbols:
            exports = elf.exports().items()
            symbols = sorted((addr, name) for name, (addr, size, _info) in exports if size)
            self.symbols[library] = (
                [addr for addr, _name in symbols],
                [name for _addr, name in symbols],
            )
        addrs, names = self.symbols[library]
        i = bisect.bisect_right(addrs, offset) - 1
        if i >= 0 and offset - addrs[i] < 0x4000:
            return '%s+%#x' % (names[i], offset - addrs[i])
        return '%#x' % offset

    def table(self):
        """All threads with their state, one per line."""
        lines = []
        for proc in self.procs.values():
            for thread in proc.threads.values():
                state = thread.state if proc.exit_reason is None else proc.exit_reason
                lines.append(
                    '%4d %2d %-20s %3d %-10s %s'
                    % (proc.pid, thread.tid, proc.name, thread.prio, state, thread.why)
                )
        return '\n'.join(lines)
