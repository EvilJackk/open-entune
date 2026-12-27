"""Scheduler part of the kernel: unit time, which thread runs, waiting and time limits."""

import heapq
import time

from unicorn import UcError
from unicorn.arm_const import (
    UC_ARM_REG_C13_C0_2,
    UC_ARM_REG_C13_C0_3,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R12,
)

from qnx_defs import BLOCK, ETIMEDOUT, LR, PC, R0, SP, STATE, Err, pack32

# A thread runs at most this many instructions before the scheduler looks again.
SLICE = 4_000_000

NS_PER_INSTRUCTION = 1.0


class Scheduler:
    def tick(self):
        """Moves unit time on by the instructions done since the last call."""
        elapsed = self.counter.count - self.ticked_count
        self.ticked_count = self.counter.count
        self.time_ns += int(elapsed * NS_PER_INSTRUCTION)

    def mark_ready(self, thread):
        self.reschedule = True
        self.ready_seq += 1
        thread.seq = self.ready_seq

    def should_preempt(self, running):
        self.reschedule = False
        for proc in self.procs.values():
            if proc.exit_reason is None and not proc.is_stopped:
                for thread in proc.threads.values():
                    if thread.state == 'READY' and thread.prio > running.prio:
                        return True
        return False

    def pick_thread(self):
        """The ready thread of highest priority that has waited longest."""
        best = None
        for proc in self.procs.values():
            if proc.exit_reason is None and not proc.is_stopped:
                for thread in proc.threads.values():
                    if thread.state == 'READY' and (
                        best is None or (thread.prio, -thread.seq) > (best.prio, -best.seq)
                    ):
                        best = thread
        return best

    def block(self, thread, state, why=''):
        thread.state = state
        thread.why = why
        thread.wake_at = None
        if thread.timeout and thread.timeout[0] & (1 << STATE.get(state, 31)):
            thread.wake_at = thread.timeout[1]
            self.add_timer(thread.wake_at, 'timeout', thread, thread.timeout)
        return BLOCK

    def finish(self, thread, result):
        """Ends the wait of a thread with the result of its call."""
        if thread.state in ('DEAD', 'READY'):
            return
        thread.state = 'READY'
        thread.why = ''
        thread.result = result
        thread.wake_at = None
        thread.timeout = None
        self.mark_ready(thread)

    def add_timer(self, when, kind, *args):
        # The number keeps the order of timers for the same moment.
        self.timer_seq += 1
        heapq.heappush(self.timer_queue, (when, self.timer_seq, kind, *args))

    def call_later(self, delay, func):
        self.add_timer(self.time_ns + delay, 'call', func)

    def run_timers(self):
        while self.timer_queue and self.timer_queue[0][0] <= self.time_ns:
            when, _seq, kind, *args = heapq.heappop(self.timer_queue)
            if kind == 'timeout':
                thread, timeout = args
                if (
                    thread.wake_at == when
                    and thread.timeout is timeout
                    and thread.state not in ('READY', 'DEAD')
                ):
                    self.time_out(thread)
            elif kind == 'timer':
                timer, generation = args
                if timer['generation'] == generation:
                    self.deliver_event(timer['proc'], timer['event'])
                    if timer['interval']:
                        timer['when'] = when + timer['interval']
                        self.add_timer(timer['when'], 'timer', timer, generation)
                    else:
                        timer['when'] = 0
            elif kind == 'call':
                func = args[0]
                func()

    def time_out(self, thread):
        if thread.state == 'NANOSLEEP':
            self.finish(thread, 0)
            return
        if thread.cancel:
            thread.cancel()
        thread.timeout = None
        if thread.state == 'CONDVAR' and thread.condvar_mutex is not None:
            self.lock_after_wake(thread, thread.condvar_mutex, Err(ETIMEDOUT))
        else:
            self.finish(thread, Err(ETIMEDOUT))

    def run(self, host=30.0, until=None, unit_seconds=None):
        """Runs the unit until one limit is reached and returns which one.

        host: seconds on the PC, until: function that says when to stop, unit_seconds: unit time in
        seconds since the start.
        """
        started = time.time()
        self.why = None
        while not self.stop:
            if time.time() - started > host:
                self.why = 'time'
                break
            if until and until():
                self.why = 'goal'
                break
            if unit_seconds and (self.time_ns - self.start_ns) > unit_seconds * 1e9:
                self.why = 'unit time'
                break
            self.run_timers()
            thread = self.pick_thread()
            if thread is None:
                if not self.timer_queue:
                    self.why = 'idle'
                    break
                self.time_ns = max(self.time_ns, self.timer_queue[0][0])
                continue
            self.run_thread(thread)
        return self.why

    def run_thread(self, thread):
        """Lets one thread run until it blocks, is preempted or its time slice ends."""
        proc = thread.proc
        uc = proc.uc
        self.switch_to(thread)
        if thread.signal:
            self.enter_signal_handler(proc, thread)
        self.stopped_in_call = False
        self.running = uc
        count_before = self.counter.count
        self.counter.limit = count_before + SLICE
        self.counter.hit = 0
        started = time.perf_counter()
        try:
            uc.emu_start(thread.pc, 0)
        except UcError as error:
            if proc.exit_reason is None and thread.state != 'DEAD':
                chain = ' < '.join(proc.backtrace())
                self.note('CRASH', '%s/%d %s at %s' % (proc.name, thread.tid, error, chain))
                self.crash(proc)
        finally:
            self.running = None
        seconds = time.perf_counter() - started
        proc.cpu_seconds += seconds
        self.cpu_seconds += seconds
        proc.instructions += self.counter.count - count_before
        self.tick()
        # Cost of a thread switch
        self.time_ns += 200
        if thread.state == 'YIELD':
            thread.state = 'READY'
        if not self.stopped_in_call and thread.state == 'READY':
            # The slice ended: behind the other threads of the same priority.
            thread.pc = uc.reg_read(PC)
            self.ready_seq += 1
            thread.seq = self.ready_seq

    def switch_to(self, thread):
        """Puts the thread's registers into the CPU of its program."""
        proc = thread.proc
        uc = proc.uc
        if proc.current is not thread:
            if proc.current is not None and proc.current.state != 'DEAD':
                proc.current.context = uc.context_save()
            if thread.context is not None:
                uc.context_restore(thread.context)
            proc.current = thread
            proc.write(proc.cpupage, pack32(thread.tls))
        if thread.start_regs:
            arg, sp, lr = thread.start_regs
            thread.start_regs = None
            for reg in range(UC_ARM_REG_R0, UC_ARM_REG_R12 + 1):
                uc.reg_write(reg, 0)
            # User mode, ARM code
            uc.reg_write(UC_ARM_REG_CPSR, 0x10)
            uc.reg_write(SP, sp)
            uc.reg_write(LR, lr)
            uc.reg_write(R0, arg or 0)
            uc.reg_write(UC_ARM_REG_C13_C0_3, thread.tls)
            uc.reg_write(UC_ARM_REG_C13_C0_2, thread.tls)
            uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        elif thread.result is not None:
            result = thread.result
            thread.result = None
            if isinstance(result, Err):
                uc.reg_write(R0, result.errno)
                thread.pc += 4
            else:
                uc.reg_write(R0, (result or 0) & 0xFFFFFFFF)
