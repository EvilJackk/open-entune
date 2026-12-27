"""A memory limit for this process and every process it starts (Windows only).

More memory than that gives an error instead of a stuck PC."""

import ctypes
from ctypes import wintypes

# JOBOBJECT_EXTENDED_LIMIT_INFORMATION and its flags, see the Windows API
EXTENDED_LIMIT_INFORMATION = 9
LIMIT_JOB_MEMORY = 0x200
LIMIT_KILL_ON_JOB_CLOSE = 0x2000


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ('process_time_limit', ctypes.c_int64),
        ('job_time_limit', ctypes.c_int64),
        ('flags', wintypes.DWORD),
        ('min_working_set', ctypes.c_size_t),
        ('max_working_set', ctypes.c_size_t),
        ('active_process_limit', wintypes.DWORD),
        ('affinity', ctypes.c_size_t),
        ('priority_class', wintypes.DWORD),
        ('scheduling_class', wintypes.DWORD),
        ('io_counters', ctypes.c_uint64 * 6),
        ('process_memory_limit', ctypes.c_size_t),
        ('job_memory_limit', ctypes.c_size_t),
        ('peak_process_memory', ctypes.c_size_t),
        ('peak_job_memory', ctypes.c_size_t),
    ]


def limit_memory(gigabytes):
    """Limits this process together with all processes that it starts. They also end with it."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    limits = ExtendedLimits()
    limits.flags = LIMIT_JOB_MEMORY | LIMIT_KILL_ON_JOB_CLOSE
    limits.job_memory_limit = int(gigabytes * (1 << 30))
    # The handle stays open on purpose: closing it would end this process.
    job = kernel32.CreateJobObjectW(None, None)
    if kernel32.SetInformationJobObject(
        job, EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())
