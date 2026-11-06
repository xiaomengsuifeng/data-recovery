import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from recovery_desktop import runtime_cache


class RuntimeCacheTests(unittest.TestCase):
    def setUp(self):
        runtime_cache._type_cache_clearer.cache_clear()
        self.addCleanup(runtime_cache._type_cache_clearer.cache_clear)

    def test_documented_signature_is_cached_and_called(self):
        clear = Mock(return_value=123)
        with patch.object(runtime_cache.ctypes, 'pythonapi', SimpleNamespace(PyType_ClearCache=clear)), \
                patch.object(runtime_cache.sys, 'implementation', SimpleNamespace(name='cpython')):
            self.assertTrue(runtime_cache.release_type_cache())
            self.assertTrue(runtime_cache.release_type_cache())
        self.assertEqual(clear.argtypes, [])
        self.assertIs(clear.restype, ctypes.c_uint)
        self.assertEqual(clear.call_count, 2)

    def test_missing_symbol_and_other_implementation_are_safe(self):
        for name in ('cpython', 'pypy'):
            with self.subTest(implementation=name), \
                    patch.object(runtime_cache.ctypes, 'pythonapi', SimpleNamespace()), \
                    patch.object(runtime_cache.sys, 'implementation', SimpleNamespace(name=name)):
                runtime_cache._type_cache_clearer.cache_clear()
                self.assertFalse(runtime_cache.release_type_cache())

    def test_native_call_works_without_private_sys_attribute(self):
        with patch.object(runtime_cache.sys, '_clear_type_cache', None, create=True):
            self.assertEqual(runtime_cache.release_type_cache(),
                             runtime_cache.sys.implementation.name == 'cpython'
                             and hasattr(ctypes.pythonapi, 'PyType_ClearCache'))

    def test_real_c_api_errors_are_not_hidden(self):
        with patch.object(runtime_cache, '_type_cache_clearer', return_value=Mock(side_effect=RuntimeError('native error'))):
            with self.assertRaisesRegex(RuntimeError, 'native error'):
                runtime_cache.release_type_cache()
