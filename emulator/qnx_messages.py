"""Messages between programs: channels, connections, pulses and POSIX message queues.

The methods kNN are kernel calls, see qnx_calls.py. A message to the process manager is answered
here in Python: the method mXX (hexadecimal, names in MNAME) answers message type XX.
"""

import struct

from qnx_defs import (
    BLOCK,
    EBADF,
    EINVAL,
    ENOENT,
    ENOSYS,
    ESRCH,
    LR,
    MESSAGE_NAMES,
    STATE,
    Err,
    pack32,
    signed32,
    unpack32,
)

# Connection to the process manager that every program has from the start
PROCMGR_COID = 0x40000000

CHANNEL_FIXED_PRIORITY = 1
# The mq program makes its message queues with this channel flag and process number 0.
CHANNEL_MESSAGE_QUEUE = 0x800

SIGEV_SIGNAL = 1
SIGEV_PULSE = 4
DEFAULT_PULSE_PRIO = 10


class Chan:
    def __init__(self, proc, chid, flags):
        self.proc = proc
        self.id = chid
        self.flags = flags
        # Messages and pulses not received yet
        self.queue = []
        # Waiting receivers: (thread, buffers, address for the message info, pulses only)
        self.receivers = []
        self.seq = 0


class Conn:
    """One end of a connection. Its number (coid) is only its key in Proc.conns.

    target is a Chan, 'proc' for the process manager (this kernel) or 'mq' for a message queue.
    """

    def __init__(self, target):
        self.target = target
        self.file = None
        self.mq = None


class Msg:
    """A message or a pulse: first in the queue of a channel, then waiting for its answer."""

    def __init__(self, chan, prio):
        chan.seq += 1
        self.chan = chan
        self.seq = chan.seq
        self.prio = prio
        self.pulse = None
        self.thread = None
        self.coid = None
        self.data = b''
        self.reply_buffers = []
        self.rcvid = None
        # How much of the data the receiver had room for
        self.delivered = 0
        # Asks the next server of the same path, see chain_servers()
        self.on_not_found = None


class MessageQueue:
    def __init__(self, number, max_messages):
        self.id = number
        self.max_messages = max_messages
        # (-priority, number, data), sorted
        self.messages = []
        self.count = 0
        # Waiting receivers: (thread, buffers, address for the message info)
        self.receivers = []
        # Waiting senders: (thread, data, priority)
        self.senders = []
        # (proc, event) to deliver when a message arrives in the empty queue
        self.notify = None

    def put(self, data, prio):
        self.count += 1
        self.messages.append((-prio, self.count, data))
        self.messages.sort(key=lambda message: message[:2])


def pack_msg_info(pid=0, tid=0, chid=0, scoid=0, coid=0, length=0, full_length=0, prio=0):
    """struct _msg_info"""
    return struct.pack(
        '<IIiiiiiiiihhI', 0, 0, pid, tid, chid, scoid, coid, length, full_length, 0, prio, 0, 0
    )


def signed_byte(value):
    return struct.unpack('<b', bytes([value & 0xFF]))[0]


def accept(self, proc, thread, conn, request):
    """Handler for messages to the process manager that need no action here."""
    return 0, b''


class Messages:
    # Channels and connections

    def k35(self, proc, thread, flags, _mode, _size, max_messages, *_):
        """ChannelCreate"""
        if flags & CHANNEL_MESSAGE_QUEUE:
            queue = MessageQueue(0x40000001 + len(self.message_queues), max_messages or 64)
            self.message_queues[queue.id] = queue
            return queue.id
        chid = 1
        while chid in proc.chans:
            chid += 1
        proc.chans[chid] = Chan(proc, chid, flags)
        return chid

    def k36(self, proc, thread, chid, *_):
        """ChannelDestroy"""
        proc.chans.pop(chid, None)
        return 0

    def k39(self, proc, thread, node, pid, chid, index, *_):
        """ConnectAttach"""
        if pid == 0 and chid in self.message_queues:
            conn = Conn('mq')
            conn.mq = self.message_queues[chid]
        elif pid == 1:
            conn = Conn('proc')
        else:
            server = self.procs.get(pid or proc.pid)
            if not server or server.exit_reason is not None or chid not in server.chans:
                return Err(ESRCH)
            conn = Conn(server.chans[chid])
        coid = index if index < 0x80000000 else 0
        while coid in proc.conns:
            coid += 1
        proc.conns[coid] = conn
        return coid

    def k40(self, proc, thread, coid, *_):
        """ConnectDetach"""
        conn = proc.conns.pop(coid, None)
        return 0 if conn else Err(EINVAL)

    def k41(self, proc, thread, pid, coid, info, *_):
        """ConnectServerInfo"""
        conn = proc.conns.get(coid)
        if not conn:
            return Err(EINVAL)
        if info:
            if isinstance(conn.target, str):
                server_pid, chid = 1, 1
            else:
                server_pid, chid = conn.target.proc.pid, conn.target.id
            proc.write(info, pack_msg_info(pid=server_pid, chid=chid, coid=coid))
        return coid

    def k42(self, proc, thread, scoid, info, ngroups, *_):
        """ConnectClientInfo: the client is root"""
        client_pid = proc.last_client
        for (pid, _chid), number in self.scoids.items():
            if number == scoid:
                client_pid = pid
                break
        proc.write(info, struct.pack('<4I', 0, client_pid, 1, 0) + b'\0' * (24 + 4 + 4 * ngroups))
        return 0

    def k43(self, proc, thread, *_):
        """ConnectFlags: close-on-exec is not kept"""
        return 0

    def server_coid(self, pid, chid):
        """The server's own number of a connection."""
        return self.scoids.setdefault((pid, chid), 0x40000100 + len(self.scoids))

    def connection(self, proc, coid):
        conn = proc.conns.get(coid)
        if conn:
            return conn
        if coid == PROCMGR_COID:
            conn = proc.conns[coid] = Conn('proc')
            return conn
        raise Err(EBADF)

    # Sending

    def k11(self, proc, thread, coid, send_iov, send_parts, recv_iov, recv_parts, _):
        """MsgSendv"""
        conn = self.connection(proc, coid)
        data = proc.gather(proc.read_iov(send_iov, send_parts))
        if conn.target == 'mq':
            return self.mq_send(proc, thread, conn.mq, data, (-signed32(recv_parts)) & 0x1F)
        buffers = proc.read_iov(recv_iov, recv_parts) if recv_iov else []
        thread.cancel = None
        if conn.target == 'proc':
            return self.process_manager(proc, thread, conn, data, buffers, coid)
        return self.send(thread, conn.target, data, buffers, coid)

    k12 = k11

    def send(self, thread, chan, data, buffers, coid):
        msg = Msg(chan, thread.prio)
        msg.thread = thread
        msg.data = data
        msg.reply_buffers = buffers
        msg.coid = coid
        thread.msg = msg
        if chan.proc.exit_reason is not None:
            return Err(ESRCH)
        chan.queue.append(msg)
        self.block(thread, 'SEND', 'to %s' % chan.proc.name)

        def cancel():
            if msg in chan.queue:
                chan.queue.remove(msg)
            else:
                chan.proc.received.pop(msg.rcvid, None)

        thread.cancel = cancel
        self.match_receivers(chan)
        return BLOCK

    def k20(self, proc, thread, coid, prio, code, value, *_):
        """MsgSendPulse"""
        prio = signed32(prio) if signed32(prio) >= 0 else thread.prio
        return self.send_pulse(proc, coid, prio, signed_byte(code), value)

    def k21(self, proc, thread, rcvid, event_addr, *_):
        """MsgDeliverEvent"""
        event = proc.read(event_addr, 16)
        if rcvid == 0 or rcvid == 0xFFFFFFFF:
            return self.deliver_event(proc, event)
        msg = proc.received.get(rcvid)
        client = msg.thread.proc if msg else proc.clients.get(rcvid)
        if client is None:
            return Err(ESRCH)
        return self.deliver_event(client, event)

    def k25(self, proc, thread, *_):
        """MsgVerifyEvent"""
        return 0

    def deliver_event(self, proc, event):
        """struct sigevent: a pulse, or a signal. Then its number is in the place of coid."""
        kind, coid, value, code_prio = struct.unpack('<4I', event)
        kind &= 0xFFFF
        if proc.exit_reason is not None:
            return 0
        if kind == SIGEV_PULSE:
            # The priority of the event (upper half of code_prio) is not used: when it is set the
            # number is out of range, and send_pulse() takes the default.
            return self.send_pulse(proc, coid, code_prio, signed_byte(code_prio), value)
        if kind == SIGEV_SIGNAL:
            self.signal_or_end(proc, coid)
        elif kind:
            self.note('EVENT', '%s: event kind %d not built %s' % (proc.name, kind, event.hex()))
        return 0

    def send_pulse(self, proc, coid, prio, code, value):
        conn = proc.conns.get(coid)
        if not conn:
            return Err(EBADF)
        chan = conn.target
        if isinstance(chan, str):
            self.trace_line('pulse to a stand-in: %s code %d value %#x' % (chan, code, value))
            return 0
        if chan.proc.exit_reason is not None:
            return Err(ESRCH)
        msg = Msg(chan, prio if 0 <= prio < 256 else DEFAULT_PULSE_PRIO)
        scoid = self.server_coid(0, coid)
        msg.pulse = struct.pack('<HHb3xIi', 0, 0, code, value & 0xFFFFFFFF, scoid)
        chan.queue.append(msg)
        self.match_receivers(chan)
        return 0

    # Receiving and answering

    def next_message(self, chan, pulses_only):
        """The oldest message of the highest priority."""
        candidates = [msg for msg in chan.queue if msg.pulse is not None or not pulses_only]
        return max(candidates, key=lambda msg: (msg.prio, -msg.seq), default=None)

    def match_receivers(self, chan):
        """Gives waiting messages to waiting receivers."""
        while chan.receivers and chan.queue:
            thread, buffers, info, pulses_only = chan.receivers[0]
            msg = self.next_message(chan, pulses_only)
            if not msg:
                return
            chan.receivers.pop(0)
            if thread.state == 'RECEIVE':
                self.finish(thread, self.hand_over(chan, msg, thread, buffers, info))

    def hand_over(self, chan, msg, thread, buffers, info):
        """Copies a message to its receiver and returns the rcvid (0 for a pulse)."""
        proc = thread.proc
        chan.queue.remove(msg)
        if msg.pulse is not None:
            proc.scatter(buffers, msg.pulse)
            if info:
                scoid = unpack32(msg.pulse, 12)
                proc.write(
                    info,
                    pack_msg_info(
                        chid=chan.id, scoid=scoid, length=16, full_length=16, prio=msg.prio
                    ),
                )
            return 0
        proc.last_rcvid += 1
        msg.rcvid = proc.last_rcvid
        proc.received[msg.rcvid] = msg
        msg.delivered = proc.scatter(buffers, msg.data)
        client = msg.thread
        client.state = 'REPLY'
        client.why = 'from %s' % proc.name
        proc.last_client = client.proc.pid
        proc.clients[msg.rcvid] = client.proc
        if client.timeout and client.timeout[0] & (1 << STATE['REPLY']):
            self.block(client, 'REPLY', 'from %s' % proc.name)
        if info:
            proc.write(info, self.message_info(msg))
        if not chan.flags & CHANNEL_FIXED_PRIORITY and thread.prio < msg.prio:
            thread.prio = msg.prio
        return msg.rcvid

    def message_info(self, msg):
        client = msg.thread
        return pack_msg_info(
            pid=client.proc.pid,
            tid=client.tid,
            chid=msg.chan.id,
            scoid=self.server_coid(client.proc.pid, msg.chan.id),
            coid=signed32(msg.coid),
            length=msg.delivered,
            full_length=len(msg.data) or msg.delivered,
            prio=msg.prio,
        )

    def receive(self, proc, thread, chid, buffers, info, pulses_only=False):
        queue = self.message_queues.get(chid)
        if queue:
            if queue.messages:
                thread.timeout = None
                return self.mq_receive(queue, thread, buffers, info)
            waiting = queue.receivers
            entry = (thread, buffers, info)
            why = 'message queue %d' % (chid & 0xFFFF)
        else:
            chan = proc.chans.get(chid)
            if not chan:
                return Err(ESRCH)
            msg = self.next_message(chan, pulses_only)
            if msg:
                thread.timeout = None
                return self.hand_over(chan, msg, thread, buffers, info)
            waiting = chan.receivers
            entry = (thread, buffers, info, pulses_only)
            why = 'channel %d' % chid

        def cancel():
            if entry in waiting:
                waiting.remove(entry)

        waiting.append(entry)
        thread.cancel = cancel
        return self.block(thread, 'RECEIVE', why)

    def k14(self, proc, thread, chid, iov, parts, info, *_):
        """MsgReceivev"""
        return self.receive(proc, thread, chid, proc.read_iov(iov, parts), info)

    def k24(self, proc, thread, chid, iov, parts, info, *_):
        """MsgReceivePulsev"""
        return self.receive(proc, thread, chid, proc.read_iov(iov, parts), info, True)

    def k15(self, proc, thread, rcvid, status, iov, parts, *_):
        """MsgReplyv"""
        msg = proc.received.pop(rcvid, None)
        if not msg:
            return Err(ESRCH)
        client = msg.thread
        if client.proc.exit_reason is None and client.state != 'DEAD':
            data = proc.gather(proc.read_iov(iov, parts)) if iov else b''
            client.proc.scatter(msg.reply_buffers, data)
            self.finish(client, status)
        return 0

    def k13(self, proc, thread, rcvid, errno, *_):
        """MsgError"""
        msg = proc.received.pop(rcvid, None)
        if not msg:
            return Err(ESRCH)
        if errno == ENOENT and msg.on_not_found:
            msg.on_not_found()
            return 0
        self.finish(msg.thread, Err(errno) if errno else 0)
        return 0

    def k16(self, proc, thread, rcvid, iov, parts, offset, *_):
        """MsgReadv"""
        msg = proc.received.get(rcvid)
        if not msg:
            return Err(ESRCH)
        return proc.scatter(proc.read_iov(iov, parts), msg.data[offset:])

    def k17(self, proc, thread, rcvid, iov, parts, offset, *_):
        """MsgWritev"""
        msg = proc.received.get(rcvid)
        if not msg:
            return Err(ESRCH)
        data = proc.gather(proc.read_iov(iov, parts))
        return msg.thread.proc.scatter(msg.reply_buffers, data, offset)

    def k19(self, proc, thread, rcvid, info, *_):
        """MsgInfo"""
        msg = proc.received.get(rcvid)
        if not msg:
            return Err(ESRCH)
        proc.write(info, self.message_info(msg))
        return 0

    def chain_servers(self, thread, conn, path, first, request):
        """Prepares the other servers of a path for the case that the first one says ENOENT.

        Several programs can serve the same name (two qdb processes serve /dev/qdb). The kernel
        then asks one after the other.
        """
        others = [
            server
            for server in self.servers
            if server is not first
            and server['path'] == first['path']
            and server['type'] == first['type']
        ]
        if not others:
            return
        buffers = thread.msg.reply_buffers
        coid = thread.msg.coid

        def ask_next():
            while others:
                server = others.pop(0)
                proc = self.procs.get(server['pid'])
                chan = proc and proc.chans.get(server['chid'])
                if not chan:
                    continue
                conn.target = chan
                self.trace_line(
                    '      open %s goes on to the next %s (pid %d)' % (path, proc.name, proc.pid)
                )
                forwarded = request[:0x10] + pack32(server['handle']) + request[0x14:]
                if self.send(thread, chan, forwarded, buffers, coid) is BLOCK:
                    thread.msg.on_not_found = ask_next if others else None
                    return
            self.finish(thread, Err(ENOENT))

        thread.msg.on_not_found = ask_next

    # POSIX message queues: the mq program keeps the names, the kernel keeps the messages.

    def k37(self, proc, thread, number, old, new, flags, *_):
        """ChannelConnectAttr: length of a message queue, event for the next message"""
        queue = self.message_queues.get(number)
        if not queue and number in proc.conns:
            queue = proc.conns[number].mq
        if not queue:
            return Err(EBADF)
        if old:
            proc.write(old, pack32(len(queue.messages)))
        if new and flags & 0x20:
            queue.notify = (proc, proc.read(new, 16)) if proc.read32(new) else None
        return 0

    def mq_send(self, proc, thread, queue, data, prio):
        if len(queue.messages) >= queue.max_messages and not queue.receivers:

            def cancel():
                queue.senders = [sender for sender in queue.senders if sender[0] is not thread]

            queue.senders.append((thread, data, prio))
            thread.cancel = cancel
            return self.block(thread, 'SEND', 'message queue %d full' % (queue.id & 0xFFFF))
        queue.put(data, prio)
        if queue.receivers:
            receiver, buffers, info = queue.receivers.pop(0)
            self.finish(receiver, self.mq_receive(queue, receiver, buffers, info))
        elif queue.notify and len(queue.messages) == 1:
            target, event = queue.notify
            queue.notify = None
            self.deliver_event(target, event)
        return 0

    def mq_receive(self, queue, thread, buffers, info):
        neg_prio, _, data = queue.messages.pop(0)
        thread.proc.scatter(buffers, data)
        if info:
            thread.proc.write(
                info,
                pack_msg_info(
                    chid=queue.id, length=len(data), full_length=len(data), prio=-neg_prio
                ),
            )
        if queue.senders:
            sender, waiting_data, prio = queue.senders.pop(0)
            queue.put(waiting_data, prio)
            self.finish(sender, 0)
        return 0

    # Messages to the process manager

    def process_manager(self, proc, thread, conn, request, buffers, coid):
        """Answers with the handler mXX, which returns (status, reply data), an Err or BLOCK."""
        msg_type, subtype = struct.unpack_from('<2H', request)
        thread.send_coid = coid
        thread.reply_buffers = buffers
        handler = getattr(self, 'm%x' % msg_type, None)
        if self.trace and self.trace(proc):
            name = MESSAGE_NAMES.get(msg_type, hex(msg_type))
            self.trace_line(
                '   msg %s sub %#x on %#x: %s' % (name, subtype, coid, request[:72].hex())
            )
        if not handler:
            caller = proc.where(proc.uc.reg_read(LR))
            self.note(
                'PROCESS MANAGER',
                'message %#x sub %#x not built (%s, %s): %s'
                % (msg_type, subtype, proc.name, caller, request[:1200].hex()),
                once=('pm', msg_type),
            )
            return Err(ENOSYS)
        answer = handler(proc, thread, conn, request)
        if answer is BLOCK or isinstance(answer, Err):
            return answer
        status, data = answer
        proc.scatter(buffers, data)
        return status
