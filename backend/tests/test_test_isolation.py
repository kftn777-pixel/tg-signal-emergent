"""Regression checks for the test-only stub guard."""

import sys
from types import ModuleType

from conftest import isolate_test_stubs


def test_restores_replaced_modules_and_attributes():
    original = sys.modules.get("engine")
    module = original if isinstance(original, ModuleType) else ModuleType("engine")
    sys.modules["engine"] = module
    previous = vars(module).get("run_real")
    guard = isolate_test_stubs.__wrapped__()
    next(guard)
    module.run_real = object()
    sys.modules["engine"] = ModuleType("engine")
    try:
        next(guard)
    except StopIteration:
        pass
    assert sys.modules["engine"] is module
    assert vars(module).get("run_real") is previous
    if original is None:
        sys.modules.pop("engine", None)


def test_removes_new_stub_module():
    original = sys.modules.pop("po_client", None)
    guard = isolate_test_stubs.__wrapped__()
    next(guard)
    sys.modules["po_client"] = ModuleType("po_client")
    try:
        next(guard)
    except StopIteration:
        pass
    assert "po_client" not in sys.modules
    if original is not None:
        sys.modules["po_client"] = original
