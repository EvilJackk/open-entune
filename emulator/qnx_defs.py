"""Constants of QNX 6.5 for ARM and the helpers that pack and unpack 32-bit words."""

import struct

from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)

R0 = UC_ARM_REG_R0
R1 = UC_ARM_REG_R1
R2 = UC_ARM_REG_R2
R3 = UC_ARM_REG_R3
R4 = UC_ARM_REG_R4
R5 = UC_ARM_REG_R5
R12 = UC_ARM_REG_R12
SP = UC_ARM_REG_SP
LR = UC_ARM_REG_LR
PC = UC_ARM_REG_PC

EPERM = 1
ENOENT = 2
ESRCH = 3
EINTR = 4
EIO = 5
ENOEXEC = 8
EBADF = 9
ECHILD = 10
EAGAIN = 11
ENOMEM = 12
EFAULT = 14
EBUSY = 16
EEXIST = 17
ENOTDIR = 20
EISDIR = 21
EINVAL = 22
ENOTTY = 25
ESPIPE = 29
EROFS = 30
EDEADLK = 45
ENOSYS = 89
ENOTEMPTY = 93
ETIMEDOUT = 260

SIGCHLD = 18

# Thread states that can time out, with the numbers QNX gives them. TimerTimeout() selects states
# by a mask with bit 1 << number.
STATE = {
    'SEND': 4,
    'RECEIVE': 5,
    'REPLY': 6,
    'SIGSUSPEND': 10,
    'SIGWAITINFO': 11,
    'NANOSLEEP': 12,
    'MUTEX': 13,
    'CONDVAR': 14,
    'JOIN': 15,
    'INTR': 16,
    'SEM': 17,
}

# Kernel calls by number
KERNEL_CALL_NAMES = {
    0: 'NOP',
    1: 'TraceEvent',
    7: 'SysCpupageGet',
    8: 'SysCpupageSet',
    10: 'MsgCurrent',
    11: 'MsgSendv',
    12: 'MsgSendvnc',
    13: 'MsgError',
    14: 'MsgReceivev',
    15: 'MsgReplyv',
    16: 'MsgReadv',
    17: 'MsgWritev',
    19: 'MsgInfo',
    20: 'MsgSendPulse',
    21: 'MsgDeliverEvent',
    23: 'MsgReadiov',
    24: 'MsgReceivePulsev',
    25: 'MsgVerifyEvent',
    26: 'SignalKill',
    27: 'SignalReturn',
    28: 'SignalFault',
    29: 'SignalAction',
    30: 'SignalProcmask',
    31: 'SignalSuspend',
    32: 'SignalWaitinfo',
    35: 'ChannelCreate',
    36: 'ChannelDestroy',
    37: 'ChannelConnectAttr',
    39: 'ConnectAttach',
    40: 'ConnectDetach',
    41: 'ConnectServerInfo',
    42: 'ConnectClientInfo',
    43: 'ConnectFlags',
    46: 'ThreadCreate',
    47: 'ThreadDestroy',
    49: 'ThreadDetach',
    50: 'ThreadJoin',
    51: 'ThreadCancel',
    52: 'ThreadCtl',
    55: 'InterruptAttach',
    58: 'InterruptWait',
    65: 'ClockTime',
    66: 'ClockAdjust',
    67: 'ClockPeriod',
    68: 'ClockId',
    70: 'TimerCreate',
    71: 'TimerDestroy',
    72: 'TimerSettime',
    73: 'TimerInfo',
    74: 'TimerAlarm',
    75: 'TimerTimeout',
    78: 'SyncTypeCreate',
    79: 'SyncDestroy',
    80: 'SyncMutexLock',
    81: 'SyncMutexUnlock',
    82: 'SyncCondvarWait',
    83: 'SyncCondvarSignal',
    84: 'SyncSemPost',
    85: 'SyncSemWait',
    86: 'SyncCtl',
    87: 'SyncMutexRevive',
    88: 'SchedGet',
    89: 'SchedSet',
    90: 'SchedYield',
    91: 'SchedInfo',
    92: 'SchedCtl',
    0xFE000000: 'ClockCycles',
    0xFF000000: 'CompareAndSwap',
}

# Messages to the process manager by type
MESSAGE_NAMES = {
    0: 'SYS_CONF',
    0x10: 'PROC_SPAWN',
    0x11: 'PROC_WAIT',
    0x40: 'MEM_MAP',
    0x41: 'MEM_CTRL',
    0x42: 'MEM_INFO',
    0x43: 'MEM_OFFSET',
    0x44: 'MEM_DEBUG_INFO',
    0x100: 'IO_CONNECT',
    0x101: 'IO_READ',
    0x102: 'IO_WRITE',
    0x104: 'IO_STAT',
    0x105: 'IO_NOTIFY',
    0x106: 'IO_DEVCTL',
    0x108: 'IO_PATHCONF',
    0x109: 'IO_LSEEK',
    0x10A: 'IO_CHMOD',
    0x10B: 'IO_CHOWN',
    0x10C: 'IO_UTIME',
    0x10D: 'IO_OPENFD',
    0x10E: 'IO_FDINFO',
    0x10F: 'IO_LOCK',
    0x110: 'IO_SPACE',
    0x111: 'IO_SHUTDOWN',
    0x112: 'IO_MMAP',
    0x113: 'IO_MSG',
    0x115: 'IO_DUP',
    0x116: 'IO_CLOSE',
    0x119: 'IO_SYNC',
}


def pack32(*values):
    """Packs numbers as little-endian 32-bit words."""
    return struct.pack('<%dI' % len(values), *[value & 0xFFFFFFFF for value in values])


def unpack32(data, offset=0):
    """Reads one unsigned little-endian 32-bit word."""
    return struct.unpack_from('<I', data, offset)[0]


def signed32(value):
    """Reads an unsigned 32-bit number as a signed one."""
    return value - (1 << 32) if value & 0x80000000 else value


class Err(Exception):
    """An error number for the program. Handlers return it or raise it."""

    def __init__(self, errno):
        self.errno = errno


# A call handler returns this when the thread has to wait.
BLOCK = object()
