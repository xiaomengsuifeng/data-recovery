"""Windows memory counters for the current desktop worker process."""
import ctypes as c
from ctypes import wintypes as w

from run_desktop_soak import MemoryCounters

memory = c.WinDLL("kernel32", use_last_error=True).K32GetProcessMemoryInfo
memory.restype = w.BOOL
memory.argtypes = (w.HANDLE, c.POINTER(MemoryCounters), w.DWORD)
