"""Release transient Qt enum lookup names through CPython's documented C API."""
import ctypes
from functools import lru_cache
import sys


@lru_cache(maxsize=1)
def _type_cache_clearer():
    if sys.implementation.name != 'cpython':
        return None
    try:
        # pythonapi is a PyDLL: it retains the GIL while calling the Stable ABI.
        clear = ctypes.pythonapi.PyType_ClearCache
    except AttributeError:
        return None
    clear.argtypes = []
    clear.restype = ctypes.c_uint
    return clear


def release_type_cache():
    """Return whether the runtime exposes the API; not a memory-release claim."""
    clear = _type_cache_clearer()
    if clear is None:
        return False
    clear()
    return True
