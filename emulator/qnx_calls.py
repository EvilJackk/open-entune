"""Kernel calls about the clock, timers, threads, signals, interrupts and locks.

The method kNN answers kernel call number NN. KERNEL_CALL_NAMES in qnx_defs.py has the names, and
the calls for messages are in qnx_messages.py. A method gets the calling program, the thread and
the registers r0 to r5. It returns the result, an Err, or BLOCK when the thread has to wait.
"""

import struct
import time

from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_R0, UC_ARM_REG_R12

from qnx_defs import (
    BLOCK,
    EAGAIN,
    EBUSY,
    EDEADLK,
    EINTR,
    EINVAL,
    ENOSYS,
    ESRCH,
    LR,
    PC,
    R0,
    R1,
    SP,
    Err,
    pack32,
    signed32,
    unpack32,
)

CLOCK_REALTIME = 0
TIMER_ABSTIME = 0x80000000
# The monotonic clock starts at this value.
MONOTONIC_START = 5 * 10**9

# State bit for TimerTimeout: the thread only wants to sleep.
TIMEOUT_NANOSLEEP = 0x1000

# Signals that do not end a program without a handler
IGNORED_SIGNALS = (17, 18, 20, 21, 28)
SIGALRM, SIGSTOP, SIGCONT = 14, 23, 25

# The second word of a lock is its owner. Special values:
LOCK_FREE = 0
LOCK_INIT = 0xFFFFFFFF
LOCK_DESTROYED = 0xFFFFFFFE
LOCK_CONDVAR = 0xFFFFFFFB
LOCK_SEM = 0xFFFFFFFC
LOCK_SPECIAL = 0xFFFFFF00
LOCK_HAS_WAITERS = 0x80000000


class KernelCalls:
    def _nothing(self, proc, thread, *_):
        return 0

    # Calls without an effect here, among them NOP, TraceEvent, ThreadCtl, ClockAdjust, SyncCtl
    k0 = k1 = k52 = k60 = k61 = k66 = k86 = _nothing

    def k7(self, proc, thread, index, *_):
        """SysCpupageGet"""
        if index == 0xFFFFFFFF:
            return proc.cpupage
        if index == 2:
            return proc.syspage
        return proc.read32(proc.cpupage + 4 * index)

    def k8(self, proc, thread, index, value, *_):
        """SysCpupageSet"""
        if index < 8 and index:
            proc.write(proc.cpupage + 4 * index, pack32(value))

    def k4278190080(self, proc, thread, addr, old, new, *_):
        """CompareAndSwap (0xFF000000). The Z flag says whether it worked."""
        value = proc.read32(addr)
        cpsr = proc.uc.reg_read(UC_ARM_REG_CPSR) & ~0x40000000
        if value == old:
            proc.write(addr, pack32(new))
            cpsr |= 0x40000000
        proc.uc.reg_write(UC_ARM_REG_CPSR, cpsr)
        return value

    # Clocks and timers

    def now(self, clock):
        self.tick()
        if clock == CLOCK_REALTIME:
            return self.time_ns + self.clock_offset
        return self.time_ns - self.start_ns + MONOTONIC_START

    def unit_time(self, clock, ns):
        """The unit time (self.time_ns) at which a clock shows ns."""
        if clock == CLOCK_REALTIME:
            return ns - self.clock_offset
        return ns - MONOTONIC_START + self.start_ns

    def k65(self, proc, thread, clock, new, old, *_):
        """ClockTime"""
        if old:
            proc.write(old, struct.pack('<Q', self.now(clock)))
        if new and clock == CLOCK_REALTIME:
            self.tick()
            self.clock_offset = struct.unpack('<Q', proc.read(new, 8))[0] - self.time_ns
            date = time.gmtime((self.time_ns + self.clock_offset) / 1e9)
            date = time.strftime('%Y-%m-%d %H:%M:%S', date)
            self.trace_line('CLOCK set by %s to %s' % (proc.name, date))
        self.time_ns += 300

    def k67(self, proc, thread, clock, new, old, *_):
        """ClockPeriod: 1 ms"""
        if old:
            proc.write(old, pack32(1000000, 0))

    def k68(self, proc, thread, *_):
        """ClockId"""
        return 3

    def k4261412864(self, proc, thread, *_):
        """ClockCycles (0xFE000000)"""
        # Time runs faster for a loop that does nothing but look at the clock.
        if thread.call_count == thread.last_clock_call + 1:
            thread.clock_polls += 1
        else:
            thread.clock_polls = 0
        thread.last_clock_call = thread.call_count
        self.tick()
        if thread.clock_polls < 20:
            self.time_ns += 300
        elif thread.clock_polls < 200:
            self.time_ns += 20000
        else:
            self.time_ns += 500000
        proc.uc.reg_write(R1, (self.time_ns >> 32) & 0xFFFFFFFF)
        return self.time_ns & 0xFFFFFFFF

    def k70(self, proc, thread, clock, event_addr, *_):
        """TimerCreate"""
        timer_id = 0
        while timer_id in proc.timers:
            timer_id += 1
        proc.timers[timer_id] = {
            'proc': proc,
            'clock': clock,
            # Without an event the timer sends SIGALRM.
            'event': proc.read(event_addr, 16) if event_addr else pack32(1, 14, 0, 0),
            'when': 0,
            'interval': 0,
            # Changes with every TimerSettime, so that an old entry in the timer queue is ignored
            'generation': 0,
        }
        return timer_id

    def k71(self, proc, thread, timer_id, *_):
        """TimerDestroy"""
        if timer_id not in proc.timers:
            return Err(EINVAL)
        proc.timers.pop(timer_id)['generation'] = -1
        return 0

    def k72(self, proc, thread, timer_id, flags, new, old, *_):
        """TimerSettime"""
        timer = proc.timers.get(timer_id)
        if not timer:
            return Err(EINVAL)
        if old:
            left = max(0, timer['when'] - self.time_ns)
            proc.write(old, struct.pack('<QQ', left, timer['interval']))
        first, interval = struct.unpack('<QQ', proc.read(new, 16))
        self.timer_seq += 1
        timer['generation'] = self.timer_seq
        timer['interval'] = interval
        if first or interval:
            if flags & TIMER_ABSTIME:
                timer['when'] = self.unit_time(timer['clock'], first)
            else:
                timer['when'] = self.time_ns + first
            self.add_timer(timer['when'], 'timer', timer, timer['generation'])
        else:
            timer['when'] = 0
        return 0

    def k73(self, proc, thread, *_):
        """TimerInfo"""
        return Err(EINVAL)

    def k74(self, proc, thread, clock, new, old, *_):
        """TimerAlarm: SIGALRM after some time, for the function alarm()"""
        left = max(0, proc.alarm['when'] - self.time_ns)
        if old:
            proc.write(old, struct.pack('<QQ', left, 0))
        first = struct.unpack('<Q', proc.read(new, 8))[0] if new else 0
        self.timer_seq += 1
        proc.alarm.update(when=first and self.time_ns + first, generation=self.timer_seq)
        if first:
            self.add_timer(proc.alarm['when'], 'timer', proc.alarm, self.timer_seq)
        return 0

    def k75(self, proc, thread, clock, flags, notify, new, old, _):
        """TimerTimeout: a time limit for the thread's next call, or a plain sleep"""
        ns = struct.unpack('<Q', proc.read(new, 8))[0] if new else 0
        if flags & TIMER_ABSTIME and new:
            when = self.unit_time(clock, ns)
        else:
            when = self.time_ns + ns
        if flags & TIMEOUT_NANOSLEEP:
            if old:
                proc.write(old, b'\0' * 8)
            thread.timeout = (TIMEOUT_NANOSLEEP, when)
            return self.block(thread, 'NANOSLEEP', '%.3f s' % ((when - self.time_ns) / 1e9))
        thread.timeout = (flags, when) if flags & 0x3FFFF else None
        return 0

    # Threads

    def find_thread(self, proc, pid, tid, thread):
        target = proc if pid in (0, proc.pid) else self.procs.get(pid)
        if tid == 0 and target is proc:
            return thread
        return target and target.threads.get(tid or 1)

    def k46(self, proc, thread, pid, func, arg, attr, *_):
        """ThreadCreate"""
        attrs = proc.read(attr, 0x44) if attr else b'\0' * 0x44
        flags, stack_size, _stack_addr, exit_func, _policy, attr_prio = struct.unpack(
            '<6I', attrs[:24]
        )
        prio = attr_prio if flags & 2 and attr_prio else thread.prio
        new = proc.new_thread(func, arg, prio, (stack_size or 0x20000) + 0x1000)
        new.start_regs = (arg, new.tls - 0x40, exit_func)
        new.detached = bool(flags & 1)
        proc.write(new.tls, pack32(exit_func, arg))
        self.mark_ready(new)
        self.trace_line(
            'NEW THREAD %r at %s prio %d stack %#x' % (new, proc.where(func), prio, stack_size)
        )
        return new.tid

    def k47(self, proc, thread, tid, _prio, status, *_):
        """ThreadDestroy: tid 0 is the calling thread, -1 the whole program"""
        if tid == 0xFFFFFFFF:
            self.kill(proc, 'exit %d' % signed32(status))
            return BLOCK
        target = thread if tid == 0 else proc.threads.get(tid)
        if not target:
            return Err(ESRCH)
        target.state = 'DEAD'
        target.exit_status = status
        if all(other.state == 'DEAD' for other in proc.threads.values()):
            self.kill(proc, 'exit %d' % signed32(status))
            return BLOCK
        for joiner in target.joiners:
            if joiner.join_status_addr:
                proc.write(joiner.join_status_addr, pack32(status))
            self.finish(joiner, 0)
        if target.joiners or target.detached:
            del proc.threads[target.tid]
            if proc.current is target:
                proc.current = None
        return BLOCK if target is thread else 0

    def k49(self, proc, thread, tid, *_):
        """ThreadDetach"""
        target = proc.threads.get(tid) or thread
        target.detached = True
        return 0

    def k50(self, proc, thread, tid, status_addr, *_):
        """ThreadJoin"""
        target = proc.threads.get(tid)
        if not target:
            return Err(ESRCH)
        if target.state == 'DEAD':
            if status_addr:
                proc.write(status_addr, pack32(target.exit_status or 0))
            del proc.threads[tid]
            return 0
        thread.join_status_addr = status_addr
        thread.cancel = lambda: target.joiners.remove(thread)
        target.joiners.append(thread)
        return self.block(thread, 'JOIN', 'thread %d' % tid)

    def k51(self, proc, thread, tid, *_):
        """ThreadCancel"""
        self.note('THREAD', '%s cancels thread %d, not built' % (proc.name, tid))
        return 0

    def k88(self, proc, thread, pid, tid, param, *_):
        """SchedGet: the policy is always 2 (round robin)"""
        target = self.find_thread(proc, pid, tid, thread)
        if not target:
            return Err(ESRCH)
        if param:
            proc.write(param, pack32(target.prio, target.prio) + b'\0' * 32)
        return 2

    def k89(self, proc, thread, pid, tid, policy, param, *_):
        """SchedSet"""
        target = self.find_thread(proc, pid, tid, thread)
        if not target:
            return Err(ESRCH)
        target.prio = proc.read32(param)
        self.reschedule = True
        return 0

    def k90(self, proc, thread, *_):
        """SchedYield"""
        self.ready_seq += 1
        thread.seq = self.ready_seq
        self.reschedule = False
        thread.result = 0
        thread.pc = proc.uc.reg_read(PC)
        thread.state = 'YIELD'
        return BLOCK

    def k91(self, proc, thread, pid, policy, info, *_):
        """SchedInfo: priorities 1 to 255, time slice 4 ms"""
        proc.write(info, struct.pack('<iiQi', 1, 255, 4000000, 63))
        return 0

    def k92(self, proc, thread, *_):
        """SchedCtl"""
        return Err(ENOSYS)

    # Signals

    def k26(self, proc, thread, node, pid, tid, signo, code, value):
        """SignalKill"""
        target = proc if pid in (0, proc.pid) else self.procs.get(pid)
        if not target:
            return Err(ESRCH)
        if signo:
            handler = unpack32(target.signal_actions.get(signo, b'\0' * 4))
            text = '%s sends signal %d to %s, handler %s' % (
                proc.name,
                signo,
                target.name,
                target.where(handler) if handler > 1 else handler,
            )
            if target is proc:
                text += ' from ' + ' < '.join(proc.backtrace(8))
            self.note('SIGNAL', text)
            if signo in (SIGSTOP, SIGCONT):
                target.is_stopped = signo == SIGSTOP
                self.reschedule = True
            else:
                self.signal_or_end(target, signo)
        return 0

    def signal_or_end(self, proc, signo):
        """Most signals end a program that has no handler and does not wait for one."""
        handler = unpack32(proc.signal_actions.get(signo, b'\0' * 4))
        waits = any(thread.state == 'SIGWAITINFO' for thread in proc.threads.values())
        if handler == 0 and not waits and signo not in IGNORED_SIGNALS:
            self.kill(proc, 'signal %d' % signo)
        else:
            self.send_signal(proc, signo)

    def k27(self, proc, thread, *_):
        """SignalReturn"""
        regs, pc = thread.saved_registers
        for reg, value in regs:
            proc.uc.reg_write(reg, value)
        thread.pc = pc
        return BLOCK

    def k29(self, proc, thread, pid, stub, signo, new, old, _):
        """SignalAction"""
        action = proc.read(new, 16) if new else None
        if old:
            proc.write(old, proc.signal_actions.get(signo, b'\0' * 16))
        if new:
            proc.signal_actions[signo] = action
            proc.signal_stub = stub
        return 0

    def k30(self, proc, thread, pid, tid, how, new, old, *_):
        """SignalProcmask"""
        if old:
            proc.write(old, b'\0' * 8)
        return 0

    def k31(self, proc, thread, *_):
        """SignalSuspend"""
        result = self.block(thread, 'SIGSUSPEND')
        if proc.pending_signals:
            self.send_signal(proc, proc.pending_signals.pop(0))
        return result

    def k32(self, proc, thread, _signals, info, *_):
        """SignalWaitinfo"""
        thread.siginfo_addr = info
        return self.block(thread, 'SIGWAITINFO')

    def send_signal(self, proc, signo):
        """Handlers only run while the program sleeps in SignalSuspend. Until then signals wait.

        Only SIGALRM also interrupts a program with one thread, whatever it does or waits for.
        """
        if proc.exit_reason is not None:
            return
        for thread in proc.threads.values():
            if thread.state == 'SIGWAITINFO':
                if thread.siginfo_addr:
                    proc.write(thread.siginfo_addr, pack32(signo) + b'\0' * 0x24)
                self.finish(thread, signo)
                return
        if unpack32(proc.signal_actions.get(signo, b'\0' * 4)) < 2:
            return
        if signo == SIGALRM and len(proc.threads) == 1:
            thread = next(iter(proc.threads.values()))
            if thread.state in ('READY', 'NANOSLEEP', 'REPLY'):
                if thread.cancel:
                    thread.cancel()
                    thread.cancel = None
                self.finish(thread, Err(EINTR))
                thread.signal = signo
                return
        for thread in proc.threads.values():
            if thread.state == 'SIGSUSPEND':
                self.finish(thread, Err(EINTR))
                thread.signal = signo
                return
        proc.pending_signals = proc.pending_signals + [signo]

    def enter_signal_handler(self, proc, thread):
        """Calls the C library's signal stub.

        r0 points to siginfo (0x28 bytes), the handler and a pointer to the saved registers.
        """
        uc = proc.uc
        signo = thread.signal
        thread.signal = None
        regs = list(range(UC_ARM_REG_R0, UC_ARM_REG_R12 + 1)) + [SP, LR, UC_ARM_REG_CPSR]
        frame = (uc.reg_read(SP) - 0x300) & ~7
        thread.saved_registers = ([(reg, uc.reg_read(reg)) for reg in regs], thread.pc)
        siginfo = pack32(signo) + b'\0' * 0x24
        handler = proc.signal_actions[signo][:4]
        proc.write(frame, siginfo + handler + pack32(frame + 0x40) + b'\0' * 0x120)
        uc.reg_write(R0, frame)
        uc.reg_write(SP, frame)
        thread.pc = proc.signal_stub

    # Interrupts

    def k55(self, proc, thread, irq, *_):
        """InterruptAttach"""
        outcome = ': given every 10 ms' if irq == 75 else ', never comes'
        self.note('INTERRUPT', '%s wants interrupt %d%s' % (proc.name, irq, outcome))
        if irq == 75:
            self.call_later(10_000_000, lambda: self.timer_interrupt(proc))
        return 1

    def k58(self, proc, thread, *_):
        """InterruptWait"""
        if proc.pending_interrupt:
            proc.pending_interrupt = 0
            return 0
        return self.block(thread, 'INTR')

    def timer_interrupt(self, proc):
        """Interrupt 75 of the timer chip at 0x48824000, used by TimerEntryDrv.

        The program at 0x100de4 sets 781 counts at 20 MHz / 256, which is 10 ms.
        """
        blob, offset = self.physical_memory(0x48824000, 0x1000, proc)
        if blob.mem[offset + 0x38] & 1:
            waiting = [thread for thread in proc.threads.values() if thread.state == 'INTR']
            if waiting:
                self.finish(waiting[0], 0)
            else:
                proc.pending_interrupt = 1
        if proc.exit_reason is None:
            self.call_later(10_000_000, lambda: self.timer_interrupt(proc))

    # Locks: mutexes, condition variables and semaphores. Their waiters are kept as
    # (thread, address of the mutex or semaphore).

    def lock_key(self, proc, addr):
        """A lock in shared memory is the same lock for every program that maps it."""
        for start, size, _name, blob, blob_offset in reversed(proc.maps):
            if start <= addr < start + size:
                if blob is not None:
                    return (id(blob), blob_offset + addr - start)
                break
        return (proc.pid, addr)

    def lock_waiters(self, proc, addr):
        return self.lock_queues.setdefault(self.lock_key(proc, addr), [])

    def add_waiter(self, waiters, thread, addr):
        waiters.append((thread, addr))
        thread.cancel = lambda: self.remove_waiter(waiters, thread)

    def remove_waiter(self, waiters, thread):
        for waiter in waiters:
            if waiter[0] is thread:
                waiters.remove(waiter)
                return

    def k78(self, proc, thread, kind, sync, attr_addr, *_):
        """SyncTypeCreate"""
        attr = proc.read(attr_addr, 16) if attr_addr else b'\0' * 16
        _protocol, flags, value, clock = struct.unpack('<4I', attr)
        kind = signed32(kind)
        if kind == 0:
            non_recursive = 0 if flags & 2 else 0x80000000
            no_error_check = 0x40000000 if flags & 4 else 0
            proc.write(sync, pack32(non_recursive | no_error_check, LOCK_FREE))
        elif kind == -5:
            proc.write(sync, pack32(clock, LOCK_CONDVAR))
        elif kind == -4:
            proc.write(sync, pack32(value, LOCK_SEM))
        else:
            proc.write(sync, pack32(0, kind))
        return 0

    def k79(self, proc, thread, sync, *_):
        """SyncDestroy"""
        owner = proc.read32(sync + 4)
        if owner not in (LOCK_FREE, LOCK_INIT) and owner < LOCK_SPECIAL:
            return Err(EBUSY)
        proc.write(sync + 4, pack32(LOCK_DESTROYED))
        return 0

    def k80(self, proc, thread, mutex, *_):
        """SyncMutexLock"""
        owner = proc.read32(mutex + 4)
        if owner in (LOCK_FREE, LOCK_INIT, LOCK_HAS_WAITERS):
            proc.write(mutex + 4, pack32(thread.owner))
            return 0
        if owner >= LOCK_SPECIAL:
            return Err(EINVAL)
        if owner & 0x7FFFFFFF == thread.owner:
            return Err(EDEADLK)
        self.add_waiter(self.lock_waiters(proc, mutex), thread, mutex)
        proc.write(mutex + 4, pack32(owner | LOCK_HAS_WAITERS))
        return self.block(thread, 'MUTEX', 'lock %#x held by %#x' % (mutex, owner))

    def k81(self, proc, thread, mutex, *_):
        """SyncMutexUnlock"""
        self.pass_on_lock(proc, mutex)
        return 0

    def pass_on_lock(self, proc, mutex):
        """Gives a released mutex to the first waiter of the highest priority."""
        waiters = self.lock_waiters(proc, mutex)
        waiters[:] = [waiter for waiter in waiters if waiter[0].state != 'DEAD']
        if not waiters:
            proc.write(mutex + 4, pack32(LOCK_FREE))
            return
        winner = max(waiters, key=lambda waiter: (waiter[0].prio, -waiters.index(waiter)))
        waiters.remove(winner)
        thread = winner[0]
        proc.write(mutex + 4, pack32(thread.owner | (LOCK_HAS_WAITERS if waiters else 0)))
        result = 0
        if thread.lock_result is not None:
            result = thread.lock_result
            proc.write(mutex, pack32(proc.read32(mutex) + 1))
        thread.lock_result = None
        self.finish(thread, result)

    def lock_after_wake(self, thread, mutex, result):
        """A thread woken from a condition variable first takes the mutex again."""
        proc = thread.proc
        owner = proc.read32(mutex + 4)
        thread.wake_at = None
        thread.timeout = None
        if owner in (LOCK_FREE, LOCK_INIT):
            proc.write(mutex + 4, pack32(thread.owner))
            proc.write(mutex, pack32(proc.read32(mutex) + 1))
            self.finish(thread, result)
            return
        thread.lock_result = result
        self.lock_waiters(proc, mutex).append((thread, mutex))
        proc.write(mutex + 4, pack32(owner | LOCK_HAS_WAITERS))
        thread.cancel = None
        thread.state = 'MUTEX'
        thread.why = 'lock %#x after wake' % mutex

    def k82(self, proc, thread, condvar, mutex, *_):
        """SyncCondvarWait"""
        self.add_waiter(self.lock_waiters(proc, condvar), thread, mutex)
        thread.condvar_mutex = mutex
        if proc.read32(condvar + 4) == LOCK_INIT:
            proc.write(condvar + 4, pack32(LOCK_CONDVAR))
        # The kernel takes the waiter's own count off the mutex and puts it back after the wait.
        count = proc.read32(mutex)
        proc.write(mutex, pack32((count & 0xFF000000) | ((count - 1) & 0xFFFFFF)))
        self.pass_on_lock(proc, mutex)
        return self.block(thread, 'CONDVAR', 'condition %#x' % condvar)

    def k83(self, proc, thread, condvar, wake_all, *_):
        """SyncCondvarSignal"""
        waiters = self.lock_waiters(proc, condvar)
        woken = sorted(waiters, key=lambda waiter: -waiter[0].prio)
        if not wake_all:
            woken = woken[:1]
        for waiter in woken:
            waiters.remove(waiter)
            waiting, mutex = waiter
            self.lock_after_wake(waiting, mutex, 0)
        return 0

    def k84(self, proc, thread, sem, *_):
        """SyncSemPost"""
        waiters = self.lock_waiters(proc, sem)
        waiters[:] = [waiter for waiter in waiters if waiter[0].state != 'DEAD']
        if waiters:
            winner = max(waiters, key=lambda waiter: waiter[0].prio)
            waiters.remove(winner)
            self.finish(winner[0], 0)
        else:
            proc.write(sem, pack32(proc.read32(sem) + 1))
        return 0

    def k85(self, proc, thread, sem, try_only, *_):
        """SyncSemWait"""
        count = proc.read32(sem)
        if count:
            proc.write(sem, pack32(count - 1))
            return 0
        if try_only:
            return Err(EAGAIN)
        self.add_waiter(self.lock_waiters(proc, sem), thread, sem)
        return self.block(thread, 'SEM', 'counter %#x' % sem)

    def k87(self, proc, thread, *_):
        """SyncMutexRevive"""
        return Err(EINVAL)
