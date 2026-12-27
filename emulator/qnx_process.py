"""One running program: its threads and its emulated CPU with the program's memory."""

import collections
import ctypes
import struct

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_BLOCK,
    UC_HOOK_CODE,
    UC_HOOK_INSN_INVALID,
    UC_HOOK_INTR,
    UC_HOOK_MEM_INVALID,
    UC_MODE_ARM,
    Uc,
    UcError,
)
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_FPEXC,
    UC_CPU_ARM_CORTEX_A15,
)
from unicorn.unicorn_py3.unicorn import uclib as UCLIB

import build_hook
from elf import Elf
from qnx_defs import (
    BLOCK,
    EFAULT,
    ENOSYS,
    KERNEL_CALL_NAMES,
    LR,
    PC,
    R0,
    R1,
    R2,
    R3,
    R4,
    R5,
    R12,
    SP,
    Err,
    pack32,
    signed32,
    unpack32,
)

# Stubs are called with "svc STUB_SVC | index", the unit's own kernel calls use small numbers.
STUB_SVC = 0x100000

PT_LOAD = 1
PT_PHDR = 6
PF_X = 1

PAGE = 0x1000
SYSPAGE = 0x0A000000
CPUPAGE = 0x0A010000

HOOK = ctypes.CDLL(build_hook.hook())


class Slice(ctypes.Structure):
    """Instruction counter shared with hook.c, which stops the CPU when the limit is reached."""

    _fields_ = [
        ('count', ctypes.c_uint64),
        ('limit', ctypes.c_uint64),
        ('blocks', ctypes.c_uint64),
        ('stop', ctypes.c_void_p),
        ('hit', ctypes.c_uint32),
        ('pad', ctypes.c_uint32),
    ]


def new_cpu():
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    # Switch the floating-point unit on.
    uc.reg_write(UC_ARM_REG_C1_C0_2, uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
    uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
    return uc


def load_segments(elf):
    """The loadable parts of a program as (file offset, address, size in file, size, flags)."""
    return [
        (offset, vaddr, filesz, memsz, flags)
        for kind, offset, vaddr, _paddr, filesz, memsz, flags, _align in elf.ph
        if kind == PT_LOAD
    ]


def is_return_address(elf, addr):
    """Is the instruction before this address a call (bl or blx register)?"""
    for offset, vaddr, filesz, _memsz, flags in load_segments(elf):
        if flags & PF_X and vaddr <= addr < vaddr + filesz:
            word = unpack32(elf.b, offset + addr - 4 - vaddr)
            return (word >> 24) & 0xF == 0xB or word & 0x0FFFFFF0 == 0x012FFF30
    return False


class Thread:
    def __init__(self, proc, tid):
        self.proc = proc
        self.tid = tid
        self.state = 'READY'
        # What it waits for, for the report
        self.why = ''
        self.prio = 10
        # Order among threads of the same priority
        self.seq = 0
        self.detached = False
        self.call_count = 0

        # Saved CPU registers while another thread of the program is on the CPU
        self.context = None
        self.pc = 0
        # (r0, sp, lr) of a thread that has not run yet
        self.start_regs = None
        # Result of the call it was blocked in; written to r0 when it runs again
        self.result = None
        self.stack = None
        self.tls = 0
        # The thread's id in locks
        self.owner = 0

        # From TimerTimeout: (mask of states, time)
        self.timeout = None
        self.wake_at = None
        # Undoes a wait that timed out
        self.cancel = None

        self.joiners = []
        self.join_status_addr = 0
        self.exit_status = None

        self.condvar_mutex = None
        # Result to give once the lock of a condition variable is taken again
        self.lock_result = None

        self.signal = None
        self.saved_registers = None

        # The message it has sent and where the answer goes
        self.msg = None
        self.reply_buffers = []
        self.send_coid = None

        self.clock_polls = 0
        self.last_clock_call = 0

    def __repr__(self):
        return '%s/%d' % (self.proc.name, self.tid)


class Proc:
    def __init__(self, kernel, pid, path, args, env, prio, parent=None):
        self.kernel = kernel
        self.pid = pid
        self.path = path
        self.args = args
        self.env = env
        self.name = path.rsplit('/', 1)[-1]
        self.parent = parent
        self.cwd = parent.cwd if parent else kernel.cwd
        self.exit_reason = None
        self.children = []
        # (pid, status) of children that ended and were not waited for yet
        self.zombies = []
        # (thread, wanted pid) of threads in waitpid
        self.waiters = []

        self.threads = {}
        # The thread whose registers are in the CPU
        self.current = None
        # High half of the owner numbers in locks
        self.owner = (len(kernel.procs) + 1) << 16

        self.chans = {}
        self.conns = {}
        # Messages received and not answered yet, by rcvid
        self.received = {}
        self.last_rcvid = 0
        self.last_client = 1
        # The program that sent each rcvid, kept after the answer for MsgDeliverEvent
        self.clients = {}

        self.timers = {}
        self.signal_actions = {}
        self.signal_stub = 0
        self.pending_signals = []
        self.is_stopped = False  # by SIGSTOP
        # What alarm() has set, in the form of a timer. Its event is SIGALRM.
        self.alarm = {'proc': self, 'event': pack32(1, 14, 0, 0), 'when': 0, 'interval': 0}
        self.alarm['generation'] = 0
        self.pending_interrupt = 0

        # Counters for the report
        self.calls = collections.Counter()
        self.cpu_seconds = 0.0
        self.instructions = 0

        # [address, size, name, Blob or None, offset in the Blob]
        self.maps = []
        # (address, name, Elf)
        self.libs = []
        self.next_addr = {'shm': 0x28000000, 'stk': 0x50000000, 'so': 0x78000000}

        self.uc = new_cpu()
        self.load(path)
        self.syspage = SYSPAGE
        self.cpupage = CPUPAGE
        self.uc.mem_map(SYSPAGE, 0x11000)
        self.init_syspage()
        kernel.open_std_files(self)
        self.install_hooks()
        # The C library is also the dynamic loader: the program starts there.
        thread = self.new_thread(self.libc_base + self.libc.entry, None, prio, 0x81000)
        self.init_stack(thread)

    def load(self, path):
        """Maps the program at its own address and the C library behind it."""
        host_path = self.kernel.program_file(path)
        if not host_path:
            raise FileNotFoundError(path)
        self.elf = Elf(host_path)
        self.libc = self.kernel.libc
        end = max(vaddr + memsz for _, vaddr, _, memsz, _ in load_segments(self.elf))
        self.libc_base = max(0x01000000, (end + 0xFFF) & ~0xFFF)
        self.libs = [(0, self.name, self.elf), (self.libc_base, 'libc.so.3', self.libc)]
        for base, name, elf in self.libs:
            for offset, vaddr, filesz, memsz, _flags in load_segments(elf):
                start = (base + vaddr) & ~0xFFF
                size = ((base + vaddr + memsz + 0xFFF) & ~0xFFF) - start
                self.uc.mem_map(start, size)
                self.uc.mem_write(base + vaddr, elf.b[offset : offset + filesz])
                self.maps.append([start, size, name, None, 0])

    def init_syspage(self):
        sections = [0x400 + i * 0x200 for i in range(24)]
        self.write(self.syspage, struct.pack('<4H', 0x100, 0x4000, 0, 2))
        for i, offset in enumerate(sections):
            self.write(self.syspage + 8 + 4 * i, struct.pack('<2H', offset, 0x200))
        cpuinfo = self.syspage + sections[4]
        qtime = self.syspage + sections[6]
        # CPU flags; bit 1: the CPU has the exclusive-access instructions
        self.write(cpuinfo + 8, pack32(0x80001002))
        # Frequency of the clock counter: ClockCycles counts nanoseconds
        self.write(qtime, struct.pack('<Q', 10**9))

    def install_hooks(self):
        self.uc.hook_add(UC_HOOK_INTR, self.on_svc)
        self.uc.hook_add(UC_HOOK_MEM_INVALID, self.on_bad_memory)
        self.uc.hook_add(UC_HOOK_INSN_INVALID, self.on_bad_instruction)
        # The block hook runs for every block of code, so it is native (hook.c).
        self.block_hook = ctypes.c_size_t()
        UCLIB.uc_hook_add(
            self.uc._uch,
            ctypes.byref(self.block_hook),
            ctypes.c_int(UC_HOOK_BLOCK),
            ctypes.cast(HOOK.block, ctypes.c_void_p),
            ctypes.byref(self.kernel.counter),
            ctypes.c_uint64(1),
            ctypes.c_uint64(0),
        )

    def new_thread(self, pc, arg, prio, stack_size):
        tid = 1
        while tid in self.threads:
            tid += 1
        thread = Thread(self, tid)
        self.threads[tid] = thread
        thread.prio = prio
        stack_size = (stack_size + 0xFFF) & ~0xFFF
        stack = self.allocate(stack_size, 'stk')
        thread.stack = (stack, stack_size)
        thread.tls = stack + stack_size - 0x100
        thread.owner = self.owner | tid
        tls = pack32(0, 0, thread.tls + 0xC, 0, 0, self.pid, tid, thread.owner, stack)
        self.write(thread.tls, tls)
        thread.pc = pc
        thread.start_regs = (arg, thread.tls - 0x40, 0)
        return thread

    def init_stack(self, thread):
        """Puts arguments, environment and the auxiliary vector on the first thread's stack."""
        top = thread.tls - 0x40
        pointers = []
        for text in list(self.args) + list(self.env):
            data = text.encode('latin1') + b'\0'
            top -= len(data)
            self.write(top, data)
            pointers.append(top)
        top &= ~7

        headers = self.elf.ph
        phdr = next((ph[2] for ph in headers if ph[0] == PT_PHDR), headers[0][2] + 52)
        auxv = [
            (3, phdr),  # AT_PHDR
            (4, 32),  # AT_PHENT
            (5, len(headers)),  # AT_PHNUM
            (6, PAGE),  # AT_PAGESZ
            (7, self.libc_base),  # AT_BASE
            (8, 0),  # AT_FLAGS
            (9, self.elf.entry),  # AT_ENTRY
            (0, 0),  # AT_NULL
        ]
        argc = len(self.args)
        words = [argc] + pointers[:argc] + [0] + pointers[argc:] + [0]
        for tag, value in auxv:
            words += [tag, value]
        sp = (top - 4 * len(words)) & ~7
        self.write(sp, pack32(*words))
        thread.start_regs = (0, sp, 0)

    def write(self, addr, data):
        self.uc.mem_write(addr, bytes(data))

    def read(self, addr, size):
        return bytes(self.uc.mem_read(addr, size))

    def read32(self, addr):
        return unpack32(self.uc.mem_read(addr, 4))

    def cstring(self, addr, limit=4096):
        text = b''
        while len(text) < limit:
            left_in_page = PAGE - ((addr + len(text)) & 0xFFF)
            chunk = bytes(self.uc.mem_read(addr + len(text), min(left_in_page, 64)))
            end = chunk.find(0)
            if end >= 0:
                return (text + chunk[:end]).decode('latin1')
            text += chunk
        return text.decode('latin1')

    def stack_pointer(self):
        return self.uc.reg_read(SP)

    def read_iov(self, addr, parts):
        """Buffers of a message as (address, size). A negative count is the size of one buffer."""
        parts = signed32(parts)
        if parts < 0:
            return [(addr, -parts)]
        if not parts:
            return []
        table = self.read(addr, 8 * parts)
        return [struct.unpack_from('<2I', table, 8 * i) for i in range(parts)]

    def gather(self, buffers):
        return b''.join(self.read(addr, size) for addr, size in buffers if size)

    def scatter(self, buffers, data, skip=0):
        """Spreads data over buffers, after the first skip bytes. Returns the number written."""
        done = 0
        for addr, size in buffers:
            if skip >= size:
                skip -= size
                continue
            addr += skip
            size -= skip
            skip = 0
            count = min(size, len(data) - done)
            if count <= 0:
                break
            self.write(addr, data[done : done + count])
            done += count
        return done

    def allocate(self, size, kind='shm'):
        size = (size + 0xFFF) & ~0xFFF
        addr = self.next_addr[kind]
        self.next_addr[kind] = addr + size + PAGE
        self.uc.mem_map(addr, size)
        return addr

    def where(self, addr):
        """An address as 'library:function+offset'."""
        found = None
        for base, name, elf in self.libs:
            end = max(vaddr + memsz for _, vaddr, _, memsz, _ in load_segments(elf))
            if base <= addr < base + end:
                found = (base, name, elf)
        if not found:
            return '%#x' % addr
        base, name, elf = found
        return '%s:%s' % (name, self.kernel.symbol_at(name, elf, addr - base))

    def backtrace(self, limit=12):
        """A rough call chain: the return addresses that lie on the stack."""
        chain = [self.where(self.uc.reg_read(PC)), self.where(self.uc.reg_read(LR))]
        sp = self.stack_pointer()
        try:
            stack, stack_size = self.current.stack
            words = self.read(sp, min(0x600, stack + stack_size - sp))
        except Exception:
            return chain
        for i in range(0, len(words) - 3, 4):
            addr = unpack32(words, i)
            for base, _name, elf in self.libs:
                if (
                    base + 0x1000 <= addr < base + 0x2000000
                    and addr & 3 == 0
                    and is_return_address(elf, addr - base)
                ):
                    chain.append(self.where(addr))
                    break
            if len(chain) > limit:
                break
        return chain

    def on_bad_memory(self, _uc, access, addr, _size, _value, _data):
        self.kernel.note(
            'CRASH',
            '%s/%d touched missing memory %#x (kind %d) at %s'
            % (self.name, self.current.tid, addr, access, ' < '.join(self.backtrace())),
        )
        self.kernel.crash(self)
        return False

    def on_bad_instruction(self, _uc, _data):
        self.kernel.note(
            'CRASH',
            '%s/%d unknown instruction at %s'
            % (self.name, self.current.tid, ' < '.join(self.backtrace())),
        )
        self.kernel.crash(self)
        return False

    def on_svc(self, uc, intno, _data):
        """Every kernel call of the program arrives here: number in r12, arguments in r0 to r5."""
        kernel = self.kernel
        thread = self.current
        if intno != 2:
            kernel.note(
                'CRASH',
                '%s/%d exception %d at %s'
                % (self.name, thread.tid, intno, ' < '.join(self.backtrace())),
            )
            kernel.kill(self, 'crash')
            uc.emu_stop()
            return
        pc = uc.reg_read(PC)
        number = uc.reg_read(R12)
        args = [uc.reg_read(reg) for reg in (R0, R1, R2, R3, R4, R5)]
        immediate = unpack32(uc.mem_read(pc - 4, 4)) & 0xFFFFFF
        if immediate >= STUB_SVC:
            kernel.call_stub(self, thread, immediate - STUB_SVC, args)
            return

        self.calls[number] += 1
        thread.call_count += 1
        kernel.call_count += 1
        traced = kernel.trace and kernel.trace(self)
        if traced:
            name = KERNEL_CALL_NAMES.get(number, number)
            caller = self.where(uc.reg_read(LR))
            shown = [hex(arg) for arg in args[:5]]
            kernel.trace_line('%s/%d %s %s < %s' % (self.name, thread.tid, name, shown, caller))

        result = self.kernel_call(thread, number, args, pc)
        if result is BLOCK or self.exit_reason is not None or thread.state != 'READY':
            kernel.stopped_in_call = True
            uc.emu_stop()
            return
        if isinstance(result, Err):
            # The C library's call stubs have the error path in the next instruction.
            uc.reg_write(R0, result.errno)
            uc.reg_write(PC, pc + 4)
            thread.pc = pc + 4
            if traced:
                kernel.trace_line('      -> error %d' % result.errno)
        else:
            uc.reg_write(R0, (result or 0) & 0xFFFFFFFF)
            thread.pc = pc
        if kernel.reschedule and kernel.should_preempt(thread):
            kernel.stopped_in_call = True
            uc.emu_stop()

    def kernel_call(self, thread, number, args, pc):
        handler = getattr(self.kernel, 'k%d' % number, None)
        if not handler:
            self.kernel.note(
                'KERNEL CALL',
                '%s (%d) not built, from %s'
                % (KERNEL_CALL_NAMES.get(number, '?'), number, ' < '.join(self.backtrace(4))),
            )
            return Err(ENOSYS)
        thread.pc = pc
        try:
            return handler(self, thread, *args)
        except Err as error:
            return error
        except UcError as error:
            shown = [hex(arg) for arg in args]
            self.kernel.note(
                'KERNEL CALL',
                '%s with a bad address: %s %s'
                % (KERNEL_CALL_NAMES.get(number, number), error, shown),
            )
            return Err(EFAULT)


def library_call_hook(library, func, callback):
    """A library hook that calls callback(proc, thread, args) whenever the function starts."""

    def hook(proc, name, base, elf):
        if name != library or func not in elf.exports():
            return
        addr = base + elf.exports()[func][0]

        def on_code(uc, _addr, _size, _data):
            callback(proc, proc.current, [uc.reg_read(reg) for reg in (R0, R1, R2, R3)])

        proc.uc.hook_add(UC_HOOK_CODE, on_code, begin=addr, end=addr)

    return hook
