"""Windows resource counters and stability thresholds for Rust acceptance runs."""
import ctypes
from ctypes import wintypes
import math
import os
import statistics

MIB = 1024 * 1024
LIMITS = {
    'working_set_bytes': {'ceiling': 768 * MIB, 'growth': 16 * MIB, 'slope': MIB},
    'private_commit_bytes': {'ceiling': 1024 * MIB, 'growth': 16 * MIB, 'slope': MIB},
    'handles': {'ceiling': 4096, 'above_initial': 64, 'growth': 8, 'slope': 0.25},
    'threads': {'ceiling': 64, 'above_initial': 8, 'growth': 2, 'slope': 0.1},
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class MemoryCounters(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize',
        'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
        'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


class ThreadEntry(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in
                ('dwSize', 'cntUsage', 'th32ThreadID', 'th32OwnerProcessID')]
    _fields_ += [('tpBasePri', wintypes.LONG), ('tpDeltaPri', wintypes.LONG), ('dwFlags', wintypes.DWORD)]


def process_resources():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessHandleCount.restype = wintypes.BOOL
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Thread32First.argtypes = kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32First.restype = kernel.Thread32Next.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    current = kernel.GetCurrentProcess()
    memory, handles = MemoryCounters(), wintypes.DWORD()
    memory.cb = ctypes.sizeof(memory)
    if not kernel.K32GetProcessMemoryInfo(current, ctypes.byref(memory), memory.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetProcessHandleCount(current, ctypes.byref(handles)):
        raise ctypes.WinError(ctypes.get_last_error())
    snapshot = kernel.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    threads, entry = 0, ThreadEntry()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        found = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            threads += entry.th32OwnerProcessID == os.getpid()
            entry.dwSize = ctypes.sizeof(entry)
            found = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        require(ctypes.get_last_error() == 18 and threads > 0, 'Windows thread enumeration failed')
    finally:
        if not kernel.CloseHandle(snapshot):
            raise ctypes.WinError(ctypes.get_last_error())
    return {'working_set_bytes': memory.WorkingSetSize, 'private_commit_bytes': memory.PrivateUsage,
            'peak_working_set_bytes': memory.PeakWorkingSetSize,
            'peak_private_commit_bytes': memory.PeakPagefileUsage,
            'handles': handles.value, 'threads': threads}


def assess_resources(cycles, warmup, initial_resources=None):
    """Evaluate cleared snapshots, ignoring OS lifetime peaks as leak signals."""
    require(2 <= warmup and len(cycles) - warmup >= 6, 'Need warmup and at least six measured cycles')
    require(all(cycle['live_workers'] == 0 for cycle in cycles), 'A finished Worker remains alive')
    measured = cycles[warmup:]
    result, failures = {}, []
    for key, limits in LIMITS.items():
        values = [cycle['stages']['cleared'][key] for cycle in measured]
        all_values = [stage[key] for cycle in cycles for stage in cycle['stages'].values()]
        require(all(isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and value >= 0 for value in all_values), 'Invalid resource sample: ' + key)
        midpoint = (len(values) - 1) / 2
        slope = sum((index - midpoint) * value for index, value in enumerate(values)) / sum(
            (index - midpoint) ** 2 for index in range(len(values)))
        growth = statistics.median(values[-3:]) - statistics.median(values[:3])
        stage_max = max(all_values)
        ceiling = limits['ceiling']
        if 'above_initial' in limits:
            baseline = (initial_resources or cycles[0]['stages']['cleared'])[key]
            require(isinstance(baseline, int) and baseline >= 0, 'Invalid initial resource sample')
            ceiling = min(ceiling, baseline + limits['above_initial'])
        exceeded = stage_max > ceiling
        growing = growth > limits['growth'] and slope > limits['slope']
        result[key] = dict(first_three_median=statistics.median(values[:3]),
                           last_three_median=statistics.median(values[-3:]), growth=growth,
                           slope_per_cycle=slope, all_stages_maximum=stage_max,
                           effective_ceiling=ceiling,
                           ceiling_exceeded=exceeded, sustained_growth=growing)
        if exceeded or growing:
            failures.append(key)
    return {'status': 'failed' if failures else 'passed', 'failures': failures, 'metrics': result,
            'warmup_cycles': warmup, 'measured_cycles': len(measured), 'limits': LIMITS,
            'method': 'OLS slope and last/first three cleared-cycle medians must both exceed tolerance; '
                      'absolute ceilings apply to all sampled stages. OS peaks are lifetime values only.'}
