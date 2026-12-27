"""Program part of the process manager: start, copy, end and wait for programs.

The methods mXX answer messages of type XX (hexadecimal), see qnx_messages.py.
"""

import collections
import copy
import os
import struct

from unicorn import UC_PROT_ALL
from unicorn.arm_const import (
    UC_ARM_REG_C13_C0_2,
    UC_ARM_REG_C13_C0_3,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_D0,
    UC_ARM_REG_D31,
    UC_ARM_REG_FPSCR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R12,
)

from qnx_defs import BLOCK, ECHILD, ENOENT, ENOEXEC, ESRCH, LR, SIGCHLD, SP, Err, pack32, unpack32
from qnx_files import File, unix_path
from qnx_messages import Conn, accept
from qnx_process import Proc, Thread, new_cpu

WNOHANG = 0x40

# Answers to sysconf() and confstr() by number
SYSTEM_NUMBERS = {1: 0x10000, 4: 1000, 11: 4096, 19: 1024, 20: 32}
SYSTEM_SETTINGS = {
    1: '/proc/boot:/bin:/usr/bin',
    2: 'localhost',
    3: '6.5.0',
    4: '2014/02/12-15:46:21EST',
    5: 'TI-DRA74X-EVM',
    10: '/proc/boot:/lib:/usr/lib:/lib/dll',
    11: 'QNX',
}


class Programs:
    def spawn(self, path, args=None, env=(), prio=10, parent=None):
        pid = self.next_pid
        self.next_pid += 1
        proc = Proc(self, pid, path, list(args or [path]), list(env), prio, parent)
        self.procs[pid] = proc
        if parent:
            parent.children.append(pid)
        self.note('START', '%s pid %d priority %d args %s' % (proc.name, pid, prio, proc.args[1:]))
        self.mark_ready(proc.threads[1])
        return proc

    def open_std_files(self, proc):
        for fd in (0, 1, 2):
            conn = Conn('proc')
            conn.file = File('/dev/tty%d' % fd, kind='tty')
            proc.conns[fd] = conn

    def crash(self, proc):
        """Ends a program, or only the thread that crashed for the programs in self.freeze."""
        if any(name in proc.name for name in self.freeze):
            proc.current.state = 'DEAD'
            proc.current.why = 'crashed, frozen'
        else:
            self.kill(proc, 'crash')

    def kill(self, proc, why):
        if proc.exit_reason is not None:
            return
        proc.exit_reason = why
        self.note('END', '%s pid %d: %s' % (proc.name, proc.pid, why))
        for thread in proc.threads.values():
            thread.state = 'DEAD'
        for chan in proc.chans.values():
            for msg in chan.queue:
                if msg.pulse is None:
                    self.finish(msg.thread, Err(ESRCH))
        for msg in proc.received.values():
            self.finish(msg.thread, Err(ESRCH))
        if proc.parent:
            if why.startswith('exit '):
                status = (int(why.split()[1]) & 0xFF) << 8
            else:
                status = int(why.split()[1]) if why.startswith('signal ') else 11
            proc.parent.zombies.append((proc.pid, status))
            self.answer_waiters(proc.parent)
            self.send_signal(proc.parent, SIGCHLD)
        self.servers = [server for server in self.servers if server['pid'] != proc.pid]
        if proc.current and self.running is proc.uc:
            proc.uc.emu_stop()

    def answer_waiters(self, proc):
        """Ends the waitpid() calls for children that have ended."""
        for waiter in list(proc.waiters):
            thread, wanted = waiter
            for zombie in proc.zombies:
                pid, status = zombie
                if wanted <= 0 or pid == wanted:
                    proc.waiters.remove(waiter)
                    proc.zombies.remove(zombie)
                    exited = status & 0xFF == 0
                    code = status >> 8 if exited else status
                    # Before and after the code are the times that the child used
                    siginfo = pack32(SIGCHLD, 1 if exited else 2, 0, pid, 0, code, 0)
                    proc.scatter(thread.reply_buffers, siginfo + b'\0' * 12)
                    self.finish(thread, pid)
                    break

    def m0(self, proc, thread, conn, request):
        """SYS_CONF: sysconf() and confstr()"""
        number = unpack32(request, 8)
        if struct.unpack_from('<H', request, 6)[0] & 0x20:
            value = SYSTEM_NUMBERS.get(number)
            self.trace_line('system number %d -> %s' % (number, value))
            return 0, request[:16] + struct.pack('<q', -1 if value is None else value)
        value = SYSTEM_SETTINGS.get(number)
        if struct.unpack_from('<H', request, 2)[0] != 0 or value is None:
            self.trace_line('system setting %d' % number)
            value = value or ''
        text = value.encode() + b'\0'
        return 0, request[:12] + pack32(1) + struct.pack('<Q', len(text)) + text

    def m10(self, proc, thread, conn, request):
        """PROC_SPAWN: spawn() and exec()"""
        _sub, search_len, path_len = struct.unpack_from('<HHH', request, 2)
        attrs = request[8:0x60]
        num_fds, num_args, num_env, _, strings_len = struct.unpack_from('<HHHHI', request, 0x60)
        rest = request[0x6C + 4 * num_fds + search_len :]
        path, args, env = self.program_strings(rest, path_len, strings_len, num_args, num_env)
        flags = unpack32(attrs)
        prio = unpack32(attrs, 48) if flags & 0x400 else thread.prio
        return self.start_program(proc, path, args, env, prio, replace=flags & 0x10000)

    def m1c(self, proc, thread, conn, request):
        """posix_spawn(): header, attributes, file actions, path, arguments, environment"""
        path_len, num_args, num_env = struct.unpack_from('<HHH', request, 4)
        actions_len, strings_len, attrs_len = struct.unpack_from('<III', request, 0x14)
        attrs = request[0x20 : 0x20 + attrs_len]
        rest = request[0x20 + attrs_len + actions_len :]
        path, args, env = self.program_strings(rest, path_len, strings_len, num_args, num_env)
        prio = unpack32(attrs, 0x28) or thread.prio
        return self.start_program(proc, path, args, env, prio)

    def program_strings(self, data, path_len, strings_len, num_args, num_env):
        path = data[:path_len].split(b'\0')[0].decode('latin1')
        strings = data[path_len : path_len + strings_len].decode('latin1').split('\0')
        return path, strings[:num_args], strings[num_args : num_args + num_env]

    def start_program(self, proc, path, args, env, prio, replace=False):
        candidates = [path]
        if '/' not in path:
            search = next((e[5:] for e in proc.env if e.startswith('PATH=')), '')
            candidates = [folder.rstrip('/') + '/' + path for folder in search.split(':') if folder]
        for program in candidates:
            program = unix_path(program).replace('//', '/')
            host_path = self.program_file(program)
            if not host_path or not os.path.isfile(host_path):
                continue
            if self.allow and not self.allow(program, args):
                self.note(
                    'NOT STARTED',
                    '%s wants to start %s %s priority %d: left out here'
                    % (proc.name, program, args[1:], prio),
                )
                # The program that wanted it gets a process number that nobody has.
                self.next_pid += 1
                return self.next_pid - 1, b''
            with open(host_path, 'rb') as file:
                head = file.read(256)
            if head[:2] == b'#!':
                interpreter = head[2:].split(b'\n')[0].decode('latin1').split()
                args = interpreter + [program] + args[1:]
                program = interpreter[0]
            elif head[:4] != b'\x7fELF':
                return Err(ENOEXEC)
            if replace:
                return self.exec_program(proc, program, args, env, prio)
            return self.spawn(program, args, env, prio, proc).pid, b''
        self.note('FILE MISSING', '%s wants to start %s' % (proc.name, path))
        return Err(ENOENT)

    def exec_program(self, proc, path, args, env, prio):
        """Another program takes over the process number, the children and the open files."""
        pid = proc.pid
        new = Proc(self, pid, path, args, env, prio, proc.parent)
        new.children = proc.children
        new.zombies = proc.zombies
        new.conns.update(proc.conns)
        proc.exit_reason = 'replaced'
        for thread in proc.threads.values():
            thread.state = 'DEAD'
        self.procs[pid] = new
        self.note('START', '%s pid %d (exec by %s) args %s' % (new.name, pid, proc.name, args[1:]))
        self.mark_ready(new.threads[1])
        return BLOCK

    def m11(self, proc, thread, conn, request):
        """PROC_WAIT: waitpid()"""
        id_type = struct.unpack_from('<H', request, 2)[0]
        options = unpack32(request, 4)
        wanted = unpack32(request, 8) if id_type == 0 else -1
        alive = [pid for pid in proc.children if self.procs[pid].exit_reason is None]
        if not proc.zombies and not alive:
            return Err(ECHILD)
        proc.waiters.append((thread, wanted))
        thread.cancel = None
        self.block(thread, 'REPLY', 'a child to end')
        self.answer_waiters(proc)
        if thread.state == 'READY':
            status = thread.result
            thread.result = None
            return status, b''
        if options & WNOHANG:
            proc.waiters.pop()
            thread.state = 'READY'
            return 0, b'\0' * 40
        return BLOCK

    def m12(self, proc, thread, conn, request):
        """fork(): only the calling thread goes on in the copy"""
        pid = self.next_pid
        self.next_pid += 1
        child = copy.copy(proc)
        child.pid = pid
        child.parent = proc
        child.owner = (len(self.procs) + 1) << 16
        child.current = None
        child.exit_reason = None
        child.last_rcvid = 0
        child.threads = {}
        child.chans = {}
        child.conns = {}
        child.received = {}
        child.timers = {}
        child.children = []
        child.waiters = []
        child.zombies = []
        child.is_stopped = False
        child.alarm = {**proc.alarm, 'proc': child, 'when': 0, 'generation': 0}
        child.clients = proc.clients or {}
        child.signal_actions = dict(proc.signal_actions)
        child.next_addr = dict(proc.next_addr)
        child.env = list(proc.env)
        child.args = list(proc.args)
        child.libs = list(proc.libs)
        child.maps = [list(mapping) for mapping in proc.maps]
        child.calls = collections.Counter()
        child.cpu_seconds = 0.0
        child.instructions = 0

        child.uc = new_cpu()
        self.copy_memory(proc, child)
        child.install_hooks()
        self.copy_registers(proc, child)
        for coid, old_conn in proc.conns.items():
            new_conn = Conn(old_conn.target)
            new_conn.file = old_conn.file
            child.conns[coid] = new_conn

        new = Thread(child, 1)
        child.threads[1] = new
        child.current = new
        new.prio = thread.prio
        new.stack = thread.stack
        new.tls = thread.tls
        new.owner = child.owner | 1
        new.pc = thread.pc
        # The result of fork() in the child
        new.result = 0
        child.write(new.tls + 20, pack32(pid, 1, new.owner))

        self.procs[pid] = child
        proc.children.append(pid)
        self.note('START', '%s pid %d is a copy (fork) of pid %d' % (proc.name, pid, proc.pid))
        self.mark_ready(new)
        return pid, b''

    def copy_memory(self, proc, child):
        shared = []
        for addr, size, _name, blob, blob_offset in child.maps:
            if blob is not None:
                blob.users += 1
                child.uc.mem_map_ptr(addr, size, UC_PROT_ALL, blob.address + blob_offset)
                shared.append((addr, addr + size))
        for start, last, _prot in list(proc.uc.mem_regions()):
            end = last + 1
            # Copy what lies between the shared pieces of the region.
            pieces = sorted(piece for piece in shared if piece[0] < end and piece[1] > start)
            for low, high in pieces + [(end, end)]:
                if low > start:
                    child.uc.mem_map(start, low - start)
                    child.uc.mem_write(start, bytes(proc.uc.mem_read(start, low - start)))
                start = max(start, high)

    def copy_registers(self, proc, child):
        regs = [UC_ARM_REG_CPSR]
        regs += range(UC_ARM_REG_R0, UC_ARM_REG_R12 + 1)
        regs += [SP, LR, UC_ARM_REG_FPSCR, UC_ARM_REG_C13_C0_2, UC_ARM_REG_C13_C0_3]
        regs += range(UC_ARM_REG_D0, UC_ARM_REG_D31 + 1)
        for reg in regs:
            child.uc.reg_write(reg, proc.uc.reg_read(reg))

    def m13(self, proc, thread, conn, request):
        """getppid()"""
        parent_pid = proc.parent.pid if proc.parent else 1
        return 0, pack32(proc.pid, 0, parent_pid) + b'\0' * 0x4C

    # m19 asks for a message when something happens, such as the start of a daemon.
    m18 = m19 = accept
